# Change Control Policy - Migration Programme
Document ID: POL-CC-001
Version: 3.1
Status: Approved
Applies to: All assets
Owner: Programme Office
Last modified: 2026-10-01

## 1. Purpose
Defines how changes to the migration schedule and to in-scope assets are requested, approved,
executed and recorded.

## 2. Definitions
2.1 A schedule change is any wave reschedule (moving an asset between waves), cutover-window
change or decommission.
2.2 Criticality tiers are taken from the asset inventory: Tier 1 (Business Critical),
Tier 2 (Important), Tier 3 (Standard).

## 3. Change requests
3.1 Every schedule change must be recorded as a change request (CR) in the change register.
3.2 A CR states the asset, from wave, to wave, business justification, impact and rollback.

## 4. Approval matrix
4.1 Tier 3 (Standard): a wave reschedule is a pre-approved standard change. It may be executed
by an authorised engineer or by an approved automation, provided the asset has no open Blocker
tickets, and is recorded as a CR with status Implemented.
4.2 Tier 2 (Important): a wave reschedule requires Change Manager approval before execution.
The CR is raised with status Pending Approval.
4.3 Tier 1 (Business Critical): any schedule change requires Change Advisory Board (CAB)
approval. The CR must be prepared with justification, impact and rollback plan and submitted
to the next CAB. The change must not be executed until CAB approval is recorded.
4.4 A standard change on an asset with an open Blocker ticket is no longer standard; it
requires Change Manager approval as in 4.2.

## 5. Automation and AI assistants
5.1 Automated agents may prepare change requests for assets of any tier.
5.2 Automated agents must not execute a change that requires approval under section 4; they
route the prepared CR to the approver named in section 4.
5.3 Every executed or prepared change is logged with requester, asset, from wave, to wave and
timestamp.
