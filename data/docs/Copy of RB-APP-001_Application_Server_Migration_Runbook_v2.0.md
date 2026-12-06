# Application Server Migration Runbook
Document ID: RB-APP-001
Version: 2.0
Status: Approved
Applies to: Application Server
Owner: Migration Engineering
Last modified: 2026-09-30

## 1. Purpose
This runbook governs the migration of application-server workloads (for example HR-Payroll,
Finance-GL, CRM-Sales, Procurement) from the client data centre to the target Azure landing
zone. It replaces the v1.3 draft.

## 2. Scope
Applies to every asset with asset type Application Server in the asset inventory. Database
servers that an application depends on are migrated under the database runbook but must be
scheduled in step with the application (see prerequisite 3.2).

## 3. Prerequisites
All five prerequisites must be met and evidenced in the wave readiness review before an
application server is cut over:
1. CMDB record confirmed: the asset, its owner team and its criticality tier are confirmed in the asset inventory.
2. Dependent databases scheduled: every database the application depends on is scheduled in the same wave or an earlier wave.
3. Interface certificates valid: vendor and interface certificates remain valid for at least 30 days after the planned cutover date.
4. UAT sign-off: the business owner has signed off the user-acceptance test plan for the target environment.
5. Backup and rollback: a verified backup exists and the rollback plan has been approved by the wave lead.

## 4. Cutover procedure
4.1 Freeze application changes 48 hours before the cutover window.
4.2 Take a final backup and record its job id in the cutover checklist.
4.3 Stop application services, replicate the final delta and start services in the target.
4.4 Run the smoke-test script and the business owner's test cases.
4.5 Switch DNS and load-balancer pools; keep the source powered off but intact for 7 days.

## 5. Rollback
If smoke tests fail or the business owner rejects the cutover within the window, restore the
source services, revert DNS and raise a P1 ticket against the asset. Rollback decisions are
made by the wave lead.
