# schemagate on Databricks

A text-to-SQL agent on Databricks has the same two problems as anywhere else. A
Unity Catalog with a few hundred tables does not fit in a prompt, and nothing
has checked which of those tables the person asking may read.

schemagate reads table and column metadata from a Databricks SQL warehouse,
gives the model only the tables a question needs from the set the caller may
see, and runs the model's SQL read-only. It connects through
[`databricks-sqlalchemy`](https://pypi.org/project/databricks-sqlalchemy/), the
SQLAlchemy dialect Databricks maintains. There is no Databricks-specific
package to install beyond that.

Everything on this page was run against a Databricks SQL warehouse (serverless,
Unity Catalog, the built-in `samples` catalog). The script is
[`benchmarks/databricks/check_databricks.py`](../benchmarks/databricks/check_databricks.py);
what was not tested is listed at the end.

## Install

```bash
pip install "schemagate[mcp]" databricks-sqlalchemy
```

Backtick-quoted names (`` `orders` ``) need a schemagate release after 1.20.0.
On 1.20.0 and earlier, `run_query` refuses a statement that quotes a name with
backticks, because the SQL parser was not told the dialect.

## Connect

The URL is a SQLAlchemy URL. Take the host and HTTP path from the warehouse's
**Connection details** tab, and use a personal access token:

```bash
export SCHEMAGATE_DATABASE_URL="databricks://token:<token>@<workspace-host>?http_path=<http-path>&catalog=samples&schema=tpch"
schemagate-mcp
```

Put the URL in the environment, not on the command line, so the token does not
land in shell history or process listings. `health()` reports the URL with the
token masked.

`catalog=` picks the Unity Catalog catalog. schemagate reads **every schema in
that catalog**; `schema=` only sets the default for unqualified names in SQL.
On the `samples` catalog that is 124 tables across 9 schemas, and reading them
took about 100 seconds on a serverless starter warehouse. One schema
(`samples.tpch`, 8 tables) took about 10 seconds.

From Python you can limit what is read:

```python
from schemagate import Catalog, Principal

cat = Catalog().bootstrap(url, schemas=["tpch"])
sel = cat.select("top 5 customers by total order value in 1995", top_k=6)
print(sel.table_names)
print(sel.prompt_fragment())   # the DDL to put in the model's prompt
```

## What it saves

On the whole `samples` catalog, the full schema is 26,130 tokens (cl100k). With
`top_k=6`, the selection for six test questions cut that by a median of 90.4%
(87.9% to 98.3%).

Read that number together with the next section: a small prompt only helps if
it still holds the tables the question needs.

## Which tables it picks

| Catalog read | Questions with every needed table selected |
|---|---|
| `samples.tpch` only, `top_k=6` | 5 of 6 |
| the whole `samples` catalog, `top_k=6` | 3 of 6 |

On 1.20.0 the second row was 1 of 6, and the saving above was 97.5%: five of
the six slots went to copies of one table, which is a small prompt and a wrong
one. A release after 1.20.0 ranks a copy in a `<schema>_<suffix>` schema
(`tpch_sf10.orders`) below the same table in the base schema (`tpch.orders`),
unless the question names that schema.

Two things explain the misses that remain, and both are worth knowing before
you rely on it:

- **The sample tables declare no keys.** schemagate follows declared foreign
  keys to bring in the tables needed for a join. `samples.tpch` declares none,
  so the one miss was a bridge table (`customer`, between `orders` and
  `nation`). On your own tables, declare `PRIMARY KEY` and `FOREIGN KEY`
  constraints in Unity Catalog, or pass `pin=[...]`, or raise `top_k`.
- **`samples` holds the same tables several times** (`tpch`, `tpch_sf1`,
  `tpch_sf10`, ...), plus unrelated weather and retail data. Copies whose
  schema name does not say they are a variant (`tpcds_sf1` and `tpcds_sf1000`)
  still compete, and so do the unrelated tables. Point schemagate at the
  schemas people actually ask about (`schemas=[...]`) instead of a whole mixed
  catalog.

## Access control

Restrictions are set on the catalog and applied before ranking, so a table the
caller may not read is not a candidate at all:

```python
cat.restrict("tpch.customer", ["sales"])
cat.restrict_column("tpch.supplier", "s_acctbal", ["finance"])

analyst = Principal("okta:analyst", roles=set())
cat.select("customer names and balances", principal=analyst).table_names
# customer is absent; with roles={"sales"} it is present
```

Measured on the warehouse:

- Without the `sales` role, `customer` is absent from the selection,
  `list_objects` and `describe_object`, and `run_query` refuses
  `SELECT c_name FROM customer`. With the role, the same query returns rows.
- Without the `finance` role, `s_acctbal` is absent from the DDL and
  `run_query` refuses a statement that selects it.
- Use the schema-qualified name. In a catalog with several `customer` tables,
  restricting `tpch.customer` leaves `tpch_sf1.customer` readable.

### Take the rules from Unity Catalog

You do not have to write the restrictions by hand. schemagate can read who
holds `SELECT` in Unity Catalog and use that (in a release after 1.20.0):

```bash
export SCHEMAGATE_RESTRICT_FROM_GRANTS=1
schemagate-mcp
```

```python
from schemagate.grants import restrict_from_grants

report = restrict_from_grants(cat, engine, report=True)
print(report)   # databricks: 124 object(s) seen, 0 restricted, 8 public, 0 unmatched, ...
```

It reads `information_schema.table_privileges`, `schema_privileges` and
`catalog_privileges` in the connection's catalog, plus each table's owner.

- A table is then visible to a caller whose roles include a grantee of
  `SELECT` or `ALL PRIVILEGES` on the table, its schema or its catalog, or the
  table's owner. Grantees are Unity Catalog names: a user's e-mail, a group
  name, or a service principal's application id.
- A grant to `account users` means everyone, so that table stays open.
- A table with no grant row is left as it was, and is named in the report.
- **Give the caller its group names.** Unity Catalog does not expose group
  membership through SQL, so schemagate cannot work out that a user belongs to
  a group. Pass the groups as the caller's roles (from your identity provider,
  or the token's `roles` / `groups` claim when the MCP server runs with OAuth).
- `USE CATALOG` and `USE SCHEMA` are not checked by schemagate. The warehouse
  checks them when the query runs.

Measured on the warehouse: the reader returned grants for all 124 tables of
`samples` in about 11 seconds, every table matched, and all came back open to
everyone, which is correct (the whole catalog is granted to `account users`).
A table restricted to one group could not be created with the test token, so
that case is covered by unit tests with rows shaped like the live ones, not by
a live run.

Unity Catalog still enforces its own grants for the identity behind the token,
so schemagate can narrow what a caller sees but never widen it.

## What `run_query` runs and refuses

It ran these, with rows back:

- three-part names (`samples.tpch.orders`), with and without backticks
- `WITH ... SELECT`, `GROUP BY ALL`, `QUALIFY ROW_NUMBER() OVER (...)`,
  `date_trunc`, `YEAR(...)`
- a table in another schema of the same catalog (`samples.nyctaxi.trips`)

Results are capped at 50 rows by default (`max_rows`), and the response says
when it was truncated.

It refused all 22 of these before they reached the warehouse, except where
noted:

| Statement | Why |
|---|---|
| `DELETE`, `UPDATE`, `INSERT`, `DROP`, `CREATE TABLE AS`, `COPY INTO`, `OPTIMIZE`, `VACUUM`, `GRANT`, `SET`, `USE CATALOG` | not a `SELECT` |
| `SELECT 1; DROP TABLE orders` | more than one statement |
| `SELECT * FROM IDENTIFIER('orders')` | runs text as SQL |
| `read_files(...)`, ``delta.`/path` ``, ``parquet.`/path` ``, ``csv.`s3://...` `` | not an object in the catalog |
| `system.information_schema.tables`, `system.access.audit`, `main.default.some_table` | another catalog |
| a restricted table, including with `TIMESTAMP AS OF` | not available to this caller |

One statement was stopped by Databricks, not by schemagate:
`SELECT ai_query(...)` passed schemagate's checks and failed only because the
function was not available on the test warehouse. Where AI functions are
enabled, expect it to run. If that matters to you, do not grant the token's
identity access to model serving endpoints.

`explain_query` returns the Databricks physical plan.

## Limits and what was not tested

- **Read-only at the database level:** not verified. The test token could not
  write at all, so it cannot show whether schemagate's own guard or the
  workspace stopped a write. Treat the `SELECT`-only check above as the guard,
  and give the token an identity that has only `SELECT`.
- **Declared keys and comments:** reflection of `PRIMARY KEY` / `FOREIGN KEY`
  constraints and of table and column comments was not tested, for the same
  reason (no table could be created).
- **Unity Catalog grants:** read, but only the open-to-everyone case was seen
  live (see above). The information schema may show a non-admin identity fewer
  grants than exist; read the grants with an identity that can see them all.
- **Row filters and column masks:** not read by schemagate. The warehouse
  still applies them.
- **Authentication:** personal access token only. OAuth (M2M or U2M) was not
  tested.
- **Selection quality:** six questions on TPC-H sample data. That is a smoke
  test, not a benchmark.
