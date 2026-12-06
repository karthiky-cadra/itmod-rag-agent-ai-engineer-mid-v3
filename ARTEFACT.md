# Artefact: Northgrid register reconciliation report

All figures are computed in code from the unedited files in `data/` and can be regenerated
with `python -m src.solution report` (cleaning logic: `src/data.py`; checked by
`tests/test_data.py`). Source rows: asset inventory 180, ticket register 360, change requests
120.

## (a) Open blocker tickets for the HR-Payroll Wave 3 migration: **3**

| ticket | title | asset (as referenced in the raw file) | priority |
|---|---|---|---|
| TCK-10001 | Dependent database HR-PAY-DB-01 not scheduled in any wave | HR-PAY-APP-01 (`AST-1104`, by id) | P1 |
| TCK-10002 | Payroll vendor interface certificate expires mid-wave | HR-PAY-APP-01 (`HR-PAY-APP-01`, by name) | P1 |
| TCK-10003 | UAT sign-off pending from HR business owner | HR-PAY-WEB-01 (`AST-1129`, by id) | P2 |

How the set is derived:

1. HR-Payroll Wave 3 = inventory assets with workload HR-Payroll whose normalised wave is 3:
   HR-PAY-APP-01 (`Wave 3`) and HR-PAY-WEB-01 (`W3`). HR-PAY-DB-01 has wave `TBC`, which is
   what TCK-10001 is about.
2. Tickets are joined to assets after reconciling `asset_ref` (rule in (c)).
3. Open = status not Resolved/Closed after case-folding; blocker = ticket_type Blocker after
   case-folding (`Blocker`, `blocker`, `BLOCKER`).
4. **Deduplication rule:** one row per ticket_id (trimmed, upper-cased). When a ticket_id
   appears more than once, the row with the latest `last_updated` (parsed from mixed date
   formats) is kept; ties keep the first row seen. The export repeats tickets on re-sync, so
   the same id means the same ticket. Content fields are not compared because the duplicates
   differ only in label case.

The raw register shows **four** open-blocker rows for these assets. The fourth is a second
TCK-10001 row (`OPEN` / `blocker`, last updated 2026-11-11) duplicating the 2026-11-18 row
(`Open` / `Blocker`) with status-case drift; the rule collapses it. Excluded on purpose:
TCK-10004 (blocker but `Resolved`) and TCK-10005 (open but a `Task`, not a blocker).

Two shortcuts give a wrong answer. Joining on asset ids only, without dedup, also returns
"3", but the set is wrong: TCK-10001 twice and no TCK-10002, because TCK-10002 references the
asset by name. Filtering on the exact raw labels `Open` / `Blocker` returns 1.

## (b) Top-3 data-quality fixes, ranked by rows affected

| rank | fix | rows affected | detail |
|---|---|---|---|
| 1 | Label normalisation: wave, criticality tier, migration/ticket/CR status, ticket type | **373** | 156 of 180 inventory rows, 144 of 360 ticket rows, 73 of 120 change requests carry at least one non-canonical spelling |
| 2 | Mixed asset references: `asset_ref` holds an asset name instead of an asset_id | **187** | **153 of 360** ticket rows and **34 of 120** change requests; all 187 reconciled, 0 unresolved |
| 3 | Duplicate ticket rows removed | **11** | **360 raw rows -> 349 unique tickets** (TCK-10001, -10021, -10038, -10055, -10077, -10095, -10122, -10201, -10215, -10282, -10301) |
| (4) | Mixed date formats in ticket `last_updated` | 9 | `DD/MM/YYYY` and `Mon D, YYYY` converted to ISO; needed for the dedup tie-break |

Label maps used (from `DATA_DICTIONARY.md`):

- wave: `Wave 2` / `W2` / `wave 2` / `2` -> 2; `TBC` / blank -> not scheduled
- tier: `Tier 1` / `T1` / `1` / `Business Critical` -> 1; `Important` -> 2; `Standard` -> 3
- migration status: `MIGRATED` / `Done` / `Complete` / `migrated` -> MIGRATED;
  `In Progress` / `IN PROGRESS` / `WIP` -> IN_PROGRESS; `Not Started` / `Scheduled` /
  `Pending` -> NOT_STARTED
- ticket status and type: case-folded; CR status `Pending CAB` / `pending cab` ->
  PENDING_APPROVAL

A row counts once per fix even if several of its columns drift. A label outside these maps is
logged and left unmapped instead of guessed; there are none in this pack.

## (c) Rule for reconciling mixed asset references (tickets and change requests)

For every `asset_ref` in `migration_tickets.csv` and `change_requests.csv`:

1. Trim whitespace. If the value matches `AST-<digits>` (any case), treat it as an asset_id,
   upper-case it, and accept it only if that id exists in the inventory.
2. Otherwise treat it as an asset name. Build a key by lower-casing and stripping every
   non-alphanumeric character (`hr-pay-app-01` -> `hrpayapp01`) and look it up in a
   name-key -> asset_id map built from the inventory (asset names are unique under this key,
   enforced by a UNIQUE constraint).
3. Store the resolved `asset_id` as the join key and keep the raw value in `asset_ref_raw` for
   traceability. Unresolved references would stay NULL and be counted. All 480 references
   resolve.

The inventory is the single source of identity: every ticket and CR query joins on
`asset_id`, never on the raw text.

## (d) Migrated share of Wave 2: **40% (24 of 60)**

- Denominator: inventory assets whose normalised wave is 2: **60** (raw labels `Wave 2` 25,
  `W2` 15, `wave 2` 10, `2` 10).
- Numerator: those whose normalised status is MIGRATED: **24** (`MIGRATED` 10, `Done` 6,
  `Complete` 5, `migrated` 3).
- Share = 24 / 60 = **40.0%**. The rest of Wave 2 is 20 in progress and 16 not started.
- Computed from the asset inventory only, one row per asset (asset_id is unique there), by
  `Registers.wave_summary(2)` (a SQL `GROUP BY` over the cleaned table).

Without normalisation the answer is badly off: counting only rows labelled exactly `Wave 2`
and `MIGRATED` gives 6 of 25 (24%).
