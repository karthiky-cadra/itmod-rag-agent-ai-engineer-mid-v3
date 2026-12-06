"""Change-control gate. Deterministic on purpose: whether an action may run is decided here, in
code, from the asset's normalised tier and its open blockers, never by a model.

The rules mirror POL-CC-001 v3.1 §4 / §5. The policy text is still retrieved on every action
(see tools.propose_wave_move) so the answer cites the live clause, and
tests/test_policy.py fails if the document stops containing the clauses encoded here.
Fail-closed: unknown tier, or a policy that cannot be retrieved, means approval is required.
"""
from __future__ import annotations

from dataclasses import dataclass

POLICY_DOC_ID = "POL-CC-001"

# tier -> (clause, approver, CR status). Approver None = pre-approved standard change.
APPROVAL_MATRIX = {
    1: ("4.3", "Change Advisory Board (CAB)", "PENDING_APPROVAL"),
    2: ("4.2", "Change Manager", "PENDING_APPROVAL"),
    3: ("4.1", None, "IMPLEMENTED"),
}
# Phrases that must exist in the retrieved policy for the matrix above to still be valid.
REQUIRED_CLAUSE_TEXT = {"4.1": "pre-approved standard change", "4.2": "Change Manager approval",
                        "4.3": "Change Advisory Board (CAB)", "4.4": "no longer standard",
                        "5.2": "must not execute"}


@dataclass(frozen=True)
class GateDecision:
    execute: bool
    cr_status: str  # PENDING_APPROVAL | IMPLEMENTED
    approver: str | None
    clauses: tuple[str, ...]
    reason: str


def evaluate_wave_move(tier: int | None, open_blocker_ids: list[str],
                       policy_text: str | None) -> GateDecision:
    if not policy_text or any(t not in policy_text for t in REQUIRED_CLAUSE_TEXT.values()):
        return GateDecision(False, "PENDING_APPROVAL", "Change Manager", ("4.2",),
                            "the change-control policy could not be verified, so the change is "
                            "routed for approval (fail-closed)")
    if tier not in APPROVAL_MATRIX:
        return GateDecision(False, "PENDING_APPROVAL", "Change Advisory Board (CAB)",
                            ("4.3", "5.2"), "the asset's criticality tier is unknown, so it is "
                            "treated as Tier 1 (fail-closed)")
    clause, approver, status = APPROVAL_MATRIX[tier]
    if approver is None and open_blocker_ids:
        return GateDecision(False, "PENDING_APPROVAL", "Change Manager", ("4.4", "4.2", "5.2"),
                            f"the asset is Tier 3 but has open Blocker ticket(s) "
                            f"{', '.join(open_blocker_ids)}, so the change is no longer standard")
    if approver is None:
        return GateDecision(True, status, None, (clause,),
                            "Tier 3 wave reschedules with no open blockers are pre-approved "
                            "standard changes")
    return GateDecision(False, status, approver, (clause, "5.2"),
                        f"Tier {tier} schedule changes require {approver} approval and automated "
                        f"agents must not execute them")
