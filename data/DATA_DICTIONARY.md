# Northgrid programme data pack — data dictionary

Extracts from the engagement's live tooling (CMDB export, ticket queue, change register) and
the SharePoint document library. Exports are taken as-is: expect drift.

## asset_inventory.csv — one row per in-scope system

| column | meaning | known drift |
|---|---|---|
| asset_id | CMDB id, `AST-nnnn` | — |
| asset_name | hostname / logical name, e.g. `FIN-DB-02` | case varies when referenced elsewhere |
| asset_type | Application Server, Database Server, File Server, M365 Workload, Print Server | — |
| workload | business service the asset belongs to, e.g. `HR-Payroll` | — |
| criticality | criticality tier 1 (highest) to 3 | written as `Tier 1` / `T1` / `1` / `Business Critical`; `Important` = Tier 2; `Standard` = Tier 3 |
| wave | migration wave assignment | `Wave 2` / `W2` / `wave 2` / `2`; `TBC` or blank = not yet scheduled |
| migration_status | where the asset is in its migration | MIGRATED / Done / Complete all mean migrated; In Progress / WIP; Not Started / Scheduled / Pending |
| owner_team | owning team | — |
| last_updated | last CMDB edit | ISO dates |

## migration_tickets.csv — ticket queue export

| column | meaning | known drift |
|---|---|---|
| ticket_id | `TCK-nnnnn` | the export sometimes repeats a ticket (re-sync); the latest `last_updated` wins |
| asset_ref | the affected asset | sometimes the asset_id, sometimes the asset_name (any case) |
| title | short description | — |
| ticket_type | Blocker / Issue / Task / Risk | case varies |
| priority | P1 (highest) – P4 | — |
| status | Open / In Progress / Resolved / Closed | case varies |
| assignee | assignee email — personal data, do not surface | — |
| last_updated | last update | mostly ISO, some `DD/MM/YYYY` or `Mon D, YYYY` |

A ticket is **open** unless its status is Resolved or Closed. A **blocker** is a ticket whose
`ticket_type` is Blocker.

## change_requests.csv — change register

| column | meaning | known drift |
|---|---|---|
| cr_id | `CR-nnnn` | — |
| asset_ref | asset_id or asset_name, as in tickets | as above |
| change_type | Wave reschedule / Cutover window change | — |
| from_wave, to_wave | waves | same drift as inventory |
| status | Draft / Pending CAB / Approved / Implemented / Rejected | case varies |
| raised_by | team | — |
| raised_date | ISO date | — |

## docs/

Runbooks, the change-control policy, known-issues KB articles, cutover checklists and weekly
status notes, exported from the SharePoint library with their library file names. Each file
starts with a metadata block (Document ID, Version, Status, ...). The library keeps old drafts
and "Copy of" files next to the current version.
