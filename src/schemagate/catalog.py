# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""Catalog: identity-scoped schema selection.

Retrieval is hybrid. Vector similarity alone under-performs badly on schema
text because identifiers are not sentences; BM25 alone misses paraphrase
("owe us money" -> balance). Ranks from both are fused with Reciprocal Rank
Fusion, then foreign-key expansion pulls in join tables the question never
names -- the single biggest cause of unrunnable generated SQL.
"""
from __future__ import annotations

import re
import math
import os
from collections import Counter
from typing import Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, Union

from .embedder import (Embedder, HashingEmbedder, tokenize, expand_joins,
                       expand_acronyms)
from .identity import Principal
from .models import ObjectDoc, Scored, Selection, allowed, ForeignKey
from .stores.memory import MemoryStore

#: The rank-fusion constant: each channel votes ``weight / (K + rank + 1)``.
#:
#: 60 is the textbook value, chosen for ranked lists a thousand long. On a
#: schema it made presence worth more than rank: at K=60 first place in a
#: channel is 1/61 and thirtieth is 1/91, so an object three lexical channels
#: rank anywhere beat one the vector channel ranks first and the others cannot
#: see at all. On a schema whose column names are codes that is every table
#: that matters: measured on LiveSQLBench-Large (Snowflake's SQL-Schema-
#: Retrieval, table level, recall@10) the vector channel alone scored 60.8 and
#: the fusion of all channels 48.2. At 10, first place is 1/11 and thirtieth
#: 1/41, rank counts again, and the same fusion scored 64.9 -- with BEAVER,
#: BIRD, Spider and LiveSQLBench unchanged or better. See `select`.
_RRF_K = 10

#: Name suffixes that, in practice, mean "a copy of the table without this
#: suffix". An object is treated as a shadow only when the un-suffixed base
#: object also exists in the catalog, so a standalone ``orders_v2`` with no
#: ``orders`` is never touched. Override with ``Catalog(shadow_suffixes=...)``
#: or disable with an empty sequence.
DEFAULT_SHADOW_SUFFIXES = (
    "_bkp", "_backup", "_bak", "_old", "_tmp", "_temp", "_new", "_copy",
    "_archive", "_arch", "_hist", "_stg", "_staging", "_v1", "_v2", "_v3",
    "_prev", "_orig",
)
# Deliberately absent: "_test" and "_dev" (and "test_", "dev_" below). In a
# clinical schema lab_test is a real table and in a telemetry schema dev_
# means device; demoting a whole domain by accident is worse than missing
# a copy. Add them yourself if your naming convention is unambiguous.

#: How much a shadow's fused score is multiplied by. 0.5 is enough to put it
#: below its base when they would otherwise tie, and not enough to hide it
#: from a question that names it outright ("the v2 claim line table").
SHADOW_PENALTY = 0.5

#: How much the name field counts for in fusion, against 1.0 for the body and
#: 1.0 for vectors. Equal: a question that names an object should reach it on
#: the name alone, and a question that describes one should still reach it on
#: the description alone.
NAME_WEIGHT = 1.0

#: What it is worth for the question to spell an object's name out. Naming a
#: thing is the strongest evidence a question can carry -- stronger than any
#: similarity -- and rank fusion cannot express that on its own: RRF turns
#: every score into 1/(60+rank), so the object the user actually named
#: arrives a hair above the ones that merely share a word with it, and the
#: other two channels can out-vote it. "show the contacts of xmagnet" put
#: `contacts_audit` and `auto_warmup_contacts` ahead of `contacts`.
#:
#: Deliberately multiplicative on an already-fused score, so it orders the
#: named objects among themselves rather than flattening them, and so an
#: object that is named but otherwise irrelevant still cannot beat one that
#: is named AND matches.
NAMED_BOOST = 4.0

#: Weight of the glossary channel (``Catalog.term``) in rank fusion, at parity
#: with the other channels. A matched term also earns ``NAMED_BOOST``: a word
#: the organisation itself defined as meaning this object is as strong a
#: signal as the user typing the object's name.
TERM_WEIGHT = 1.0

#: A concept one step from a matched one (broader or narrower): half a
#: channel, no boost, no guaranteed slot.
RELATED_WEIGHT = 0.5

#: A question word has to be informative before its absence is worth a slot.
#: Measured against the name field, where the domain's own nouns stay rare:
#: "tenant" is in 30 names of 1,245, "the" is in none. Low enough to catch a
#: common-ish entity, high enough that filler never buys a table.
_COVERAGE_MIN_IDF = 2.0

#: At most this many added for coverage, so a long question cannot quietly
#: double the prompt it was meant to keep small.
_COVERAGE_MAX = 3


#: What a description is worth, against 1.0 for the name and 1.0 for the body.
#: Below them on purpose: a description is generated, it is the part most
#: likely to be wrong or generic, and it should be able to help a question
#: that uses no schema words without being able to overturn a question that
#: names an object outright.
#: Equal to the others. An earlier version starved this channel to keep bad
#: descriptions from doing damage; that was the wrong lever and it cost
#: "per member per month cost" -> v_pmpm. Isolation is what contains a weak
#: catalogue -- prose can only ever win the prose channel -- so the weight can
#: be honest about how useful a good description is.
PROSE_WEIGHT = 1.0


def _body_text(doc) -> str:
    """What the body channel indexes: everything `embed_text` carries except
    the per-column comments.

    The same sentence should not vote three times. A column comment is
    already reachable through the prose channel, and its column through the
    name it is attached to; putting it in the body document as well makes a
    wide table match any question that shares a word with any one of its
    columns' text. Measured on Spider 2.0-lite, whose tables carry a
    description per column: a table with 181 of them was being ranked for
    questions about none of them, and taking the comments out of this
    channel alone recovered eleven of the thirteen questions that deleting
    every description recovered (n=212, p=0.0225 at k=10).

    The vectors are deliberately *not* built from this. `embed_text` is a
    published, pinned guarantee -- changing it would invalidate every stored
    index -- so the fix is scoped to the channel that can be rebuilt.
    """
    parts = [doc.name.replace("_", " "), doc.name]
    if doc.hint:
        parts.append(doc.hint)
    if doc.description:
        parts.append(doc.description)
    parts.extend(c.name.replace("_", " ") for c in doc.columns)
    if doc.definition:
        from .models import _identifiers
        parts.append(_identifiers(doc.definition))
    return " \n".join(p for p in parts if p)


def _prose_text(doc) -> str:
    """Everything written *about the object as a whole*: hint, description.

    Not the per-column comments. One hundred and eighty-one column blurbs
    concatenated are not a description of the table they belong to, and
    indexing them here makes the prose channel rank a wide table for any
    question that brushes any of its columns.
    """
    return " ".join(x for x in (doc.hint or "", doc.description or "") if x)


def _name_text(doc) -> str:
    """Just the identifiers: schema, name, and the name split on underscores."""
    return " ".join(x for x in (doc.schema or "", doc.name or "",
                                (doc.name or "").replace("_", " ")) if x)

_NAME_COLUMN = re.compile(r"(?:^|_)(?:name|title|label)$", re.I)


def _names_something(doc) -> bool:
    """Whether a table holds a name a reader would show: `name`, `display_name`, `last_name`, `title`."""
    return any(_NAME_COLUMN.search(c.name or "") for c in doc.columns)


#: The join graph's vote in ``select``: an object gains ``JOIN_WEIGHT`` times the
#: summed fused scores of its neighbours among the ``JOIN_WINDOW`` best-ranked
#: objects. See ``Catalog._join_lift``.
#:
#: Off by default. On a schema crowded with look-alike tables it helps (LiveSQLBench-Large recall@10 64.9 -> 74.9
#: at 0.25), but on questions in business words, which share no vocabulary with the schema, it lifts the tables
#: that join the first guesses over the right ones: tests/bench.py's clinical claims fell 46.7% -> 33.3% and the
#: claims warehouse 58.3% -> 33.3% at 0.25, and the warehouse still lost a question at 0.05. Turn it on for a big
#: distractor-heavy schema with `Catalog.join_weight = 0.25`.
JOIN_WEIGHT = 0.0
JOIN_WINDOW = 10
#: How many statements must have used two tables together before the query log's
#: word counts as an edge -- the same bar ``learn_from_log`` sets for a key.
JOIN_LOG_MIN = 2


#: Prefixes that mark a staging or scratch copy of some other object. An
#: object is a shadow only when another, non-shadow object shares its stem
#: once layer prefixes (dim_, fact_, v_ ...) are stripped: ``stg_member`` is
#: demoted because ``dim_member`` exists; a lone ``stg_events`` is not.
DEFAULT_SHADOW_PREFIXES = (
    "stg_", "staging_", "tmp_", "temp_", "bkp_", "backup_", "old_",
    "copy_", "scratch_", "wip_",
)

#: Layer prefixes ignored when matching a staging copy to its real object.
_LAYER_PREFIXES = ("dim_", "fact_", "fct_", "f_", "d_", "v_", "vw_", "view_",
                   "bridge_", "br_", "tbl_", "t_", "agg_", "mv_")


#: Words that appear inside identifiers as glue, never as meaning.
_BOOST_STOP = frozenset("of by as at in on to for and or per the a an is are was".split())


#: Endings whose plural really does take "-es", so the "e" belongs to the
#: suffix and not to the word: box -> boxes, match -> matches, dish -> dishes.
_ES_PLURAL = ("s", "x", "z", "ch", "sh")


def _stem(t: str) -> str:
    """Just enough to let a plural meet its singular. Not a stemmer.

    The "-es" rule used to strip both letters unconditionally, which is right
    for `boxes -> box` and wrong for every noun whose singular already ends in
    "e". It turned `invoices` into `invoic` while `invoice` stayed `invoice`,
    so the two never met -- and the same for employees, notes, prices,
    packages, services. Six of eleven common plurals did not reach their
    singular, and this function exists for exactly that.

    It is not a small bug in a small helper. Both sides of the lexical index
    are stemmed through here, so a question asking about "invoices" simply did
    not match the `invoice` table on the lexical channel at all; it had to be
    rescued by vectors. The coverage pass, which asks whether a question word
    is informative enough to be worth a slot, missed them too.

    The fix is to strip "es" only after a sibilant, where English actually
    adds one, and otherwise to strip the "s" alone.
    """
    if len(t) > 4 and t.endswith("ies"):
        return t[:-3] + "y"
    if len(t) > 4 and t.endswith("es") and not t.endswith("ses"):
        return t[:-2] if t[:-2].endswith(_ES_PLURAL) else t[:-1]
    if len(t) > 3 and t.endswith("s") and not t.endswith("ss"):
        return t[:-1]
    return t


def _named_in(question_tokens: List[str], doc: ObjectDoc) -> bool:
    """True if the question spells out this object's name.

    A heuristic must never override what the user literally typed: if they
    ask for ``fact_claim_line_v2`` by name, the shadow penalty does not
    apply. Name tokens must appear contiguously, so "claim line" does not
    count as naming ``fact_claim_line_v2``.
    """
    name = tokenize(doc.name)
    if not name or len(name) > len(question_tokens):
        return False
    n = len(name)
    return any(question_tokens[i:i + n] == name
               for i in range(len(question_tokens) - n + 1))


def _schema_named_in(question_tokens: List[str], doc: ObjectDoc) -> bool:
    """True if the question spells out this object's schema.

    A copy in a variant schema has the same name as the table it copies, so
    the name cannot tell them apart. Asking for ``tpch_sf10`` can.
    """
    schema = tokenize(doc.schema or "")
    if not schema or len(schema) > len(question_tokens):
        return False
    n = len(schema)
    return any(question_tokens[i:i + n] == schema
               for i in range(len(question_tokens) - n + 1))


class _BM25:
    """Small in-memory BM25. Rebuilt on bootstrap; schemas are not big."""

    def __init__(self, docs: Sequence[str], k1: float = 1.4, b: float = 0.72):
        self.k1, self.b = k1, b
        # Stemmed, both sides. A question says "how many claims"; the object
        # says "one row per claim". Without this they are different words and
        # the match never happens -- which is not a quirk of one schema, it is
        # every plural anyone types: contacts/contact, orders/order,
        # users/user. Only the lexical layer stems; `tokenize` itself is left
        # alone because the embedder's vectors are a published, pinned
        # guarantee and changing them would break every stored index.
        self.docs = [[_stem(t) for t in tokenize(d)] for d in docs]
        self.len = [len(d) for d in self.docs]
        self.avg = (sum(self.len) / len(self.len)) if self.len else 0.0
        self.tf = [Counter(d) for d in self.docs]
        df: Counter = Counter()
        for d in self.docs:
            df.update(set(d))
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - c + 0.5) / (c + 0.5)) for t, c in df.items()}

    def _query_terms(self, query: str) -> List[str]:
        toks = tokenize(query)
        q = [_stem(t) for t in expand_joins(toks)]
        q.extend(t for t in expand_acronyms(toks, self.idf) if t not in q)
        return q

    def explained(self, query: str) -> List[float]:
        """How much of the question each document accounts for, 0..1.

        The share of the query's idf mass -- over the terms this field knows
        at all -- that the document contains. A document that matches one
        common word of a six-word question explains little of it; one that
        carries every informative word explains it all. BM25's score cannot
        say this: it grows with term frequency and shrinks with length, and
        its scale differs between fields and between questions, so it cannot
        be compared across channels. A share can.
        """
        # Sorted, so the floating-point sum is the same here and in the JS
        # twin: a set iterates in one order in Python and another in a
        # browser, and two near-tied objects then swapped places between them.
        q = sorted(set(self._query_terms(query)))
        total = 0.0
        for t in q:
            total += self.idf.get(t, 0.0)
        if total <= 0:
            return [0.0] * len(self.tf)
        out = []
        for tf in self.tf:
            m = 0.0
            for t in q:
                if t in self.idf and tf.get(t):
                    m += self.idf[t]
            out.append(m / total)
        return out

    def scores(self, query: str) -> List[float]:
        q = self._query_terms(query)
        out = []
        for i, tf in enumerate(self.tf):
            s = 0.0
            for t in q:
                f = tf.get(t, 0)
                if not f:
                    continue
                denom = f + self.k1 * (1 - self.b + self.b * self.len[i] / (self.avg or 1))
                s += self.idf.get(t, 0.0) * f * (self.k1 + 1) / denom
            out.append(s)
        return out


#: Set to "0" to keep the hashed embedder even when a sentence model is
#: installed. Only needed to reproduce an index built before this existed.
_AUTO_EMBEDDER_ENV = "SCHEMAGATE_AUTO_EMBEDDER"


def default_embedder() -> Embedder:
    """The best embedder available in this environment, chosen for you.

    `pip install schemagate` stays one dependency and gets the hashed n-gram
    vectoriser: offline, instant, byte-identical on every machine.

    But someone who installed `schemagate[huggingface]` has already paid for
    torch, and asking them to read a benchmark and pass `embedder=` before
    they see the benefit is our job pushed onto them. So it is taken
    automatically. Measured across the six bundled schemas, 98 questions, no
    descriptions: hashed 90/98, all-MiniLM-L6-v2 93/98. The gain is in the
    questions phrased the way people speak -- on the commerce schema, the one
    with the business-language set, 15/18 to 18/18 -- which is exactly where
    the hashed embedder is documented to be weak, because it matches
    substrings and "owe us money" shares none with `balance`.

    Not the default in the base install, and deliberately so: it would trade
    one dependency for torch, and the promise that the same text gives the
    same vector on every machine and every Python version.
    """
    if os.environ.get(_AUTO_EMBEDDER_ENV, "1") == "0":
        return HashingEmbedder()
    try:
        from .embedders.hf import SentenceTransformerEmbedder
        return SentenceTransformerEmbedder()
    except Exception:          # noqa: BLE001
        # Not installed, no network for the weights, no disk -- any of these
        # means fall back, never fail. The hashed embedder needs nothing and
        # is what the base install has always used.
        return HashingEmbedder()


#: A field abstains when the best query term it knows is less informative than
#: this. The number is an idf, on the same scale as `_COVERAGE_MIN_IDF` above.
#:
#: The case it exists for is the one the 1,245-object schema produced: every
#: description written in the domain's own vocabulary, so `contact` appears in
#: most of them and its idf in the prose field collapses towards zero. That
#: field then still produces a full ranking -- BM25 happily orders documents on
#: a term that separates none of them -- and rank fusion treats that ranking as
#: evidence equal to the name field's, where the same term is still worth 4.3.
#: Noise given a vote.
#:
#: Abstaining is not the same as scoring zero. A field that returns no ranking
#: contributes nothing to fusion and the remaining fields decide; a field that
#: ranks on a worthless term actively reorders the result.
#:
#: 0.1 is deliberately low. At N=1,200 it is reached only once a term is in
#: roughly 1,090 of 1,200 documents -- genuinely in almost everything. A term
#: in "only" 1,035 of 1,200 scores 0.147 and still votes, which is the right
#: side of the line to err on: a field that abstains too eagerly loses real
#: signal, and nothing else will put it back.
ABSTAIN_MIN_IDF = 0.1


def _abstains(index: Optional[_BM25], question: str) -> bool:
    """True when this field knows nothing discriminating about the question.

    Judged on the best term, not the average: one informative word is enough
    to make a field worth hearing, however much filler surrounds it.
    """
    if index is None or not index.idf:
        return False
    best = 0.0
    for token in tokenize(question):
        value = index.idf.get(_stem(token))
        if value is not None and value > best:
            best = value
    # A question whose terms are entirely absent from this field scores 0.0
    # here, and abstaining is exactly right for that too -- an index that has
    # never seen any of these words cannot rank on them.
    return best < ABSTAIN_MIN_IDF


def _full_vote(qname: str) -> float:
    return 1.0


def _share_vote(mode: str, shares: Dict[str, float], best: float):
    """How much of its vote a lexical channel keeps for each object.

    ``channel``: every object gets the channel's best share -- the channel as
    a whole is trusted as far as its best document explains the question.
    ``relative``: each object's own share against that best, so the top
    match keeps its full vote and a one-word match keeps a fraction.
    ``object``: each object's own share, unscaled.
    """
    if mode == "channel":
        def vote(qname: str) -> float:
            return best
    elif mode == "relative":
        def vote(qname: str) -> float:
            return (shares.get(qname, 0.0) / best) if best else 0.0
    else:
        def vote(qname: str) -> float:
            return shares.get(qname, 0.0)
    return vote


def _competition_rank(pairs: Sequence[Tuple[str, float]]) -> Dict[str, int]:
    """Rank by score, giving equal scores the SAME rank. Fix A of two.

    Every ranked list feeding rank fusion used to be positional: the items
    were sorted by score alone and then numbered 0, 1, 2, ... Two objects
    scoring identically -- which is common, because a BM25 score over a short
    name is a coarse number and most objects share a schema -- were handed
    different ranks purely by where they happened to sit in the sort, and that
    order comes from the order the database was reflected in. The same
    database read twice in a different order produced different fused scores
    and, downstream, a different set of tables.

    Competition ranking ("1224") removes the question: tied items share the
    first rank of their group, so the rank a tie receives no longer depends on
    the order inside it. Measured over 6 index orders x 12 questions x 3 prose
    rows, this takes the fused scores from moving on 3-4 of 12 to 0 of 12.

    It is NOT sufficient on its own, and shipping it alone would leave the
    reproducibility claim one row short of true: with every score frozen, the
    top-6 still moved on 1-2 of 12, because a tie can survive into the final
    sort where nothing remains to break it. See fix B at the `ranked = ` line.

    The secondary sort on the qname here is what makes the group boundaries
    themselves deterministic -- without it the *set* of items sharing a rank
    is stable but which one is seen first is not, and that leaks back out
    through any caller that reads the order rather than the rank.
    """
    ordered = sorted(pairs, key=lambda p: (-p[1], p[0]))
    out: Dict[str, int] = {}
    last_score: Optional[float] = None
    last_rank = 0
    for position, (qname, score) in enumerate(ordered):
        if last_score is not None and score == last_score:
            out[qname] = last_rank
        else:
            out[qname] = position
            last_rank, last_score = position, score
    return out


class Catalog:
    """Reflect a schema once, then select a small relevant subset per question."""

    def __init__(self, embedder: Optional[Embedder] = None, store=None,
                 name: str = "default",
                 shadow_suffixes: Sequence[str] = DEFAULT_SHADOW_SUFFIXES,
                 shadow_prefixes: Sequence[str] = DEFAULT_SHADOW_PREFIXES):
        self.embedder = embedder or default_embedder()
        self.store = store or MemoryStore()
        self.name = name
        self.shadow_suffixes = tuple(x.lower() for x in shadow_suffixes)
        self.shadow_prefixes = tuple(x.lower() for x in shadow_prefixes)
        self._docs: Dict[str, ObjectDoc] = {}
        self._order: List[str] = []
        self._bm25: Optional[_BM25] = None
        self._shadows: Dict[str, str] = {}      # shadow qname -> base qname
        self._schema_copies: Dict[str, str] = {}  # the subset that copies another schema's table
        self._dims: Optional[Dict[str, int]] = None
        self._stale = True
        from .ontology import Ontology
        #: The organisation's vocabulary: concepts, their words, where they live.
        self.ontology = Ontology()
        #: Business rules (``schemagate.rules.Rule``); empty means the prompt is unchanged.
        self.rules: List = []
        #: Follow the terms a concept's definition cites (Ontology.with_cited).
        #: On by default; off only to measure what it changes.
        self.cite_definitions = True
        #: Tell the model when this caller sees only part of the database (never what is withheld),
        #: so a question that needs the hidden part is declined instead of approximated from the
        #: columns that are left. On a 100-question BIRD pilot of the RBAC Text-to-SQL benchmark
        #: this took answers to denied questions from 16% to 5% (BENCHMARKS.md). Off only to measure it.
        self.restriction_notice = True
        #: What the query log said (``schemagate.querylog.LogFacts``), for ``graph()``; None until
        #: ``learn_from_log``. Holds no statement text and no values.
        self.query_log = None
        #: The rank-fusion constant (see `_RRF_K`). Per catalog so a benchmark can
        #: compare settings on one index without rebuilding it.
        self.rrf_k = _RRF_K
        #: How much of its vote a lexical channel keeps per object. ``"relative"``:
        #: the object's share of the question's idf mass, against the best share
        #: in that channel -- the top match keeps its full vote, a one-word match
        #: on a six-word question keeps a sixth. ``"channel"``: every object gets
        #: the channel's best share. ``"object"``: the object's own share, unscaled.
        #: ``"none"``: every vote at full weight, which is what a textbook RRF does
        #: and what let one shared word out-vote a vector match (see `_RRF_K`).
        self.lexical_confidence = "relative"
        #: Weight of the column channel: an object scored by its single best
        #: column (name and comment), never the sum, so a wide table cannot win by
        #: breadth and the one column whose comment says what the question asked
        #: counts. The only lexical channel that reads column comments; the body
        #: channel leaves them out because summed they flood (see `_body_text`).
        #: Measured on LiveSQLBench-Large: this channel alone 60.8 recall@10
        #: against 43.5 for the body channel. 0 turns it off.
        self.column_weight = 1.0
        #: The join graph's vote (see ``_join_lift``): an object gains ``join_weight``
        #: times the summed scores of its neighbours among the ``join_window``
        #: best-ranked objects. 0 turns it off.
        self.join_weight = JOIN_WEIGHT
        self.join_window = JOIN_WINDOW

    # ---------------- build ----------------

    def add(self, doc: ObjectDoc) -> None:
        self._docs[doc.qname] = doc
        self._stale = True

    def add_all(self, docs: Iterable[ObjectDoc]) -> None:
        for d in docs:
            self.add(d)

    def hint(self, table: str, text: str) -> None:
        """Human correction. Beats any generated description, and is the
        cheapest accuracy lever in the whole library.

        A hint is part of the indexed text, so it marks the index stale;
        the next ``select()`` rebuilds automatically. Call ``index()``
        yourself only if you want to pay that cost at a chosen moment.
        """
        for qname, doc in self._docs.items():
            if qname == table or doc.name == table:
                doc.hint = text
                self._stale = True
                return
        raise KeyError(f"{table!r} not in catalog")

    def describe(self, describer, only_missing: bool = True) -> int:
        """Fill in ``description`` for catalog objects using a describer.

        Entirely optional: without it the catalog uses whatever comments the
        database already carries. See ``schemagate.ai`` for describers backed by
        Anthropic, OpenAI or Gemini, or pass anything with a
        ``describe(docs) -> {qname: text}`` method.

        ``only_missing=True`` (default) skips objects that already have a
        database comment or a human hint, so you only pay for the objects
        that need help. Returns how many descriptions were written.

        Human hints set with ``hint()`` outrank descriptions everywhere, so
        a wrong description is corrected without regenerating anything.
        """
        targets = [d for d in self._docs.values()
                   if not (only_missing and (d.description or d.hint))]
        if not targets:
            return 0
        if isinstance(describer, Mapping):
            # No key, no SDK: descriptions you already have -- from
            # describe_prompt() pasted into any chat, from a colleague's
            # file, from anywhere. Keys may be qualified or bare names.
            by_name = {d.name: d.qname for d in targets}
            by_qname = {d.qname for d in targets}
            written = {}
            for key, text in describer.items():
                q = key if key in by_qname else by_name.get(key)
                if q and str(text).strip():
                    written[q] = str(text).strip()
        else:
            written = describer.describe(targets)
        for qname, text in written.items():
            if qname in self._docs:
                self._docs[qname].description = text
        if written:
            self._stale = True
        return len(written)

    def describe_prompt(self, only_missing: bool = True, max_columns: int = 30) -> str:
        """A single prompt you can paste into any chat -- ChatGPT,
        Gemini, a local model -- to get descriptions without an API key.

        The reply is JSON mapping object name to a one-sentence description;
        feed it back with ``describe(json.loads(reply))`` or
        ``schemagate describe --apply reply.json``. Only metadata is in the
        prompt: names, types, comments, foreign keys. Never rows.
        """
        from .ai.describe import _SYSTEM, _render
        targets = [d for d in self._docs.values()
                   if not (only_missing and (d.description or d.hint))]
        if not targets:
            return ""
        parts = [_SYSTEM, "",
                 "Do this for every object below. Reply with ONLY a JSON object "
                 "mapping each object's full name (exactly as written, e.g. "
                 f'"{targets[0].qname}") to its one-sentence description. '
                 "No markdown fences, no commentary.", ""]
        for d in targets:
            parts.append(_render(d, max_columns))
            parts.append("")
        return "\n".join(parts).rstrip() + "\n"

    def restrict_column(self, table: str, column: str,
                        roles: Sequence[str]) -> None:
        """Make one column visible only to principals holding one of ``roles``.

        For the case the object-level rule cannot express: the table is the
        right answer and one column in it is not -- salary on an employee
        table, a national insurance number on a patient. Restricting the whole
        object would make the question unanswerable; leaving it open puts the
        column in the prompt.

        Raises ``KeyError`` for an unknown table or column rather than
        succeeding quietly. A typo in an ACL that reports success is a
        restriction that silently is not there.
        """
        if not roles:
            # an empty list means everyone under `models.allowed`: the opposite
            # of what a call named "restrict" asks for
            raise ValueError("restrict_column needs at least one role; an empty list would make "
                             "the column visible to everyone")
        # Every object the name matches, not the first: a bare `employees` with both
        # `hr.employees` and `sales.employees` in the catalog used to restrict one and leave
        # the other open while reporting success.
        matches = [d for q, d in self._docs.items() if q == table or d.name == table]
        if not matches:
            raise KeyError(f"{table!r} not in catalog")
        hit = False
        for doc in matches:
            for col in doc.columns:
                if col.name == column:
                    col.roles = list(roles)
                    # Values sampled before the restriction was applied
                    # would otherwise sit on the column, reachable by
                    # anything that reads `Column.values` directly. The
                    # DDL already omits a restricted column, but the data
                    # should not survive the restriction either.
                    col.values = None
                    hit = True
        if not hit:
            raise KeyError(f"{table!r} has no column {column!r}")

    def _resolve_object(self, name: str) -> str:
        hit = next((q for q, d in self._docs.items() if q == name or d.name == name), None)
        if hit is None:
            # Case-insensitively, when that names exactly one object: Oracle
            # folds names to upper case, SQLAlchemy to lower, and a person
            # writes whichever they see. Two candidates is ambiguity, not a match.
            low = name.lower()
            hits = [q for q, d in self._docs.items() if q.lower() == low or d.name.lower() == low]
            if len(hits) == 1:
                hit = hits[0]
        if hit is None:
            raise KeyError(f"{name!r} not in catalog")
        return hit

    def _resolve_map(self, ref: str) -> Tuple[str, Optional[str]]:
        """``table``, ``schema.table``, ``table.column`` or ``schema.table.column``
        -> (qname, column or None). An object name wins over a column reading,
        so ``billing.account`` is the table when that table exists."""
        try:
            return self._resolve_object(ref), None
        except KeyError:
            pass
        table, _, column = ref.rpartition(".")
        if table and column:
            try:
                q = self._resolve_object(table)
            except KeyError:
                raise KeyError(f"{ref!r} is neither an object nor object.column in the catalog") from None
            exact = [c.name for c in self._docs[q].columns if c.name == column]
            folded = [c.name for c in self._docs[q].columns if c.name.lower() == column.lower()]
            if exact or len(folded) == 1:
                return q, (exact or folded)[0]
            raise KeyError(f"{table!r} has no column {column!r}")
        raise KeyError(f"{ref!r} not in catalog")

    def concept(self, name: str, *, synonyms: Sequence[str] = (), maps: Sequence[str] = (),
                filter: Optional[str] = None, definition: Optional[str] = None,
                broader: Sequence[str] = (), source: str = "manual"):
        """Add a business concept to the catalog's ontology (see ``schemagate.ontology``).

        ``maps`` names objects (``billing_invoice``) or columns
        (``billing_invoice.total_net``); ``filter`` is the rule that makes the
        concept precise (``billing_invoice.status = 'issued'``); ``broader``
        places it under other concepts by name. A question using ``name`` or a
        synonym brings the mapped objects in, and the concept's meaning is
        written into the prompt for any caller who may see everything it
        describes. Applied at select time: no reindex, vectors untouched.

        Never widens access, and raises ``KeyError`` for an object or column
        not in the catalog: a vocabulary typo that reports success is a concept
        that silently does nothing.
        """
        from .ontology import Concept
        objects: List[str] = []
        columns: List[Tuple[str, str]] = []
        for ref in ([maps] if isinstance(maps, str) else list(maps)):
            q, col = self._resolve_map(ref)
            if col is None:
                if q not in objects:
                    objects.append(q)
            elif (q, col) not in columns:
                columns.append((q, col))
        return self.ontology.add(Concept(
            name=name,
            synonyms=[synonyms] if isinstance(synonyms, str) else list(synonyms),
            objects=objects, columns=columns, filter=filter, definition=definition,
            broader=[broader] if isinstance(broader, str) else list(broader), source=source))

    def learn_concepts(self, history, *, apply: bool = False, min_support: int = 2,
                       min_precision: float = 0.6, max_per_object: int = 5) -> List[Dict]:
        """Suggest concepts from questions people asked and the SQL that answered them.

        ``history`` is a ``schemagate.learn.Memory``, or an iterable of
        ``(question, sql)`` or ``(question, [table, ...])`` pairs. Tables are
        read from the SQL, resolved against this catalog, and unknown ones are
        skipped. A phrase the table's own name already contains is not
        suggested: the name finds it without help.

        Returns the suggestions (see ``schemagate.ontology.learn``). With
        ``apply=True`` each becomes a concept with ``source="learned"``; without
        it nothing changes, so a person can review them first. Learned concepts
        obey access exactly like written ones.
        """
        from .learn import referenced_tables
        from .ontology import learn as _learn, phrase_key
        if hasattr(history, "_entries"):
            raw = [(e.get("question", ""), e.get("tables") or e.get("sql", "")) for e in list(history._entries)]
        else:
            raw = list(history)
        pairs = []
        for question, tabs in raw:
            names = referenced_tables(tabs) if isinstance(tabs, str) else list(tabs or [])
            qs = []
            for n in names:
                try:
                    qs.append(self._resolve_object(n))
                except KeyError:
                    continue
            if question and qs:
                pairs.append((question, qs))
        name_stems = {q: set(phrase_key(d.name)) for q, d in self._docs.items()}

        def already_named(key, q):
            # the object's own name finds it already, and a phrase the
            # vocabulary already has needs no second concept
            return set(key) <= name_stems.get(q, set()) or tuple(key) in self.ontology._phrases

        found = _learn(pairs, min_support=min_support, min_precision=min_precision,
                       max_per_object=max_per_object, already_named=already_named)
        if apply:
            for s in found:
                self.concept(s["phrase"], maps=[s["object"]], source="learned")
        return found

    def pull_concepts(self, *, apply: bool = False, dialect: Optional[str] = None):
        """Propose concepts from what the database already says: table and column
        comments, view filters and computed view columns. No file, no model call.

        Returns a ``schemagate.graph.PullReport``. With ``apply=True`` each proposal
        becomes a concept with ``source="pulled"``; without it nothing changes, so a
        person can review them first. A phrase the vocabulary already has is left
        alone, and one that would mean two different things is reported, not
        guessed. ``dialect`` is the SQLAlchemy name used to read view SQL. Pulled
        concepts obey access exactly like written ones.
        """
        from .graph import pull_concepts as _pull
        report = _pull(self, dialect=dialect)
        if apply:
            for p in list(report.proposals):
                try:
                    self.concept(p.name, maps=p.maps, definition=p.definition, source="pulled")
                except (KeyError, ValueError) as e:      # a view column the catalog did not read
                    report.proposals.remove(p)
                    report.skipped.append(f"{p.name!r}: {e}")
        return report

    def learn_from_log(self, source, *, dialect: Optional[str] = None, apply: bool = True,
                       min_count: int = 2, limit: int = 2000):
        """Learn joins from the database's own query log (see ``schemagate.querylog``).

        ``source`` is an Engine (its statement store is read with one bounded query),
        a path to a file of SQL, or an iterable of SQL strings. A join seen at least
        ``min_count`` times whose far side is a single-column primary key becomes an
        inferred foreign key, so FK expansion follows it; the rest (joins, tables read
        together, filters) is kept for ``graph()``. Every literal is dropped before a
        statement is looked at, and no statement text is kept. With ``apply=False``
        nothing changes. Returns a ``LogReport``. ``LogUnavailable`` if a store cannot
        be read.
        """
        from .querylog import LogReport, key_candidates, mine, read
        facts = mine(self, read(source, limit=limit), dialect=dialect)
        report = LogReport(facts)
        keys, report.keys_skipped = key_candidates(self, facts, min_count=min_count)
        for qa, ca, qb, cb, n in keys:
            a, b = self._docs[qa], self._docs[qb]
            if any(c.lower() == ca.lower() for fk in a.foreign_keys for c in fk.columns):
                report.keys_skipped.append(f"{qa}.{ca}: already a foreign key")
                continue
            report.keys_added.append(f"{qa}.{ca} -> {qb}.{cb} (seen {n} times)")
            if apply:
                a.foreign_keys.append(ForeignKey(columns=[ca], ref_table=b.name, ref_columns=[cb],
                                                 inferred=True))
        if apply:
            self.query_log = facts
            self._dims = None                        # the join graph changed
        return report

    def graph(self, principal: Optional[Principal] = None, *, dialect: Optional[str] = None):
        """The schema as a ``schemagate.graph.PropertyGraph``, for this caller only.

        Tables, views, columns and concepts, joined by foreign keys, the joins view
        SQL declares, and concept mappings. Nothing this caller may not see is a
        node or an edge; with no ``principal`` restricted objects are left out.
        """
        from .graph import build_graph
        return build_graph(self, principal, dialect=dialect)

    def create_graph_sql(self, principal: Optional[Principal] = None, *, dialect: Optional[str] = None,
                         name: str = "schemagate_graph") -> str:
        """``CREATE PROPERTY GRAPH`` for Oracle 23ai and later, as text to review.

        Nothing is run. Vertices are the tables this caller may see that have a
        primary key, with only the columns they may read as properties; edges are
        foreign keys, inferred ones and joins read from view SQL, when they point
        at a key. ``ValueError`` for any other ``dialect``.
        """
        from .graph import create_graph_sql
        return create_graph_sql(self, principal, dialect=dialect, name=name)

    def term(self, phrase: str, objects: Union[str, Sequence[str]]) -> None:
        """Teach the catalog a business word: ``phrase`` means ``objects``.

        The one-line form of ``concept``: ``cat.term("refund",
        "billing_credit_note")``. For the questions identifiers cannot answer.
        Matched as a phrase, plurals folded, the most specific phrase winning;
        applied at select time; never widens access; ``KeyError`` for an
        object not in the catalog.
        """
        self.concept(phrase, maps=[objects] if isinstance(objects, str) else list(objects))

    def terms(self) -> Dict[str, List[str]]:
        """The vocabulary as ``{concept: [qname, ...]}``."""
        return {c.name: c.all_objects() for c in self.ontology.concepts.values()}

    def _terms_in(self, question: str) -> List[Tuple[str, List[str]]]:
        """The concepts the question uses, as ``(name, objects)``, in order."""
        return [(c.name, c.all_objects()) for c, _ in self.ontology.match(question)]

    def restrict(self, table: str, roles: Sequence[str]) -> None:
        """Make an object visible only to principals holding one of ``roles``.

        Visibility is applied at select time, not at index time, so this
        takes effect immediately and needs no reindex.
        """
        if not roles:
            # an empty list means everyone under `models.allowed`: the opposite
            # of what a call named "restrict" asks for
            raise ValueError("restrict needs at least one role; an empty list would make the "
                             "object visible to everyone (use exclude= to drop it)")
        # Every object the name matches: a bare name shared by two schemas restricts both,
        # rather than the first one found while the other stays visible.
        matches = [d for q, d in self._docs.items() if q == table or d.name == table]
        if not matches:
            raise KeyError(f"{table!r} not in catalog")
        for doc in matches:
            doc.roles = list(roles)

    def bootstrap(self, engine_or_url=None, include=None, exclude=None,
                  schemas=None, include_views=True,
                  sample_values: bool = False,
                  sample_budget: float = 30.0) -> "Catalog":
        """``sample_values`` reads a little data as well as the catalog: for
        short string columns holding only a handful of distinct values, it
        puts those values in the prompt. Off by default -- everything else
        here reads metadata only."""
        if engine_or_url is not None:
            from .introspect import reflect
            self.add_all(reflect(engine_or_url, include=include, exclude=exclude,
                                 schemas=schemas, include_views=include_views,
                                 sample_values=sample_values,
                                 sample_budget=sample_budget))
        # Fold the date-partitioned families first: a table written one file
        # per day is one table, and ninety-two copies of it crowd out
        # everything else before any of the rest of this can help.
        self.collapse_partitions()
        # Read the joins the schema implies but never declared, before the
        # index is built -- they are part of what an object *is*.
        self.infer_foreign_keys()
        self.index()
        return self

    #: `events_20240131`, `ga_sessions_20170801`, `logs_202401`, and per year
    #: or quarter, `storms_2014`, `gsod2014`, `sales_2020_q1`. Three of them
    #: in one schema is a partitioned table, not three tables. A bare four
    #: digits counts only as a year (19xx or 20xx), so `port_8080` stays put.
    #:
    #: Years and quarters were added after Spider 2.0's NOAA data: eleven
    #: questions over a run of years needed `storms_2014` .. `storms_2024` or
    #: `gsod2014` .. as separate tables, more than top_k could hold, and every
    #: one of them was answered once each family folded to one entry
    #: (benchmarks/token_savings, 11 more questions with every gold table
    #: selected, none fewer).
    _DATED_SUFFIX = re.compile(r"^(.*?[_\-]?)((?:19|20)\d{2}(?:_?[qQ][1-4])?|\d{6}|\d{8})$")

    #: Below this many siblings it is more likely to be a coincidence -- two
    #: tables ending in a year are a pair of annual snapshots someone may well
    #: want told apart.
    _PARTITION_FAMILY_MIN = 3

    def collapse_partitions(self) -> int:
        """Fold date-suffixed sibling tables into one object each.

        A warehouse writes one table per day and queries them as a set:
        `events_20201101` through `events_20210131` is ninety-two objects in
        the dictionary and one table to anybody using it -- BigQuery even
        spells that `events_*`. Held apart, the siblings differ only by a
        date, which no retriever can reason about, so they behave as ninety-two
        near-identical documents competing for the same slots.

        Measured on Spider 2.0's `ga4`: asked about a week in January, the top
        twelve objects were twelve days in November, and the model correctly
        said it could not answer. Folding the family into one entry took the
        same questions from nothing runnable to every query executing.

        Returns the number of objects removed. Conservative: a family must
        have at least `_PARTITION_FAMILY_MIN` members in the same schema, and
        the surviving entry keeps the widest column list in the family, since
        a schema that grew a column mid-year should advertise it.
        """
        fams: Dict[tuple, List[str]] = {}
        for q, doc in self._docs.items():
            m = self._DATED_SUFFIX.match(doc.name or "")
            if not m or len(m.group(1).rstrip("_-")) < 3:
                continue
            fams.setdefault((doc.schema, m.group(1)), []).append(q)

        removed = 0
        for (schema, stem), members in fams.items():
            if len(members) < self._PARTITION_FAMILY_MIN:
                continue
            docs = [self._docs[q] for q in members]
            dates = sorted(self._DATED_SUFFIX.match(d.name).group(2) for d in docs)
            keep = max(docs, key=lambda d: len(d.columns))
            note = ("one table per period, %d of them, %s to %s; "
                    "query the set, not a single day" % (len(docs), dates[0], dates[-1]))
            keep.name = stem + "*"
            keep.description = ((keep.description + " ") if keep.description else "") + note
            for q in members:
                if self._docs[q] is not keep:
                    del self._docs[q]
                    removed += 1
            # the survivor is re-keyed under its new wildcard name
            old = next(q for q in members if self._docs.get(q) is keep)
            self._docs.pop(old, None)
            self._docs[keep.qname] = keep

        if removed:
            self._stale = True
        return removed

    def infer_foreign_keys(self) -> int:
        """Add the joins the schema implies but never declared.

        Application schemas carry their relationships in column names and
        leave the constraints off -- migrations are faster without them, and
        ORMs do the joining. On a real 1,245-object schema: `contacts`
        declares `company_id -> companies` and `user_id -> users` but not
        `tenant_id`, though `tenants` is right there; across the schema 2,291
        columns name a table that exists and are not declared as keys.

        That matters because a question like "the contacts of xmagnet" needs
        `tenants` to resolve the name, and nothing put it in front of the
        model: FK expansion only follows declared edges, so the model was
        shown `contacts` alone and correctly said it could not answer.

        Conservative on purpose. An edge is added only when the column ends
        in `_id`, its stem names an object in the same schema (singular or
        plural), that object has a single-column primary key -- or, if it
        declares no primary key at all, a column spelled exactly like the key
        -- and no declared constraint already covers the column. Everything added is marked
        `inferred` so `render_ddl` can label it.
        """
        # Every way a table might be named for the same thing. Conventions
        # are not universal and one schema often holds several: `tenants`,
        # `CRM_CUSTOMER`, `dim_member`, `tbl_order` all name the object a key
        # column points at. So index each object under its name, its name
        # without a leading domain or layer word, and the singular/plural of
        # both -- then a stem is looked up rather than guessed at.
        def variants(word: str):
            out = {word}
            if word.endswith("ies") and len(word) > 4:
                out.add(word[:-3] + "y")
            if word.endswith("es") and len(word) > 3:
                out.add(word[:-2])
            if word.endswith("s") and len(word) > 2:
                out.add(word[:-1])
            else:
                out.add(word + "s")
                if word.endswith("y") and len(word) > 2:
                    out.add(word[:-1] + "ies")
                else:
                    out.add(word + "es")
            return out

        by_key: Dict[tuple, set] = {}
        for d in self._docs.values():
            name = (d.name or "").lower()
            if not name:
                continue
            keys = set(variants(name))
            # `crm_customer` answers to `customer`, and so does `dim_customer`
            # -- which is exactly why an ambiguous stem is left alone below.
            if "_" in name:
                keys |= variants(name.rsplit("_", 1)[-1])
            for k in keys:
                by_key.setdefault((d.schema, k), set()).add(d.qname)

        def target(stem: str, schema) -> Optional[ObjectDoc]:
            hits = set()
            for v in variants(stem):
                hits |= by_key.get((schema, v), set())
            if len(hits) != 1:
                # Nothing, or more than one plausible table. A wrong join is
                # worse than a missing one: the model writes it confidently
                # and the rows come back quietly incorrect.
                return None
            return self._docs[next(iter(hits))]

        def key_of(ref: ObjectDoc, col_name: str):
            """The column of `ref` the key points at, or None.

            Its single-column primary key when it declares one. Warehouses
            often declare none at all (BEAVER's 97-table `dw` has no primary
            key anywhere), and then the edge is added only when `ref` carries
            a column spelled exactly like the key -- `TIP_DETAIL.
            TIP_SUBJECT_OFFERED_KEY` into `TIP_SUBJECT_OFFERED.
            TIP_SUBJECT_OFFERED_KEY` -- which is how such schemas say it.
            """
            pk = [c.name for c in ref.columns if c.pk]
            if pk:
                return pk if len(pk) == 1 else None
            same = [c.name for c in ref.columns if (c.name or "").lower() == col_name]
            return same if len(same) == 1 else None

        def stem_of(name: str):
            """The object a key column points at, however the shop spells it.

            Conventions are per-database, per-team, and often mixed inside
            one schema: PostgreSQL and MySQL write `customer_id`, Oracle
            commonly writes `ID_CUSTOMER`, warehouses write `member_key`.
            Reading one spelling infers nothing at all on half the databases
            this runs against.
            """
            for suffix in ("_id", "_key", "_fk"):
                if name.endswith(suffix) and len(name) > len(suffix):
                    return name[:-len(suffix)]
            for prefix in ("id_", "fk_"):
                if name.startswith(prefix) and len(name) > len(prefix):
                    return name[len(prefix):]
            return None

        added = 0
        for doc in self._docs.values():
            declared = {c.lower() for fk in doc.foreign_keys for c in fk.columns}
            for col in doc.columns:
                name = (col.name or "").lower()
                stem = stem_of(name)
                if stem is None or name in declared:
                    continue
                ref = target(stem, doc.schema)
                if ref is None or ref is doc:
                    continue
                pk = key_of(ref, name)
                if pk is None:
                    continue
                doc.foreign_keys.append(ForeignKey(
                    columns=[col.name], ref_table=ref.name,
                    ref_columns=pk, inferred=True))
                declared.add(name)
                added += 1
        if added:
            self._stale = True
        return added

    #: How many distinct objects must point at something before the schema is
    #: telling us it is a dimension. Two is enough to mean "shared", and low
    #: enough to catch a small schema; the rank is what uses this, not a
    #: filter, so a wrong guess costs a position rather than an object.
    _DIMENSION_IN_DEGREE = 2

    def dimensions(self) -> Dict[str, int]:
        """Objects the rest of the schema is *about*, and how many point at them.

        Read off the join graph -- declared edges and the ones inferred from
        the dictionary. An object that two or more others reference is what a
        warehouse would call a dimension and an application calls a lookup:
        `tenants`, `users`, `companies`, `countries`. It is derived, never
        declared, so it works on a schema nobody modelled.
        """
        if self._stale or self._dims is None:
            counts: Dict[str, int] = {}
            for doc in self._docs.values():
                seen = set()
                for fk in doc.foreign_keys:
                    ref = (fk.ref_table or "").lower()
                    if not ref or ref in seen:
                        continue
                    seen.add(ref)
                    for q, d in self._docs.items():
                        if (d.name or "").lower() == ref and q != doc.qname:
                            counts[q] = counts.get(q, 0) + 1
                            break
            self._dims = {q: n for q, n in counts.items()
                          if n >= self._DIMENSION_IN_DEGREE}
        return dict(self._dims)

    def _ordered(self) -> List[str]:
        """The indexed qnames, rebuilding first if the catalogue moved.

        `_order` is derived from `_docs` and is assigned in exactly one
        place, `index()`. Every mutation path that removes or re-keys a doc
        leaves the two disagreeing until the next index: `collapse_partitions`
        re-keys the survivor under its wildcard name and deletes the rest, so
        `_order` holds qnames `_docs` no longer has and is missing the one it
        gained. That window is legitimate and closes on the next index() --
        but only while every reader of `_order` comes through here. Read it
        directly and you get the dead names, silently, which is the failure
        that returns an absence rather than raising.
        """
        if self._stale or not self._order:
            self.index()
        return self._order

    def index(self) -> "Catalog":
        store_dim = getattr(self.store, "dim", None)
        if store_dim is not None and store_dim != self.embedder.dim:
            raise ValueError(
                f"store expects {store_dim}-dim vectors but "
                f"{self.embedder.name!r} produces {self.embedder.dim}; "
                "recreate the store with dim= matching the embedder, or set "
                f"{_AUTO_EMBEDDER_ENV}=0 to keep the hashed one"
            )
        self._order = list(self._docs)
        texts = [self._docs[q].embed_text() for q in self._order]
        # Vectors from `texts`, below, unchanged. The body channel gets its
        # own text without the column comments -- see `_body_text`.
        self._bm25 = _BM25([_body_text(self._docs[q]) for q in self._order])
        # The name, scored as its own field.
        #
        # One flat document per object is what made a catalogued schema worse
        # at the questions cataloguing is for. Every description repeats the
        # domain's words, so on a 1,245-object schema "contact" fell to idf
        # 0.15 -- the word the user typed became the least informative token
        # in the index -- while the table literally called `contacts` was
        # pushed down by length normalisation for carrying 55 columns, a
        # description and a row of alias words. Measured on that schema:
        # `contacts` ranked 3rd before cataloguing and below 40th after it.
        #
        # A field of its own fixes both halves. Its idf is computed over names
        # alone, where "contact" appears in 17 of 1,245 and is rare again; and
        # its length is the name's length, which no description can inflate.
        self._bm25_name = _BM25([_name_text(self._docs[q]) for q in self._order])
        # And the written text -- description, hint, comments -- in a third.
        #
        # Fields do not just protect the name from length; they contain a bad
        # catalogue. A weak model writes the same generic sentence about every
        # object ("Stores data about users and their settings"), and in one
        # flat document that is indistinguishable from signal: the words it
        # repeats become common everywhere, every object looks a bit like
        # every question, and retrieval gets worse the more of the schema you
        # describe. Kept apart, useless prose can only make the prose channel
        # useless. The name and the columns are untouched, so the floor is
        # "no better than before cataloguing" instead of "worse".
        self._bm25_prose = _BM25([_prose_text(self._docs[q]) for q in self._order])
        # One document per column -- its name and its comment -- and the
        # object scored by its best column, never the sum. The sum is what
        # made comments flood a wide table (see `_body_text`); the max cannot
        # flood, because a hundred columns that each match one word score the
        # same as one column that does. What it finds is the table whose one
        # column says what the question asked, however cryptic the rest is.
        col_docs, owners = [], []
        for i, q in enumerate(self._order):
            for c in self._docs[q].columns:
                col_docs.append(" ".join(x for x in (c.name.replace("_", " "), c.name, c.comment or "") if x))
                owners.append(i)
        self._bm25_col = _BM25(col_docs) if col_docs else None
        self._col_owner = owners
        self._shadows = self._find_shadows()
        self._dims = None                       # recomputed on next request
        vecs = self.embedder.embed(texts)
        self.store.purge(self._ns)
        for qname, vec in zip(self._order, vecs):
            self.store.upsert(self._ns, qname, vec, {"qname": qname})
        self._stale = False
        return self

    #: The few suffixes that mean "a backup" with no room for doubt, with or
    #: without a date stamp, and with or without the original still in the
    #: schema. Deliberately NOT `_old`, `_copy`, `_archive`, `_prev`: a lone
    #: `account_old` is often a real table (the tests say so), and those keep
    #: needing a base. But `ecm_template_link_bak_20260722` is never the table
    #: anyone wants, and with its original gone it out-ranked the live tables
    #: on a 1,245-object schema because its columns matched the question just
    #: as well. Honours `shadow_suffixes=()` like the base rule does.
    _STANDALONE_SHADOW = re.compile(
        r"_(?:bak|bkp|backup)(?:_?\d{4}_?\d{2}_?\d{2}|_\d{6,8})?$", re.I)

    #: Table partitions: `contacts_p0217`, `events_2026_07`, `sales_y2025m03`.
    #: Postgres and Oracle both expose them as ordinary tables, and each one
    #: carries the parent's exact columns in a shorter document -- so on a
    #: partitioned schema the partitions out-rank the parent for every
    #: question that names it. Demoted only when the parent is present in
    #: the same schema, like every other suffix rule.
    _PARTITION = re.compile(
        r"_(?:p\d+|\d{4}(?:_?\d{2}){0,2}|y\d{4}(?:m\d{2})?(?:d\d{2})?)$", re.I)

    def _find_shadows(self) -> Dict[str, str]:
        found = self._find_shadows_by_base()
        if not self.shadow_suffixes:
            return found
        by_schema: Dict[tuple, str] = {}
        for q, d in self._docs.items():
            by_schema[(d.schema, (d.name or "").lower())] = q
        for q, d in self._docs.items():
            if q in found:
                continue
            m = self._PARTITION.search((d.name or "").lower())
            if not m:
                continue
            parent = by_schema.get((d.schema, (d.name or "").lower()[:m.start()]))
            if parent and parent != q and parent not in found:
                found[q] = parent
        for q, d in self._docs.items():
            if q in found:
                continue
            m = self._STANDALONE_SHADOW.search(d.name or "")
            if m and m.start() > 0:
                # No base to point at: the stem is recorded so shadows() still
                # says what it is a copy of, and the penalty below treats a
                # base that is not in the catalog as "always demote".
                #
                # `m.start() > 0` because the suffix has to be a suffix *of*
                # something. A table named exactly `_backup` leaves an empty
                # stem, and the old fallback then mapped it to its own name --
                # an object recorded as a copy of itself, demoted for
                # shadowing itself, and reported that way by shadows().
                # Found by the property test, not by a schema: nobody writes
                # that name on purpose, which is exactly why nothing caught it.
                found[q] = (d.name or "")[:m.start()]
        self._schema_copies = self._find_schema_copies(found)
        found.update(self._schema_copies)
        return found

    def _find_schema_copies(self, taken: Dict[str, str]) -> Dict[str, str]:
        """Map a table in a variant schema to the same table in the base schema.

        ``tpch_sf10.orders`` is a copy of ``tpch.orders`` when the schema is
        named ``<base>_<something>`` and both tables have the same name and the
        same columns with the same types. Column order is not compared: three
        of the ``tpch_sf1000`` tables list theirs in a different order from
        ``tpch`` and are no less copies for it. Scale-factor,
        dev, staging and archive schemas all look like this. On a catalog that
        holds the same eight tables in five schemas, the copies took five of
        six selection slots for a question about one table and pushed out the
        table it had to be joined to (measured on Databricks ``samples``).

        The schema name has to say it is a variant. Two unrelated schemas that
        happen to hold an identical table (``crm.country`` and
        ``billing.country``) are left alone: nothing says which one is the
        copy.
        """
        groups: Dict[tuple, Dict[str, str]] = {}
        for q, d in self._docs.items():
            if q in taken or not d.schema or not d.columns:
                continue
            sig = ((d.name or "").lower(),
                   tuple(sorted((c.name.lower(), str(c.type).lower()) for c in d.columns)))
            groups.setdefault(sig, {})[d.schema.lower()] = q
        copies: Dict[str, str] = {}
        for by_schema in groups.values():
            if len(by_schema) < 2:
                continue
            for schema, q in by_schema.items():
                bases = [b for b in by_schema if b != schema and schema.startswith(b + "_")]
                if bases:
                    # The shortest base: `tpch_sf10_tmp` points at `tpch`, not
                    # at `tpch_sf10`, which is itself a copy.
                    copies[q] = by_schema[min(bases, key=len)]
        return copies

    def _find_shadows_by_base(self) -> Dict[str, str]:
        """Map each backup/staging-style object to the real object it shadows.

        Two patterns, both requiring the real object to exist:

        * suffix: ``fact_claim_line_bkp`` -> ``fact_claim_line``
        * prefix: ``stg_member`` -> ``dim_member`` (stems match once layer
          prefixes are stripped)

        Same schema only: ``billing.account_old`` shadows ``billing.account``,
        never ``crm.account``.
        """
        def stems_of(name: str) -> List[str]:
            """The name itself, the name minus a known layer prefix, and the
            name minus its first segment -- so ``stg_trade`` can find
            ``trd_trade`` and ``stg_member`` can find ``dim_member``, while
            a name with no underscore only matches itself."""
            out = [name]
            for prefix in _LAYER_PREFIXES:
                if name.startswith(prefix) and len(name) > len(prefix):
                    out.append(name[len(prefix):])
                    break
            head, sep, tail = name.partition("_")
            if sep and len(tail) >= 4 and tail not in out:
                out.append(tail)
            return out

        by_schema: Dict[Optional[str], Dict[str, str]] = {}
        stems: Dict[Optional[str], Dict[str, str]] = {}
        for q, d in self._docs.items():
            name = d.name.lower()
            by_schema.setdefault(d.schema, {})[name] = q
            if not name.startswith(self.shadow_prefixes):
                for stem in stems_of(name):
                    stems.setdefault(d.schema, {}).setdefault(stem, q)

        shadows: Dict[str, str] = {}
        for q, d in self._docs.items():
            name = d.name.lower()
            for suffix in self.shadow_suffixes:
                if name.endswith(suffix) and len(name) > len(suffix):
                    base = by_schema[d.schema].get(name[: -len(suffix)])
                    if base and base != q:
                        shadows[q] = base
                        break
            if q in shadows:
                continue
            for prefix in self.shadow_prefixes:
                if name.startswith(prefix) and len(name) > len(prefix):
                    rest = name[len(prefix):]
                    base = stems.get(d.schema, {}).get(rest)
                    if base and base != q:
                        shadows[q] = base
                        break
        return shadows

    def shadows(self) -> Dict[str, str]:
        """Objects ranked below a same-named base object, and which base."""
        self._ordered()
        return dict(self._shadows)

    def __len__(self) -> int:
        return len(self._docs)

    def objects(self) -> List[ObjectDoc]:
        """Every indexed object, in insertion order."""
        return list(self._docs.values())

    @property
    def _ns(self) -> str:
        return f"catalog:{self.name}"

    # ---------------- select ----------------

    def _visible(self, doc: ObjectDoc, principal: Optional[Principal]) -> bool:
        return allowed(doc.roles, principal)

    def _ref_visible(self, principal: Optional[Principal]):
        """A test for whether ``principal`` may see a foreign key's target.

        An FK line or entry names the table it points at, so one from a visible
        table to a hidden one discloses that the hidden table exists. Matched
        the way FK expansion matches (bare name, case-insensitive), plus a
        schema-qualified reference. A name some visible object also has stays
        visible; a target outside the catalog hides nothing and is kept.
        """
        hidden, shown = set(), set()
        for d in self._docs.values():
            (shown if self._visible(d, principal) else hidden).update(
                {(d.name or "").lower(), (d.qname or "").lower()})
        hidden -= shown

        def visible(ref: str) -> bool:
            ref = (ref or "").lower()
            return ref not in hidden and ref.split(".")[-1] not in hidden
        return visible

    def _join_lift(self, ranked: List[tuple], principal: Optional[Principal]) -> List[tuple]:
        """Re-rank ``ranked`` with the join graph: a table that joins strong picks rises.

        A question that needs two tables usually says the words of one of them.
        The other -- the event table behind "scan quality", the lookup that holds
        the site name -- shares a key with it and few words with the question,
        and on a schema full of look-alike tables it ranks below distractors that
        join to nothing the question touches. So every object gains
        ``join_weight`` times the summed scores of its neighbours among the
        ``join_window`` best-ranked objects: one strong neighbour lifts it, and a
        table that joins two of them -- the bridge a two-table question needs --
        is lifted by both.

        Which edges count:

        * declared foreign keys, either direction;
        * a key ``infer_foreign_keys`` guessed from a column name only when the
          query log saw those two tables used together. Counted on their own,
          the guesses bought BEAVER (no declared key anywhere) half a point of
          recall@10 and cost Spider a question it had answered: a guess ties
          a fact to every dimension whose name its columns spell;
        * from the query log (``learn_from_log``), tables joined or read in one
          statement at least ``JOIN_LOG_MIN`` times.

        Only between objects in ``ranked``, which is already this caller's:
        nothing hidden can be lifted, and nothing hidden can lift. A key or a
        logged join counts only if the caller may read its columns on both
        sides, as in ``graph()``. It only reorders: no object enters that the
        maths did not already score.

        Measured with ``benchmarks/schema_retrieval.py --infer`` (Snowflake's
        SQL-Schema-Retrieval, hashed embedder, no model): LiveSQLBench-Large
        recall@10 64.9 -> 74.9, every gold table found 40.4% -> 52.7% of
        questions; at top_k=6 56.4 -> 64.0. Spider, BIRD and BEAVER unchanged,
        LiveSQLBench 95.3 -> 95.1 (nDCG 77.9 -> 79.4). The best neighbour
        alone (max, not sum) gave 73.5; 0.4 instead of 0.25 gave 76.5 but cost
        warehouse and view questions at top_k=6 in the test suite. With a
        stand-in query log (``--log-loo``: the tables the database's other
        questions read together) LiveSQLBench-Large reaches 82.1 and BEAVER
        65.9 -> 79.6.
        """
        weight, window = self.join_weight, self.join_window
        if not weight or window <= 0 or len(ranked) < 2:
            return ranked
        score = dict(ranked)
        top = dict(ranked[:window])
        by_qname = {q.lower(): q for q in score}
        by_name: Dict[str, List[str]] = {}
        for q in score:
            by_name.setdefault((self._docs[q].name or "").lower(), []).append(q)
        hidden_cols: Dict[str, set] = {}

        def readable(q: str, cols) -> bool:
            if q not in hidden_cols:
                hidden_cols[q] = {c.name.lower() for c in self._docs[q].columns
                                  if not allowed(c.roles, principal)}
            return not (hidden_cols[q] and any((c or "").lower() in hidden_cols[q] for c in cols))

        log = self.query_log
        logged = set()                       # pairs the log saw together, whatever the columns
        pairs = set()
        if log:
            for pair, n in log.together.items():
                if n >= JOIN_LOG_MIN and len(pair) == 2:
                    logged.add(pair)
                    a, b = sorted(pair)
                    if a in score and b in score and (a in top or b in top):
                        pairs.add((a, b))
            for (a, ca, b, cb), n in log.joins.items():
                if n < JOIN_LOG_MIN or a == b:
                    continue
                logged.add(frozenset((a, b)))
                if (a in score and b in score and (a in top or b in top)
                        and readable(a, [ca]) and readable(b, [cb])):
                    pairs.add(tuple(sorted((a, b))))
        for a in score:
            doc = self._docs[a]
            for fk in doc.foreign_keys:
                ref = (fk.ref_table or "").lower()
                if ref in by_qname:
                    targets = [by_qname[ref]]
                else:
                    targets = by_name.get(ref.split(".")[-1], [])
                    if len(targets) > 1:
                        near = [t for t in targets if self._docs[t].schema == doc.schema]
                        targets = near or targets
                for b in targets:
                    if b == a or (a not in top and b not in top):
                        continue
                    if fk.inferred and frozenset((a, b)) not in logged:
                        continue
                    if readable(a, fk.columns) and readable(b, fk.ref_columns):
                        pairs.add(tuple(sorted((a, b))))
        if not pairs:
            return ranked
        lift: Dict[str, float] = {}
        for a, b in sorted(pairs):           # sorted: a float sum must not depend on hash order
            if a in top:
                lift[b] = lift.get(b, 0.0) + top[a]
            if b in top:
                lift[a] = lift.get(a, 0.0) + top[b]
        return sorted(((q, s + weight * lift.get(q, 0.0)) for q, s in ranked),
                      key=lambda p: (-p[1], p[0]))

    def select(self, question: str, top_k: int = 6,
               principal: Optional[Principal] = None,
               expand_fks: bool = True, pin: Optional[Sequence[str]] = None,
               vector_weight: float = 1.0, lexical_weight: float = 0.5,
               reranker=None, rerank_candidates: int = 20,
               expand_inward: int = 0) -> Selection:
        """``reranker`` is any provider with ``.complete(system, prompt)``.

        ``lexical_weight`` is the body channel's vote (name and column names,
        summed) against 1.0 for the vector channel, the name channel, the
        prose channel and the column channel. Half, since the column channel
        exists: the body is the one channel that rewards a table for how many
        of its column names brush the question, which is right when a question
        is asked in the schema's own words (BEAVER) and wrong when the schema's
        words are codes and a readable table merely shares one (LiveSQLBench-
        Large). Measured with the sentence embedder: 1.0 scored 66.4 there and
        0.5 scored 73.9, with BEAVER 67.1 and 66.2 -- a question's worth either
        way. 1.0 is still right for a schema whose questions name columns.

        ``expand_inward`` (off by default) also adds tables that join *into*
        the selection: of the ``expand_inward`` best-ranked objects, any not
        yet chosen whose foreign key points at a chosen table. FK expansion
        only follows a chosen table's own keys outward, so a bridge or child
        table -- `TIP_DETAIL` pointing at `TIP_SUBJECT_OFFERED` -- was never
        pulled in by its parent. On BEAVER's dw at top_k=25, 50 lifted "every
        gold table selected" from 78 to 89 of 100 questions. Like FK
        expansion it grows the answer beyond ``top_k`` instead of displacing
        a ranked pick.

        The rest of this docstring is about ``reranker``.

        Given one, the maths still runs first and still decides which objects
        are even eligible -- it just narrows the field to ``rerank_candidates``
        and lets the model order those. That ordering is where identifier
        matching is weakest: measured recall@6 is 100% when a question uses
        schema words and 50% when it uses business words, and no weighting
        fixes that, because "doctors" and `provider` share no characters.

        The model never sees an object this principal cannot, because it is
        handed the already-filtered list. And a model that fails leaves the
        maths order untouched, so this can only help.
        """
        order = self._ordered()

        allowed = [q for q in order if self._visible(self._docs[q], principal)]
        allowed_set = set(allowed)

        # The joined forms confirmed against the index vocabulary go to the
        # vector side as well. Without this `myconvo` scored on BM25 alone and
        # rank fusion let a table that merely said "campaign" win.
        _vocab = self._bm25.idf if self._bm25 is not None else None
        _max_idf = max(self._bm25.idf.values()) if (self._bm25 is not None and self._bm25.idf) else 0.0
        _base = tokenize(question)
        _joins = [t for t in expand_joins(_base, vocab=_vocab) if t not in _base]
        qvec = self.embedder.embed([question + (" " + " ".join(_joins) if _joins else "")])[0]
        vec_hits = self.store.search(self._ns, qvec, k=len(order) or 1,
                                     max_distance=2.0)
        vec_rank = _competition_rank(
            [(h["qname"], -float(h.get("_distance", 0.0)))
             for h in vec_hits if h["qname"] in allowed_set])

        def _rank(index: Optional[_BM25]) -> Dict[str, int]:
            if index is None:
                return {}
            if _abstains(index, question):
                return {}
            scores = index.scores(question)
            return _competition_rank(
                [(order[i], s) for i, s in enumerate(scores)
                 if order[i] in allowed_set and s > 0])

        lex_rank = _rank(self._bm25)
        name_rank = _rank(self._bm25_name)
        prose_rank = _rank(self._bm25_prose)
        _k = self.rrf_k

        def _confidence(index: Optional[_BM25], ranked: Dict[str, int]):
            """Per-object multiplier for one lexical channel's vote."""
            if self.lexical_confidence == "none" or index is None or not ranked:
                return _full_vote
            shares = index.explained(question)
            by_q = {order[i]: sh for i, sh in enumerate(shares)}
            best = max((by_q.get(q, 0.0) for q in ranked), default=0.0)
            return _share_vote(self.lexical_confidence, by_q, best)

        lex_conf = _confidence(self._bm25, lex_rank)
        name_conf = _confidence(self._bm25_name, name_rank)
        prose_conf = _confidence(self._bm25_prose, prose_rank)

        # The column channel: an object scored by its single best column (name
        # and comment), never the sum, so a wide table cannot win by breadth.
        col_rank: Dict[str, int] = {}
        col_conf = _full_vote
        _col_index = getattr(self, "_bm25_col", None)
        if self.column_weight and _col_index is not None and not _abstains(_col_index, question):
            best_s: Dict[str, float] = {}
            best_e: Dict[str, float] = {}
            col_scores = _col_index.scores(question)
            col_shares = _col_index.explained(question) if self.lexical_confidence != "none" else None
            for j, s_val in enumerate(col_scores):
                q = order[self._col_owner[j]]
                if q not in allowed_set or s_val <= 0:
                    continue
                if s_val > best_s.get(q, 0.0):
                    best_s[q] = s_val
                if col_shares is not None and col_shares[j] > best_e.get(q, 0.0):
                    best_e[q] = col_shares[j]
            col_rank = _competition_rank(list(best_s.items()))
            if col_shares is not None:
                col_conf = _share_vote(self.lexical_confidence, best_e, max(best_e.values(), default=0.0))
        q_tokens = expand_joins(tokenize(question), vocab=_vocab)
        _q_stems = {_stem(t) for t in q_tokens if len(t) > 2 and t not in _BOOST_STOP}

        fused: Dict[str, float] = {}
        # Which objects the question actually names, keeping only the longest
        # match where one name is a token-prefix of another.
        _named = {q: tokenize(self._docs[q].name)
                  for q in allowed if _named_in(q_tokens, self._docs[q])}
        _named_best = {
            q for q, toks in _named.items()
            if not any(other is not toks and len(other) > len(toks)
                       and other[:len(toks)] == toks
                       for other in _named.values())}

        # Glossary terms the question uses. Only objects this caller may see
        # count; a term can rank a visible object, never reveal a hidden one.
        # Plus the concepts those definitions cite: "partner sales is revenue on
        # partner orders" is unusable without what revenue means.
        _matched = self.ontology.match(question) if self.ontology else []
        if _matched and getattr(self, "cite_definitions", True):
            _matched = self.ontology.with_cited(_matched)
        _term_hits = [(c.name, [q for q in c.all_objects() if q in allowed_set])
                      for c, _ in _matched]
        _term_objs = {q for _, qs in _term_hits for q in qs}
        # One step away in the hierarchy -- broader or narrower -- is a weaker
        # signal with no guaranteed slot: "parties" should consider
        # `crm_customer`, not insist on it.
        _related_objs = {q for c, _ in _matched for n in self.ontology.neighbours(c)
                         for q in n.all_objects() if q in allowed_set} - _term_objs

        for q in allowed:
            s = 0.0
            if q in _term_objs:
                s += TERM_WEIGHT / (_k + 1)
            elif q in _related_objs:
                s += RELATED_WEIGHT / (_k + 1)
            if q in vec_rank:
                s += vector_weight / (_k + vec_rank[q] + 1)
            if q in lex_rank:
                s += lexical_weight * lex_conf(q) / (_k + lex_rank[q] + 1)
            if q in name_rank:
                s += NAME_WEIGHT * name_conf(q) / (_k + name_rank[q] + 1)
            if q in prose_rank:
                s += PROSE_WEIGHT * prose_conf(q) / (_k + prose_rank[q] + 1)
            if q in col_rank:
                s += self.column_weight * col_conf(q) / (_k + col_rank[q] + 1)
            # A backup or staging copy carries the same name words in a
            # shorter document, and cosine similarity rewards exactly that.
            # Demote it -- only while the object it shadows is visible to
            # this caller, so scoping can never make a shadow vanish along
            # with its base.
            # A copy in a variant schema carries the base table's exact name,
            # so naming the table says nothing about which copy was meant;
            # only naming the schema does. While it is demoted it also earns
            # no name boost, or `part` would lift all five `part` tables and
            # leave them where they started.
            copy_asked_for = (q in self._schema_copies
                              and _schema_named_in(q_tokens, self._docs[q]))
            copy_demoted = (q in self._schema_copies and not copy_asked_for
                            and self._schema_copies[q] in allowed_set)
            if copy_demoted:
                s *= SHADOW_PENALTY
            elif copy_asked_for:
                # `tpch_sf10` was typed. Its table otherwise ties with the
                # base's, and the tie-break is alphabetical: the base wins.
                s *= NAMED_BOOST
            elif (s and q in self._shadows and q not in self._schema_copies
                    and (self._shadows[q] in allowed_set
                         or self._shadows[q] not in self._docs)
                    and not _named_in(q_tokens, self._docs[q])):
                s *= SHADOW_PENALTY
            # A rare question word that is *in the object's name* is the
            # strongest signal there is, and rank fusion under-weights it:
            # `myconvo` appears in 5 names out of 1,245, matched the question
            # exactly, and the table still sat seventh behind six that merely
            # said "campaign". Weighted by IDF so a word in every other name
            # earns nothing, capped so it reorders the neighbourhood rather
            # than the page, and a little more when the whole name is the
            # word -- "users" should find `users` before `ai_reporter_users`.
            # (An IDF boost for question words appearing in a name used to sit
            # here. It was patching this same dilution from the outside, and
            # it looked up the idf of the *stem* -- so "contacts" was scored
            # as the flooded "contact" and the boost collapsed to nothing.
            # The name field does the job properly.)
            # The user typed this object's name. Nothing else in the query is
            # as reliable -- but only the most specific match counts. Asking
            # for `fact_claim_line_v2` also spells out `fact_claim_line`, and
            # boosting both handed it to the shorter one, which is the table
            # the question went out of its way not to ask for.
            if s and not copy_demoted and (q in _named_best or q in _term_objs):
                s *= NAMED_BOOST
            if s:
                fused[q] = s

        # FIX B of two. Shared ranks (fix A) freeze every input score, and a
        # tie can still arrive here with nothing left to break it -- at which
        # point Python's stable sort falls back on insertion order, which is
        # reflection order. Measured: fix A alone froze the fused scores and
        # still moved the top-6 on 1 of 12 questions. The qname is the only
        # key available that does not depend on how the database was read.
        ranked = sorted(fused.items(), key=lambda p: (-p[1], p[0]))
        # The join graph votes last: a table that joins a strong pick rises.
        # `ranked` holds only what this caller may see, and so does every edge.
        ranked = self._join_lift(ranked, principal)
        chosen: List[Scored] = []
        taken = set()

        for name in (pin or []):
            for q, d in self._docs.items():
                if (q == name or d.name == name) and q in allowed_set and q not in taken:
                    chosen.append(Scored(d, 1.0, "pinned"))
                    taken.add(q)

        # The model reorders what the maths shortlisted, and only that. It is
        # handed `ranked`, which is already filtered by principal, so it can
        # promote a table but never introduce one this caller may not see.
        if reranker is not None and ranked:
            from .rerank import rerank as _rerank
            shortlist = [self._docs[q] for q, _ in ranked if q not in taken]
            reordered = _rerank(reranker, question, shortlist, top_k=top_k,
                                candidates=rerank_candidates)
            score_of = dict(ranked)
            ranked = [(d.qname, score_of.get(d.qname, 0.0)) for d in reordered]

        for q, s in ranked:
            if len(chosen) >= top_k:
                break
            if q not in taken:
                reason = "term" if (q in _term_objs and q not in vec_rank and q not in lex_rank) else (
                    "hybrid" if (q in vec_rank and q in lex_rank) else (
                        "vector" if q in vec_rank else "lexical"))
                chosen.append(Scored(self._docs[q], s, reason))
                taken.add(q)

        # Every glossary term the question used gets one of its objects in,
        # the way coverage below does for words in names. Budget-neutral: it
        # displaces the weakest ranked pick, never a pinned, covering or term
        # pick, and is abandoned rather than break the budget.
        for _phrase, qs in _term_hits:
            if not qs or any(q in taken for q in qs):
                continue
            best = max(qs, key=lambda q: (fused.get(q, 0.0), q))
            if len(chosen) >= top_k:
                for i in range(len(chosen) - 1, -1, -1):
                    if chosen[i].reason not in ("pinned", "covers", "term"):
                        taken.discard(chosen[i].doc.qname)
                        del chosen[i]
                        break
                else:
                    continue
            chosen.append(Scored(self._docs[best], fused.get(best, 0.0), "term"))
            taken.add(best)

        # Column evidence gets one slot, the way a named thing gets one below.
        #
        # Rank fusion rewards breadth over depth: an object that is first on
        # two channels can lose to twenty objects that are tenth on three.
        # Measured on a 1,200-object schema, "email opens per contact" ranked
        # the engagement fact table first on the body channel and first on
        # prose -- its columns are email_open_7d, email_open_30d -- and fused
        # it to 30th, behind twenty-nine crm_contact_* and crm_company_*
        # siblings that merely share a word with the question in their name.
        # The coverage pass below could not help, because it covers words that
        # appear in NAMES, and "email" and "open" appear only in columns.
        #
        # The body channel is the only one that sees columns, so its single
        # best hit is the one piece of evidence nothing else guarantees. One
        # slot, budget-neutral, under the same rules as coverage: it displaces
        # the weakest ranked pick, never a pinned or covering one, and is
        # abandoned rather than break the budget. It is a no-op on any schema
        # where the best lexical match already made the cut -- which is every
        # small one -- and bites only when a name family floods the budget.
        # Not a fix for one database: the rule names no schema and no word.
        if lex_rank:
            body_best = min(lex_rank.items(), key=lambda p: (p[1], p[0]))[0]
            if (lex_rank[body_best] == 0 and body_best in allowed_set
                    and body_best not in taken):
                if len(chosen) >= top_k:
                    for i in range(len(chosen) - 1, -1, -1):
                        if chosen[i].reason not in ("pinned", "covers", "term"):
                            taken.discard(chosen[i].doc.qname)
                            del chosen[i]
                            break
                    else:
                        body_best = None
                if body_best is not None:
                    chosen.append(Scored(self._docs[body_best],
                                         fused.get(body_best, 0.0), "covers"))
                    taken.add(body_best)

        # Cover every thing the question named, not just the best-scoring ones.
        #
        # A question that needs a join names two things -- "campaigns … and
        # the tenant name" -- and ranking answers only the first. Every slot
        # went to a campaign table, `tenants` was absent at top_k=30, and the
        # model correctly reported that the tables it was shown could not
        # answer the question. More top_k does not help: it deepens the
        # concept that was already winning.
        #
        # So after ranking, each informative word the question used that no
        # chosen object carries in its name gets the best object that does.
        #
        # Budget-neutral, not additive. It used to grow the selection past
        # top_k; since 5199001 it stays inside the budget, which means that
        # once the budget is full a coverage pick *displaces* the weakest
        # ranked object -- see the drop below. A caller that asked for six
        # objects gets six, and the prompt it sized stays the size it sized.
        # Pinned and previous coverage picks are not droppable, so if nothing
        # else remains the coverage pick is abandoned rather than the budget
        # broken.
        dims = self.dimensions()
        uncovered = []
        if self._bm25_name is not None and self._bm25_name.idf:
            covered = set()
            for sc in chosen:
                covered.update(tokenize(_name_text(sc.doc)))
            # In question order, and de-duplicated by hand. Building this
            # from a set made the order arbitrary, so which token got the
            # last coverage slot could change between runs -- and did differ
            # from the JS twin on one case in 1,789.
            covered_stems = {_stem(c) for c in covered}
            uncovered = []
            for t in q_tokens:
                if (len(t) > 2 and t not in _BOOST_STOP
                        # Stemmed, because the index is. Looking up the raw
                        # token meant a plural scored 0.0 here and never
                        # cleared the threshold, so coverage silently did
                        # nothing for "contacts", "payments", "invoices" --
                        # the ordinary way anyone phrases a question. The line
                        # below already stems for the `covered` test.
                        and self._bm25_name.idf.get(
                            _stem(t), 0.0) >= _COVERAGE_MIN_IDF
                        and t not in covered and _stem(t) not in covered_stems
                        and t not in uncovered):
                    uncovered.append(t)
        for token in uncovered[:_COVERAGE_MAX]:
            # Among the objects carrying this word, prefer the one the schema
            # itself treats as the thing -- the one other objects point at.
            # Ranking alone gave "…and the tenant name" a dashboard view over
            # `tenants`, and the model could not resolve a tenant from it.
            best = fallback = None
            for q, sc_val in ranked:
                if q in taken:
                    continue
                if token not in tokenize(_name_text(self._docs[q])):
                    continue
                if fallback is None:
                    fallback = (q, sc_val)     # `ranked` is already sorted
                if q in dims:
                    best = (q, sc_val)
                    break
            best = best or fallback
            if best is None:
                continue
            # Inside the budget, not beyond it: drop the weakest ranked pick
            # rather than grow the answer. A caller that asked for six objects
            # gets six, and the prompt it was sizing stays the size it sized.
            if len(chosen) >= top_k:
                for i in range(len(chosen) - 1, -1, -1):
                    if chosen[i].reason not in ("pinned", "covers", "term"):
                        taken.discard(chosen[i].doc.qname)
                        del chosen[i]
                        break
                else:
                    break                      # nothing droppable; leave it be
            chosen.append(Scored(self._docs[best[0]], best[1], "covers"))
            taken.add(best[0])

        if expand_fks:
            reached = []
            for sc in list(chosen):
                for fk in sc.doc.foreign_keys:
                    for q in allowed:
                        d = self._docs[q]
                        if d.name.lower() == fk.ref_table.lower() and q not in taken:
                            chosen.append(Scored(d, 0.0, "fk"))
                            taken.add(q)
                            reached.append(d)
            # A table reached through a key that has no name of its own names nothing: sup_supplier holds a
            # vendor number and a key to core_party, so "which 3 suppliers did we spend the most with" came
            # back as V-0408, V-0410, V-0403 on every database. One more hop, only from such a table, only to
            # a table that holds a name -- `allowed` is already this caller's, so nothing hidden enters.
            for d0 in reached:
                if _names_something(d0):
                    continue
                for fk in d0.foreign_keys:
                    for q in allowed:
                        d = self._docs[q]
                        if d.name.lower() == fk.ref_table.lower() and q not in taken and _names_something(d):
                            chosen.append(Scored(d, 0.0, "fk"))
                            taken.add(q)

        if expand_inward > 0:
            # `ranked` is already filtered by principal, so nothing hidden can enter here
            picked = {sc.doc.name.lower() for sc in chosen}
            for q, sc_val in ranked[:expand_inward]:
                if q in taken:
                    continue
                d = self._docs[q]
                if any((fk.ref_table or "").split(".")[-1].lower() in picked for fk in d.foreign_keys):
                    chosen.append(Scored(d, sc_val, "fk"))
                    taken.add(q)

        # Whether anything at all is withheld from this caller -- a yes/no, never which object.
        restricted = self.restriction_notice and any(
            not self._visible(d, principal) or len(d.visible_columns(principal)) < len(d.columns)
            for d in self._docs.values())
        rules = []
        if self.rules:
            from .rules import relevant
            rules = [r.line() for r in relevant(self.rules, question, [sc.doc.qname for sc in chosen],
                                                getattr(principal, "roles", None) or ())]
        return Selection(question=question, hits=chosen,
                         total_objects=len(order), principal=principal,
                         meanings=self._meanings(_matched, {sc.doc.qname for sc in chosen}, principal),
                         restricted=restricted, rules=rules,
                         ref_visible=self._ref_visible(principal))

    def _meanings(self, matched, selected, principal) -> List[str]:
        """Meaning lines for the concepts this question used, for this caller.

        A line is written only when every object the concept maps to is
        selected-or-visible to the caller and every column it names -- in its
        mapping, its filter or its definition -- is one the caller may see. A
        definition that mentions `salary` would otherwise put a withheld
        column's name back into the prompt, which is the one thing a column
        restriction exists to prevent.
        """
        from .ontology import meaning_line
        candidates = []
        for c, _ in matched:
            line = meaning_line(c)
            tables = c.all_objects()
            # A concept that maps to objects speaks when one of them is in the
            # prompt; one that maps to none (a definition alone -- "female
            # refers to gender = 'F'") speaks whenever the question uses it.
            if line is not None and (not tables or any(q in selected for q in tables)):
                candidates.append((c, line, tables))
        if not candidates:
            return []
        # Built only when a line is about to be written, which is rare.
        hidden = self._hidden_names(principal)
        return [line for c, line, _ in candidates if self._concept_allowed(c, principal, hidden)]

    def _hidden_names(self, principal) -> set:
        """Everything this caller may not see, by name: hidden objects and
        withheld columns anywhere in the catalog."""
        hidden = set()
        for d in self._docs.values():
            if not self._visible(d, principal):
                hidden.add(d.name.lower())
                hidden |= {col.name.lower() for col in d.columns}
                continue
            vis = {col.name for col in d.visible_columns(principal)}
            hidden |= {col.name.lower() for col in d.columns if col.name not in vis}
        # A name that is also visible somewhere (`status` on two tables, one
        # restricted) is not a disclosure; only names the caller cannot see
        # anywhere are.
        seen = set()
        for d in self._docs.values():
            if self._visible(d, principal):
                seen.add(d.name.lower())
                seen |= {col.name.lower() for col in d.visible_columns(principal)}
        return hidden - seen

    def _concept_allowed(self, c, principal, hidden: set) -> bool:
        """Whether this caller may be told about a concept: it maps only to objects
        they may see, and names no withheld object or column in its mapping, its
        filter or its definition. ``hidden`` comes from `_hidden_names`."""
        from .ontology import identifiers
        if any(self._docs.get(q) is None or not self._visible(self._docs[q], principal)
               for q in c.all_objects()):
            return False
        if any(col.lower() in hidden for _, col in c.columns):
            return False
        if (identifiers(c.filter) | identifiers(c.definition)) & hidden:
            return False
        return not self._names_withheld_column(f"{c.filter or ''} {c.definition or ''}", principal)

    def _names_withheld_column(self, text: str, principal) -> bool:
        """True if ``text`` spells ``table.column`` (or ``schema.table.column``)
        for a column this caller may not see on that table -- the case the
        bare-name check lets through when the same column name is visible
        on some other table."""
        import re as _re
        by_name: Dict[str, List[ObjectDoc]] = {}
        for d in self._docs.values():
            by_name.setdefault(d.name.lower(), []).append(d)
        for m in _re.finditer(r"([A-Za-z_][\w$#]*)\.([A-Za-z_][\w$#]*)", text or ""):
            table, column = m.group(1).lower(), m.group(2).lower()
            for d in by_name.get(table, []):
                if not self._visible(d, principal):
                    return True
                vis = {col.name.lower() for col in d.visible_columns(principal)}
                if any(col.name.lower() == column for col in d.columns) and column not in vis:
                    return True
        return False
