"""The SQL parser must be told the engine's dialect.

Databricks and BigQuery quote identifiers with backticks. Read with the generic
parser, `SELECT `a` FROM `t`` does not parse, so the scope check refused every
such statement on those engines (found on a live Databricks warehouse).
"""
import pytest

sqlglot = pytest.importorskip("sqlglot")

from schemagate import mcp_server, sqltext  # noqa: E402

ENGINES = ["databricks", "snowflake", "bigquery", "duckdb"]


@pytest.mark.parametrize("name", ENGINES)
def test_both_maps_know_the_engine(name):
    assert mcp_server._SQLGLOT_DIALECT.get(name) == name
    assert sqltext._SQLGLOT_READ.get(name) == name


@pytest.mark.parametrize("name", ["databricks", "bigquery"])
def test_backtick_identifiers_parse(name):
    sql = "SELECT `o_orderkey` FROM `samples`.`tpch`.`orders` LIMIT 1"
    trees = sqlglot.parse(sql, read=mcp_server._SQLGLOT_DIALECT[name])
    assert len(trees) == 1
    tables = [t.name for t in trees[0].find_all(sqlglot.exp.Table)]
    assert tables == ["orders"]


@pytest.mark.parametrize("name", ["databricks", "bigquery"])
def test_statement_count_with_backticks(name):
    assert sqltext.statement_count("SELECT `a` FROM `t`; DROP TABLE `t`", name) == 2
    assert sqltext.statement_count("SELECT `a` FROM `t`", name) == 1


def test_databricks_path_table_is_seen_as_a_table():
    # delta.`/path` reads files directly; the scope check can only refuse it if
    # the parser reports it as a table reference rather than failing to parse.
    tree = sqlglot.parse_one("SELECT * FROM delta.`/mnt/some/path`", read="databricks")
    assert [t.name for t in tree.find_all(sqlglot.exp.Table)] == ["/mnt/some/path"]
