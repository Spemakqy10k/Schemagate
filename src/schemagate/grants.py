# Copyright 2026 Ashish Sinha. Licensed under the Apache License, Version 2.0.
"""Derive object visibility from the database's own GRANTs.

At forty tables a hand-written `restrict` map is fine. At four hundred it is a
second copy of an access-control list that already exists -- in the directory,
and in the database. Two copies drift, and drift in an ACL is the failure this
library exists to prevent: the catalog says a table is restricted long after
the grant was revoked, or worse, says nothing while the grant was added.

So read the real one. `restrict_from_grants` fills in `doc.roles` from the
privileges the server actually holds, and reports what it could not match
rather than guessing.

Two rules matter more than the SQL.

An object absent from the grant map is left untouched. Silence is not a
denial: the reader may lack visibility into a schema, the object may be a view
the dialect's grant view does not cover, or the reflection may have come from
somewhere else entirely. Restricting on absence would break a working catalog
the first time a connection could not see everything, and it would look like
the library was working.

A grant to PUBLIC clears roles instead of inventing a `public` role. `not
doc.roles` already means everyone, and a role named "public" that every
principal must remember to hold is a trap that fails closed for real users.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple

__all__ = ["GrantReport", "GRANT_READERS", "ROLE_GRAPH_READERS",
           "grantees_by_object", "restrict_from_grants", "expand_roles"]

#: dialect name -> callable(engine) -> {(schema, object): {grantee, ...}}
GRANT_READERS: Dict[str, Callable] = {}
#: dialect name -> callable(engine) -> {role: {roles that INHERIT it, ...}}
#:
#: The direction is the whole correctness of this feature and it is easy to
#: get backwards -- I did, and a live PostgreSQL caught it. `GRANT a TO b`
#: makes b a member of a, so b inherits a's privileges. An object granted to
#: `a` is therefore reachable by `a` and by everything that inherits `a`.
#: Mapping "roles a is a member of" instead expands upward and hands the
#: object to every parent role -- an over-grant, which is the direction that
#: actually leaks.
ROLE_GRAPH_READERS: Dict[str, Callable] = {}


@dataclass
class GrantReport:
    """What was read, what was applied, and what could not be."""
    dialect: str = ""
    objects_seen: int = 0
    objects_restricted: int = 0
    objects_public: int = 0
    #: In the catalog but not in the grant map. Left untouched, and named here
    #: so "nothing happened" is visible rather than silent.
    objects_unmatched: List[str] = field(default_factory=list)
    roles_expanded: int = 0
    warnings: List[str] = field(default_factory=list)

    def __str__(self) -> str:
        bits = [f"{self.dialect}: {self.objects_seen} object(s) seen",
                f"{self.objects_restricted} restricted",
                f"{self.objects_public} public",
                f"{len(self.objects_unmatched)} unmatched",
                f"{self.roles_expanded} role(s) expanded"]
        out = ", ".join(bits)
        for w in self.warnings:
            out += f"\n  warning: {w}"
        return out


# --------------------------------------------------------------------------
# role graphs
# --------------------------------------------------------------------------

def expand_roles(direct: Set[str], graph: Dict[str, Set[str]]) -> Set[str]:
    """``direct`` plus every role that inherits one of them.

    Nested roles are the Entra case: a user whose group maps to a role that
    inherits the granted one must still reach the object. Walking one level
    puts it out of reach of exactly the people the directory says should have
    it.

    ``graph`` maps a role to the roles that inherit it, not the other way
    round. The inverse expands upward and grants the object to every parent
    role, which is an over-grant -- and an over-grant in an ACL is the one
    direction that leaks rather than annoys.

    Cycle-safe, because a role graph is user data and `GRANT a TO b` alongside
    `GRANT b TO a` is legal in both engines and would otherwise hang.
    """
    seen, stack = set(), list(direct)
    while stack:
        role = stack.pop()
        if role in seen:
            continue
        seen.add(role)
        stack.extend(graph.get(role, ()))
    return seen


#: The public name is `expand_roles` and so is the parameter that switches it
#: on, so inside `restrict_from_grants` the parameter shadows the function.
#: An alias is clearer than renaming either -- the brief names both.
_expand = expand_roles


# --------------------------------------------------------------------------
# reading the grants
# --------------------------------------------------------------------------

def grantees_by_object(engine) -> Dict[Tuple[Optional[str], str], Set[str]]:
    """{(schema, object) -> {grantee}} for this engine's dialect."""
    name = engine.dialect.name
    reader = GRANT_READERS.get(name)
    if reader is None:
        raise NotImplementedError(
            f"reading grants is not implemented for {name!r}; "
            f"supported: {', '.join(sorted(GRANT_READERS)) or 'none'}")
    return reader(engine)


def restrict_from_grants(catalog, engine, *, expand_roles: bool = True,
                         public_grantees: Sequence[str] = ("PUBLIC",),
                         report: bool = False):
    """Set ``doc.roles`` on every catalog object from the database's grants.

    Returns the catalog, or a ``GrantReport`` when ``report=True``.
    """
    rep = GrantReport(dialect=engine.dialect.name)
    grants = grantees_by_object(engine)
    rep.objects_seen = len(grants)

    # An empty map means "nothing to restrict" everywhere except one case:
    # MySQL does not show a user the grants it inherits through a role, so a
    # role-only connection reads zero grants and restricts nothing while
    # looking exactly like a database that needed no restricting.
    if not grants and engine.dialect.name == "mysql" and my_role_only_blind_spot(engine):
        rep.warnings.append(_MY_ROLE_ONLY_WARNING)

    graph: Dict[str, Set[str]] = {}
    if expand_roles:
        reader = ROLE_GRAPH_READERS.get(engine.dialect.name)
        if reader is not None:
            try:
                graph = reader(engine)
            except Exception as e:                    # noqa: BLE001
                # An unreadable role graph must never look like "no nesting".
                # Silently flattening one level under-grants, which reads as
                # the library working and the directory being wrong.
                rep.warnings.append(
                    f"could not read the role graph ({type(e).__name__}: {e}); "
                    "nested roles were not expanded")

    public = {g.casefold() for g in public_grantees}
    # The catalog and the dictionary rarely agree on case: Oracle stores
    # identifiers upper, PostgreSQL lower, and reflection preserves whatever
    # it found. Match on casefold so a correct grant is not missed over it.
    folded = {(s.casefold() if s else None, o.casefold()): v
              for (s, o), v in grants.items()}

    for qkey, doc in list(catalog._docs.items()):
        key = (doc.schema.casefold() if doc.schema else None, doc.name.casefold())
        grantees = folded.get(key)
        if grantees is None and key[0] is not None:
            grantees = folded.get((None, key[1]))     # unqualified reflection
        if grantees is None:
            rep.objects_unmatched.append(doc.qname)
            continue
        if any(g.casefold() in public for g in grantees):
            doc.roles = None
            rep.objects_public += 1
            continue
        roles = {g for g in grantees}
        if graph:
            before = len(roles)
            roles = _expand(roles, graph)
            rep.roles_expanded += max(0, len(roles) - before)
        if not roles:
            # A grant entry naming nobody. An empty role list means everyone
            # under `models.allowed`, so never write one: withhold the object.
            del catalog._docs[qkey]
            rep.warnings.append(f"{doc.qname}: its grant list is empty, so it is withheld from everyone")
            continue
        doc.roles = sorted(roles)
        rep.objects_restricted += 1

    catalog._stale = True
    return rep if report else catalog


# --------------------------------------------------------------------------
# PostgreSQL
# --------------------------------------------------------------------------

#: `aclexplode` on `pg_class.relacl`, not `information_schema.role_table_grants`.
#: That view only returns rows where the connected user is the grantor, the
#: grantee, or a member of the grantee -- so it hides grants the reader is not
#: party to, and hidden grants make us *under*-restrict, which is the direction
#: that matters. A NULL relacl means default privileges, which is owner-only,
#: so the owner pass is not an optimisation: without it every untouched table
#: reads as having no grants at all.
_PG_SQL = """
    SELECT n.nspname, c.relname,
           -- grantee 0 is PUBLIC, and pg_get_userbyid(0) renders it as
           -- 'unknown (OID=0)', not 'PUBLIC'. Found against a live server:
           -- without this the PUBLIC rule never fires on PostgreSQL and every
           -- world-readable table comes back restricted to a role nobody holds.
           CASE WHEN a.grantee = 0 THEN 'PUBLIC'
                ELSE pg_get_userbyid(a.grantee) END AS grantee
      FROM pg_class c
      JOIN pg_namespace n ON n.oid = c.relnamespace
      CROSS JOIN LATERAL aclexplode(c.relacl) AS a
     WHERE c.relkind IN ('r','v','m','p','f')
       AND c.relacl IS NOT NULL
       AND a.privilege_type = 'SELECT'
       AND n.nspname NOT IN ('pg_catalog', 'information_schema')
    UNION
    SELECT n.nspname, c.relname, pg_get_userbyid(c.relowner)
      FROM pg_class c
      JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE c.relkind IN ('r','v','m','p','f')
       AND n.nspname NOT IN ('pg_catalog', 'information_schema')
"""

#: `roleid` is the role being granted; `member` is the role that receives it
#: and therefore inherits its privileges. Keyed by the granted role, valued by
#: the ones that inherit it -- see ROLE_GRAPH_READERS for why the direction is
#: the whole ballgame.
_PG_ROLES = """
    SELECT r.rolname AS granted, m.rolname AS inheritor
      FROM pg_auth_members am
      JOIN pg_roles m ON m.oid = am.member
      JOIN pg_roles r ON r.oid = am.roleid
"""


def _pg_grants(engine):
    out: Dict[Tuple[Optional[str], str], Set[str]] = {}
    with engine.connect() as conn:
        for schema, obj, grantee in conn.exec_driver_sql(_PG_SQL).fetchall():
            out.setdefault((schema, obj), set()).add(str(grantee))
    return out


def _pg_role_graph(engine):
    graph: Dict[str, Set[str]] = {}
    with engine.connect() as conn:
        for granted, inheritor in conn.exec_driver_sql(_PG_ROLES).fetchall():
            graph.setdefault(str(granted), set()).add(str(inheritor))
    return graph


# --------------------------------------------------------------------------
# Oracle
# --------------------------------------------------------------------------

#: Oracle does not record a self-grant, so an owner has every privilege on its
#: own tables and `all_tab_privs` says nothing about it. Without the owner pass
#: every table a user owns would come back with no grantees and be reported as
#: unmatched.
_ORA_SQL = """
    SELECT table_schema, table_name, grantee
      FROM all_tab_privs
     WHERE privilege IN ('SELECT', 'READ')
    UNION
    SELECT owner, table_name, owner FROM all_tables
    UNION
    SELECT owner, view_name, owner FROM all_views
"""

#: Preferred when the connection may read it. `all_tab_privs` lists only the
#: grants the connected user is party to -- owner, grantor or grantee -- so a
#: catalogue built by a DBA account that is none of those (ADMIN on an
#: Autonomous Database, reading an application schema) saw *no* grants on
#: that schema, restricted every table to its owner, and withheld it from
#: readers who hold SELECT. Found against a live 26ai. `READ` is included in
#: both: it is the grant Oracle has recommended over SELECT since 12c and it
#: permits exactly the query this library writes.
_ORA_SQL_DBA = """
    SELECT owner, table_name, grantee
      FROM dba_tab_privs
     WHERE privilege IN ('SELECT', 'READ')
    UNION
    SELECT owner, table_name, owner FROM dba_tables
    UNION
    SELECT owner, view_name, owner FROM dba_views
"""

#: `grantee` receives `granted_role` and so inherits its privileges. Keyed by
#: the granted role, valued by the ones that inherit it.
_ORA_ROLES = "SELECT granted_role, grantee FROM dba_role_privs"
_ORA_ROLES_FALLBACK = "SELECT granted_role, username FROM user_role_privs"


def _ora_grants(engine):
    out: Dict[Tuple[Optional[str], str], Set[str]] = {}
    with engine.connect() as conn:
        try:
            rows = conn.exec_driver_sql(_ORA_SQL_DBA).fetchall()
        except Exception:                             # noqa: BLE001
            # ORA-00942: the DBA views need SELECT_CATALOG_ROLE or better,
            # which an application user rarely holds. all_* is what that
            # user is party to, which is less than the whole picture but is
            # exactly right for a catalogue built as the reader itself.
            rows = conn.exec_driver_sql(_ORA_SQL).fetchall()
        for schema, obj, grantee in rows:
            out.setdefault((schema, obj), set()).add(str(grantee))
    return out


def _ora_role_graph(engine):
    graph: Dict[str, Set[str]] = {}
    with engine.connect() as conn:
        try:
            rows = conn.exec_driver_sql(_ORA_ROLES).fetchall()
        except Exception:
            # dba_role_privs needs a privilege an application user rarely has.
            # user_role_privs covers the connected user only, which is less
            # than the whole graph but more than nothing.
            rows = conn.exec_driver_sql(_ORA_ROLES_FALLBACK).fetchall()
        for granted, inheritor in rows:
            graph.setdefault(str(granted), set()).add(str(inheritor))
    return graph


# --------------------------------------------------------------------------
# MySQL
# --------------------------------------------------------------------------

#: Skipped everywhere below. These are the server's own schemas and reflection
#: already ignores them; expanding a global `GRANT SELECT ON *.*` across them
#: would bury the real objects in several hundred system tables.
_MY_SYSTEM = "('mysql', 'information_schema', 'performance_schema', 'sys')"

#: Three levels, unioned. Table-level is a direct row; schema-level and global
#: are expressed against the schema or the server and have to be expanded over
#: the tables they cover, or every object reachable only by one of those grants
#: comes back with no grantee and is reported unmatched.
#:
#: information_schema.TABLES is itself grant-filtered, which is the point: the
#: expansion can only ever name objects the connected user may already see.
#: information_schema.INNODB_* is not filtered -- it answers to PROCESS, not to
#: any privilege on the data -- and is deliberately absent from this query.
_MY_SQL = f"""
    SELECT p.TABLE_SCHEMA, p.TABLE_NAME, p.GRANTEE
      FROM information_schema.TABLE_PRIVILEGES p
     WHERE p.PRIVILEGE_TYPE = 'SELECT'
       AND p.TABLE_SCHEMA NOT IN {_MY_SYSTEM}
    UNION
    SELECT t.TABLE_SCHEMA, t.TABLE_NAME, s.GRANTEE
      FROM information_schema.SCHEMA_PRIVILEGES s
      JOIN information_schema.TABLES t
        ON t.TABLE_SCHEMA = s.TABLE_SCHEMA
     WHERE s.PRIVILEGE_TYPE = 'SELECT'
       AND t.TABLE_SCHEMA NOT IN {_MY_SYSTEM}
    UNION
    SELECT t.TABLE_SCHEMA, t.TABLE_NAME, u.GRANTEE
      FROM information_schema.USER_PRIVILEGES u
      JOIN information_schema.TABLES t
        ON 1 = 1
     WHERE u.PRIVILEGE_TYPE = 'SELECT'
       AND t.TABLE_SCHEMA NOT IN {_MY_SYSTEM}
"""

#: `FROM_USER` is the role that was GRANTED; `TO_USER` inherits it. Keyed by
#: the granted role, valued by what inherits it -- the direction this module
#: requires, and the one that over-grants if you reverse it. Verified on a live
#: server: `GRANT r_orders TO u_reader` yields FROM_USER=r_orders,
#: TO_USER=u_reader.
_MY_ROLES = "SELECT FROM_USER, TO_USER FROM mysql.role_edges"

#: mysql.role_edges needs SELECT on the `mysql` schema, which an application
#: user does not have -- measured: ERROR 1142 for a user with one table grant.
#: applicable_roles is grant-filtered and covers the connected user's own
#: roles, which is less than the whole graph and more than nothing. Here
#: ROLE_NAME is the granted role and GRANTEE inherits it.
_MY_ROLES_FALLBACK = """
    SELECT ROLE_NAME, GRANTEE FROM information_schema.APPLICABLE_ROLES
"""


def _my_grantees(raw):
    """Every name a principal might plausibly carry for one MySQL grantee.

    MySQL writes a grantee as `'u_reader'@'%'` in the privilege views and as a
    bare `u_reader` in the role views, so a map built from one will not match
    roles read from the other. Both forms go in: a Principal holding the role
    name works, and so does one holding the fully qualified account.
    """
    text = str(raw).strip()
    bare = text.replace("`", "").replace("'", "").replace('"', "")
    out = {bare}
    if "@" in bare:
        user, _, host = bare.partition("@")
        if user:
            out.add(user)
        if host:
            out.add(f"{user}@{host}")
    return {x for x in out if x}


#: A user whose SELECT arrives through a role cannot see the row that grants
#: it. Measured on 8.4.11, with the role active and CURRENT_ROLE() confirming
#: it: a direct grant to the user shows one row in table_privileges, a schema
#: grant shows one in schema_privileges, and a grant to a role the user holds
#: shows *nothing* in either. The map then comes back empty, every object is
#: unmatched, and nothing is restricted -- which is the right failure, because
#: silence is not a denial, but it is indistinguishable from "there was
#: nothing to restrict" unless somebody says so.
_MY_ROLE_ONLY_WARNING = (
    "MySQL: the connected user holds role(s) but information_schema returned "
    "no SELECT grants. MySQL does not show a user the grants it inherits "
    "through a role, so nothing could be restricted. Read the grants from a "
    "connection that can see them, or grant SELECT to the user directly."
)


def _my_grants(engine):
    out: Dict[Tuple[Optional[str], str], Set[str]] = {}
    with engine.connect() as conn:
        for schema, obj, grantee in conn.exec_driver_sql(_MY_SQL).fetchall():
            out.setdefault((schema, obj), set()).update(_my_grantees(grantee))
    return out


def my_role_only_blind_spot(engine) -> bool:
    """True when this connection holds roles and can see no grants at all.

    The one case where an empty map means "I cannot see" rather than "there is
    nothing there".
    """
    try:
        with engine.connect() as conn:
            roles = conn.exec_driver_sql(
                "SELECT COUNT(*) FROM information_schema.APPLICABLE_ROLES"
            ).scalar() or 0
            grants = conn.exec_driver_sql(
                "SELECT COUNT(*) FROM information_schema.TABLE_PRIVILEGES "
                "WHERE PRIVILEGE_TYPE = 'SELECT'"
            ).scalar() or 0
        return bool(roles) and not grants
    except Exception:                                        # noqa: BLE001
        return False


def _my_role_graph(engine):
    graph: Dict[str, Set[str]] = {}
    with engine.connect() as conn:
        try:
            rows = conn.exec_driver_sql(_MY_ROLES).fetchall()
        except Exception:
            # No privilege on the `mysql` schema. Warn by degrading rather than
            # failing: a partial graph restricts no more than an absent one,
            # because an object nobody is mapped to is left alone.
            rows = conn.exec_driver_sql(_MY_ROLES_FALLBACK).fetchall()
        for granted, inheritor in rows:
            for g in _my_grantees(granted):
                graph.setdefault(g, set()).update(_my_grantees(inheritor))
    return graph


# --------------------------------------------------------------------------
# Databricks (Unity Catalog)
# --------------------------------------------------------------------------

#: The group every user of the account belongs to. A grant to it is Unity
#: Catalog's PUBLIC, and is reported under that name so the PUBLIC rule in
#: `restrict_from_grants` fires. Left as a role called "account users" it
#: would be a role every principal has to remember to hold.
_DBX_EVERYONE = "account users"

#: Unity Catalog privileges are inherited downward: SELECT on a catalog or a
#: schema covers every table in it. `table_privileges` already carries those
#: rows (`inherited_from` is CATALOG or SCHEMA; measured on a live warehouse,
#: where every `samples` table shows SELECT for `account users` inherited from
#: the catalog). The schema and catalog passes repeat that expansion on
#: purpose: a grant that is missed leaves a table restricted to too few
#: people, and the UNION makes the repeat free.
#:
#: ALL PRIVILEGES includes SELECT. An owner can always read its own table and
#: has no grant row, so the owner pass is not optional.
#:
#: SELECT alone does not let a principal read: Unity Catalog also wants USE
#: CATALOG and USE SCHEMA. Those are not folded in here. They can arrive
#: through a different group than SELECT does, which a flat list of roles
#: cannot express, and the warehouse still enforces them on every query.
_DBX_SQL = """
    SELECT table_schema, table_name, grantee
      FROM {cat}.information_schema.table_privileges
     WHERE privilege_type IN ('SELECT', 'ALL_PRIVILEGES', 'ALL PRIVILEGES')
       AND table_schema <> 'information_schema'
    UNION
    SELECT t.table_schema, t.table_name, s.grantee
      FROM {cat}.information_schema.schema_privileges s
      JOIN {cat}.information_schema.tables t
        ON t.table_schema = s.schema_name
     WHERE s.privilege_type IN ('SELECT', 'ALL_PRIVILEGES', 'ALL PRIVILEGES')
       AND t.table_schema <> 'information_schema'
    UNION
    SELECT t.table_schema, t.table_name, c.grantee
      FROM {cat}.information_schema.catalog_privileges c
      JOIN {cat}.information_schema.tables t
        ON t.table_catalog = c.catalog_name
     WHERE c.privilege_type IN ('SELECT', 'ALL_PRIVILEGES', 'ALL PRIVILEGES')
       AND t.table_schema <> 'information_schema'
    UNION
    SELECT table_schema, table_name, table_owner
      FROM {cat}.information_schema.tables
     WHERE table_schema <> 'information_schema'
       AND table_owner IS NOT NULL
"""


def _dbx_grants(engine):
    """Who holds SELECT on each table of the connection's catalog.

    Grantees are Unity Catalog principals: a user's e-mail, a group name, or a
    service principal's application id. There is no role graph to read. Group
    membership lives in the account's identity store, not in SQL, so a
    `Principal` must carry the names of the groups the caller belongs to.
    """
    out: Dict[Tuple[Optional[str], str], Set[str]] = {}
    with engine.connect() as conn:
        cat = conn.exec_driver_sql("SELECT current_catalog()").scalar()
        quoted = "`" + str(cat).replace("`", "``") + "`"
        rows = conn.exec_driver_sql(_DBX_SQL.format(cat=quoted)).fetchall()
        for schema, obj, grantee in rows:
            name = str(grantee)
            if name.casefold() == _DBX_EVERYONE:
                name = "PUBLIC"
            out.setdefault((schema, obj), set()).add(name)
    return out


GRANT_READERS["postgresql"] = _pg_grants
GRANT_READERS["databricks"] = _dbx_grants
GRANT_READERS["oracle"] = _ora_grants
GRANT_READERS["mysql"] = _my_grants
ROLE_GRAPH_READERS["postgresql"] = _pg_role_graph
ROLE_GRAPH_READERS["oracle"] = _ora_role_graph
ROLE_GRAPH_READERS["mysql"] = _my_role_graph
