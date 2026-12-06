# KB-002 Share permissions lost after file-server migration
Document ID: KB-002
Version: 1.2
Status: Published
Applies to: File Server
Last modified: 2026-08-02

## Symptom
Users get access denied on migrated shares.

## Cause
Robocopy was run without /COPYALL, so NTFS ACLs were not carried over.

## Resolution
Re-run the delta with /COPYALL and compare ACLs against the exported share inventory.
