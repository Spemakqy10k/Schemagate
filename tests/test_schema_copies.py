"""Copies of a table in a variant schema (`tpch_sf10.orders` beside `tpch.orders`).

Found on the Databricks `samples` catalog: the same eight tables in five
schemas, and the copies took the selection slots the joined table needed.
"""
from schemagate import Catalog, Principal
from schemagate.models import Column, ObjectDoc


def _orders(schema, extra=None, order=("o_orderkey", "o_custkey", "o_totalprice")):
    types = {"o_orderkey": "BIGINT", "o_custkey": "BIGINT", "o_totalprice": "NUMERIC(18, 2)"}
    cols = [Column(n, types[n]) for n in order]
    if extra:
        cols.append(Column(extra, "VARCHAR"))
    return ObjectDoc(name="orders", schema=schema, columns=cols)


def _customer(schema):
    return ObjectDoc(name="customer", schema=schema,
                     columns=[Column("c_custkey", "BIGINT"), Column("c_name", "VARCHAR")])


def _catalog(*docs):
    cat = Catalog()
    for d in docs:
        cat.add(d)
    cat.index()
    return cat


def test_a_same_table_in_a_suffixed_schema_is_a_copy_of_the_base():
    cat = _catalog(_orders("tpch"), _orders("tpch_sf10"), _orders("tpch_sf100"))
    assert cat.shadows() == {"tpch_sf10.orders": "tpch.orders",
                             "tpch_sf100.orders": "tpch.orders"}


def test_column_order_does_not_matter():
    cat = _catalog(_orders("tpch"),
                   _orders("tpch_sf1000", order=("o_totalprice", "o_orderkey", "o_custkey")))
    assert cat.shadows() == {"tpch_sf1000.orders": "tpch.orders"}


def test_different_columns_are_not_a_copy():
    cat = _catalog(_orders("tpch"), _orders("tpch_v2", extra="o_channel"))
    assert cat.shadows() == {}


def test_unrelated_schemas_with_an_identical_table_are_left_alone():
    cat = _catalog(_orders("crm"), _orders("billing"))
    assert cat.shadows() == {}


def test_a_schema_that_only_shares_a_prefix_is_not_a_variant():
    # `tpcds` is not `tpc` + "_", and `tpch2` is not `tpch` + "_".
    cat = _catalog(_orders("tpc"), _orders("tpcds"), _orders("tpch"), _orders("tpch2"))
    assert cat.shadows() == {}


def test_a_copy_of_a_copy_points_at_the_base():
    cat = _catalog(_orders("tpch"), _orders("tpch_sf10"), _orders("tpch_sf10_tmp"))
    assert cat.shadows()["tpch_sf10_tmp.orders"] == "tpch.orders"


def test_copies_no_longer_crowd_out_the_table_to_join():
    schemas = ["tpch", "tpch_sf1", "tpch_sf10", "tpch_sf100", "tpch_sf1000"]
    cat = _catalog(*[_orders(s) for s in schemas], *[_customer(s) for s in schemas])
    picked = cat.select("total price of orders for each customer", top_k=2).table_names
    assert set(picked) == {"tpch.orders", "tpch.customer"}


def test_naming_the_schema_gets_the_copy():
    cat = _catalog(_orders("tpch"), _orders("tpch_sf10"), _customer("tpch"))
    picked = cat.select("orders in tpch_sf10", top_k=2).table_names
    assert picked[0] == "tpch_sf10.orders"


def test_a_copy_is_not_demoted_when_its_base_is_hidden_from_the_caller():
    cat = _catalog(_orders("tpch"), _orders("tpch_sf10"), _customer("tpch"))
    cat.restrict("tpch.orders", ["admin"])
    picked = cat.select("total price of orders", top_k=1,
                        principal=Principal("u:a", roles=set())).table_names
    assert picked == ["tpch_sf10.orders"]


def test_switching_shadow_rules_off_switches_this_off():
    cat = Catalog(shadow_suffixes=())
    for d in (_orders("tpch"), _orders("tpch_sf10")):
        cat.add(d)
    cat.index()
    assert cat.shadows() == {}
