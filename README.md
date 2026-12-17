# schema-drift-sentinel

A gatekeeper for daily file loads. Before a CSV file goes into the warehouse, it is checked against a **data contract**: a small JSON file that says which columns the table expects, their types, which ones may be empty, and the rules their values must follow. The checker also compares today's file with **the last file that loaded**, so slow drift shows up early.

Every difference is labelled:

- **safe**: the load goes ahead. Examples: a new column, columns in a new order, a renamed column the contract already knows about, text that got longer than the column allows. Where the warehouse needs a change, the checker writes the Snowflake `ALTER TABLE` for a person to review.
- **breaking**: nothing loads. Examples: a required column is gone, a column was renamed without warning, numbers turned into text. A person decides what happens next.

Rows that break a rule (a negative amount, a status nobody has heard of, a duplicate order number) go to a **quarantine** table with the reasons, and the good rows still load. If too many rows are bad, or the newest date in the file is too old, the whole file is held back. Each run writes a JSON report and a Markdown report.

It runs offline with the Python standard library. SQLite stands in for Snowflake, and the Snowflake SQL is generated as text.

## Architecture

```mermaid
flowchart TB
    subgraph Inputs
        CSV["Daily CSV file<br/>orders_2026-12-16.csv"]
        CONTRACT["Data contract<br/>contracts/orders.contract.json"]
    end

    subgraph Checks["drift_sentinel package"]
        READ["pipeline.read_csv<br/>header + rows, SHA-256 of the bytes"]
        PROFILE["infer.profile<br/>guess each column's type,<br/>count empties, longest value, sample"]
        CDIFF["drift.compare_to_contract<br/>added / removed / renamed /<br/>retyped / widened / reordered<br/>labelled safe or breaking"]
        PDIFF["drift.compare_to_previous<br/>day-over-day changes,<br/>null spikes (info only)"]
        RULES["validate.validate_rows<br/>required, type, allowed values,<br/>range, pattern, length, duplicate key"]
        FRESH["validate.freshness_age_days<br/>is the newest date recent enough?"]
        DECIDE{"pipeline.run_load<br/>decide"}
        SQL["snowflake_sql<br/>ALTER TABLE suggestions<br/>CREATE TABLE from contract"]
    end

    subgraph Warehouse["SQLite warehouse (Snowflake stand-in)"]
        TABLE[("orders<br/>target table")]
        QUAR[("_quarantine<br/>bad rows + reasons")]
        SNAP[("_schema_snapshots<br/>profile of every file")]
        RUNS[("_load_runs<br/>one row per file + outcome")]
    end

    subgraph Outputs
        JSON["reports/orders_DATE.json"]
        MD["reports/orders_DATE.md"]
    end

    CSV --> READ --> PROFILE
    CONTRACT --> CDIFF
    CONTRACT --> RULES
    PROFILE --> CDIFF
    SNAP -- "last loaded profile" --> PDIFF
    PROFILE --> PDIFF
    SNAP -- "old values help spot renames" --> CDIFF
    CDIFF --> DECIDE
    CDIFF --> SQL
    READ --> RULES --> FRESH --> DECIDE
    PDIFF --> DECIDE
    DECIDE -- "good rows" --> TABLE
    DECIDE -- "bad rows" --> QUAR
    DECIDE --> SNAP
    DECIDE --> RUNS
    RUNS -- "same file hash already loaded?" --> DECIDE
    DECIDE --> JSON
    DECIDE --> MD
    SQL --> JSON
    SQL --> MD
```

## One load, step by step

```mermaid
flowchart TD
    A([Start: contract + CSV file]) --> B[Read bytes, compute SHA-256]
    B --> C{Same file already loaded?}
    C -- yes --> C1[SKIPPED_DUPLICATE<br/>nothing changes]
    C -- no --> D[Parse CSV: header + rows]
    D --> E{Empty file?}
    E -- yes --> X[BLOCKED]
    E -- no --> F[Profile columns:<br/>inferred type, empties, longest value]
    F --> G[Compare with contract]
    F --> H[Compare with last loaded file<br/>early warning only]
    G --> I{Any breaking change?}
    I -- yes --> X
    I -- no --> J[Check every row against the rules]
    J --> K{Newest date older than<br/>freshness limit?}
    K -- yes --> X
    K -- no --> L{Bad rows above<br/>max_quarantine_rate?}
    L -- yes --> X
    L -- no --> M[One transaction:<br/>good rows into table,<br/>bad rows into _quarantine,<br/>snapshot + run row]
    M --> N{Any bad rows?}
    N -- no --> O[LOADED]
    N -- yes --> P[LOADED_WITH_QUARANTINE]
    X --> Q[Record snapshot + run row<br/>table untouched]
    O --> R[Write JSON + Markdown report<br/>with suggested Snowflake SQL]
    P --> R
    Q --> R
    C1 --> R
```

## Try it

```bash
python -m pip install -e ".[dev]"
python -m pytest -q
drift-sentinel demo                 # loads five example days into an in-memory database
drift-sentinel demo --reports out   # same, and writes a report per day into out/
```

Output of the demo, trimmed:

```text
orders_2026-12-14.csv    LOADED                  in=8   loaded=8   quarantined=0   breaking=0 safe=0
orders_2026-12-15.csv    LOADED_WITH_QUARANTINE  in=10  loaded=8   quarantined=2   breaking=0 safe=2
    [safe] added channel: new column channel (string); it is kept out of the table until the contract adds it
    [safe] reordered *: columns arrive in a different order; loading by name (not by position) keeps this harmless
    sql> ALTER TABLE ORDERS ADD COLUMN CHANNEL VARCHAR(16);
orders_2026-12-16.csv    LOADED_WITH_QUARANTINE  in=10  loaded=9   quarantined=1   breaking=0 safe=4
    [safe] renamed customer_id: source now calls it customer_ref; the contract lists that as an alias, so it loads into customer_id
    [safe] widened coupon_code: longest coupon_code is 18 characters, contract allows 12; ...
    sql> ALTER TABLE ORDERS ALTER COLUMN COUPON_CODE SET DATA TYPE VARCHAR(32);
orders_2026-12-17.csv    BLOCKED                 in=6   loaded=0   quarantined=0   breaking=1 safe=3
    [breaking] retyped amount: amount should be number but the file's values look like string; ...
orders_2026-12-18.csv    BLOCKED                 in=6   loaded=0   quarantined=0   breaking=1 safe=3
    [breaking] renamed order_id: order_id is missing and orderid looks like its new name; add "aliases": ["orderid"] ...
```

The five example days tell one story:

| Day | What the source system did | Result |
|---|---|---|
| Dec 14 | Clean file | LOADED |
| Dec 15 | Added a `channel` column, shuffled column order, sent a negative amount and an unknown status | LOADED_WITH_QUARANTINE, `ADD COLUMN` suggested |
| Dec 16 | Renamed `customer_id` to `customer_ref` (declared alias), dropped optional `is_gift`, sent an 18-character coupon code | LOADED_WITH_QUARANTINE, `SET DATA TYPE VARCHAR(32)` suggested |
| Dec 17 | Amounts arrive as `12.50 USD` text | BLOCKED |
| Dec 18 | `order_id` arrives as `orderid` with no warning | BLOCKED, with the alias that would accept it |

Other commands:

```bash
drift-sentinel run   --contract contracts/orders.contract.json --file examples/orders/orders_2026-12-14.csv --db wh.db --reports reports
drift-sentinel check --contract contracts/orders.contract.json --file examples/orders/orders_2026-12-17.csv   # dry run, writes nothing
drift-sentinel history --db wh.db --table orders
drift-sentinel ddl --contract contracts/orders.contract.json                                                   # Snowflake CREATE TABLE
```

`run` exits with 0 when the file loaded (with or without quarantine) or was a duplicate, 2 when it was blocked, and 3 when the contract itself is wrong, so a scheduler can stop downstream jobs on a blocked file.

## The contract

```json
{
  "table": "orders",
  "version": 1,
  "primary_key": ["order_id"],
  "freshness": {"column": "order_date", "max_age_days": 2},
  "max_quarantine_rate": 0.25,
  "columns": [
    {"name": "order_id", "type": "integer", "nullable": false, "minimum": 1},
    {"name": "customer_id", "type": "string", "nullable": false, "pattern": "C\\d{5}", "aliases": ["customer_ref"]},
    {"name": "status", "type": "string", "nullable": false, "max_length": 12,
     "allowed": ["placed", "shipped", "delivered", "cancelled", "returned"]}
  ]
}
```

Types: `integer`, `number`, `string`, `boolean`, `date`, `timestamp`. Rules: `nullable`, `allowed`, `minimum`, `maximum`, `pattern`, `max_length`, `aliases`. The contract is checked when it loads, so a typo in it fails loudly instead of letting everything through.

## How changes are labelled

| Change | Label | Why |
|---|---|---|
| New column in the file | safe | Known columns still load; the new one waits for the contract. `ADD COLUMN` suggested. |
| Columns in a new order | safe | The loader matches by name, not position. |
| Rename listed in `aliases` | safe | The contract owner already agreed to it. |
| Optional column missing | safe | It loads as empty. |
| Text longer than `max_length` | safe | Snowflake can lengthen a VARCHAR in place. Long rows are quarantined until the contract changes. |
| Required column missing | breaking | Every row would fail. |
| Rename not in `aliases` | breaking | Guessing could load data into the wrong column. The report names the alias that would accept it. |
| Values no longer fit the type | breaking | Snowflake can't turn text into a number in place; this needs a new column and a backfill. |
| Same column name twice | breaking | The values can't be told apart. |

Day-over-day changes (renames, type moves, a column suddenly going empty) are reported as **info** and never block a load.

## Layout

```text
drift_sentinel/
  contract.py      load and check the contract
  infer.py         parse cells into types, profile a file
  drift.py         compare with the contract and with the last load
  validate.py      row rules, primary key, freshness
  snowflake_sql.py CREATE TABLE and ALTER TABLE text
  warehouse.py     SQLite target table, quarantine, snapshots, run log
  pipeline.py      one load end to end
  report.py        JSON and Markdown reports
  cli.py           drift-sentinel command
contracts/         example contract
examples/orders/   five example days
tests/             pytest suite
```

## In Snowflake

The same design maps onto Snowflake like this: files land in a stage, `COPY INTO ... MATCH_BY_COLUMN_NAME = CASE_INSENSITIVE` loads by name (so reordered columns don't matter), `ON_ERROR = CONTINUE` with `VALIDATE()` or an error table plays the quarantine role, `INFER_SCHEMA` gives the profile, and the generated `ALTER TABLE` statements adopt safe changes. Snowflake's own `ENABLE_SCHEMA_EVOLUTION` can add new columns automatically; this project keeps a person in the loop for every change instead, because a contract is a promise between two teams.

## License

MIT
