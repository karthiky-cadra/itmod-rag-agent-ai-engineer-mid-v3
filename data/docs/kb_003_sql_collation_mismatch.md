# KB-003 SQL collation mismatch on target database
Document ID: KB-003
Version: 1.0
Status: Published
Applies to: Database Server
Last modified: 2026-08-19

## Symptom
Application errors on string comparison after a database migration.

## Cause
Target SQL instance created with the default collation instead of the source collation.

## Resolution
Check collation during the pre-migration assessment and create the target instance with the
source collation.
