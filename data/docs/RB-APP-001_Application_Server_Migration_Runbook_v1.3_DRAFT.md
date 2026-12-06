# Application Server Migration Runbook (DRAFT)
Document ID: RB-APP-001
Version: 1.3
Status: Draft - superseded
Applies to: Application Server
Owner: Migration Engineering
Last modified: 2026-06-12

## 1. Purpose
Draft runbook for application-server migrations. Under review.

## 3. Prerequisites
Before an application server is cut over:
1. CMDB record confirmed for the asset and its owner team.
2. Interface certificates valid through the cutover date.
3. UAT sign-off from the business owner.
4. Verified backup and an agreed rollback plan.

## 4. Cutover procedure
Stop services, replicate, start in target, run smoke tests, switch DNS.
