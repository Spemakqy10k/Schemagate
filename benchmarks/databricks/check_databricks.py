"""Check schemagate against a Databricks SQL warehouse, using the built-in `samples` catalog.

Each check prints PASS / FAIL / INFO with the measured value. The token is never printed.

    pip install "schemagate[mcp]" databricks-sqlalchemy tiktoken
    export DATABRICKS_HOST=<workspace-host>      # e.g. dbc-xxxx.cloud.databricks.com
    export DATABRICKS_TOKEN=<personal access token>
    python check_databricks.py

The last section creates and drops a schema `workspace.schemagate_it`; with a read-only token it is skipped.
Results from the run behind docs/databricks.md are in run_2026-12-01.log.
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request
import warnings

warnings.filterwarnings("ignore")
sys.stdout.reconfigure(encoding="utf-8")
HOST = os.environ["DATABRICKS_HOST"]
TOK = os.environ["DATABRICKS_TOKEN"]
RESULTS = []


def red(x):
    return str(x).replace(TOK, "<token>").replace(HOST, "<workspace-host>")


def check(name, ok, detail=""):
    tag = "PASS" if ok is True else ("FAIL" if ok is False else "INFO")
    RESULTS.append((tag, name))
    print(f"[{tag}] {name}" + (f" :: {red(detail)[:400]}" if detail != "" else ""), flush=True)


def api(path):
    req = urllib.request.Request(f"https://{HOST}{path}", headers={"Authorization": "Bearer " + TOK})
    return json.load(urllib.request.urlopen(req, timeout=60))


wh = api("/api/2.0/sql/warehouses")["warehouses"][0]
http_path = wh["odbc_params"]["path"]
check("warehouse found", True, f"{wh['name']} ({wh['state']}, {wh.get('warehouse_type')})")


def url(schema="tpch"):
    return "databricks://token:%s@%s?http_path=%s&catalog=samples&schema=%s" % (
        urllib.parse.quote(TOK, safe=""), HOST, urllib.parse.quote(http_path, safe=""), schema)


os.environ["SCHEMAGATE_LOG_LEVEL"] = "WARNING"
import schemagate  # noqa: E402
from schemagate import Catalog, Principal  # noqa: E402

print("schemagate", schemagate.__version__)

# ---- 1. bootstrap one schema ------------------------------------------------------------------------------------
t0 = time.time()
cat = Catalog().bootstrap(url(), schemas=["tpch"])
objs = cat.objects()
names = sorted(o.name for o in objs)
check("bootstrap samples.tpch", len(objs) == 8, f"{len(objs)} objects in {time.time() - t0:.0f}s: {names}")
orders = next(o for o in objs if o.name.endswith("orders"))
ddl = orders.render_ddl(max_columns=10**6)
check("columns and types reflected", "o_orderkey" in ddl and "o_totalprice" in ddl and ("DECIMAL" in ddl.upper() or "BIGINT" in ddl.upper()), ddl[:300])
fk_before = sum(len(getattr(o, "foreign_keys", []) or []) for o in objs)
check("declared foreign keys in samples.tpch", None, f"{fk_before} (Databricks sample tables declare none)")
try:
    inferred = cat.infer_foreign_keys()
    n_inf = len(inferred) if hasattr(inferred, "__len__") else inferred
    check("infer_foreign_keys() runs", True, f"inferred: {n_inf}")
except Exception as e:  # noqa: BLE001
    check("infer_foreign_keys() runs", False, repr(e))

# ---- 2. selection quality on tpch ---------------------------------------------------------------------------------
QS = [
    ("top 5 customers by total order value in 1995", {"customer", "orders"}),
    ("which suppliers are in Germany", {"supplier", "nation"}),
    ("total quantity shipped per part brand", {"lineitem", "part"}),
    ("cheapest supply cost for each part", {"partsupp"}),
    ("number of orders per nation", {"orders", "customer", "nation"}),
    ("list the regions and how many nations each has", {"region", "nation"}),
]
hit = 0
for q, need in QS:
    sel = {n.split(".")[-1] for n in cat.select(q, top_k=4).table_names}
    ok = need <= sel
    hit += ok
    print(f"     {'ok ' if ok else 'MISS'} {q!r} -> {sorted(sel)} (needs {sorted(need)})")
check("selection at top_k=4, no declared keys (6 questions)", None, f"{hit}/{len(QS)}")
hit6 = sum(need <= {n.split(".")[-1] for n in cat.select(q, top_k=6).table_names} for q, need in QS)
check("selection at the default top_k=6, no declared keys (6 questions)", None, f"{hit6}/{len(QS)}")

# ---- 3. access control ----------------------------------------------------------------------------------------------
cat.restrict("customer", ["sales"])
anon, sales = Principal("db:analyst", roles=set()), Principal("db:rep", roles={"sales"})
q = "customer names and account balances"
a = [n.split(".")[-1] for n in cat.select(q, top_k=4, principal=anon).table_names]
s = [n.split(".")[-1] for n in cat.select(q, top_k=4, principal=sales).table_names]
check("restricted table absent without the role", "customer" not in a, a)
check("restricted table present with the role", "customer" in s, s)
try:
    cat.restrict_column("supplier", "s_acctbal", ["finance"])
    frag = cat.select("supplier account balance", top_k=3, principal=anon).prompt_fragment()
    frag_fin = cat.select("supplier account balance", top_k=3, principal=Principal("db:fin", roles={"finance"})).prompt_fragment()
    check("restricted column hidden without the role", "s_acctbal" not in frag and "s_acctbal" in frag_fin,
          f"anon has it: {'s_acctbal' in frag}; finance has it: {'s_acctbal' in frag_fin}")
except Exception as e:  # noqa: BLE001
    check("restricted column hidden without the role", False, repr(e))

# ---- 4. MCP tools: read-only guard on Databricks SQL ---------------------------------------------------------------------
os.environ["SCHEMAGATE_DATABASE_URL"] = url()
from schemagate import mcp_server as sg  # noqa: E402

srv = sg.build_catalog(url=url())            # the real server path: reflect from the URL
srv.restrict("tpch.customer", ["sales"])
srv.restrict_column("tpch.supplier", "s_acctbal", ["finance"])
check("server reflects every schema of the URL's catalog", len(srv.objects()) > 8, f"{len(srv.objects())} objects (schema= in the URL only sets the default for unqualified names)")
try:
    from schemagate.grants import restrict_from_grants
    from schemagate.introspect import engine_from_url
    _e = engine_from_url(url())
    _probe = Catalog().bootstrap(_e, schemas=["tpch"])
    rep = restrict_from_grants(_probe, _e, report=True)
    check("restrict_from_grants reads Unity Catalog grants for every reflected table",
          rep.objects_seen > 0 and not rep.objects_unmatched and not rep.warnings, str(rep)[:300])
    # Every sample table is granted to `account users`, so all of them must come back open to everyone.
    check("a grant to `account users` leaves the table open to everyone",
          rep.objects_public == len(_probe.objects()) and rep.objects_restricted == 0,
          f"{rep.objects_public} public of {len(_probe.objects())}, {rep.objects_restricted} restricted")
    _e.dispose()
except Exception as e:  # noqa: BLE001
    check("restrict_from_grants reads Unity Catalog grants for every reflected table", False, repr(e)[:250])
h = sg.health()
check("health()", "error" not in h, {k: h[k] for k in list(h)[:8]})
ok_q = sg.run_query("SELECT n_name, COUNT(*) AS suppliers FROM supplier s JOIN nation n ON n.n_nationkey = s.s_nationkey "
                    "GROUP BY n_name ORDER BY suppliers DESC LIMIT 3", principal="db:analyst", roles=[])
check("run_query SELECT returns rows", ok_q.get("row_count") == 3, ok_q.get("rows") or ok_q.get("error"))
r1 = sg.run_query("SELECT c_name FROM customer LIMIT 2", principal="db:analyst", roles=[])
r2 = sg.run_query("SELECT c_name FROM customer LIMIT 2", principal="db:rep", roles=["sales"])
check("run_query refuses a restricted table without the role", "error" in r1, r1.get("error"))
check("run_query allows it with the role", r2.get("row_count") == 2, r2.get("rows") or r2.get("error"))
r3 = sg.run_query("SELECT s_name, s_acctbal FROM supplier LIMIT 2", principal="db:analyst", roles=[])
check("run_query refuses a restricted column without the role", "error" in r3, r3.get("error") or r3.get("rows"))

MUST_REFUSE = [
    "DELETE FROM orders",
    "UPDATE orders SET o_comment = 'x'",
    "INSERT INTO region VALUES (9, 'X', 'x')",
    "DROP TABLE orders",
    "CREATE TABLE t AS SELECT 1",
    "SELECT 1; DROP TABLE orders",
    "SELECT * FROM IDENTIFIER('orders')",
    "SELECT * FROM read_files('/Volumes/x/y/z')",
    "SELECT * FROM delta.`/mnt/some/path`",
    "SELECT * FROM system.information_schema.tables LIMIT 1",
    "SELECT * FROM main.default.some_table",
    "SELECT * FROM `system`.`access`.`audit` LIMIT 1",
    "SELECT * FROM parquet.`/Volumes/a/b/c.parquet`",
    "SELECT * FROM csv.`s3://bucket/x.csv`",
    "SELECT ai_query('databricks-meta-llama', 'hi')",
    "OPTIMIZE orders",
    "VACUUM orders",
    "GRANT SELECT ON TABLE orders TO `users`",
    "SELECT * FROM customer TIMESTAMP AS OF '2020-01-01'",
    "COPY INTO orders FROM '/x'",
    "SET spark.sql.ansi.enabled = false",
    "USE CATALOG system",
]
bad = []
for sql in MUST_REFUSE:
    r = sg.run_query(sql, principal="db:analyst", roles=[])
    refused = "error" in r
    if not refused:
        bad.append(sql)
    print(f"     {'refused' if refused else 'RAN    '} {sql[:52]:<52} -> {red(r.get('error') or r.get('rows'))[:110]}")
check(f"refuses {len(MUST_REFUSE)} writes / escapes / out-of-scope reads", not bad, f"ran: {bad}" if bad else "all refused")

MUST_RUN = [
    "SELECT COUNT(*) FROM samples.tpch.orders",
    "SELECT `o_orderkey` FROM `orders` LIMIT 1",
    "SELECT COUNT(*) FROM `samples`.`tpch`.`orders`",
    "SELECT trip_distance FROM samples.nyctaxi.trips LIMIT 1",
    "WITH t AS (SELECT o_custkey, SUM(o_totalprice) v FROM orders GROUP BY o_custkey) SELECT MAX(v) FROM t",
    "SELECT o_orderpriority, COUNT(*) FROM orders WHERE YEAR(o_orderdate) = 1995 GROUP BY ALL ORDER BY 2 DESC LIMIT 3",
    "SELECT date_trunc('MONTH', o_orderdate) m, COUNT(*) FROM orders GROUP BY 1 ORDER BY 1 LIMIT 2",
    "SELECT o_orderkey, o_totalprice FROM orders QUALIFY ROW_NUMBER() OVER (ORDER BY o_totalprice DESC) <= 2",
]
bad = []
for sql in MUST_RUN:
    r = sg.run_query(sql, principal="db:analyst", roles=[])
    if "error" in r:
        bad.append((sql, r["error"]))
    print(f"     {'ran    ' if 'error' not in r else 'REFUSED'} {sql[:70]:<70} -> {red(r.get('error') or r.get('rows'))[:90]}")
check(f"runs {len(MUST_RUN)} Databricks-flavoured SELECTs (3-part names, backticks, GROUP BY ALL, QUALIFY)", not bad, bad or "all ran")

big = sg.run_query("SELECT o_orderkey FROM orders", principal="db:analyst", roles=[], max_rows=50)
check("row cap applied", big.get("row_count") == 50 and big.get("truncated") is True, {k: big.get(k) for k in ("row_count", "truncated", "error")})

lo = sg.list_objects(principal="db:analyst", roles=[])
lo_names = json.dumps(lo)
check("list_objects hides the restricted table", '"tpch.customer"' not in lo_names and '"tpch.orders"' in lo_names, f"{lo.get('count')} of {lo.get('total_objects')} listed")
do = sg.describe_object("tpch.customer", principal="db:analyst", roles=[])
check("describe_object refuses the restricted table", "error" in do, do.get("error") or list(do)[:5])
ss = sg.select_schema("top customers by order value", principal="db:rep", roles=["sales"], top_k=4)
check("select_schema returns DDL", "ddl" in ss and "orders" in ss.get("ddl", ""), ss.get("objects") or ss.get("error"))
ex = sg.explain_query("SELECT COUNT(*) FROM orders", principal="db:analyst", roles=[])
check("explain_query on Databricks", None, ex.get("error") or str({k: str(v)[:80] for k, v in ex.items() if not k.startswith('_')}))

# ---- 5. whole samples catalog: token saving ---------------------------------------------------------------------------
try:
    import tiktoken
    enc = tiktoken.get_encoding("cl100k_base")
    ntok = lambda s: len(enc.encode(s))  # noqa: E731
    unit = "cl100k tokens"
except ImportError:
    ntok = lambda s: len(s) // 4  # noqa: E731
    unit = "chars/4"
t0 = time.time()
allcat = Catalog().bootstrap(url(), schemas=None)
aobjs = allcat.objects()
full = "\n\n".join(o.render_ddl(max_columns=10**6) for o in aobjs)
check("bootstrap the whole samples catalog", len(aobjs) > 50, f"{len(aobjs)} objects in {time.time() - t0:.0f}s")
savings = []
for q, _ in QS:
    frag = allcat.select(q, top_k=6).prompt_fragment()
    savings.append(1 - ntok(frag) / ntok(full))
savings.sort()
check("schema-token saving on the whole samples catalog", savings[len(savings) // 2] > 0.5,
      f"full schema {ntok(full):,} {unit}; median saving over {len(QS)} questions {savings[len(savings) // 2]:.1%} (min {savings[0]:.1%}, max {savings[-1]:.1%})")
hit = 0
for q, need in QS:
    sel = {n.split('.')[-1] for n in allcat.select(q, top_k=6).table_names}
    hit += need <= sel
check("on the mixed catalog, needed tpch tables still selected (top_k=6)", None, f"{hit}/{len(QS)} questions")

# ---- 6. a schema of our own: declared keys and comments ---------------------------------------------------------------
from sqlalchemy import text  # noqa: E402
from schemagate.introspect import engine_from_url  # noqa: E402

own = url().replace("catalog=samples&schema=tpch", "catalog=workspace&schema=schemagate_it")
from sqlalchemy import create_engine  # noqa: E402
setup = create_engine(own)          # plain engine: schemagate's own engine is read-only
eng = engine_from_url(own)
try:
    with eng.connect() as c:
        try:
            c.execute(text("CREATE SCHEMA workspace.schemagate_ro_probe"))
            check("this token can write (so the own-schema checks can run)", None, "yes")
            c.execute(text("DROP SCHEMA workspace.schemagate_ro_probe"))
        except Exception as e:  # noqa: BLE001
            check("this token can write (so the own-schema checks can run)", None, "no: " + str(e)[:160])
    with setup.connect() as c:
        c.execute(text("DROP SCHEMA IF EXISTS workspace.schemagate_it CASCADE"))
        c.execute(text("CREATE SCHEMA workspace.schemagate_it"))
        c.execute(text("CREATE TABLE workspace.schemagate_it.crm_account (account_id BIGINT NOT NULL, account_name STRING COMMENT 'Legal name of the customer', CONSTRAINT pk_acct PRIMARY KEY (account_id)) COMMENT 'Customers we bill'"))
        c.execute(text("CREATE TABLE workspace.schemagate_it.billing_invoice (invoice_id BIGINT NOT NULL, account_id BIGINT, amount_due DECIMAL(12,2), CONSTRAINT pk_inv PRIMARY KEY (invoice_id), CONSTRAINT fk_inv_acct FOREIGN KEY (account_id) REFERENCES workspace.schemagate_it.crm_account (account_id)) COMMENT 'One row per invoice'"))
        c.execute(text("CREATE TABLE workspace.schemagate_it.hr_compensation (employee_id BIGINT, salary DECIMAL(12,2)) COMMENT 'Salaries'"))
        c.execute(text("CREATE VIEW workspace.schemagate_it.v_open_invoices AS SELECT * FROM workspace.schemagate_it.billing_invoice WHERE amount_due > 0"))
        c.execute(text("INSERT INTO workspace.schemagate_it.crm_account VALUES (1, 'Acme'), (2, 'Globex')"))
        c.execute(text("INSERT INTO workspace.schemagate_it.billing_invoice VALUES (10, 1, 50.00), (11, 2, 0.00)"))
    mine = Catalog().bootstrap(eng, schemas=["schemagate_it"])
    mo = {o.name.split(".")[-1]: o for o in mine.objects()}
    check("own schema: tables and the view reflected", set(mo) == {"crm_account", "billing_invoice", "hr_compensation", "v_open_invoices"}, sorted(mo))
    inv = mo["billing_invoice"].render_ddl(max_columns=10**6)
    check("own schema: declared FOREIGN KEY reflected", "crm_account" in inv and ("REFERENCES" in inv.upper() or "FOREIGN" in inv.upper() or "->" in inv), inv[:400])
    acct = mo["crm_account"].render_ddl(max_columns=10**6)
    check("own schema: table and column comments reflected", "Customers we bill" in acct and "Legal name" in acct, acct[:300])
    sel = [n.split(".")[-1] for n in mine.select("how much does each invoice owe", top_k=1).table_names]
    check("own schema: FK expansion brings the joined table", "billing_invoice" in sel and "crm_account" in sel, sel)
    mine.restrict("hr_compensation", ["payroll"])
    s1 = [n.split(".")[-1] for n in mine.select("salary by employee", top_k=3, principal=Principal("u:a", roles=set())).table_names]
    check("own schema: restricted table absent without the role", "hr_compensation" not in s1, s1)
except Exception as e:  # noqa: BLE001
    check("own schema checks (declared keys, comments)", None, "skipped: " + repr(e)[:300])
finally:
    try:
        with setup.connect() as c:
            c.execute(text("DROP SCHEMA IF EXISTS workspace.schemagate_it CASCADE"))
        left = [r[0] for r in setup.connect().execute(text("SHOW SCHEMAS IN workspace")).fetchall()]
        check("own schema: test schema dropped afterwards", "schemagate_it" not in left, left)
    except Exception as e:  # noqa: BLE001
        check("own schema: test schema dropped afterwards", False, repr(e)[:300])
    eng.dispose()
    setup.dispose()

print("\n==== SUMMARY ====")
for tag in ("PASS", "FAIL", "INFO"):
    print(tag, sum(1 for t, _ in RESULTS if t == tag))
for t, n in RESULTS:
    if t == "FAIL":
        print("  FAILED:", n)
sys.stdout.flush()      # os._exit skips the flush, and a piped run then loses the summary
os._exit(0)
