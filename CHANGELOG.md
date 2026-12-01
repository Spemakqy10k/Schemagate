# Changelog

## Unreleased

- **Fix: backtick-quoted names on Databricks and BigQuery.** The SQL parser was not told the dialect for
  Databricks, Snowflake, BigQuery or DuckDB, so `run_query` refused any statement that quoted a name with
  backticks ("could not be parsed"). Found on a live Databricks warehouse. Both dialect maps now cover the four.
- **Copies of a table in a variant schema rank below the original.** `tpch_sf10.orders` is treated as a copy of
  `tpch.orders` when the schema is named `<base>_<something>` and the table has the same name, columns and
  types. A copy is ranked below its original unless the question names the copy's schema, or the caller cannot
  see the original. On the Databricks `samples` catalog (124 tables, the TPC-H tables in five schemas) the
  questions with every needed table selected went from 1 of 6 to 3 of 6 at top_k=6. Listed by `shadows()`;
  switched off with `shadow_suffixes=()` like the other copy rules.
- **Unity Catalog grants on Databricks.** `restrict_from_grants` (and `SCHEMAGATE_RESTRICT_FROM_GRANTS=1`,
  `--restrict-from-grants`) now reads who holds SELECT from Unity Catalog's information schema: table, schema
  and catalog grants, ALL PRIVILEGES, and the table owner. A grant to `account users` means everyone. Group
  membership is not readable through SQL, so the caller's roles must carry its group names. Run on a live
  warehouse for the open-to-everyone case; the restricted case is unit-tested.
- **docs/databricks.md**: schemagate on Databricks, with what was measured on a SQL warehouse and what was not
  tested ([docs/databricks.md](docs/databricks.md), script in benchmarks/databricks/).

## 1.20.0

**Make a slow query faster, with proof it returns the same rows** ([docs/optimize.md](docs/optimize.md)).

- **schemagate.optimize**: compare(engine, original, candidate) checks that two reads return the same rows
  (on PostgreSQL inside the server: a row count plus an order-insensitive hash, and the order when the
  original has ORDER BY) and times them (PostgreSQL: the server's own EXPLAIN ANALYZE execution time).
  optimize(engine, sql, provider) asks a model for rewrites and returns the fastest one that is identical
  and at least 1.1x faster, or the original. Read-only: every statement passes check_read_only and runs in
  a transaction that is always rolled back (READ ONLY on PostgreSQL), under a statement timeout.
- A rewrite that adds constants the original did not have (other than 0 and 1) is listed in new_literals
  and never chosen: a value read from the data makes a rewrite that is only right for today's rows.
- **MCP:** explain_query and compare_queries (no server model needed; the client's model writes the
  rewrite) and optimize_query (the server's model), all under run_query's read-only and caller-scope
  checks. optimize_query gives the model only DDL the caller may see.
- **CLI:** schemagate optimize. **LangChain:** optimizer_tools(engine, catalog=, principal=).

## 1.19.2

Public claims brought up to date; no library code changes.

- BIRD released an updated Mini-Dev on 2026-10-28 and moved earlier results, including schemagate's
  81.0 / 72.6 / 72.4, to its legacy table. The README (this PyPI page), BENCHMARKS.md, the docs and the
  Claude Code plugin no longer say "#1 on BIRD Mini-Dev" without that context; they lead with the
  result on BIRD's main board, 74.34 execution accuracy on the hidden test set, scored by the BIRD team.
- Removed "smaller prompts, no accuracy given up": no measurement compares Mini-Dev accuracy with and
  without selection, and the one comparison in BENCHMARKS.md shows a small loss.
- The plugin's skill now says PostgreSQL row-level security is checked when the connection may act as
  the caller's role, as docs/row-level-security.md does.
- The token-savings GIF is rebuilt from the current selection (13 tables, 1,796 tokens) and its
  caption matches.
- Tests pass from an unpacked sdist against the installed package (#240).

## 1.19.1

Documentation and package metadata only; the library is unchanged from 1.19.0.

- **The hosted version, [schemagate.app](https://schemagate.app), is linked from the README and the PyPI page**: a badge, a short note after the introduction and a link in the navigation line. It runs this library from PyPI.
- **PyPI metadata:** the summary leads with what the library saves (91% fewer schema tokens); development status is Production/Stable; project links add the hosted app, the documentation and the live demo; keywords add the engines and uses it already supports.
- **CI: a `mutation-check` job** proves a chosen test can fail: it must pass as written and fail on its named assertion when deliberately mutated (first entry: the role-list revoke test's six-read identity check).

## 1.19.0

Security:

- **A comment marker inside a string no longer hides the rest of a statement from the checks
  (GHSA-334g-6594-p54w, high).** `check_read_only` and the `run_query` scope check removed comments with one regular
  expression and then emptied string literals with another, so a `--` or `/*` inside a string hid the rest of the
  line from every check. The new `schemagate.sqltext` scans once, left to right, the way each database reads text
  (MySQL backslash escapes and its `-- ` rule, PostgreSQL dollar quotes, `E''` strings and nested comments, Oracle
  `q'[...]'` quoting); with the dialect unknown, every reading is checked. MySQL's executable `/*! */` comments are
  refused. `Catalog.restrict` and `restrict_column` now apply to every object a bare name matches, not the first.
- **`SELECT ... INTO` is no longer accepted as a read (GHSA-2h6p-vmrf-3c76).** `SELECT * FROM users INTO OUTFILE
  '/tmp/out.txt'` and `SELECT 'x' INTO DUMPFILE '/tmp/x'` passed `check_read_only`; on MySQL or MariaDB with the FILE
  privilege they write a file on the database server, and `SELECT * INTO new_t FROM t` creates a table on PostgreSQL
  and SQL Server. `INTO` outside a string or a comment is now refused. Reported by Jeetu SK. As before, the
  strongest guarantee is a database login that cannot write.

Correctness on every engine (found by a five-engine evaluation of the same data on SQLite, PostgreSQL 16, MySQL 8.4,
SQL Server 2022 and Oracle 23ai):

- **The scope check no longer refuses `EXTRACT(YEAR FROM col)`, `SUBSTRING(s FROM n)`, `TRIM(... FROM s)` or
  `a IS [NOT] DISTINCT FROM b`.** The table reader took each FROM as a table, so `po.raised_on` or `'cancelled'` was
  refused as a table nobody may see: every "per year" question answered the standard way failed on PostgreSQL and
  Oracle. A subquery inside those calls has its own bracket and is still read and checked.
- **A table reached through a key that has no name column follows its keys once more to one that has.**
  `sup_purchase_order` reached `sup_supplier`, which holds a vendor number and a key to `core_party`, so "which
  suppliers did we spend the most with" was answered with V-0408, V-0410, V-0403 on every engine. Only to a table
  holding a name, and only within the caller's scope. It costs prompt size: `tests/bench.py` averages 818
  tokens instead of 757 (savings 70.9% instead of 73.1% of the whole schema), and business-word recall on the
  clinical claims schema rose from 46.7% to 53.3%.
- **PostgreSQL, MySQL and SQL Server get dialect rules in the SQL prompt, as Oracle has**: LIMIT vs TOP, GROUP BY
  never by position, each engine's date functions, integer division, quoting. Oracle also says never `GROUP BY 1`.
  The SQLite prompt is unchanged.
- **Category values are read on the column types real databases use.** `status VARCHAR(255)` (the default string
  column of most ORMs) was ruled out by its declared width, and SQL Server's `VARCHAR(255) COLLATE "..."` by its
  type string, so `sample_values=True` read nothing on PostgreSQL, MySQL, SQL Server and Oracle schemas built that
  way (0 columns on all four, 32 on the same data in SQLite). Declarations up to 255 are now asked, and what comes
  back is judged as before (short values, few of them, well under the row count). A flag of two or three values on
  a small lookup table is read too. Personal-looking names are still never read.
- **MariaDB's statement time limit uses `max_statement_time`.** `MAX_EXECUTION_TIME` is MySQL-only; on MariaDB every
  timed read failed with error 1193.
- **Reflection on restricted logins and large schemas.** A read-only PostgreSQL role that may not read every
  catalog table got no tables back (EBI RNAcentral: 316 tables, 235 s, 0 found; now 294 tables in 39 s). Batch
  reflection passes known names and reads view definitions per schema (AdventureWorks on SQL Server: 269 queries to
  about 90). SQL Server columns of a user-defined type the login cannot see (every `Name` column in AdventureWorks
  under `db_datareader`) are filled in from `INFORMATION_SCHEMA.COLUMNS`.

Also in this release:

- **`select` can use the join graph to rank, opt-in (`Catalog.join_weight = 0.25`): a table that joins strong picks
  rises.** Off by default: on questions in business words (`tests/bench.py`) it lifted the tables that join the
  first guesses over the right ones (clinical claims 46.7% -> 33.3%, claims warehouse 58.3% -> 33.3% at 0.25), so it
  is for large schemas crowded with look-alike tables, where it helps. A question that needs two
  tables usually says the words of one; the other shares a key with it and few words with the question, and on a
  schema full of look-alike tables it lost its slot to tables that join nothing the question touches. Each object
  now gains a quarter of the summed scores of its neighbours among the ten best-ranked objects, so a bridge that
  joins two picks is lifted by both. Edges are declared foreign keys, plus -- once `learn_from_log` has run --
  tables the log joined or read together at least twice; a key guessed from a column name counts only when the log
  backs it. Every edge stays inside the caller's scope: only objects the caller may see are ranked, and a key or
  logged join on a column the caller may not read is not an edge. On Snowflake's SQL-Schema-Retrieval benchmark
  (`benchmarks/schema_retrieval.py --infer`, hashed embedder, no model) LiveSQLBench-Large recall@10 went from 64.9
  to 74.9 and questions with every gold table found from 40.4% to 52.7%; with the local MiniLM embedder 73.9 to 79.3.
  Spider, BIRD and BEAVER are unchanged, LiveSQLBench 95.3 to 95.1. The
  harness gained `--infer`, `--log-loo`, `--join-weight`, every-gold-table and selection precision columns. The
  Studio's JS port follows, and now also has the name hop and shared vector ranks, so it ranks exactly as Python
  again (476 of 1,789 parity cases differed before).
- **`schemagate.scope.check_scope(catalog, sql, principal, dialect)`: the scope check `run_query` enforces, as a
  public function.** It returns None when the SQL reads only objects and columns the principal may see, and the
  refusal otherwise. `run_query` takes the SQL dialect from the server's one connection; this takes it as an
  argument, so a process that serves several databases checks each one with its own grammar. Same function, so
  one rule everywhere.
- **Studio's answer now holds the model's SQL to the caller before running it.** Selection already showed the
  model only the tables the caller may see, but the SQL it wrote ran unchecked, so a question asking it to read
  a table it was never shown (`SELECT * FROM hr_compensation` as a `sales` caller) returned the rows. Studio's
  roles come from the page itself, so this was not a way around a real access boundary, but the answer now
  agrees with the selection: such SQL is refused with the same message `run_query` gives.

## 1.18.3

- **The Docker image is published again.** 1.18.2's image build failed: Dependabot had moved the base image to
  Python 3.15, where `pyodbc` has no wheel yet and the slim image has no compiler. The image is back on Python 3.14
  (with the latest 3.14 patch), Dependabot no longer proposes 3.15, and pull requests that touch the Dockerfile now
  build the image for amd64 and arm64 before merge. The library itself is unchanged from 1.18.2.

## 1.18.2

- **Case-sensitive names on Oracle (and Snowflake, DB2) now reach the model in quotes.** These databases fold
  unquoted names to upper case, and SQLAlchemy reports a table stored as `FRPM` and one created as `"frpm"` with the
  same plain `frpm`. Shown that, a model wrote `FROM frpm`, Oracle looked for `FRPM`, and the query failed. The DDL
  in the prompt now spells such names the way SQL must write them (`"frpm"`, `"CDSCode"`, `"Free Meal Count (K-12)"`,
  `"DATE"`), using SQLAlchemy's own quoting rules, recorded at reflection. Matching, roles and scope checks still use
  the plain name. Other dialects' prompts are unchanged. Found when UniQL reloaded its Oracle data with the original
  quoted names.
- **UniQL Oracle, re-run on UniQL's re-audited 2026-11-12 release:** 63.69 first try, 64.93 with execution repair
  (Gemini 3.8 Flash, all 1,534 questions, UniQL's own evaluator). Run files in `benchmarks/results/uniql_oracle/`.
  The benchmark runner now also retries a model API's 502/503 errors.

## 1.18.1

- **Security fix: on PostgreSQL, `run_query` could read a column hidden by `restrict_column` through a whole-row
  reference.** The scope check refused a statement that named a withheld column and refused `SELECT *` / `t.*`, but
  PostgreSQL also returns every column of a row through the table or its alias used as a value: `SELECT e FROM t e`,
  `row_to_json(e)`, `to_jsonb(t)`, `e::text`, `json_agg(e)`, `hstore(e)`, also schema-qualified. None of those names
  the column, so the statement ran and the hidden value came back. While any table in the statement withholds a
  column from the caller, a table name or alias used as a value is now refused, and without the SQL parser such a
  statement is refused rather than guessed at. Object-level restrictions were not affected, nor were dialects
  without whole-row references. Thanks to Mohamad Njadat for the report, the analysis and the suggested fix.
- A regular expression in `graph.py` is now a raw string (code scanning alert 92); behaviour is unchanged.
- **`certify --golden` on a schema with nothing visible now fails instead of passing.** An empty database, a
  `--schema`/`--include` that filters everything out, or a `--principal` who can see nothing printed "no questions"
  and exited 0, which read as a pass. It now says nothing was tested, names the likely cause and exits 2.

## 1.18.0

- **Rank fusion that knows how sure each channel is.** Three changes to `select()`, measured on Snowflake's
  SQL-Schema-Retrieval benchmark (table level, recall@10) and on the shipped schemas. A **column channel**: each
  object scored by its single best column, name and comment, never the sum, so the one column whose comment says
  what the question asked counts and a wide table cannot win by breadth (the only lexical channel that reads column
  comments). A **lexical vote scaled by how much of the question the match explains** (`Catalog.lexical_confidence`,
  default `"relative"`): the best match keeps its full vote, a one-word match on a six-word question keeps a sixth.
  The **rank-fusion constant is 10, not 60**: at 60, being anywhere in a channel was worth more than being first in
  another, and three one-word lexical matches out-voted a vector match the lexical channels could not see. The body
  channel's default weight (`lexical_weight`) is 0.5 against 1.0 for the rest. On LiveSQLBench-Large, 971 tables whose
  column names are codes, recall@10 went from 48.2 to 64.9 with the hashed embedder and from 51.9 to 73.9 with
  all-MiniLM-L6-v2 (the paper's best, Qwen3-Embedding-4B: 75.8); BEAVER 64.9 → 65.9 and 66.6 → 66.2; Spider, BIRD and
  LiveSQLBench unchanged or up. On the shipped schemas every literal set stays 100%, the warehouse business-words set
  went 50.0% → 58.3%, and recall without foreign-key expansion 93.8% → 100%. `benchmarks/schema_retrieval.py`
  reproduces the public numbers; `Catalog.rrf_k`, `lexical_confidence` and `column_weight` put the old behaviour back.
  The Studio's JavaScript twin (`studio/schemagate.js`) carries the same fusion and the parity test still holds on
  all 1,789 cases; the selector embedded in the demo page (`studio.html`) had fallen behind the twin by several
  releases and is now the twin verbatim. Fixed on the way: the twin's coverage pass evicted a table from the budget
  without un-marking it as taken, so foreign-key expansion could not bring it back (one table short of Python).
- **A golden set for your own schema** (`schemagate certify URL --golden [FILE] [--save FILE]`). One question per
  table from the table's own words, one per foreign key, one per view, answers known by construction, run through
  `select()`. Prints the tables that cannot be found even by their own description; exit 1 when there is one.
  `--save` writes JSONL to edit and rerun; `--provider`/`--model` has a model rewrite the questions in a user's words.
  Nothing is created on the engine and no model is called unless asked.

## 1.17.0

- **The schema as a property graph** (`schemagate graph`, `Catalog.graph(principal)`). Tables, views, columns and
  concepts, joined by foreign keys, joins read from view SQL and concept mappings, as JSON or GraphML. Built for one
  caller: nothing they may not see is a node or an edge. It doesn't change `select()`.
- **Concepts pulled from the database** (`schemagate ontology pull`, `Catalog.pull_concepts()`). Proposes terms and
  definitions from table and column comments, view filters and computed view columns, with no file and no model call.
  `SCHEMAGATE_ONTOLOGY_PULL=1` does it on every catalogue read of an MCP server; off by default. The effect on answers
  hasn't been measured. Reading view SQL needs `pip install 'schemagate[graph]'`.
- **`CREATE PROPERTY GRAPH` for Oracle 23ai and later** (`schemagate graph --format sql`), written for you to review and
  run; schemagate never runs it. Tested on a real Oracle 26ai Free server, where the database refused withheld columns
  and hidden tables read through the graph. PostgreSQL isn't supported: 19rc1 rejects the syntax.
- **Joins from the query log** (`--query-log` on `schemagate graph` and `ontology pull`, `Catalog.learn_from_log`,
  `SCHEMAGATE_QUERY_LOG=1` for the server). Reads the engine's statement store (`pg_stat_statements`,
  `performance_schema`, `V$SQL`, `dm_exec_query_stats`) or a file of SQL. A join seen twice whose far side is a
  primary key becomes an inferred foreign key, so `select()` follows it; the rest becomes `JOINS` and
  `QUERIED_WITH` edges and `common_filters` in the graph. Every literal is dropped before a statement is read and no
  statement text is kept.
- **`schemagate certify` is now a golden set**: fixed questions with known answers through reflection, selection,
  visibility, pulled concepts, the graph, query-log mining and what `run_query` refuses, on any SQLAlchemy URL, with
  `SKIP` and a reason for what the engine or user lacks. Certified on Oracle 26ai Free, PostgreSQL 16, MySQL 8.4,
  MariaDB 11, SQL Server 2022 and SQLite. The catalog it checks is built through `bootstrap`, as a user's is.
- **`run_query` now refuses `GRAPH_TABLE` by name.** It was already refused, but only because sqlglot can't parse it yet,
  which a release could change. See `docs/property-graph.md`.

## 1.16.0

- **A Pydantic AI capability** (`pip install 'schemagate[pydantic-ai]'`). `SchemagateCapability` gives an agent one tool,
  `select_schema(question)`, plus instructions to call it before writing SQL, and works in agent spec files. The tool
  takes a question and nothing else, so the model can't choose who it's asking as. Tested against pydantic-ai-slim in
  its own CI job. See `docs/pydantic-ai.md`.
- **`health` now reports `reread_running_seconds`**: how long the automatic catalogue re-read in flight has been
  running, `null` when none is. Callers' waits are bounded by `SCHEMAGATE_REREAD_TIMEOUT`, so their latency never
  showed a re-read that does not finish; this makes it a number you can alert on.
- Tests: a caller that times out leaves the re-read running, and a later caller that joins it is answered by its
  late result; the revoke test now checks that every read is served by one catalog object. These and the health
  field came from suggestions by ahmetozel on dev.to.

## 1.15.7

Security fix. Thanks to @ogzerber and @jmstar85 for a careful report, a working proof of concept, and the
remediation this follows.

- **A web page can no longer drive a local Studio** (GHSA-5fcm-hgr8-hff5, reported by @ogzerber and @jmstar85).
  On its default loopback bind the Studio trusted any request that reached it, but other pages open in the same
  browser can reach `127.0.0.1` too. A `file://` page, another local port or a LAN site could send a POST to
  `/api/connect` that needed no CORS preflight, making the Studio connect to a database URL of the page's choosing
  and, with `sample_values`, read low-cardinality column values from it. Now:
  - every POST must carry a random per-session token (`X-Schemagate-Token`) that only the page the Studio served
    knows; the page adds it to each `/api` call, and sending it forces a preflight this server never approves;
  - a POST whose `Origin` is not the Studio's own is refused, including `Origin: null` from `file://` pages;
  - a CORS preflight gets an explicit 403 with no `Access-Control-*` headers;
  - the Studio answers only to an IP address, `localhost`, or a name in the new `SCHEMAGATE_STUDIO_ALLOWED_HOSTS`,
    so a DNS-rebinding page cannot load it under its own name and read the token;
  - a refused request is answered before its body is parsed, so it has no effect at all.

  Connecting stays on by default on loopback; the token is what now makes that safe.

## 1.15.6

Security fix.

- **A foreign key no longer names a table the caller cannot see** (GHSA-xp79-wpv4-qj59, reported by @VIPERQ88).
  A restricted table was hidden from selection, from FK expansion and from `describe_object`, but a visible table
  with a foreign key into it still named it: in `describe_object`'s `foreign_keys`, and in the
  `-- FK ... -> <table>` line of the DDL that `select_schema`, `deep_answer` and the LangChain and LlamaIndex
  retrievers return. Only the name and the FK columns leaked, never the hidden table's columns or rows. Both paths
  now drop an edge whose target the caller cannot see (`Catalog._ref_visible`, matched the way FK expansion
  matches targets).

## 1.15.5

Dependencies and documentation; the library code is unchanged from 1.15.4.

- **pyasn1 0.6.5 in the Docker image** (#208). The image's hash-pinned lock carried pyasn1 0.6.4, which has four
  high-severity decoding denial-of-service advisories (GHSA-2qm8-x737-gmw5, GHSA-mm57-4v3p-rchx,
  GHSA-9m75-vc3g-4x39, GHSA-fm9c-5rcf-2q5p). Re-locked with `LOCK_UPGRADE=pyasn1`, so no other pin moved.
- **The README leads with the token saving** (#207): 91.1% fewer schema tokens (median, databases with 50+ tables),
  with a before/after GIF that `docs/media/make_token_gif.py` measures when it runs. Released so PyPI shows it too.

## 1.15.4

- **Joins are inferred on warehouses that declare no primary keys** (#204). `infer_foreign_keys` only accepted
  a target with a single-column primary key, so a schema with none at all inferred nothing: BEAVER's 97-table
  `dw` got 0 joins and now gets 55. With no primary key, an edge is added only when the target has a column
  spelled exactly like the key. Targets with a primary key behave as before; BIRD dev selection is unchanged.
- **`select(..., expand_inward=N)`**, off by default, adds tables that join *into* the selection: of the N
  best-ranked objects, any not yet chosen whose foreign key points at a chosen table. FK expansion only
  followed keys outward, so a bridge table pointing at its parent was never pulled in. On BEAVER dw it selects
  every zero-overlap bridge table on 90.4% of the questions that have one, against 71.2% without. Only objects
  the caller may see are considered.
- **`benchmarks/bridge_tables.py`**: recall on gold tables that share no word with the question, on BIRD dev and
  (optionally) BEAVER. Results in BENCHMARKS.md.

## 1.15.3

- **LangChain and LlamaIndex retrievers render each table for their bound caller.** Both called `render_ddl()`
  without the principal, so a caller with a role that unlocks a restricted column still got the anonymous DDL,
  without that column. It failed safe (nothing leaked), but authorised callers lost columns they may read. The
  `columns` metadata also counted every column, restricted ones included, which revealed that hidden columns
  existed; it now counts the columns this caller can see.

## 1.15.2

Documentation only; the code is unchanged from 1.15.1.

- **#1 on BIRD Mini-Dev in all three dialects.** BIRD merged the entry (bird-bench.github.io#251); on the live
  leaderboard, checked 2026-10-31, schemagate + Claude Opus 5.5 is first on SQLite (81.00), PostgreSQL (72.60) and
  MySQL (72.40). The README badge and headline say so, and the "self-reported until BIRD merges" notes are gone.
- **The package summary no longer claims "75% fewer prompt tokens"**, which BENCHMARKS.md does not support; it cites
  the measured 91% median saving on warehouses with 50+ tables.
- **The README lists all nine MCP tools** (it said seven; `semantic_query` and `deep_answer` were missing).
- **A GitHub Copilot plugin** in `copilot-plugin/`: the local read-only MCP server on the bundled demo schema, plus a
  skill for the select-schema, write-SQL, run-query workflow.

## 1.15.1

- **Security: a query hidden in a string the database runs is refused**
  ([GHSA-r77g-5v43-wh54](https://github.com/ashishsinha1602/schemagate/security/advisories/GHSA-r77g-5v43-wh54)).
  `run_query` read table names from the statement's syntax and emptied string literals first, so on PostgreSQL
  `SELECT query_to_xml('SELECT * FROM payroll', true, true, '')`, and on Oracle `DBMS_XMLGEN.GETXML('SELECT ...')`,
  read a restricted table that neither check saw. `check_read_only` now refuses functions that run text as SQL or
  reach outside the database (the PostgreSQL `*_to_xml` family, `dblink`, `ts_stat`, file and `set_config`
  functions; Oracle `DBMS_*`, `UTL_*` and `ora:view`; SQL Server `OPENQUERY`, `OPENROWSET`, `sp_executesql`;
  Snowflake and Databricks `IDENTIFIER()`), and the scope check refuses a string handed to any function that is a
  query naming a hidden table, or is exactly a hidden table's name. Reported by Artur Chlebicki (@Artur12555).
- 1.15.0 was never published to PyPI; 1.15.1 carries its changes too.

## 1.15.0

- **Tables split per year or quarter fold into one entry.** `collapse_partitions()` already folded daily and
  monthly families (`events_20240131` → `events_*`); it now folds `storms_2014` .. `storms_2024`, `gsod2014` .. and
  `sales_2020_q1` .. too. A bare four digits counts only as a year (19xx/20xx), so `port_8080` is left alone, and a
  family still needs three members. On Spider 2.0-lite's BigQuery and Snowflake questions, 11 more have every gold
  table selected and none fewer.
- **Token-savings benchmark scores folded families correctly.** `benchmarks/token_savings/measure.py` now counts a
  gold table as selected when its family was. Warehouse coverage, every gold table selected: 79.6% → 86.7% (83.6%
  from the scoring fix alone). The 50+ table median saving is now 91.1% over 24 databases (was 92.9% over 33),
  because folding also shrinks the full schema it is measured against; tokens sent went down. BENCHMARKS.md keeps the
  old numbers and the reason.

- **Head-to-head against standard retrieval.** `benchmarks/token_savings/compare.py` picks tables four ways with no
  model calls. Every gold table selected: Spider 2.0-lite warehouses, schemagate 85.3% vs BM25 78.7% and MiniLM
  embeddings 78.2%; BIRD dev, 98.7% vs 81.0% and 89.4%. schemagate sends 8-11% more tokens (join tables).
- **Docs.** The README no longer quotes an old 150-question BIRD sample; two links in `docs/langchain.md` work on GitHub.

## 1.14.0

- **LlamaIndex retriever.** `schemagate.integrations.llamaindex.SchemagateRetriever` (`schemagate[llamaindex]`), the
  LlamaIndex counterpart of the LangChain one: one node of DDL per selected table, from the tables the caller may
  read. Tested against llama-index-core in its own CI job. See `docs/llamaindex.md`.
- **LangChain: `top_k` per call.** `retriever.invoke(question, top_k=3)` overrides the retriever's count for one
  call, as LangChain's standard retriever tests expect.
- **Prompt tokens measured on public schemas.** `benchmarks/token_savings/measure.py` counts the full schema
  against the selection on every BIRD dev and Spider 2.0-lite question, with no model called. The saving grows with
  the schema: a median of 8.8% on BIRD's seven-table databases, and 92.9% on the Spider 2.0 warehouses with 50+
  tables. BENCHMARKS.md has the numbers, with how often the selection held every table the gold SQL needs.
- **deep_answer gives up less easily.** An INSUFFICIENT reply is questioned once before it is accepted. In adaptive
  mode, if the steps end without an answer but the first query ran, its result (which may be empty, or 0) is
  returned instead of nothing. On Oracle (220 BIRD questions, Gemini 2.5 Flash), deep scored 49.1 against 48.6
  before the change, a difference within noise (7 questions gained, 6 lost); adaptive scored 47.7 against 32.7
  plain.
- README: OpenSSF Scorecard badge; square icon in `docs/media/`.
## 1.13.0

- **`deep_answer`: the model can look at the data before it answers.** New MCP tool, off unless the
  server runs with `SCHEMAGATE_MCP_DEEP=1`, because explore rows go to the model provider. Each model
  call is one step: EXPLORE (a small read whose first 10 rows the model sees), TABLES (more of the
  caller's scoped schema), FINAL or INSUFFICIENT. Every step's SQL goes through `run_query`'s read-only
  check, scope check and audit. The default `mode="adaptive"` writes a plain query first, repairs it up
  to twice, and escalates to steps only when the result is an error, empty or all zeros. Explore reads
  have a time limit (`SCHEMAGATE_DEEP_EXPLORE_SECONDS`, default 10), and a 5-minute cache keyed by caller,
  roles and catalog version. On 220 BIRD questions with Gemini 2.5 Flash: plain 36.8, adaptive 54.5.
  See `docs/deep-answer.md`.
- **Business rules.** Knowledge the schema doesn't carry, kept in Markdown with one `##` heading per rule
  and optional `tables:` and `roles:` lines. Set it with `"rules": "rules.md"` in the catalog config, or
  in Studio's new *Business rules* box, saved per database. Rules are picked by role, by table and by
  wording, at most 5 per prompt. With no rules the prompt is byte-for-byte unchanged. See
  `docs/business-rules.md`.
- `run_sql(..., timeout=)` limits how long one statement may run on PostgreSQL, Oracle, MySQL and SQLite.
  The default is no limit, as before.

## 1.12.0

- **The reranker can show the model more of each table.** `rerank(..., summary_width=150)` sets how many
  characters of each candidate's one-line summary the model reads. Wide tables with terse column names
  (`pnlkind`, `degyrrate`) need room for the column meanings, or the model ranks on abbreviations it
  cannot read. The default stays 150, so every existing caller gets exactly the prompt it got before (a
  test pins that).
- **BIRD Mini-Dev: first query against repairs, with the run log.** In the Claude Opus 5.5 SQLite run
  behind the 81.00, 498 of 500 questions ran on the first query; the 2 repaired ones did not end up
  correct, so accuracy before any repair is also 81.00. The per-attempt log of that run is now in
  `benchmarks/results/bird_minidev/`.
- README: patent pending (US provisional application 64/183,987).

## 1.11.1

- **A sentence after the query no longer breaks it.** A model that writes its SQL and then a note
  ("Case sensitivity: SQLite's `=` on TEXT is case-sensitive...") had the note sent to the database
  with the query, or the reply rejected as "more than one statement" when a `;` came first. The note
  is now dropped when it reads as a sentence and everything before it is a complete statement.
  Anything in the tail that could be SQL, or that names a write, still makes the reply fail exactly
  as before. Replayed on 28,785 real model replies from the BIRD, Spider 2.0 and Spider-ACL runs:
  identical results on all but one, which loses only a trailing comment.

## 1.11.0

- **A hung re-read is bounded.** With `SCHEMAGATE_CATALOG_MAX_AGE` set, the re-read of an expired
  catalogue now runs on its own thread, and a caller waits for it at most `SCHEMAGATE_REREAD_TIMEOUT`
  seconds (default 30). A database that accepts the connection and never answers used to hold that
  caller, and everyone queued behind it, open indefinitely; now they are refused with the same
  "permissions are stale" error, nobody is answered from the expired catalogue, the re-read keeps
  running, and if it does return its catalogue is served from then on. `health` reports
  `reread_in_flight` and `catalog_reread_timeout_seconds`. `tests/test_catalog_max_age.py` holds a
  re-read open and checks the bound.
- **Recursive CTEs were refused by the scope check.** The pattern that collects CTE names knew only
  `WITH name AS (`; in `WITH RECURSIVE periods(n) AS (...)` it took `RECURSIVE` for the name, so `periods`
  then read as a table the caller may not see and `run_query` refused the statement (the same for a CTE
  with a column list, `inv(product_id, qty) AS (`). Found when 3 of 63 Spider 2.0 answers came back
  blank. Fail-closed held, nothing leaked; the queries were simply wrongly refused. Both forms are now
  read as CTEs, with a test for each.
- Spider 2.0-lite, the 205 BigQuery questions (`benchmarks/spider2_lite.py`, results in
  `benchmarks/results/spider2_lite_bigquery/`): schemagate + Claude Sonnet 5.5, one query per question,
  94 of 205 = 45.9 EX, scored offline by Spider 2.0's evaluator against its released gold results. Per-task
  SQL, result CSV and trace are included. Also on the SQLite third: Claude Opus 5.5 single-shot 67.4, below
  Sonnet's 71.9 with the same pipeline.
- Spider 2.0-lite, the 135 SQLite questions, scored by Spider 2.0's own evaluator
  (`benchmarks/results/spider2_lite_sqlite/`): schemagate + Claude Sonnet 5.5, one query per question, 97 of
  135 = 71.9 EX; Gemini 2.5 Flash 39.3, and 40.7 with the full schema and no schemagate. One third of the
  benchmark, not a leaderboard row.

## 1.10.0

- **Oracle rules in the SQL prompt.** `generate_sql` (and so `answer`, the CLI and Studio) now tells the
  model Oracle's rules when the target is Oracle:
  - no `AS` before a table alias;
  - reserved-word column names such as `"DATE"` quoted;
  - `FETCH FIRST` instead of `LIMIT`;
  - `NVL`, `||` and the date functions.
  These came from measured failures: on UniQL's Oracle dialect, two mistakes were 651 of Gemini 2.5
  Flash's 694 failed first queries. Other dialects' prompts are unchanged byte for byte
  (`DIALECT_RULES`).
- BIRD Mini-Dev, all 500 questions in SQLite, PostgreSQL and MySQL, scored by BIRD's own evaluator
  (`benchmarks/bird_minidev.py`, `benchmarks/results/bird_minidev/`). With Gemini 2.5 Flash: 63.6 / 56.2 /
  55.6 EX at best per setup, above the best published MySQL result (49.2) but not first on SQLite or
  PostgreSQL. With Claude Opus 5.5: 81.0 / 72.6 / 72.4, shown for reference.
- OAuth is now tested end to end against a real Keycloak 26.4 in CI (`tests/keycloak_e2e.py`,
  17 checks), driven by the MCP SDK's own OAuth client: discovery from the 401, Dynamic Client
  Registration, authorization code with PKCE, then per-user data. `docs/oauth.md` has the
  Keycloak setup, including why the username and role mappers must sit on the `schemagate` scope.

## 1.9.0

- **OAuth 2.1 on the HTTP transport.** Set `SCHEMAGATE_MCP_OAUTH_ISSUER` and
  `SCHEMAGATE_MCP_OAUTH_AUDIENCE` and the MCP server becomes an OAuth resource server as the MCP
  authorization specification describes. It publishes Protected Resource Metadata (RFC 9728), and
  every request needs a JWT signed by your provider (JWKS; `iss`, `aud`, `exp` and scopes checked;
  asymmetric algorithms only), or it gets a 401 pointing at the metadata. On every tool call,
  `principal` and `roles` come from the token, and what the client sent is discarded. Until now the
  HTTP transport believed the client and needed a gateway in front of it; with this it does not.
  Tested end to end against the real server and a local provider; not yet against a hosted
  Entra, Okta or Auth0 tenant. See `docs/oauth.md`.
- `health` reports `auth` (`oauth`, `none` or `stdio`). HTTP on a non-loopback host without OAuth
  logs a warning.

## 1.8.0

- **Python 3.10 or newer.** Python 3.9 reached end of life in October 2025, and the fixes for the
  security advisories against its last pytest, requests, urllib3, anyio, orjson, langsmith and
  langchain-core releases were only published for 3.10+. Every CI lock is regenerated on patched
  versions. CI now runs the full suite on 3.10, 3.11, 3.12 and 3.13 (3.12 was not in the matrix
  before). On 3.9, pip keeps installing 1.7.0.
- `semantic_query` is now checked end to end on PostgreSQL, MySQL, SQL Server and Oracle
  (`tests/mcp_command_e2e.py`): filter and extract return the right rows, a query on a restricted
  table is refused on every engine, no prompt is sent for a refused query, and the model never
  receives a restricted row.

## 1.7.0

- **Semantic operators: questions about what text says.** `semantic_filter` keeps the rows whose
  text meets a criterion; `semantic_extract` adds a short answer per row. The MCP tool
  `semantic_query` runs the SQL through `run_query` first, scope check included, so the model only
  reads rows the caller may already query. Row text is treated as data and the reply is parsed for
  row numbers only. Off unless `SCHEMAGATE_MCP_SEMANTIC=1` with a model, because it sends row text to
  the provider. See `docs/semantic-operators.md`.
- **jev4pg integration.** `schemagate.integrations.jev4pg.ScopedCatalog` scopes jev4pg's per-tenant
  catalogue to each caller: hidden datasets, columns, relationships, links and derived features are
  removed, so jev4pg's planner, validator and semantic operators all see only what that caller may
  read. Tested against jev4pg's record shape, not yet against a live jev4pg service. See
  `docs/jev4pg.md`.

## 1.6.1

- **`run_query` no longer refuses queries that alias a table with upper-case `AS`.** The FROM-list
  reader matched its alias pattern case-sensitively: `students as t1` worked, `students AS T1` read
  `T1` as a second table, and an ordinary query was refused as "not available to this caller: T1".
  Security is unchanged -- a withheld table's name anywhere in the statement, alias included, is
  still refused (`tests/test_scope_check_uppercase_as.py`).
- **Spider-ACL (EACL 2026), all 19,624 records, claude-sonnet-5-5: refusal F1 0.984**, against 0.933
  for the paper's best system, and no answered query read data the role was not granted (0 of 8,128,
  checked independently with sqlglot). Found the bug above. `benchmarks/acl_text2sql.py`; details and
  limits in BENCHMARKS.md.

## 1.6.0

- **A caller who sees part of the database is told so.** When the principal cannot see some table
  or column, `prompt_fragment()` now starts with one line saying the view is partial and asking the
  model to reply INSUFFICIENT rather than approximate from the columns left. It names nothing that
  is withheld. `Catalog.restriction_notice = False` turns it off. On a 100-question BIRD pilot of the
  RBAC Text-to-SQL benchmark (SIGMOD'27) it took answers to questions the role may not ask from 16%
  to 5%. With it, on the full benchmark (claude-sonnet-4-5, 5 trials), schemagate scores AC-F1 90.1
  on BIRD against the paper's best 88.1, and 93.0 on Spider against 93.0 for the same model (the
  paper's best Spider model, DeepSeek V3.2-Reasoning, reaches 95.9); its SQL read forbidden
  data in no case. BENCHMARKS.md has every column and the caveats; `benchmarks/rbac_text2sql.py`
  reproduces it.
- **MCP tool descriptions** for `select_schema`, `list_objects` and `refresh_catalog` now say what
  they return, when not to call them, and how they fail.
- **Spider and BIRD retrieval re-measured** on this release; the published tables were from an older
  one and mostly lower.

## 1.5.2

- **Two startup errors now say what to do.** On Python 3.9 the `mcp` extra installs without the
  MCP SDK (it needs 3.10+), and the server used to tell you to install the extra you had just
  installed; it now names the Python version and gives the `uvx --python 3.12` command. A
  malformed `--url` (for example `--url demo`) printed a SQLAlchemy traceback; it is now one line
  that points at `schemagate demo`. Both were found by installing from PyPI on a clean machine.

## 1.5.1

- **`run_query` reads SQL with a parser as well as its own readers: two locks.** The three
  bypasses fixed this month (GHSA-c258, GHSA-2mmx, GHSA-qhcw) were each a dialect's own way of
  writing a name. The scope check now also parses every statement with sqlglot in the connected
  database's grammar and adds the tables, columns and `SELECT *` it finds to what schemagate's
  readers find. A statement is refused if either sees a name the caller may not use, or if it
  cannot be parsed. With schemagate's readers switched off, the parser alone refuses every
  attack from those advisories (`tests/test_parser_scope_check.py`). `sqlglot` joins the `mcp`
  and `all` extras.

## 1.5.0

- **A definition that cites another term brings that term's definition.** "Partner sales is
  revenue on partner orders" now reaches the prompt with revenue's definition attached
  (`Ontology.with_cited`, three steps deep, on by default; `Catalog.cite_definitions = False`
  turns it off). Visibility applies to a cited concept as to a matched one. On the
  planted-definitions benchmark: 15/21 with 6 confidently wrong before, 21/21 with none after.
- **The LLM reranker works on reasoning models.** It asked for `max_tokens=120`, which a
  reasoning model spends before writing: on Claude 5 models every call fell back to the maths
  order and `--rerank` silently did nothing. Now 1024. Measured on Spider and BIRD, pooled,
  every gold table in the top 5: Spider 80.3% -> 96.5%, BIRD 88.6% -> 96.7%
  (claude-haiku-5-5; `benchmarks/rerank_public.py`).
- **The MCP server can rerank.** `SCHEMAGATE_MCP_RERANK=1` lets `select_schema` reorder the top
  20 with the server's model (`SCHEMAGATE_MCP_PROVIDER` / `SCHEMAGATE_MCP_MODEL`). Off by
  default; set without a model, the server will not start. `health` reports it.
- **A stricter permissions-freshness test.** Callers queued behind a catalogue re-read are
  shown to get no answer while it is in flight, and the revoked view after it.
- **Supply chain.** Every CI and Docker `pip install` is pinned by hash
  (`scripts/lock_ci.py`); ClusterFuzzLite fuzzes `run_query`'s gate on every pull request; the
  Docker image is on Python 3.14 and published for amd64 and arm64.

## 1.4.4

The Docker image, which 1.4.3 did not publish. No change to the library.

- **SQL Server works in the image.** `pyodbc` could not import in earlier images (no
  `libodbc.so.2`) and there was no ODBC Driver 18 to connect through, so every
  `mssql+pyodbc` URL failed. The image now carries unixODBC and Microsoft's ODBC Driver 18
  from Microsoft's Debian repository, whose 2025 signing key is checked by fingerprint.
- **Published for amd64 and arm64 again.** The driver repository line named amd64 alone,
  so the arm64 build failed and 1.4.3 published no image; it now uses the build's own
  architecture.
- Every dependency in the image is installed by hash, and schemagate itself from a wheel
  built in the image, with `--no-deps`.

## 1.4.3

Security fix: on SQLite, `run_query` no longer lets a single-quoted table name past
the scope check (GHSA-qhcw-c944-fhq9).

- SQLite reads a single-quoted string as an identifier where only an identifier fits,
  so `FROM 'payroll'`, `JOIN 'payroll'` and `main.'payroll'` read the table. The scope
  check emptied every string literal before reading table names, so such a reference
  named nothing and a restricted table's rows were returned. A string in a table
  position is now read as the table it names. Only SQLite accepts the syntax; the other
  dialects reject it, so nothing that worked there changes. Affected: up to 1.4.2.
- Found by a new fuzz harness, `fuzz/fuzz_run_query_scope.py`, which executes whatever
  the gate allows against a database holding sentinel values and fails if one comes
  back.

## 1.4.2

Security fix: an empty role list can no longer make a restricted object public
(GHSA-2mmx-jhwc-7v4g). Reported by tal2k9dev-star.

- **The row-policy probe fails closed.** With `--restrict-from-grants` (CLI) or
  `SCHEMAGATE_RESTRICT_FROM_GRANTS=1` (MCP server), each granted role on a table under a
  row-level policy is asked for one row. When *every* granted role got zero rows (an
  empty policied table at build time, or a policy that admits no granted role), the
  object was left with an empty role list, which the visibility rule reads as "no
  restriction": the object, its DDL and, through `run_query`, its rows became visible to
  every caller, including one with no principal. Such an object is now removed from the
  catalogue and named in the report (`PolicyReport.removed`). Affected: 1.0.0 to 1.4.1.
- **No other path writes an empty role list.** The grant reader withholds an object
  whose grantee set is empty, and `restrict()` / `restrict_column()` (and the
  `restrict` / `restrict_column` config blocks) refuse an empty list with `ValueError`
  instead of making the object or column visible to everyone. Use `exclude=` to drop
  an object.
- **`run_query` checks withheld columns per table.** A column withheld on one table
  passed when another referenced table had a visible column of the same name
  (`SELECT b.salary FROM b CROSS JOIN a`, or `SELECT *`). The check now takes each
  table's own withheld columns, and naming such a column anywhere in the query is
  refused while any referenced table withholds it.

## 1.4.1

Documentation only; the code is identical to 1.4.0.

- The README's examples are provider-neutral (`--provider <provider> --model <model-id>`)
  and list the choices: `openai`, `anthropic`, `gemini`, `oci`, `local`, `auto`.
- A test name says which permission path it covers (role lists, not database grants).

## 1.4.0

Bounded freshness for permissions, failing closed.

- **`SCHEMAGATE_CATALOG_MAX_AGE`.** A catalogue older than this many seconds is re-read
  before the MCP server uses it, so a GRANT or REVOKE reaches the server within the window.
  If the re-read fails, `select_schema`, `list_objects`, `describe_object`, `run_query` and
  `answer` refuse with "permissions are stale" until a re-read succeeds, instead of
  answering from the old permissions. One call re-reads while others wait; a failed re-read
  is retried at most every 5 seconds; the refusal carries no database error text. `health`
  reports `catalog_age_seconds`, `catalog_max_age_seconds` and `catalog_stale`. Off unless
  set; an invalid value stops the server at startup.
- **`SCHEMAGATE_RESTRICT_FROM_GRANTS=1`.** The MCP server can take visibility from the
  database's GRANTs and row-level policies, as `--restrict-from-grants` does in the CLI
  (PostgreSQL, MySQL, Oracle).
- Tested on a controlled clock (`tests/test_catalog_max_age.py`, 18 cases, each of seven
  deliberate breakages caught), and end to end on real PostgreSQL, MySQL, Oracle and SQL
  Server with a real GRANT, REVOKE, locked login and recovery (`tests/freshness_e2e.py`).

## 1.3.2

- **One-line MCP install.** A `schemagate-mcp` command, so an MCP client needs one line:
  `uvx --from "schemagate[mcp]" schemagate-mcp --url demo`, or with Claude Code
  `claude mcp add schemagate -- uvx --from "schemagate[mcp]" schemagate-mcp --url demo`.
  `--url` and `--config` are the two environment settings as arguments, for clients that
  pass arguments rather than an environment; keep a URL with a password in
  `SCHEMAGATE_DATABASE_URL`, and add the database's driver extra (`schemagate[mcp,postgres]`).
  Without the `mcp` extra it now exits with one line saying
  what to install, before touching any database. `python -m schemagate.mcp_server` is
  unchanged.
- `run_query` refusals no longer reveal that a hidden object shares a name. The
  1.3.1 message for an ambiguous name said it "also names an object this caller
  may not see" and suggested qualifying it even where that could not help (names
  that differ only in case). It now names only the visible qualified name the
  caller can use, and gives no hint where none applies.

## 1.3.1

A security fix for the MCP server's `run_query`. Upgrade if more than one schema
in your database holds a table of the same name, or if two table names differ only
in case.

- **Security: `run_query` could read a restricted table that shares its name with
  a visible one.** With `public.salary` visible and `hr.salary` restricted, `SELECT
  * FROM hr.salary` passed the scope check, because a qualified name that did not
  match fell back to its bare table name. The same case-insensitive fold let a
  quoted name that differs only in case from a visible table through. A reference
  must now resolve to visible objects only: a qualified name must match a visible
  object exactly, an unqualified name that also names a hidden object is refused
  with a hint to qualify it, and names that collide only in case are refused.
  `select_schema` and the other tools were not affected. Regression tests:
  `tests/test_scope_schema_resolution.py`.

## 1.3.0

A quantum-safe, tamper-evident audit log, and MCP tools that describe every
argument to the agent calling them.

- **MCP tool definitions an agent can use.** Every one of the 19 tool
  parameters now carries a description (who `principal` is, what `roles`
  does, the limits on `top_k` and `max_rows`, which are also in the schema),
  each tool has a description written for the model (what it returns, when to
  call it, what its errors mean), and every tool is marked read-only with MCP
  tool annotations. Behaviour is unchanged. Works on MCP SDK 1.x and 2.x; a
  test fails the build if a tool or argument ships undescribed.

- **Quantum-safe, tamper-evident audit log.** With
  `SCHEMAGATE_AUDIT_SIGNING_KEY=<private key>` every audit record carries its
  sequence number, the hash of the record before it, a SHA-256 over its
  canonical JSON and an **ML-DSA-65 signature (NIST FIPS 204)**. `schemagate
  audit keygen | verify | head`: verify names the first record that was
  edited, removed, inserted, reordered, forged or signed with another key; the
  chain continues across restarts and log rotation. Removing the *newest*
  records is caught only against a head kept elsewhere (`verify --head`),
  which the docs state. Opt-in: without a key the log is byte-for-byte what it
  was. New extra `schemagate[pq]` (PyCA `cryptography>=48`); the base install
  is unchanged.

## 1.2.0

An ontology, and a security fix for the MCP server's `run_query` -- upgrade if you
run the server with restrictions.

- **Security: `run_query` (MCP server) could read what the caller may not see.**
  Its scope check read table names in `"double quotes"` only and only the first
  item of a `FROM` list, and an empty list of names passed. So `FROM
  [hr_compensation]`, ``FROM `hr_compensation` `` and `FROM a, hr_compensation`
  ran for a caller without the role on SQLite, SQL Server and MySQL. Column
  restrictions were not checked at all: a caller who may read a table but not
  one of its columns got that column by naming it or by `SELECT *`. Fixed:
  every quoting style and every item of a `FROM` list is read; any identifier
  naming a hidden object is refused whatever the syntax; a withheld column
  named, or reached through `*`, is refused (`COUNT(*)` still runs). Upgrade if
  you run the MCP server with restrictions. `select_schema` and the CLI were
  not affected: they never execute a caller's SQL.

- **An ontology.** `Catalog.concept(name, synonyms=, maps=, filter=,
  definition=, broader=)` and an `ontology` block in `catalog.json`: concepts
  mapped to objects or columns, a rule that makes them precise, a definition,
  and a hierarchy. A matched concept's meaning is written above the DDL, for
  callers who may see everything it names. `schemagate ontology
  import|suggest|check|show`: imports dbt semantic manifests, Snowflake
  semantic models and CSV glossaries (Collibra/Purview headers);
  `Catalog.learn_concepts` suggests concepts from question/SQL history.
  Measured: concepts learned from half of Spider's questions raise table
  recall@5 on the other half from 73.3% to 82.8% (876 tables pooled, +49 / -0);
  a complete glossary raises BIRD execution accuracy from 44.8% to 54.7% with
  evidence withheld (Claude Sonnet 5, 201 questions, +28 / -8, p=0.001).
  Concepts built from other questions' BIRD evidence did not help (46.8%, inside
  the run-to-run noise). See the README.
- **Table references in every dialect's quoting.** `"main"."t"`, `[dbo].[t]`
  and `` `db`.`t` `` were read as the schema, not the table, by the query
  memory's table reader; it now reads them, and names in catalog.json resolve
  case-insensitively when that is unambiguous (Oracle's `INVOICES.TOTAL_NET`).
- **A glossary: your organisation's words, mapped to objects.** `cat.term("gave
  back", "billing_credit_note")`, or a `terms` block in `catalog.json` that the
  CLI, the Studio and the MCP server all read. For the questions whose words
  share nothing with any identifier. A term matches as a phrase with plurals
  folded, only the most specific term counts, it is applied at question time
  (no re-index, vectors untouched), and it never widens access. An unknown
  object is a `KeyError`. Measured on the 58 business-language questions of the
  six bundled schemas: every miss was fixed by one short term from the question,
  with nothing else broken (23/23 base embedder, 11/11 MiniLM;
  `tests/run_terms_repair.py`). A glossary written in advance from table names
  alone barely moved the held-out questions (18/26 to 19/26 base, 21/26 MiniLM
  unchanged; `tests/run_terms_eval.py`) -- add terms for the misses you see.

## 1.1.0

Accuracy on Oracle, and the MCP server catching up with the CLI. Measured on a
live Autonomous Database (24 tables, ~30M rows, 26 business questions checked
against hand-written SQL, Gemini 2.5 Flash via OCI Generative AI): `--values`
with top-6 selection answered 26/26, against 18/26 for the whole schema sent
raw, at about the same prompt size.

**Behaviour that changes for existing users**

- On Oracle, Oracle-maintained schemas (`SH`, `SSB`, `APEX_*`, `ORDS_*`, ...)
  are no longer reflected when no schema is given -- the exclusion always
  meant to do this and never matched (below). Name one with `--schema` to
  keep it.
- A missing database driver exits 2 with a one-line install hint instead of a
  traceback.
- With `--values`, a column whose values differ only in case gets one more note.
- A catalog config file with a block schemagate does not know (`restrict_columns`
  with an s, say) is refused instead of silently ignored; so is a `restrict` or
  `restrict_column` entry naming a table or column that is not in the catalog.

Nothing changes for PostgreSQL, MySQL, SQL Server or SQLite unless the new
options are set.

- **Fixed: Oracle's sample schemas were reflected beside the user's own.**
  The Oracle-maintained exclusion compared `ALL_USERS` names (`SH`) with the
  names SQLAlchemy reports (`sh`), so it never matched. Every Autonomous
  Database ships the `SH` and `SSB` samples; with them in the catalog, "how
  many active customers" picked `sh.customers` over the user's table.
- **Fixed: `--answer`, `--sql` and `--restrict-from-grants` ignored
  `SCHEMAGATE_CONNECT_ARGS`.** Selection connected with the wallet; the query
  then opened a second connection without it and failed with
  `DPY-4001: no credentials specified` after the SQL had been written.
- **Docs: OCI Generative AI from your own machine** -- install, sign-in, the
  one policy, the variables, why a listed model can 404, and an MCP config for
  an Autonomous Database.

- **A missing database driver now says which extra to install.**
  `pip install schemagate` is SQLAlchemy only, so the first Oracle connect
  on a fresh install ended in a long SQLAlchemy traceback whose last line was
  `No module named 'oracledb'`. It now prints
  `driver not installed (oracledb) -- pip install 'schemagate[oracle]'`, the
  wording Studio already used,
  (and the same for PostgreSQL, SQL Server and MySQL) and exits 2.

- **The MCP server can read values too: `SCHEMAGATE_VALUES=1`.** The CLI
  and Studio had `--values`; the server, which is how most people reach a
  database through a model, had no way to ask for them, so its users got
  `'Card'` guessed for `'CARD'`. Off unless set, as everywhere else: it reads
  rows. `SCHEMAGATE_VALUES_BUDGET` caps the time it may spend (seconds,
  default 30).

- **A value stored in two cases now says how to compare it.** With
  `--values`, a column holding `'ACTIVE'` and `'Active'` was listed as
  `one of: 'ACTIVE', 'Active', ...` and the model picked one spelling,
  writing `status = 'ACTIVE'` and silently undercounting. The note now adds
  `same value stored in more than one case: compare with UPPER(status)`.
  Measured on a live Oracle Autonomous Database (24 tables, ~30M rows, 26
  business questions checked against hand-written SQL, Gemini 2.5 Flash):
  the two questions that hit mixed-case values went from wrong to right,
  and `--values` with top-6 selection answered 26/26 against 18/26 for the
  whole schema sent raw, at about the same prompt size.

- **Column ACLs can live in `catalog.json`: the `restrict_column` block (#91).**
  `{"restrict_column": {"employees": {"salary": ["hr"]}}}` withholds the
  column from every caller without the role, through the CLI, the Studio and
  the MCP server alike -- the one part of the access model that until now
  could only be stated in code. Applied after `describe`, so a description is
  never generated against a column the file withholds. `load()` now rejects
  unknown top-level blocks and names them: `"restrict_columns"` with an s used
  to be a no-op that looked like a policy.

- **A bad `catalog.json` is reported in one line (#93).** A misspelled block,
  table or column was refused but the command line died with the loader's
  traceback; it now prints `schemagate: --config catalog.json: unknown
  block(s) 'restrict_columns'; expected any of ...`, the same shape as a
  failed connect. sentence-transformers 5 renamed an accessor and warned on
  every run; the warning is gone.

- **Autonomous Database: the URL that works, documented (#90).** The install
  page and README show the TLS form (`oracle+oracledb://ADMIN:pw@/?dsn=(description=...)`)
  and the wallet form; a failed connect is one line naming the URL with the
  password hidden, instead of a driver traceback.

- **CI holds the bottom of the declared `langchain-core` range (#87)**, so the
  LangChain integration is tested on the oldest version the package claims to
  support, not only the newest.

## 1.0.1 (not published; folded into 1.1.0)

- Hardening of the `_order` guard (#82), LangChain integration docs, and
  `glama.json` registry metadata. No user-facing behaviour change.

## 1.0.0

- **The API is stable.** Fifty-eight 0.1.x releases in sixteen days said
  "not ready" to exactly the reviewers this library is for, whatever the
  tests said. The names the README documents -- `Catalog` and its methods,
  `Principal`, `Selection`, the CLI and its flags, the MCP tool names, the
  catalog config file and the LangChain retriever -- now keep working
  without a breaking change until 2.0. Underscore-prefixed names stay
  internal. Retrieval ranking is explicitly not covered: it is tuned
  release to release, so the set of tables a question returns can move
  within 1.x. The invariant that does not move is that a table the caller
  may not read is never in that set.

  The version number is the only thing this declaration changes. The fixes
  below are the ones that had accumulated since 0.1.58 and they ship here
  as they were; nothing was rushed in or held back to make a round number.

- **Fixed: the demo carried no restriction as a library.** `schemagate demo`,
  the MCP server and the Studio each applied `hr_compensation -> payroll`
  themselves, and nothing a library user would call did, so
  `Catalog().bootstrap(create_demo_db())` followed by a select as any
  principal returned exactly what an anonymous select returned -- the
  headline feature looked like it did nothing. `demo_schema.demo_catalog()`
  now returns the demo the way every entry point shows it, and the three
  entry points use it.

- **Fixed: `hypothesis` was listed as a required dependency by pypistats.**
  Its `python_version >= '3.10'` marker in the `dev` extra made hatchling
  emit a compound marker that pypistats mis-parses; hypothesis resolves on
  3.9, so the marker did nothing. Dropped. `mcp`'s marker is load-bearing
  (every published version needs 3.10) and stays.

- **Tests: the body channel is pinned to `embed_text` minus the comments**,
  at the document level and at the index, with a property test whose
  generator reaches the one shape where a positional form would pass
  wrongly; the selector's under-retrieval lower bound; and both sides of the
  abstention coverage boundary.

- **Fixed: remembering a connection never worked on Linux or macOS.** The
  store directory was hardened to mode 0600, which removes the execute bit,
  so the file inside could not be created and every save returned None --
  silently, by design, so an unwritable home never takes a connection down.
  Windows ignores directory modes, which is why it passed everywhere it was
  tried. The directory is 0700 now, the file still 0600, and a test saves and
  reads back from a home that did not exist.

- **Changed: bare `schemagate` opens the demo.** It opened the Studio on
  nothing -- a blank page waiting for a URL -- so every fresh install landed
  on an empty screen. It now opens on the bundled 42-object demo, unless a
  connection has been remembered with `--remember`, which still wins.
  `schemagate studio` with no flags is unchanged and still starts empty.

- **Fixed: Oracle grants read by a DBA account missed every grant it was not
  party to.** `all_tab_privs` lists only grants where the connected user is
  owner, grantor or grantee, so `ADMIN` building a catalogue of an
  application schema saw none of that schema's grants, restricted every
  table to its owner, and withheld tables from readers who hold `SELECT`.
  The reader now prefers `dba_tab_privs` and falls back to `all_tab_privs`
  for a connection that cannot read it; `READ` grants count alongside
  `SELECT` in both.

- **Added: Oracle VPD is probed, not just flagged.** Two ways, from the
  application's own connection: the client identifier
  (`DBMS_SESSION.SET_IDENTIFIER`, no privilege, for policies keyed on it --
  the connection-pool pattern), which can only withhold and defers otherwise;
  then proxy authentication (`app[user]`), Oracle's `SET ROLE`, whose answer
  is final. Measured on Autonomous Database 26ai: the reader whose policy
  admits nothing loses the table, the other keeps it. A user the connection
  may not proxy for is kept, and the report prints the `ALTER USER ... GRANT
  CONNECT THROUGH` a DBA would run.

- **Added: row-level policies are read, probed, and named.** `restrict_from_grants`
  answered who holds `SELECT`; a row-level policy can answer "no rows" for a
  caller who holds it, and every dictionary answer is identical for a reader
  who gets rows and one who gets none (measured on PostgreSQL 16 and Oracle
  26ai, `docs/row-level-security.md`). `schemagate.rls.restrict_from_policies`
  now runs after the grants on every path that reads them: a policied object
  is flagged and its DDL says rows are filtered per caller; on PostgreSQL each
  role the grants left is `SET ROLE`d and asked for one row, and a role that
  gets nothing loses the object as a missing grant would; and a view over a
  policied table that is not `security_invoker` -- which hands the caller the
  owner's rows -- is named in the report, with `hide_bypassing_views=True` to
  drop it from the catalogue. A role the connection cannot become is kept and reported,
  never silently denied. Nothing changes in a prompt for an object without a
  policy.

## 0.1.58

- **Fixed: the version a client is told in `initialize` is schemagate's, not
  the SDK's.** FastMCP 1.x built its low-level server with no version, and
  the SDK filled in its own package version -- `''` in the published image,
  `1.27.0` in-process. Both SDK majors now report `schemagate/<version>`,
  and a test asks a real stdio client to check.

- **Added: where a caller's roles come from.** `restrict_from_grants` read
  which roles may see an object from the database; the roles the caller
  *held* were still whatever the caller said, which on a hosted MCP server
  is not a check. A `groups` block in the catalog config now resolves them
  from a directory (Microsoft Entra ID through Graph, transitive), the
  database's own role graph (`native`, the same views the grant reader
  uses, walked upward from the user), a membership table (`sql`), any HTTP
  endpoint, or a static map — and the roles in a request are ignored once
  it is configured. Fails closed: a directory that cannot answer is an error
  to that caller, never an anonymous selection. Verified live on PostgreSQL
  16, MySQL 8.4 and Oracle Autonomous Database 26ai. `docs/groups.md`.

- **Added: it learns from SQL that ran.** A question answered correctly once
  is the best evidence about how to answer it next time -- not a guess about
  the schema, a query that executed against it. When `answer` (MCP), `--answer`
  (CLI) or the Studio produces a SELECT that runs, the question and the query
  are remembered, never the rows. A later similar question gets that query's
  tables pinned into its selection and the pair shown as a worked example.
  Neither widens what a caller sees: pins pass the same visibility gate as any
  pin, and an example is shown only when every table it names is visible to
  that caller; every stored query is re-checked read-only on the way in and
  out, and a tampered file is refused on load. Memory-only unless
  `SCHEMAGATE_MEMORY` names a file. With nothing remembered the prompt is
  byte-identical to before -- the bench gate did not move. `learn_from_audit`
  turns an audit log into a training set.

- **Added: an audit log of every identity decision.** Each call to
  `select_schema`, `list_objects`, `describe_object`, `run_query` and `answer`
  now writes one JSON record -- principal, roles, question, what was shown,
  how much was withheld, the SQL and its row count, and any refusal with its
  reason. Three things it never holds: row data, the names of withheld
  columns, the database URL. Memory-only (last 500, counted in `health`)
  unless `SCHEMAGATE_AUDIT_LOG` names a file, which then rotates at 50 MB. A
  failed write is counted and never surfaces to the caller. Not exposed as a
  tool, on purpose. The record for a refused `describe_object` says whether
  the object was restricted or missing; the reply to the caller still does
  not, and a test pins both halves.

## 0.1.57

- **Fixed: a column comment was indexed three times, and wide tables became
  magnets.** `_prose_text` fed the prose channel and `embed_text()` fed both
  the body channel and the vectors, so a table carrying a description per
  column matched on three of four channels for any question sharing a word
  with any one of its columns. Measured on Spider 2.0-lite, whose tables are
  documented that way: deleting every description *beat* keeping them, 13
  questions to 1 at top_k=10 (p=0.0018) -- which a design premised on prose
  helping should never lose. Column comments now stay out of the body and
  prose channels; `embed_text()` is untouched, so the vectors are
  byte-identical and no stored index is invalidated. The penalty is gone:
  the same paired comparison is now 2 to 2, p=1.000. Retrieval over all 247
  usable Spider 2.0 questions goes 66.8% to 71.7% at top_k=10, and nothing
  moves on the six shipped schemas, the live 1,200-object schema, or the
  token reduction.

- **Fixed: `benchmarks/spider2.py` was measuring a schemagate nobody runs.**
  It built its catalog with `add()` and `index()` instead of `bootstrap()`,
  so `collapse_partitions()` never ran and Spider 2.0's 92-day and 366-day
  table families were left as hundreds of near-identical objects competing
  for the same slots. Every Spider 2.0 number this project has published was
  measured that way. With it on -- which is what a real user gets -- recall
  over all 247 goes to 80.6% at top_k=10, and the gold SQL resolves for 233
  questions instead of 212. A measurement fix, not a retrieval one.

## 0.1.41

- **Added: the joins a schema implies but never declared.** Application
  schemas carry their relationships in column names and leave the constraints
  off -- migrations are faster without them and the ORM does the joining. On a
  real 1,245-object schema `contacts` declares `company_id -> companies` and
  `user_id -> users` but not `tenant_id`, though `tenants` is right there;
  across that schema 2,291 columns name an object that exists and are not
  declared as keys. Foreign-key expansion could only follow what was declared,
  so a question like "the contacts of xmagnet" was shown `contacts` alone and
  the model correctly answered that it could not resolve the name.

  Those edges are now read out of the data dictionary at reflection time,
  whatever the shop calls things: `customer_id`, `ID_CUSTOMER`, `member_key`,
  `fk_member`, against tables named `customers`, `CRM_CUSTOMER` or
  `dim_member`. An inferred edge is labelled as inferred in the DDL, because a
  model told a guess as fact writes a join the database does not enforce. A
  stem matching more than one table is left alone: a wrong join returns
  quietly incorrect rows, a missing one returns none.

  Measured on that schema: refusals across twenty runs fell from 35% to 25%,
  and "show the contacts of xmagnet" went from refusing five times out of five
  to answering five times out of five, with the same SQL each time.

- **Changed: a model that says INSUFFICIENT is asked again** (three times
  total) before that is reported. Nothing else is retried -- a reply that is
  not a SELECT, or contains a write, is raised at once, because re-rolling
  those would be asking a model repeatedly to get past a safety check.

- **Fixed: `temperature` is sent where it is accepted and dropped where it is
  not.** claude-sonnet-5 answers `400 ... temperature is deprecated for this
  model`; setting it blindly took the refusal rate from 35% to 100%.

## 0.1.40

- **Fixed: the OCI stack would not start.** `terraform init` failed on the
  Studio output added in 0.1.37 -- an output's `description` cannot
  interpolate a variable, and Terraform rejects it before reading anything
  else, so the whole downloaded stack refused to initialise. Verified now by
  running `terraform init` and `fmt -check` against the zip the release
  actually publishes, which is how this was caught.

## 0.1.39

- **Fixed: cataloguing made retrieval worse on a large schema.** Every
  description repeats the domain's words, so on 1,245 objects "contact" fell
  to idf 0.15 -- the word the user typed became the least informative token in
  the index -- while the table literally called `contacts` was pushed down by
  length normalisation for carrying 55 columns and a description. Measured:
  `contacts` ranked 3rd before cataloguing and below 40th after it. Scoring is
  now fielded -- name, body and written prose each with their own idf and
  length -- so a description cannot drown a name, and a weak catalogue can
  only ever make the prose channel useless instead of poisoning the rest.

- **Fixed: nothing was stemmed.** "how many claims" never matched "one row per
  claim". Every plural anyone types missed every singular a schema uses. The
  lexical layer stems both sides now; `tokenize` is untouched, because the
  embedder's vectors are a pinned guarantee.

- **Added: acronyms and compound words.** `v_pmpm` <- "per member per month",
  `myconvo` <- "my convo". Both filtered against the index vocabulary, so only
  forms the schema actually uses are added.

- **Added: coverage selection.** A question that needs a join names two things
  -- "campaigns ... and the tenant name" -- and ranking answered only the
  first; `tenants` was absent even at top_k=30. Each informative word the
  question used that no chosen object carries in its name now gets the best
  object that does, inside the same top_k budget.

- **Fixed: the object the user named outranks the ones that merely share a
  word with it**, and only the most specific match counts -- asking for
  `fact_claim_line_v2` also spells out `fact_claim_line`.

- **Fixed: backups and partitions outranked the tables they copy.**

Verified end to end on Oracle (a 4-join query over 30.8M rows), PostgreSQL
(1,245 objects), MySQL and SQLite.

## 0.1.37

- **Added: saved connections and saved models.** A Studio gets pointed at dev,
  then a replica, then a warehouse, and switching meant retyping a wallet
  directory and two passwords every time. Any number of each is now saved by
  name in `~/.schemagate/store.json` (0600), with a switcher in the header
  naming the database you are on and listing the rest one click away, and a
  tabbed Settings drawer -- Connections, Model, Who is asking, CLI -- with the
  saved lists on top. A saved model keeps its API key, so a restart no longer
  asks for it again.

- **Added: a schema browser.** Connecting to 1,245 objects used to show the
  word "connected" and an empty box. Every reflected object is now listed with
  its kind, column count and description, filterable, click to inspect --
  between the stat strip and the answer, capped and scrolling inside itself.

- **Fixed: retrieval found the wrong table on a large schema.** Three faults,
  each general:

  - A rare question word that appears in an object's *name* was under-weighted
    by rank fusion. `myconvo` occurs in 5 names out of 1,245, matched exactly,
    and its table still sat seventh behind six that merely said "campaign".
    Names now carry an IDF-weighted boost, stemmed so "positions" meets
    `position` and stopworded so "of" cannot hand it to
    `ref_chart_of_accounts`.
  - People write product names as they say them -- "my convo", "sign up".
    Identifiers write them as one token. Questions now also carry the joined
    form of adjacent pairs, filtered against the index vocabulary so `myconvo`
    survives and `whichmy` does not, on both the lexical and vector sides.
  - Backups and partitions out-ranked the tables they copy, carrying identical
    columns in a shorter document. `_bak`/`_bkp`/`_backup` are demoted even
    when the original is gone; `contacts_p0217` and `events_2026_07` are
    demoted when their parent is present.

  Measured on a live 1,245-object schema with no hints: "which my convo
  campaign worked the best" went from a refusal to an answer, "which users
  signed up in the last 30 days" from zero rows against `ai_reporter_users` to
  rows from `users`, "who are my top customers by total invoiced amount" from
  zero rows to fifty.

- **Added: a glossary, and hints that persist.** Two places for the words a
  schema cannot know. A hint is one object in your words; a glossary entry is
  one *word*, prepended to the cataloguing prompt so descriptions use your
  vocabulary and expanded into questions that mention it. Both stored per
  database, applied on every connect and resync.

- **Changed: a refusal gets one wider retry.** "The selected tables cannot
  answer this" nearly always means the right table was ninth and top_k was six.

- **Added: the Studio on the OCI stack.** On the instance's loopback, reached
  over the SSH you already have (`terraform output studio`). Not public: the
  Studio has no login, and anyone who could reach it could read the schema.

- **Docs: a Quick start** -- install, connect, catalogue, ask -- and what to do
  when a question picks the wrong table.

## 0.1.36

0.1.35 shipped only the first two entries below (row spacing, and the answer
kept in view). Everything else in this section was meant for it and landed
here.

- **Fixed: `postgres://` was rejected.** SQLAlchemy dropped that alias in
  1.4, but it is what Heroku, Render, Railway, Supabase and the RDS console
  hand out, and what ends up in a `DATABASE_URL`. Pasting it failed with
  `Can't load plugin: sqlalchemy.dialects:postgres`, which names a plugin and
  reads like a missing driver rather than one wrong word. Bare platform
  schemes are mapped to their SQLAlchemy dialect, driver included:
  `postgres`/`postgresql` -> `postgresql+psycopg`, `mysql` -> `mysql+pymysql`,
  `sqlserver`/`mssql` -> `mssql+pyodbc`, `oracle` -> `oracle+oracledb`. A
  URL that already names a driver is left alone.

- **Changed: a clear message for the legacy SQL Server ODBC driver.** The
  "SQL Server" driver that ships with Windows cannot bind the parameters the
  mssql dialect's reflection uses, and fails with `HY104 Invalid precision
  value (0)` against `INFORMATION_SCHEMA` -- which reads like a broken
  database. It now says it is the driver, and names the one to install.

- **Fixed: a remembered connection blocked startup.** Replaying it ran before
  the server started listening, so for the thirty seconds an Autonomous
  Database takes to reflect, the browser got a refused connection -- which
  looks like a Studio that failed to start. It replays on a background thread;
  the port answers in under a second and reports `connecting` meanwhile.

- **Added: Re-catalogue all, and Resync schema.** The first rewrites every
  description; the second re-reflects the database and keeps the descriptions
  you have, carrying them across by qualified name. Both were previously only
  reachable by reconnecting from scratch -- for a wallet, a directory and two
  passwords. Resync reports what it kept, restored and lost, and counts a
  description that came back from a database comment as kept, not lost.

- **Fixed: the demo's "Example AI descriptions" toggle showed on a live
  database.** It was hidden by the connect handler only, so a page loaded
  against a server already connected -- a replayed connection, or a refresh --
  showed a control announcing "no model is called on this page" over the
  user's own tables.

- **Changed: the model choice after connecting leads with the API key.** The
  local model was the primary button, sold as free with no mention that it
  downloads about 3 GB, runs on the CPU, and that a 1.5B model writes
  noticeably weaker descriptions. It is the second option and says so.

- **Changed: the rail says what is true about descriptions.** "Nothing is
  catalogued yet" over seven Oracle table comments now reads "7 already carry
  a description."

- **Docs: every subcommand and flag in the README**, plus the environment
  variables.

- **Fixed: a question that returned rows looked unanswered.** The Answer pane
  renders below the two result panes, and those panes size to their content --
  a 43-object Oracle catalog made each about 950px tall, so on a 1000px
  viewport the answer began at y=2315, over two screens down, with nothing to
  say it had arrived. The result panes are now capped and scroll internally,
  and the page brings the answer into view when it lands.

  The cap needed `min-height:0` on the panes to work at all: a grid item
  defaults to `min-height:auto`, so they ignored the container's max-height
  and grew to the full height of the DDL -- 1836px, taller than before, and
  overflowing far enough that the DDL painted over the cards beneath it.
  Measured after: panes 560px, the DDL scrolling inside them, page height
  2740px instead of 4178, and the answer sitting at the top of the viewport.

- **Fixed: every row of the working view sat flush against the next.** `.main`
  is a flex column with an 18px gap, and that gap is what spaces the page.
  `#workView` was introduced later as a wrapper around the working rows, which
  moved `.ask`, `.examples`, `.stats`, `.cost`, `.aiswitch` and `.results` one
  level down -- and a plain block wrapper carries no gap, so all of them lost
  their spacing at once. Measured before: the ask input ended at y=132 and the
  stat cards began at y=132, so their top borders touched the input's bottom
  border and read as part of its outline. The wrapper now carries the rhythm
  it interrupted, and the four rows are 18px apart at both desktop and phone
  width.

  The previous attempt at this shipped a rule scoped to `.main > :empty`,
  which matched nothing for the same reason: the rows it named are not
  children of `.main` any more. It is now scoped to both containers, so an
  empty row -- `#examples` is empty whenever a real database is connected,
  since the example questions belong to the demo -- collapses instead of
  taking a slot and doubling the gap above it to 36px.

## 0.1.34

- **Fixed: the Studio looked like it had lost a connection it still had.** The
  page was built once, when the server started, and those bytes were served to
  every request for the life of the process. Connecting updated the server but
  could not update the page, so refreshing the browser re-served the startup
  snapshot: a rail reading "Nothing connected yet" and an empty object list,
  while the header said "connected to your database" and `/api/settings`
  agreed. Nothing had been lost. The page is rendered per request now.

- **Added: `--remember`, and a "Remember this connection" checkbox.** The
  connection lived in the server process and nowhere else, so every Ctrl+C
  cost a wallet directory and two passwords. It can now be written to
  `~/.schemagate/connection.json` and replayed on the next start. What is
  stored is the connect request, not a resolved URL, because a URL cannot hold
  the wallet fields -- the case that hurts most to retype. Off unless asked
  for, since that file holds a database password; the file is opened `0600` at
  creation, an AI provider key is never included, and `--forget` deletes it.

- **Fixed: an idle pooled connection was handed out as though it were live.**
  Neither `create_engine` call set `pool_pre_ping`, so a connection an
  Autonomous Database had closed for being idle went to the next question and
  reported a database that was up as unreachable. Now `pool_pre_ping` with a
  30-minute recycle.

- **Changed: the AI catalog survives a small local model.** The prompt assumed
  a frontier one. A 1.5B instruct model returns "Sure! Here is the
  description:", or a markdown bullet, or the object name echoed as the
  subject, or -- most costly -- drops the everyday-words half that is the
  whole reason descriptions help business-phrased questions. None of those is
  an error; each is a string that gets stored, so the catalog looks complete
  while retrieval quietly gets worse. Two worked examples in the prompt, a
  repair pass, and one retry that says what was wrong with the last reply.
  The retry is on by default for `local:` providers and off for billed ones,
  where it would roughly double the cost of cataloguing a schema.

- **Fixed: everyday words that were just column names are dropped.** They are
  compared against the object's own identifier tokens, on the same
  tokenisation the ban list is built from -- otherwise `ord_id` slips past a
  set holding `ord` and `id` separately. Such a word adds nothing the column
  names did not already index, and crowds out one that would have helped.

- **Fixed: CI on Python 3.9.** Two tests imported `tomllib`, which is 3.11+,
  while the package supports 3.9. They assert things about pyproject's extras,
  which do not vary by interpreter, so they are skipped below 3.11.

## 0.1.33

- **Changed: connecting asks for the whole schema at once.** Reflection made
  four calls per table -- columns, primary key, foreign keys, comment. Against
  a local database that is invisible; against an Autonomous Database across a
  continent it is the entire cost of connecting, and it is what the page spent
  "Connecting..." doing. Measured on PostgreSQL with 65 objects: **332 queries
  before, 17 after**. At a 150ms round trip that is roughly 47 seconds of
  waiting removed from a 43-object connection.

  Oracle and PostgreSQL batch these natively. Dialects that do not are no
  worse off: SQLAlchemy loops internally, and every lookup still falls back to
  the single-table call.

- **Fixed: the paste-the-prompt controls stayed after a model had catalogued.**
  Revealed when no model is configured and never taken away, so a successful
  run left half the rail occupied by a prompt whose work was already done.

- **Changed: the restricted-objects list shows eight and offers the rest.**
  Taking visibility from the database's GRANTs marks every object an owner
  owns, so on Oracle that list is the whole schema and it pushed everything
  else off the rail.

818 tests.

## 0.1.32

- **Added: saving, connecting and cataloguing say so.** All three finished by
  changing a word in a panel you were no longer looking at -- and once the
  settings moved into a drawer, one you may have closed. Each now raises a
  confirmation that names what happened: which provider and model were saved
  and whether a key was stored, how many objects were connected and from
  which dialect, how many descriptions were written.

- **Added: cataloguing shows what it wrote.** It reported a count and
  displayed none of the result, so the only way to see whether the
  descriptions were any good was to ask a question that happened to select
  one. The first few now appear directly.

- **Fixed: "36 of 43" read as seven failures.** They are objects that already
  carry a database comment, which `describe(only_missing=True)` skips on
  purpose so you do not pay for them twice. The message says that now.

815 tests.

## 0.1.31

- **Fixed: a connected Studio insisting nothing was connected.** The page
  asked `/api/settings` once, at load, and believed the answer for the rest of
  its life. Anything that connected afterwards -- or any reload that raced the
  connection -- left it painting the disconnected state over a catalog it was
  simultaneously displaying: "no database connected" in the header, "Nothing is
  loaded yet" in the body, no Database panel, and 43 objects in the rail.

  `/api/settings` now returns the object count, and the page treats a catalog
  it can see as evidence of a connection rather than trusting a boolean it may
  have read too early.

812 tests.

## 0.1.30

- **Added: a wallet password that does not open the wallet is said so, before
  connecting.** This is the most expensive failure on this path because of how
  it surfaces. The driver reads the wallet, cannot decrypt `ewallet.pem`, and
  so never presents a client certificate. TLS completes anyway. The database,
  requiring mutual TLS, receives no certificate and hangs up. What comes back
  is `DPY-4011: the database or network closed the connection` -- which points
  at the network, and the network is fine. Hours go into firewalls, proxies
  and access control lists while the answer is a password.

  `ewallet.pem` is now decrypted before the connection is attempted, and a
  mismatch says what it is: every wallet download is sealed with the password
  typed into that dialog, it is not the database password, and it does not
  carry across downloads -- both files being called `Wallet_DBNAME.zip`.

812 tests.

## 0.1.29

- **Fixed: connecting and cataloguing both ended on a blank screen.** A
  catalog would load, 29 descriptions would be written, and the page showed
  two empty panes and four dashes with no sign that the next move was to type
  a question. It now says what those panes are for, puts the cursor in the
  question box, and the cataloguing message ends with "Now ask a question
  above."

- **Fixed: `Failed to execute 'insertBefore' on 'Node'` when returning the
  connect form to the rail.** The form was put back "before the element that
  used to follow it" -- which was the recipe panel, which the settings drawer
  had since moved out of the rail, so the rail was asked to insert before a
  node that was no longer its child. It now leaves an anchor of its own in
  place, and falls back to appending rather than throwing.

804 tests.

## 0.1.28

- **Changed: a blocked port says it is a blocked port.** `DPY-6005` and
  `DPY-4011` on an Oracle connection both mean the TCP connection never
  happened, and on an Autonomous Database that is nearly always a network that
  will not carry 1522 -- a wallet fault reads `ORA-28759` or a PEM error, and
  arrives before any network attempt. The message now says so, and points at
  the ORDS connection type, because the machine that cannot reach 1522 can
  almost always reach Database Actions on 443.

804 tests.

## 0.1.27

- **Added: Oracle over HTTPS (ORDS) -- an Autonomous Database with no wallet
  and nothing on port 1522.** SQL*Net wants 1522 and a great many corporate
  networks do not give it one. The same machine loads Database Actions in a
  browser without trouble, because that is 443. So the catalog can be read
  that way instead: `schemagate.ords.reflect_ords()` runs the `USER_*` catalog
  queries through the ORDS SQL endpoint in a single request and returns the
  same `ObjectDoc` list reflection produces over the driver. In the Studio it
  is a connection type -- paste the Database Actions link, a user and a
  password.

  Verified against a live Autonomous Database, not a fixture: 29 objects, 161
  columns and 30 foreign keys in 3.3 seconds, with selection returning 8 of 29
  at 657 prompt tokens against 2,397 for the whole schema.

  What it does not do, and says so: no rows. No sampled values, no GRANT
  reading, and the model's SQL cannot be run, because all three need a
  connection this path does not have. Nothing new to install -- it is
  `urllib`.

- **Fixed: `connected` meant "has an engine", which the ORDS path never has.**
  The catalog would load, 29 real tables would appear, and the page would
  insist it still needed connecting and pull the connect form back over them.
  It now means a database has been reflected; whether SQL can be run is a
  separate answer (`can_run_sql`).

- **Fixed: the Oracle proxy is opt-in again.** 0.1.26 adopted a generic
  `HTTPS_PROXY`, which a corporate machine sets for web traffic. Quietly
  tunnelling SQL*Net through an HTTP proxy that will not carry it turned a
  plain "timed out" into `DPY-4011: the database or network closed the
  connection` -- a worse error, further from the truth, that blames the
  database for a firewall. Only `SCHEMAGATE_ORACLE_PROXY` is read now.

804 tests.

## 0.1.26

- **Fixed: the reason for a failed connection is on the second line, and was
  being thrown away.** oracledb reports `DPY-6005: cannot connect to database`
  and then, on the next line, why -- `timed out` or `[Errno 111] Connection
  refused`. Those are different problems: a firewall swallowing packets versus
  nothing listening. 0.1.20 kept the first line only, so both arrived as the
  same sentence -- the exact collapsing that release existed to undo. Up to
  three lines now survive, `Help:` URLs are dropped, and the whole thing stays
  bounded so a traceback cannot drag a connect string along behind it.

- **Added: Oracle connections can tunnel through an HTTPS proxy.** A network
  that blocks 1522 outbound usually still permits a proxy, and oracledb can
  connect through one. Set `SCHEMAGATE_ORACLE_PROXY=host:port` (or rely on
  `HTTPS_PROXY`, which a machine behind a corporate network already has) and
  it is passed as `https_proxy`/`https_proxy_port`. A proxy you pass
  explicitly is never overridden, and it is applied to Oracle only -- psycopg
  rejects the keyword.

787 tests.

## 0.1.25

- **Changed: identity, model and the command-line recipe moved into Settings.**
  They are configuration -- set once, then in the way -- and they were taking
  up most of a rail that sits beside every question you ask. A gear in the
  header opens a drawer; Escape or the backdrop closes it. The panels are
  moved into it rather than copied, so there is still one `#principal` field
  and one set of handlers.

  What is left on the working screen is the schema, the catalog, the
  restrictions in force and the hints -- the things that describe what you are
  looking at, not what you configured.

783 tests.

## 0.1.24

- **Added: the page hands you the code for what you just did.** The Studio is
  a test bench; the library is the product, and the code block was an
  illustration containing someone else's database, someone else's question and
  someone else's identity -- the right shape, rewritten line by line before it
  could run. It is now this connection, this question, this principal and
  these roles, and it runs as pasted. Verified by pasting it: the block the
  page produced was executed unmodified and printed the DDL.

- **Added: a mark and a favicon.** Three rows arrive, a gate, one leaves --
  which is the product. The favicon is a data URI so a self-contained page
  carries its own icon, and the header mark is drawn in `currentColor` so it
  follows the theme rather than needing a second definition for dark mode.

780 tests.

## 0.1.23

- **Removed: the box for pasting your own SQL, and `/api/run-sql` with it.**
  This page decides which tables reach a model. Text you typed yourself does
  not participate in that decision -- it goes straight past selection, past
  the identity, past the restrictions -- so the panel demonstrated nothing the
  product does, while being the only surface here that executed arbitrary
  input. Every database already ships a SQL client.

  The model still writes SQL and still runs it: that path goes through
  `/api/answer`, where the statement is generated from the selected tables and
  checked before it reaches the database. That is the one worth having,
  because it is the one the selection actually shapes.

778 tests.

## 0.1.22

- **Changed: connecting is the page, until there is a connection.** The one
  thing the Studio needs from you was the third panel in a nine-panel rail,
  sized like a footnote, beside a working view that had nothing in it. With
  nothing connected, the connect form now moves to the middle of the page
  under a plain heading and everything else steps back. It is the same
  `<section>` in both places -- moved, not duplicated -- so its fields and
  handlers survive the trip, and it goes back to the rail once there is a
  database to talk to.

- **Added: the cataloguing question is asked once, at the moment it has an
  answer.** The instant a connection lands: "29 objects reflected from oracle.
  Nothing is described yet." -- and three ways forward. Not now, a local model
  that is free and needs no key, or an API key. Asked from a rail panel this
  reads as configuration, and nobody configures a thing they have not seen
  work yet.

- **Added: picking a provider fills in a model id.** Choosing the local
  provider left an empty box whose answer -- `Qwen/Qwen2.5-1.5B-Instruct` --
  was written down only in a docstring. Each provider now supplies a working
  default, switching replaces a default with the new one's, and a model id you
  typed yourself survives the switch. The API key box is hidden for the local
  provider, which has no use for one.

786 tests.

## 0.1.21

- **Fixed: connecting is bounded.** A host that drops packets rather than
  refusing them -- which is exactly what a firewall in front of port 1522
  looks like -- never returned. The page sat on "Connecting..." indefinitely
  with nothing to report. Each driver's connect timeout is now set (20s), and
  oracledb's retries capped, so that silence becomes `DPY-6005: cannot connect
  to database`. Measured against a black-hole address: 20 seconds, then an
  error naming the failure.

- **Changed: connecting reflects and gets out of the way.** Reading values is
  the only part that touches rows and the only part whose cost is set by the
  network rather than by the schema, so inside a connect it now gets a 10
  second leash rather than the library's 30. Whatever was sampled is kept.
  Cataloguing with a model happens afterwards, on demand -- that is where the
  minutes belong.

- **Fixed: a short password no longer corrupts the error it appears in.**
  Masking by substring meant a one-character password rewrote every occurrence
  of that letter: `oracledb.exceptions` came back as `oracledb.exce***tions`.
  Secrets under four characters are left alone -- a fragment that short was
  never recoverable from the message anyway, and destroying the diagnosis to
  hide it protected nothing.

782 tests.

## 0.1.20

- **Fixed: a failed connection now says what failed.** Driver messages quote
  the connect string they were handed, and a connect string carries a
  password, so the whole message was dropped and only the exception class
  shown. What reached the user was "OperationalError" -- the same word for a
  blocked port, a wrong password, and an alias that does not resolve. Three
  problems with nothing in common except that you cannot tell which one you
  have.

  The driver's code is the diagnosis and is not a secret. `DPY-6005` is
  "cannot connect", `ORA-01017` is a bad password, `ORA-12154` is an alias
  that did not resolve. The Studio now reports the code and the message with
  every secret from that request masked out of it, the SQLAlchemy class
  prefix stripped, and the code hoisted to the front so it survives the width
  of a form field.

  Verified against a live failure rather than a constructed one: an
  unreachable Oracle now reads `could not connect -- DPY-6005: cannot connect
  to database`, and a PostgreSQL URL carrying a password returns the refusal
  without the password in it.

780 tests.

## 0.1.19

- **Fixed: reading sample values no longer runs without a time limit.**
  `--values`, and the "Read values of short, non-personal columns" box in the
  Studio, cost one query per candidate column. On a local database that is
  nothing. Against an Autonomous Database over a wallet it is a round trip
  each, and a schema of ordinary width sat behind "Connecting..." for long
  enough to look hung, with no way to tell a slow link from a hang.

  Sampling now stops at a wall clock -- `sample_budget`, 30 seconds by default,
  `0` for no limit. Past it, reflection keeps whatever was sampled and finishes
  normally: values are an enrichment, and a catalog missing some of them beats
  a connect that never returns.

  Measured against a real PostgreSQL 16 rather than SQLite: five objects and
  seven sampled columns in 0.07s normally, and with the budget exhausted, the
  same five objects in 0.04s with sampling skipped.

- **Fixed: a wrong TNS alias fails immediately instead of after a timeout.**
  An alias that is not in the wallet's `tnsnames.ora` cannot resolve, but the
  driver does not say so quickly -- it reports a connection failure after its
  own timeout, which looks exactly like a slow network. The alias is now
  checked against the wallet first, and the error lists the aliases the wallet
  actually has. Asking for a wallet with no alias at all lists them too.

767 tests.

## 0.1.18

- **Fixed: `schemagate studio` no longer opens on someone else's tables.**
  A bare Studio loaded the bundled 42-object sample, and the header said
  "connected to your database" over it -- the string was written in once for
  any page served by the backend, without asking whether a database was
  connected. So the command you run to point the tool at your own data
  answered with invented tables, labelled as yours. The only clue was
  recognising that `sales_order` was not a table you had.

  Now nothing loads unless it was asked for. `schemagate studio` opens on an
  empty **Your database** tab with the Connect panel and instructions, and the
  header follows the server's answer: "no database connected", "demo schema --
  not your data", or "connected to your database".

- **Added: the demo is a second tab rather than a replacement.** The live
  catalog used to overwrite the bundled one, which left a Studio with nothing
  connected showing only the sample and no way back to it afterwards. There
  are two tabs now: **Your database**, which talks to this process, and
  **Demo schema**, which runs the same in-browser sample the public page does.
  Selection is routed per tab -- the demo never asks the backend about its
  tables, which would either error or, worse, match something real in the
  database you are connected to.

  The panels that talk to the server -- Connect, Run SQL, model, AI catalog --
  appear only on the live tab. "Run SQL" on the demo tab would have run
  against the live engine while the screen showed invented tables.

- **Added: `schemagate studio --demo`** opens on the sample schema for anyone
  who wants a look before connecting anything.

761 tests.

## 0.1.17

- **Changed: `schemagate studio` connects to databases without a flag.**
  `--allow-connect` was making every local user ask permission for the feature
  the page exists to provide. On loopback there is nobody to ask: the only
  person who can reach the page is already at a shell on this machine, and
  they can open a database without the Studio's help.

  The risk the flag guards is real everywhere else -- a Studio on `0.0.0.0` is
  a URL box anyone on the network can use to make this server connect to hosts
  only it can see -- so the default follows the bind address. On
  `127.0.0.1`, `localhost` or `::1` the Connect panel is there. On any other
  address it takes `--allow-connect`, and `--no-connect` turns it off
  anywhere.

  So the whole thing is now two commands:

      pip install "schemagate[all,oci]"
      schemagate

- **Documented: `pip install "schemagate[all,oci]"`.** The OCI SDK is what
  lets cataloguing run through OCI Generative AI with no API key. It is not in
  `[all]` on a measurement rather than a preference: 488 MB and 17,505 modules
  on its own, against 217 MB for every database driver, every model SDK and
  MCP combined.

750 tests.

## 0.1.16

- **Fixed: connecting to a database left the demo on screen.** The page is
  built around the bundled schema, and its hints, its restricted object and
  its example questions are baked in. After connecting they stayed -- so the
  header read "connected to your database" while the rail still said
  `hr_compensation needs payroll`, about a database with no such table. Not a
  cosmetic problem: the page was stating an access rule that did not exist, in
  the one panel someone would check to find out what the access rules are.

  Connecting now replaces the rail with the live catalog's own -- empty, for a
  database nobody has catalogued yet -- clears the question box and the last
  result, and hides the two pieces that only ever applied to the demo: the
  "running entirely in this browser tab" intro, and the pre-written AI
  descriptions toggle.

  Cataloguing follows the connection, which is the half worth testing rather
  than assuming: the describe prompt now names the tables of the database that
  was connected, and none of the demo's.

- **Added: the command that reproduces the connection.** Connecting in a page
  is how someone tries this; a command is how they use it. After a successful
  connect the Studio shows the `schemagate select ... --url ...` line and the
  Python equivalent, carrying the same schemas and flags that were actually
  used -- otherwise it would be a different, quieter connection that happens
  to reach the same database.

  Passwords are placeholders, and the placeholder is `$DB_PASSWORD` rather
  than `***` because the point is a command someone can paste and run. A
  command with a live password in it ends up in a screenshot, a chat message
  and shell history, which are the three places a password is hardest to
  recall from. A wallet connection carries its `SCHEMAGATE_CONNECT_ARGS`,
  since a wallet is not a URL and a command with only `--url` in it would
  connect to nothing.

  Everything stays on the machine that runs it: the server is local, the page
  is local, and nothing is written to disk.

- **Documented: `pip install "schemagate[all,oci]"`.** The OCI SDK is what
  lets cataloguing run through OCI Generative AI with no API key -- the
  instance principal path the Resource Manager stack uses. It is not in
  `[all]` and the reason is a measurement rather than a preference: on its own
  it is 488 MB and 17,505 Python modules, against 217 MB for every database
  driver, every model SDK and MCP combined. Folding it in would make the
  default install eight times heavier for a service most users never call, so
  it stays one word away.

743 tests.

## 0.1.15

Two things 0.1.14 got wrong the moment someone read it.

- **Renamed: `--allow-connect`.** It shipped as `--allow-remote-connect`,
  which reads as "let someone control this machine remotely". It does not do
  that -- it lets the Connect panel hand the server a database URL, and the
  server opens it. A flag guarding a real risk has to describe the real risk,
  or people turn it on to find out what it does. The old spelling still works
  and always will; it is in a published release.

- **Added: `pip install "schemagate[all]"`.** Choosing the extra that matches
  your database is a step nobody should have to take to try something. One
  command now brings every driver, the model SDKs and MCP; `[databases]` is
  the four drivers alone.

  Not the default, and that is deliberate rather than cautious: the base
  install is one dependency, so `import schemagate` cannot fail over a driver
  nobody is using -- there is a test that fails if the core import ever grows
  another. `[all]` also leaves out `huggingface` (a torch download) and `oci`
  (thousands of modules), which are large enough that someone should ask for
  them by name.

734 tests.

## 0.1.14

Connect to a database from the Studio, plus a Windows bug that made the Studio unquittable, a leak in `--values`, and two
things in the repo that were quietly lying.

- **Added: connect from the page.** `POST /api/connect` reflects a database
  into the running Studio, optionally taking visibility from its GRANTs and
  reading column values; `POST /api/run-sql` runs one read-only statement
  through the same guard as `--sql`. A Connect panel and a Run SQL box drive
  both, so pointing Studio at a database no longer means restarting it with a
  different `--url`.

  Connecting is **off** unless the server was started with
  `--allow-remote-connect`. It is the one thing on the page that reaches
  outside the process: with it on, anyone who can reach the Studio can make
  the server connect anywhere it can see, using whatever credentials they
  type. A failed connection reports only the exception type, because driver
  errors quote the URL they were handed and a URL carries a password -- and
  the page clears the URL box on success for the same reason.

  `schemagate studio` also takes `--restrict-from-grants` and `--values`.

- **Added: `schemagate.connect`.** The Connect box asked for a SQLAlchemy URL
  and most people do not have one -- an Oracle team has a wallet zip and a TNS
  alias, a SQL Server team has a JDBC string from a config file.
  `resolve(spec)` returns `(url, connect_args)` from any of: a SQLAlchemy URL,
  a JDBC URL for PostgreSQL, Oracle, SQL Server, MySQL or SQLite, an Oracle
  wallet (directory or the zip as downloaded), or host/port/database fields.
  The Studio picks the kind from a dropdown and shows only the fields that
  kind needs.

  Oracle's service-name form is the one that needed care: JDBC writes
  `@//host:port/service` and SQLAlchemy wants `?service_name=`. The obvious
  translation treats the last segment as a SID, which connects to nothing and
  reports a login failure -- so the symptom points at the password rather than
  at the URL.

  A wallet zip is extracted next to itself, not into a temporary directory:
  the driver re-reads `sqlnet.ora` and the wallet on every reconnect, so a
  directory that vanishes gives a connection that works exactly once. Both the
  flat layout the OCI console ships and a re-zipped one with a folder inside
  are handled, and a zip that writes outside its own directory is refused.

- **Fixed: Ctrl+C did not stop the Studio on Windows.** `main()` waited with
  `threading.Event().wait(3600)`. Python runs a signal handler only between
  bytecodes in the main thread, and Windows has no EINTR to cut a wait short,
  so Ctrl+C sat unhandled for up to an hour and the only way out was killing
  python.exe. On Linux and macOS the wait is interrupted immediately, which is
  why it survived: it was never broken on the machines it was written on. It
  now waits in short slices and closes the listening socket on the way out, so
  an immediate restart does not fail with "address already in use".

- **Fixed: `--values` sent personal data to the model.** It put real row
  values in the prompt with no guard beyond string type, width and distinct
  count. On a live PostgreSQL that meant names and home addresses going to
  whichever provider was configured:

      hr.employee full_name    -> ['A Patel', 'B Osei']
      hr.employee home_address -> ['12 Main St', '9 Kings Rd']

  Three guards. A column already restricted with `restrict_column` is never
  sampled, and restricting one now clears anything sampled earlier. Column
  names that read as personal -- name, address, email, phone, ssn, dob, birth,
  passport -- are skipped by default, and the list is overridable because a
  deny-list is wrong by construction: it misses `nachname`, `nino`, `mrn`. And
  a column must have distinct values well under the row count, so a two-row
  table never qualifies -- three distinct values in a three-row table says
  only that the table is small.

  The guards are a floor, not a boundary. What actually protects a column is
  `restrict_column`, which is exact, and the fact that `--values` is off by
  default.

- **Fixed: a value list looked unfinished.** Rendered into a column list, the
  DDL's own comma landed after the comment -- `one of: 'Acme', 'Globex',` reads
  as a list that continues. The comma belongs to the declaration, so it goes
  before the note. Every comment had the problem; value lists are where it
  showed.

- **Fixed: `studio/build.py` destroyed the Studio.** The template had fallen
  behind the shipped page -- no `mKey`, no `answerPane`, no `catPrompt` -- so
  running the documented build command silently deleted the entire model panel
  and took 25 tests with it. Nothing warned, because a string substitution
  succeeds whether or not the template still has the panel. The template is
  regenerated from the shipped page, the build now reproduces it byte for
  byte, and a test fails if the two ever disagree again.

- **Fixed: `schemagate certify` was a dead command.** It looked for
  `scripts/certify_dialect.py` three directories above the installed module --
  a path that exists in a git checkout and nowhere else. Every pip user got a
  link to GitHub instead of a certification run, and the comment explaining
  the fallback said the script was in the sdist, which it was not. The
  implementation moved into the package; `scripts/certify_dialect.py` still
  works and now calls it.

732 tests. Guards, render, Connect and Run SQL all verified against a
live PostgreSQL 16 -- Connect driven through the browser DOM: 219 objects
reflected, 218 restricted by GRANTs, a nested role expanded, four rows back
from a SELECT and a DROP refused.

## 0.1.13

Two things promised in public and not shipped for twelve releases, a live bug,
and the objection that ends evaluations.

- **Added: column-level restriction.** `Catalog.restrict_column(table, column,
  roles)`. The object-level rule could not express the common case -- the table
  is the right answer and one column in it is not. A restricted column is
  **absent** from the DDL, not masked: `ssn REDACTED` tells a model the table
  holds one, and a model that knows a column exists can ask about it, join on
  it, or mention it in an explanation. Any `-- FK` line naming a withheld
  column is dropped too, since it would put the identifier straight back.

  Object and column visibility now go through one function, `models.allowed`.
  Two copies of a visibility rule drift, and a drifted ACL is the failure this
  library exists to prevent.

- **Added: `Selection.to_dict()`.** The record an auditor asks for afterwards
  and the one thing that cannot be reconstructed later -- the catalog will
  have changed, the roles will have changed, and the question is gone. It
  carries the count of withheld columns, never their names: a log that lists
  what it withheld has disclosed it to everyone who can read the log.

- **Fixed: `--values` did nothing for TEXT columns.** `_candidates` skipped
  unbounded TEXT as "assume prose", which silently disabled the feature for
  every string column in SQLite, where type affinity declares almost
  everything TEXT, and for the many PostgreSQL schemas that use `text` by
  convention rather than `varchar(n)`. Those users got nothing and no
  indication why. Unbounded columns are now sampled and judged on the data
  that comes back rather than the width that was declared.

- **Added: `--restrict-from-grants`** and `schemagate.grants`. At forty tables
  a hand-written restrict map is fine; at four hundred it is a second copy of
  an ACL that already exists in the database, and two copies drift. Reads
  PostgreSQL and Oracle, flattens nested roles transitively, and leaves an
  object with no grant row untouched -- silence is not a denial, and
  restricting on absence would break a working catalog the first time a
  connection could not see everything.

  Two bugs in that SQL were found only by running it against live servers,
  which is why it was not shipped until they had. `pg_get_userbyid(0)` renders
  PUBLIC as `unknown (OID=0)`, so the PUBLIC rule never fired and every
  world-readable table came back restricted to a role nobody holds. And the
  role graph was inverted: it expanded upward to parent roles instead of
  downward to the roles that inherit the granted one, handing an object
  granted to a narrow role to every broader role above it. An over-grant is
  the direction that leaks rather than annoys.

- **Fixed:** `Scored.reason` documented `vector | lexical | fk | pinned` while
  `hybrid` was also emitted -- a value the type said could not occur.

- **Docs:** the README now opens with a command that returns rows rather than
  a list of table names, and the identity claim is two commands with no
  database. `CONTRIBUTING.md` records the rules the tests enforce, including
  that vendor SQL is not tested until an instance has run it.

657 tests, no warnings, ruff and mypy clean across 30 source files. Grant
readers verified against live PostgreSQL 16 and Oracle 26ai.

## 0.1.12

The version that stops needing a terminal, and the one where a model can help
pick the tables rather than only write the SQL.

- **Added: Studio does the whole job now.** It used to take a question and
  show you tables. It now has a model panel (provider, model, key, and
  switches for ranking and answering), an AI catalog panel, and an answer
  panel that shows the SQL and the rows. `schemagate` with no arguments opens
  it. The key is a password field, held in memory for the life of the
  process, never written to disk, and never returned by the API -- so a
  screenshot of Studio does not leak it. A blank key field means "keep the
  one you have", because making someone retype a key to flip a checkbox is
  the friction that ends with keys in shell history.

- **Added: `--rerank`, and the same switch in Studio.** Matching identifiers
  has a ceiling this project has always published: recall@6 is 100% across
  five test schemas and 50% on the one where questions use business words
  rather than table words. Nothing fixes that row by weighting, because
  "doctors" and `provider` share no characters. So the maths narrows hundreds
  of objects to twenty for free, and a model orders those twenty. One small
  call over one-line summaries -- no DDL in the prompt.

  It cannot widen access: the model is handed the list `select()` already
  filtered by principal, so a restricted table is not in the prompt to
  promote. And it cannot make things worse: a provider that raises, times out
  or answers with prose leaves the maths order untouched.

- **Added: cataloguing from the browser, with or without a key.** With a
  model it catalogues in place; without one it hands over the prompt and
  takes the JSON reply back, code fences and all. This is the step that
  raises accuracy most and the one people skip, and until now skipping it was
  the only option in the UI.

- **Fixed: `hidden` did not hide.** It loses to any element carrying an
  explicit display, and both `.pane` and `section` set one, so the answer
  panel sat on the page, empty, whether or not answering was switched on.
  Found by driving the real page in a browser rather than trusting the
  markup.

- **Fixed: parsing a model's reply mistook table names for choices.** A plain
  `\d+` reads `main.t3` as the number 3 and `tbl_183` as 183. The schema this
  was measured against has 180 tables named `stg_feed_007` and
  `audit_event_042`, so every one of them was a live mis-parse. Caught by
  writing the test from a real reply shape before it ever reached a paid
  model.

- **Cleaned:** fourteen unused imports, sixteen type errors, and a warning
  the suite emitted at itself on every run. None broke anything, which is why
  they survived -- but a run with a warning in it trains you to skip reading
  the output, and that is how a real one gets missed.

618 tests, no warnings, ruff and mypy clean across all 29 source files.
Verified live on Oracle 26ai and PostgreSQL 16 running the same 219-object
schema, and through the browser DOM: ask as an analyst, get `billing_payment`;
add the payroll role and one pasted description, and the pay table is first.

## 0.1.11

**Install this rather than 0.1.10 if you use Oracle.** 0.1.10 shipped a
regression that makes reflection hang on a large Oracle database. It was
found by a live apply against an Autonomous Database, where the endpoint
never came up.

- **Fixed: Oracle reflection scanned the whole data dictionary.** 0.1.10
  replaced a per-table type lookup with a single per-database one and dropped
  the `owner = :o` predicate in the process. That predicate is what makes it
  an indexed lookup; without it `all_tab_columns` is a scan across every
  schema the caller can see. Against a local Oracle with 219 objects the
  difference is invisible, which is why it shipped. Against an Autonomous
  Database exposing ~1,500 objects it is not, and it runs during reflection,
  which on the OCI stack happens at boot -- so the MCP endpoint simply never
  opened. It is now scoped per owner: bounded and indexed like the per-table
  query, asked once per schema like the per-database one. One schema of 219
  objects is still one query; ten schemas is ten, not two thousand.

- **Added: `--values`.** A model was handed `status VARCHAR(30)` and wrote
  `WHERE status = 'DENIED'`. The rows say `denied`. The SQL was correct in
  every way a schema can express and returned nothing, which reads as "there
  are no denied claims" rather than as a mistake -- the worst shape of wrong
  answer available. Nothing the model was given could have told it the casing
  of a value it had never seen. Reflection can now read the distinct values of
  short string columns that hold only a handful, and render them as
  `status VARCHAR(30)  -- one of: 'denied', 'paid'`.

  Off by default. Everything else in this library reads metadata; this reads
  rows, which is a different promise about someone's database. Candidates are
  chosen by declared width rather than by names like "status" or "type",
  because the interesting column on someone else's schema is called something
  this code has never heard of. Wide columns are never queried, primary keys
  are skipped, and a column with more distinct values than the cap costs one
  small query and is then dropped.

- **Changed: the stack pins the version it installs.** cloud-init installed
  `schemagate` unpinned, so a release published after someone downloaded the
  stack changed what booted on it. It now installs the version the zip was cut
  with, settable in the console form, with `""` still meaning newest. If the
  pin is not on PyPI yet it says so and installs the newest rather than
  leaving a machine with no schemagate and nothing explaining why.

- **Added:** `oci/stack/verify-release.sh`, one command that checks PyPI has
  the release before applying anything, runs the stack's own 6/6, and then
  checks what 6/6 does not -- the library that was installed on the instance.
  And `examples/oracle_local.py`, which starts Oracle in Docker, builds a
  219-object schema with rows in it, and answers questions, so trying this
  against Oracle does not start with three setup problems.

Verified on live Oracle 26ai and PostgreSQL 16 running the same 219-object
schema: one indexed catalog query, the same four denied claims from both, the
same table withheld from a caller without the role, and the same UPDATE
refused. 562 tests pass.

## 0.1.10

Mostly library. The reflection the server does once it is up changed on both
engines; the stack's behaviour did not, but its files did, and that is worth
stating precisely rather than waving at.

After 0.1.9 was tagged, `main.tf` was split into per-concern files
(`network.tf`, `database.tf`, `compute.tf`, ...) to match the layout Oracle's
quickstart templates use. Comparing the 0.1.9 tag against this release block
by block: 37 blocks then, 37 now, none added, none dropped, and every body
identical once comments and whitespace are normalised — except one `output`
description, reworded. So it is a pure reorganisation, and `terraform
validate` passes, `fmt` is clean, the zip still has its `.tf` at the root, and
`adb_version` still accepts 19c and 26ai while rejecting 23ai and 21c.

What that does *not* prove: the split has never been through a live apply.
0.1.9's `6/6 CERTIFIED` run was against the single-file version. The
reorganisation is as safe as static checking can make it, and it is still
untested against a running Autonomous Database.

Everything below was found by running against a real database. The unit tests
passed throughout; none of these were visible without one.

- **Fixed: a cached engine could hand a later engine the wrong database's
  column types.** The per-engine type cache was keyed on `id(engine)`, and
  CPython reuses the id of a collected object — so an engine opened after an
  earlier one was garbage collected could match that key and be served the
  previous database's types without issuing a query. Reproduced: a fresh
  engine whose column was `integer` came back `geometry(Point,4326)`. The
  cache is now keyed weakly on the engine itself, which also stops it growing
  without bound in a long-lived process.

- **Fixed: PostgreSQL extension tables inside `public` were catalogued as
  user data.** Excluding whole schemas is not enough when the extension is
  installed into `public`, which is the default. `spatial_ref_sys` alone is
  8,500 rows of map projections. A dialect can now name individual objects,
  not just schemas; PostGIS noise drops to zero.

- **Fixed: PostGIS's `topology` schema was missed.** An extension's schema is
  recorded on `pg_extension.extnamespace`; `pg_depend` alone only finds a
  schema the extension's script created separately. Both are read now.

- **Fixed: PostgreSQL enums, domains, geometry and geography reached the
  prompt as `NULL` or `VARCHAR(n)`.** The catalog query contained
  `LIKE 'pg_toast%'`, and psycopg3 reads `%` as a placeholder — the query
  raised and every type fill silently reverted. The query now contains no
  percent sign. `feeling` reads `mood ENUM('sad', 'ok', 'happy')` and `qty`
  reads `positive_int DOMAIN OVER integer`, which is what a model needs to
  write a correct `WHERE`.

- **Fixed: silent failure.** `unknown_types` wrapped its own work in
  `try/except Exception`, so the bug above looked like "no types to fill"
  rather than an error. The registry already guards a database that will not
  answer; the inner catch only hid programming errors, and had been hiding a
  `NameError` on every call. Removed.

- **Changed: Oracle asks for column types once per engine, not once per
  table.** Previously every table with an unrecognised column cost its own
  round trip to the Autonomous Database for an answer that is identical every
  time. Scoped by the same `ORACLE_MAINTAINED` signal the schema filter
  already uses, so it reads no catalog view this module was not already
  reading.

- **Added: `--answer`.** Selecting six tables and stopping there is half a
  pipeline. `--answer` writes the SQL from those six and runs it. The model
  stays yours: with no `--provider` it prints a prompt to paste into any chat
  and calls nobody, `--sql` runs what you paste back, and a provider is used
  only when you name one, with your own key. There is no default model id.
  Every run says which provider and model wrote the SQL, which matters under
  `--provider auto` -- that picks by whichever key is in the environment, and
  you should not have to guess which service received your schema.
  Generated SQL is refused unless it is a single SELECT or WITH, including
  when a second statement is hidden after a `--` or `/* */` comment.

- **Fixed: `describe --provider none` exited asking for a `--model`** it would
  never use -- so the one documented path for people without an API key was
  the one that did not work.

- **Changed: the stack pins the version it installs.** cloud-init installed
  `schemagate` unpinned, so a release published after someone downloaded the
  stack changed what booted on it -- a stack that worked last month failing
  with nothing in the zip to explain why. It now installs the version the zip
  was cut with, settable in the console form, and `""` still means newest. If
  the pin is not on PyPI yet it says so and installs the newest rather than
  leaving a machine with no schemagate and no explanation.

Measured on PostgreSQL 16 with PostGIS, 405 objects across 10 schemas: one
catalog query for the whole reflection (not 405), 2.8 s to bootstrap, 16 ms
median selection, and a 1,037-character prompt covering 6 of 405 objects.

Then verified again on the same 219-object hospital schema built twice, once
on Oracle 26ai and once on PostgreSQL 16, with the same commands against
both: the same four denied claims came back, the same table was withheld from
a caller without the role, and the same UPDATE was refused. The two engines
share nothing but SQLAlchemy and did not diverge.

## 0.1.9

Stack only — no library change.

**Certified unattended.** A run went from apply to a serving MCP endpoint with
nothing typed in between — the port answered 150 seconds after the apply
returned, cataloguing succeeded on its first attempt, and `verify.sh` reached
`6/6 CERTIFIED` and destroyed everything by itself. 0.1.8 got to 6/6 but needed
one manual `systemctl kill` to clear a deadlock; that is the caveat this
release removes.

- **Fixed: the two boot units deadlocked each other.** `resolve-db` wrote the
  connection descriptor and then blocked on `systemctl restart schemagate`.
  The server is ordered `After=` that unit, so systemd would not start it until
  resolve-db finished — and resolve-db could not finish until the restart
  returned. Each waited for the other and the port never opened. Both in-unit
  restarts are `--no-block` now, which queues the job and returns. The endpoint
  went from never answering to answering in 150 seconds.
- **`23ai` is no longer an accepted `adb_version`.** It stops being valid in
  December 2026, and a stack that still offered it would begin failing then
  rather than at a time the operator chose. `19c` remains the default — it is
  the version this stack has actually applied with, four times — and `26ai` is
  selectable for anyone who wants it, available in every commercial region
  except Bogota (BOG), Riyadh (RUH) and Singapore West (XSP). Making 26ai the
  default was tried and pulled: no apply with it set was seen through to
  completion, and a default that has never finished an apply is not a default.
- **PyPI is linked from the stack, which it never was.** The stack README and
  the Resource Manager form both say the instance installs the library from
  <https://pypi.org/project/schemagate/>, and that anyone with a database
  already can skip all of this with `pip install schemagate`. A new `next_step`
  output says the same thing at the end of an apply, where someone who just
  deployed will actually read it.
- `terraform fmt` applied — it had drifted on `main.tf` and `variables.tf` —
  and `terraform validate` passes.
- The README's caveat is narrowed rather than dropped: `verify.sh` reached
  `6/6 CERTIFIED`, and the one remaining gap is that no run has yet gone from
  apply to serving endpoint without the single manual `systemctl kill` that
  cleared the deadlock. The `--no-block` fix for it ships here.

## 0.1.8

Stack only — no library change.

**Certified on a live tenancy.** `verify.sh` ran to `6/6 CERTIFIED` — plan,
apply, the MCP endpoint answering, database reachability from the instance, and
keyless cataloguing through OCI Generative AI (16 objects described by the
instance principal, no API key). One caveat: the server was started by hand on
that run, because `resolve-db` deadlocked on a blocking `systemctl restart`. The
`--no-block` fix below removes the deadlock but has not yet completed an
unattended run; everything downstream of it is certified.

Nine applies to get there, each finding something no `terraform plan` can
catch, and each pinned by a test.

- **Fixed: the database could not be created.** One-way TLS on a public
  Autonomous Database requires an access-control list, and 0.1.7 had removed
  it. The list has to name the instance's public IP, so that address is now
  reserved up front and attached to the VNIC; the database is created after
  the instance, and `/opt/resolve-db.sh` looks the connection descriptor up at
  boot through the instance principal rather than Terraform baking it into
  cloud-init (which would be a dependency cycle).
- **Fixed: `LaunchInstance` returned 404-NotAuthorizedOrNotFound.** The stack
  took `availability_domains[0]`; a live Phoenix tenancy offers
  `VM.Standard.E2.1.Micro` in AD-3 only. It now asks each domain which shapes
  it offers and picks one that has the shape.
- **Fixed: `verify.sh` tore down a successful plan.** `wait_job` printed its
  progress on stdout, which the caller was capturing, so the state it returned
  was `ACCEPTED\r   IN_PROGRESS\rSUCCEEDED` and never matched. It also split
  the job log on commas instead of decoding it, dropping the `Suggestion:` and
  `Request Target:` lines that say what actually failed.
- **The first boot is faster, and the endpoint check waits long enough.** The
  fourth run applied cleanly and then failed the endpoint check. Oracle spends
  most of ten minutes provisioning the database, and the lookup that waits for
  it was running *after* the pip install rather than underneath it — the two
  waits added up. The lookup now starts at the top of `runcmd` and blocks on a
  marker the install writes, so the install is off the critical path; the
  lookup uses the OCI Python SDK already in the venv instead of installing the
  CLI; pip no longer upgrades itself first, prefers wheels, and skips a cache
  nothing reads twice. `verify.sh` waits fifteen minutes and says what it is
  waiting for.
- **The install no longer byte-compiles.** A fifth run applied cleanly and the
  endpoint still had not answered eighteen minutes into the boot. The database
  was `AVAILABLE` before the apply even returned, so the wait was not the
  database -- it was pip compiling the OCI SDK's thousands of modules on one
  burstable OCPU. `--no-compile` removes that; Python compiles what it imports,
  and this venv imports a fraction of it. The SDK is also now installed only
  when something needs it, which takes it off the boot path entirely for a
  stack pointed at your own database. `verify.sh` takes `SHAPE`, `OCPUS` and
  `MEMORY_GBS`, and on a timeout it prints what the instance was doing before
  tearing it down.
- **Fixed: a second run in the same tenancy could not apply.** The dynamic
  group, the policy and the database name were all derived from
  `md5(compartment_ocid)`, which is the same on every run in that compartment.
  One leftover from an earlier run -- a destroy that did not finish -- and the
  next apply failed with *"DynamicResourceGroup with the same displayName
  already exists"* and *"a database named sg... already exists"*. All three are
  now keyed on the VCN's OCID, which is unique to the apply. The database's
  display name is too, which also stops the boot-time lookup resolving an
  abandoned database instead of this one. `verify.sh` reports leftovers before
  it starts, and the README says how to remove them.
- **Fixed: cloud-init died before it ever reached the install.** Seven applies
  in, an SSH into a still-running instance showed why the endpoint never
  answered: no venv marker, no resolve log, no units -- but `/etc/schemagate.env`
  written, cloud-init dead inside `update_package_sources` on a signal, and a
  load average of 6.3 on a single core. `write_files` had run and `runcmd` never
  started. VM.Standard.E2.1.Micro is one burstable OCPU and one gigabyte of RAM,
  the Oracle Linux image ships no swap, and dnf's metadata refresh alone can
  exceed that. The boot now creates a 2 GB swapfile before any package work and
  no longer refreshes every repository's metadata to install one package that is
  in the base repository. Every earlier fix on this boot path had never once
  executed.
- **Fixed: one failed database lookup killed the endpoint permanently.** An
  instance ran for twelve hours with its database present and the MCP port
  dead. `/opt/resolve-db.sh` races an IAM policy that is created alongside the
  database and then has to propagate, and losing that race once was terminal:
  the oneshot failed, `Requires=` made that fatal for `schemagate.service`, and
  nothing retried either. The lookup now has `Restart=on-failure` and keeps
  trying, the server only `Wants=` it so a failure cannot block it for ever,
  and a successful lookup restarts the server rather than waiting for one.
- **`verify.sh` keeps its SSH key in `$HOME`.** It was in the work directory
  under `/tmp`, which Cloud Shell discards when it hands you a new machine
  after an idle disconnect. Twice that left an instance standing with no way
  back into it and no diagnosis. The apply now also prints the `ssh` line.
- **Fixed: the root cause. `write_files` aborted on the first file, every
  time.** `/etc/schemagate.env` was declared `owner: "root:opc"`. write_files
  runs *before* users-groups in cloud-init's init stage, so the opc group does
  not exist yet, and the module raised `getgrnam(): name not found: 'opc'` and
  stopped -- silently discarding every file after it. No `pick-extras.sh`, no
  `resolve-db.sh`, **no systemd units at all**, and then runcmd failed on files
  that were never written. This is why the MCP endpoint never answered on any
  run, on either shape, from the first apply to the eighth: nothing that would
  have served it was ever on disk. Ownership is set in runcmd now, where opc
  exists. Every other fix in this entry was to code that had never executed.
- **Fixed: the two units deadlocked each other.** With the files finally on
  disk, a live boot got further than ever and then stopped: `resolve-db`
  resolved the connection descriptor in 29 seconds and hung on the
  `systemctl restart schemagate` that followed it. `schemagate.service` is
  `After=` that unit, so systemd would not start the server until resolve-db
  finished -- and resolve-db could not finish until the restart returned.
  resolve-db sat in `activating (start)`, the server sat `inactive (dead)`, and
  the port never opened. Both in-unit restarts are `--no-block` now, which
  queues the job and returns.
- `tests/test_oci_stack.py` pins each of these. Twenty-one invariants now, and
  every one of them came from a failure a live apply produced.

## 0.1.7

**Applying the stack in a real tenancy for the first time found a bug that no
`terraform plan` can catch, because only the API rejects it. The apply still
does not complete** — the fix below moved the failure rather than removing it;
see *Still broken* at the end of this entry.

- **Fixed: the stack could never apply.** 0.1.4 added a service gateway so the
  database's access-control list could name the VCN — Oracle honours a VCN
  entry only when traffic arrives through one. The OCI API refuses a route
  table that holds both a service gateway for all services and an internet
  gateway default route: *"Internet Gateway target cannot be used together
  with Service Gateway target for All Services in the same routing table"*.
  The instance needs the internet gateway to install anything at all, so the
  service gateway is gone. Every apply since 0.1.4 would have failed here,
  after provisioning the database and before creating the instance.
- With the service gateway goes the VCN-scoped access-control list: naming the
  instance's public IP instead is circular, since cloud-init already carries
  the database's connection descriptor. The demo database this stack creates
  is therefore reachable over TLS with the ADMIN password and nothing else —
  it is created empty and destroyed with the stack, and the README says so
  plainly. New `adb_allowed_cidrs` narrows it, and `create_adb = false`
  against your own database remains the path for real data.
- **Fixed: `verify.sh` reported nothing when a job failed.** It waited with
  `oci resource-manager job get --wait-for-state`, which that subcommand does
  not accept; the non-zero exit tripped `set -e` and ran the teardown trap
  before any diagnostic printed, so a failed plan looked like the script
  silently skipping three steps. Every wait is now an explicit poll that
  prints the state it sees, and both failure paths dump the job's error lines.
- `tests/test_oci_stack.py` pins the routing rule and asserts `schema.yaml` and
  `variables.tf` declare the same variables.

**Still broken after this release.** Removing the access-control list made the
database itself invalid: with `is_mtls_connection_required = false` and no
list, Oracle rejects the create with *"One-way TLS connections require a
private endpoint or a public IP with an ACL"*. The apply now gets as far as the
database and fails there. Restoring the list needs the instance's public IP,
and the instance cannot precede the database because its cloud-init carries the
connection descriptor — so this needs a real change, not a parameter. Use the
Cloud Shell route in `oci/README.md` until then.

## 0.1.6

The stack's keyless cataloguing raced the permission that authorises it, and
there is now a script that proves a deployment works rather than asserting it.

- **Fixed: first-boot cataloguing raced its own IAM policy.** The dynamic
  group's matching rule needs the instance OCID, so Terraform cannot create the
  group or the Generative AI policy until the instance exists — by which time
  the instance is already running `catalog-once.sh`. Authorisation also takes
  minutes to propagate after the policy is written. The single attempt on first
  boot usually lost that race and failed with `NotAuthorizedOrNotFound`, which
  the stack logged and moved past, leaving a catalog with no descriptions in it.
  Cataloguing now retries for twelve minutes and restarts the server when it
  succeeds.
- The MCP endpoint now comes up *before* cataloguing rather than after, so the
  retry window no longer holds the service down.
- `oci/stack/verify.sh`: end-to-end certification of the stack in your own
  tenancy, through Resource Manager — the same path the Deploy button takes. It
  uploads the released zip, plans, applies, then checks the machine rather than
  the plan: the MCP port answers, the instance can reach the database through
  the service gateway, and cataloguing genuinely called OCI Generative AI
  through the instance principal. Destroys everything afterwards. It generates
  its own key and password and narrows both CIDRs to the calling shell.
- `tests/test_oci_stack.py` pins the cloud-init template contract and the
  ordering above; nothing else in the suite would have noticed either.

## 0.1.5

**PostgreSQL users on 0.1.1-0.1.4 should upgrade: their catalog was empty.**

- **Fixed: PostgreSQL reflected nothing at all.** 0.1.1 added an
  internal-schema filter for Oracle Autonomous Database and put `public` on
  the list, because `PUBLIC` is a pseudo-schema on Oracle. On PostgreSQL
  `public` is the user's entire database, so every schema was filtered out and
  `Catalog.bootstrap()` returned zero objects. Caught by running
  `scripts/certify_dialect.py` against a live PostgreSQL 16, which failed 7 of
  10 checks.
- Internal-schema detection now lives behind a per-dialect hook
  (`schemagate.dialects.is_internal_schema`) and applies only to the engine
  that defines it. A test asserts no cross-dialect list exists in
  `introspect.py`, because that is what caused this.
- **PostgreSQL 16 re-certified live**: certify script 10/10, plus the dialect
  and 260-object hostile suites.
- The OCI stack installs the driver matching your database URL instead of
  always Oracle, so `create_adb = false` with a PostgreSQL, SQL Server or MySQL
  URL now works rather than failing at import.
- Stack: `shape_config` for Flex shapes (A1.Flex is the other Always Free
  option and would 400 without it), a selectable availability domain for the
  "out of host capacity" case, GenAI policy scoped to the compartment instead
  of the tenancy, and preconditions that catch a missing password or database
  URL at plan time.

## 0.1.4

An audit of the OCI stack — which had never been applied — found that its
headline feature never ran and that a default deploy could not have worked.

- **Fixed: `describe --provider oci` ignored instance-principal auth.** On an
  OCI VM there is no `~/.oci/config`; the machine authenticates as itself. The
  CLI built `OCIGenAIProvider` with the default `auth="config"`, failed with
  `ConfigFileNotFound`, and the stack's `|| true` swallowed it — so the
  first-boot cataloguing the README promised silently never happened. The CLI
  now honours `OCI_CLI_AUTH`, as every other OCI tool does.
- **The stack now creates a service gateway.** The database's access-control
  list admits the VCN, and Oracle only honours a VCN entry when traffic arrives
  through a service gateway. Without one the database refused the VM's
  connections — the stack applied cleanly and never worked.
- The DSN is now selected as the LOW, server-authentication profile rather than
  `profiles[0]`, which can be a mutual-TLS profile that thin-mode
  python-oracledb cannot use without a wallet.
- `adb_version` defaults to 19c: Always Free offers it in every home region,
  while 26ai and 23ai exist in only a few and 23ai stops being a valid value in
  December 2026.
- Database, dynamic-group and policy names are suffixed from the compartment,
  so a second deploy in one tenancy no longer collides.
- The image lookup asserts it found one instead of indexing an empty list.
- `allowed_cidr` and `ssh_cidr` are now separate and have **no defaults** — the
  MCP endpoint has no authentication of its own, so the stack refuses
  `0.0.0.0/0` rather than shipping an internet-facing schema browser.
- Password validation matches Oracle's actual rule, including its rejection of
  passwords containing "admin".
- cloud-init: online `firewall-cmd` instead of `firewall-offline-cmd`, an env
  file the documented re-run command can actually read, and cataloguing output
  captured to `/var/log/schemagate-catalog.log` instead of discarded.
- The stack README now states plainly that it has not been applied end to end,
  and lists the home-region, tenancy-admin and credential-exposure caveats.

## 0.1.2

One click onto Oracle Cloud, and the OCI provider no longer truncates.

- **Deploy to Oracle Cloud.** Resource Manager accepts a stack from a zip URL,
  so the button in the README gives the same one-click install a Marketplace
  listing would, with no partner membership, supplier registration or separate
  tenancy involved. Each release now carries `schemagate-oci-stack.zip` with the
  Terraform at the zip root, which is what Resource Manager reads.
- `oci/quickstart.sh`: schemagate against an existing Autonomous Database from
  OCI Cloud Shell in about a minute — no VM, no Terraform, no API key.
- `oci/stack/` catalogues on first boot: a dynamic group and policy let that one
  instance call OCI Generative AI through its instance principal, so
  descriptions are written with no key and no prompt leaving the tenancy.
- **Fixed: descriptions arrived truncated from OCI.** `_oci_text` read only the
  first content part of a reply, so every Gemini description on a live run was
  cut off mid-sentence at about ten tokens and business-language recall fell
  twenty points with nothing logged. It now walks every response shape the
  service returns.
- A reply that stops mid-clause is retried with real headroom, and anything
  still short is collected on `SchemaDescriber.truncated` and raised as one
  `RuntimeWarning`. A provider that caps output can no longer degrade a catalog
  in silence.

## 0.1.1

Oracle, certified live on Autonomous Database 26ai — and the AI cataloging
that makes retrieval work on real, cryptic schema names.

- **Oracle certified live** on Oracle AI Database 26ai (Autonomous Database):
  `certify_dialect.py` 10/10, the native `VECTOR(512, FLOAT32)` store
  conformance suite, and the dialect suite. Stress-tested against a live
  127-object, 3-domain schema with ~7M rows.
- `SCHEMAGATE_CONNECT_ARGS` reaches every entry point — `introspect.reflect()`,
  the CLI, `Catalog.bootstrap()`, the MCP server and `OracleStore` — so a
  wallet-protected ATP connects everywhere, not just in the certify script
  (`introspect.connect_args_from_env` / `engine_from_url`).
- Per-dialect reflection hooks (`schemagate.dialects`): on Oracle, Autonomous
  Database service schemas (`ORACLE_MAINTAINED`, APEX/ORDS/OML/ODI) are left
  out of reflection, and column types SQLAlchemy reports as `NULL`
  (XMLTYPE, JSON, VECTOR, object types) are recovered from the data dictionary.
- Fixed on live 26ai: the JSON payload `OracleStore` reads back can arrive
  already decoded by the driver.
- **Provider matrix for AI cataloging.** `OCIGenAIProvider` — OCI Generative AI
  with no API key (`~/.oci/config`, resource or instance principal); Cohere and
  generic chat shapes, dedicated endpoints, embeddings. `LocalProvider` — a
  small instruct model via `transformers`, fully offline. `schemagate describe
  --provider oci | local` join `anthropic | openai | gemini | auto` and the
  keyless paste-into-any-chat flow.
- Descriptions without an API key: `Catalog.describe_prompt()` renders one
  prompt for any chat window; `Catalog.describe()` accepts the JSON reply as a
  plain dict; `schemagate describe` does both from the shell and saves into the
  `describe` block of a catalog config, which `select`, `studio` and the MCP
  server all read (`schemagate.config`).
- The `describe` prompt now also asks for the everyday words a person would use;
  they are indexed for retrieval and kept out of the prompt DDL. Blind
  benchmark across six schemas: business-language recall rises from ~56% on
  identifiers alone to ~92% with descriptions (`tests/test_business_language.py`).
- `Catalog.__len__` and `Catalog.objects()`.
- `python -m schemagate` works.
- `pip install schemagate[ai]` no longer drags in the ~100 MB `oci` SDK; that
  lives in `schemagate[oci]`.
- README hero image, badges, SECURITY/CONTRIBUTING/CITATION, MCP registry
  manifest.

## 0.1.0

First release. (Published for one day as `ashiq` 0.1.0 before the rename;
that name now installs this package and warns.)

- Identity-scoped schema selection: reflect any SQLAlchemy dialect, retrieve
  with BM25 + vector fusion, expand foreign keys, filter by caller before the
  model sees anything.
- Offline default embedder, deterministic across processes and machines.
- Optional AI cataloguing through Claude, GPT, Gemini or any callable; nothing
  is sent unless you ask, and never row data.
- `OracleStore` on Oracle 23ai native VECTOR (statically verified; live run
  pending).
- `schemagate` command line with a no-database demo.
- MCP server (`python -m schemagate.mcp_server`) and a LangChain retriever.
- Unicode identifiers, including CJK, with accent folding.
- Backup and staging copies (`_bkp`, `_old`, `_v2`, `stg_` ...) are ranked
  below the object they shadow, unless named outright.
- `schemagate studio`: a local page on your own database, and a hosted demo of the
  same page running a JavaScript port of the selector (parity-tested).
- Claims-warehouse star schema fixture: grain, SCD2, role-playing dates,
  bridges, fifteen backup copies.
- Six benchmark schemas (commerce, clinical, claims warehouse, bank ledger,
  IoT telemetry, hostile), 430+ tests, dialect certification script,
  TESTING.md.
