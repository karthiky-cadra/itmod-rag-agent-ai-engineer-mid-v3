# File Server Migration Runbook
Document ID: RB-FS-002
Version: 1.1
Status: Approved
Applies to: File Server
Owner: Infrastructure
Last modified: 2026-08-21

## 1. Purpose
Migration of SMB file shares from on-premises file servers to Azure Files and SharePoint.

## 3. Prerequisites
1. Share inventory exported, including NTFS permissions and owners.
2. Long path names (over 256 characters) remediated or excluded.
3. Quotas mapped to the target storage account.
4. Users notified 5 business days before cutover.

## 4. Cutover procedure
4.1 Run the final Robocopy delta with /MIR after setting shares read-only.
4.2 Re-point DFS namespace targets to the new location.
4.3 Validate permissions against the exported inventory (see KB-002).
