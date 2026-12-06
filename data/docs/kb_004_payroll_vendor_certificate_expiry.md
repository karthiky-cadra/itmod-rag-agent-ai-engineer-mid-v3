# KB-004 Payroll vendor interface certificate expiry
Document ID: KB-004
Version: 1.1
Status: Published
Applies to: Application Server
Last modified: 2026-11-15

## Symptom
The HR-Payroll outbound interface to the payroll vendor fails TLS handshake; pay files are not
delivered.

## Cause
The client certificate used by the payroll vendor interface expires during the Wave 3 window.
A migrated server presents the old certificate unless it is re-issued for the new host.

## Resolution
Request a renewed certificate from the vendor at least 30 days before cutover (runbook
RB-APP-001 prerequisite 3), install it on the target host and test a non-production pay file.
Track the request as a Blocker ticket against the HR-Payroll application server.
