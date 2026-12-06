# KB-001 DNS TTL not lowered before cutover
Document ID: KB-001
Version: 1.0
Status: Published
Applies to: Application Server
Last modified: 2026-07-15

## Symptom
Users keep reaching the source server for hours after cutover.

## Cause
The DNS record TTL was left at 24 hours.

## Resolution
Lower the TTL to 300 seconds at least 48 hours before the cutover window; restore it after
the hypercare period.
