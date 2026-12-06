from pathlib import Path

import pytest

from src.data import Registers, norm_date, norm_tier, norm_wave

DATA = Path(__file__).resolve().parent.parent / "data"


@pytest.fixture(scope="module")
def reg():
    return Registers(DATA)


@pytest.mark.parametrize("raw,expected", [("Wave 2", 2), ("W2", 2), ("wave 2", 2), ("2", 2),
                                          (" w3 ", 3), ("TBC", None), ("", None)])
def test_norm_wave(raw, expected):
    assert norm_wave(raw) == expected


@pytest.mark.parametrize("raw,expected", [("Tier 1", 1), ("T1", 1), ("1", 1),
                                          ("Business Critical", 1), ("Important", 2),
                                          ("Standard", 3), ("tier-3", 3), ("gold", None)])
def test_norm_tier(raw, expected):
    assert norm_tier(raw) == expected


def test_norm_date_formats():
    assert norm_date("2026-11-03") == norm_date("03/11/2026") == norm_date("Nov 3, 2026")


def test_ticket_dedup_and_reference_reconciliation(reg):
    assert reg.dq["ticket_duplicates"] == {"rows": 11, "of": 360, "unique": 349}
    assert reg.dq["ticket_refs_by_name"]["rows"] == 153
    assert reg.dq["cr_refs_by_name"]["rows"] == 34
    assert reg.dq["ticket_refs_unresolved"]["rows"] == 0


def test_wave2_share_uses_normalised_labels(reg):
    s = reg.wave_summary(2)
    assert (s["total"], s["migrated"], s["migrated_pct"]) == (60, 24, 40.0)


def test_hr_payroll_wave3_open_blockers(reg):
    ids = [b["ticket_id"] for b in reg.open_blockers(workload="HR-Payroll", wave=3)]
    assert ids == ["TCK-10001", "TCK-10002", "TCK-10003"]  # duplicate TCK-10001 row collapsed


def test_findb02_resolves_by_name_any_case(reg):
    a = reg.get_asset("fin-db-02")
    assert (a["tier"], a["tier_raw"], a["wave"], a["wave_raw"]) == (1, "Business Critical", 2, "W2")
