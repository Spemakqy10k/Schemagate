"""The Databricks (Unity Catalog) grant reader.

The first half needs no warehouse: a fake connection returns rows shaped like
the ones a live warehouse returned, and checks what the reader does with them.
The last test runs the real SQL and is skipped unless SCHEMAGATE_DATABRICKS_URL
is set, because a query no warehouse has ever run is not tested.

    SCHEMAGATE_DATABRICKS_URL="databricks://token:...@host?http_path=...&catalog=samples&schema=tpch" \
        pytest tests/test_grants_databricks.py
"""
from __future__ import annotations

import os

import pytest

from schemagate import Catalog, Principal
from schemagate.grants import GRANT_READERS, _DBX_SQL, _dbx_grants, restrict_from_grants
from schemagate.models import Column, ObjectDoc


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def scalar(self):
        return self._rows[0][0]

    def fetchall(self):
        return self._rows


class _Conn:
    def __init__(self, engine):
        self.engine = engine

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def exec_driver_sql(self, sql):
        self.engine.statements.append(sql)
        if "current_catalog()" in sql:
            return _Result([(self.engine.catalog,)])
        return _Result(self.engine.rows)


class FakeDatabricks:
    def __init__(self, rows, catalog="main"):
        class D:
            name = "databricks"
        self.dialect = D()
        self.rows = rows
        self.catalog = catalog
        self.statements = []

    def connect(self):
        return _Conn(self)


def catalog_of(*names):
    cat = Catalog()
    for n in names:
        schema, _, table = n.rpartition(".")
        cat.add(ObjectDoc(name=table, schema=schema or None,
                          columns=[Column("id", "INTEGER", pk=True)]))
    cat.index()
    return cat


def test_databricks_is_registered():
    assert GRANT_READERS["databricks"] is _dbx_grants


def test_a_grant_to_a_group_restricts_the_table_to_that_group():
    eng = FakeDatabricks([("hr", "salaries", "payroll"),
                          ("hr", "salaries", "owner@example.com")])
    cat = catalog_of("hr.salaries")
    rep = restrict_from_grants(cat, eng, report=True)
    assert cat._docs["hr.salaries"].roles == ["owner@example.com", "payroll"]
    assert rep.objects_restricted == 1 and rep.objects_public == 0


def test_account_users_is_everyone_not_a_role_to_hold():
    eng = FakeDatabricks([("tpch", "orders", "account users"),
                          ("tpch", "orders", "System user")])
    cat = catalog_of("tpch.orders")
    rep = restrict_from_grants(cat, eng, report=True)
    assert cat._docs["tpch.orders"].roles is None
    assert rep.objects_public == 1


def test_account_users_is_matched_whatever_its_case():
    eng = FakeDatabricks([("tpch", "orders", "Account Users")])
    assert _dbx_grants(eng) == {("tpch", "orders"): {"PUBLIC"}}


def test_a_table_with_no_grant_row_is_left_alone():
    eng = FakeDatabricks([("hr", "salaries", "payroll")])
    cat = catalog_of("hr.salaries", "hr.badges")
    rep = restrict_from_grants(cat, eng, report=True)
    assert cat._docs["hr.badges"].roles is None
    assert rep.objects_unmatched == ["hr.badges"]


def test_selection_follows_the_grants():
    eng = FakeDatabricks([("hr", "salaries", "payroll"),
                          ("sales", "orders", "account users")])
    cat = catalog_of("hr.salaries", "sales.orders")
    restrict_from_grants(cat, eng)
    outsider = cat.select("salaries and orders", top_k=5,
                          principal=Principal("u:a", roles=set())).table_names
    insider = cat.select("salaries and orders", top_k=5,
                         principal=Principal("u:b", roles={"payroll"})).table_names
    assert "hr.salaries" not in outsider and "sales.orders" in outsider
    assert "hr.salaries" in insider


def test_the_catalog_name_is_quoted_into_the_query():
    eng = FakeDatabricks([], catalog="odd`name")
    _dbx_grants(eng)
    assert "`odd``name`.information_schema.table_privileges" in eng.statements[-1]


def test_the_query_covers_inherited_grants_owners_and_all_privileges():
    sql = _DBX_SQL
    assert "table_privileges" in sql and "schema_privileges" in sql and "catalog_privileges" in sql
    assert "table_owner" in sql
    assert "ALL_PRIVILEGES" in sql and "ALL PRIVILEGES" in sql
    # The catalog's own information_schema describes itself; it is not data.
    assert sql.count("<> 'information_schema'") == 4


URL = os.environ.get("SCHEMAGATE_DATABRICKS_URL")


@pytest.mark.skipif(not URL, reason="set SCHEMAGATE_DATABRICKS_URL")
def test_live_warehouse_returns_grants_for_reflected_tables():
    from schemagate.introspect import engine_from_url
    eng = engine_from_url(URL)
    try:
        grants = _dbx_grants(eng)
        assert grants, "the warehouse returned no grant rows at all"
        assert all(s != "information_schema" for s, _ in grants)
        assert all(g for gs in grants.values() for g in gs)
    finally:
        eng.dispose()
