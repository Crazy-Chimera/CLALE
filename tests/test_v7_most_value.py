import pytest

from clale_core import most_value


def test_contribution_score_shares_and_example():
    values = {"D": 0.8, "A": 0.6, "R": 0.8, "E": 0.7, "V": 0.9}
    cs = most_value.contribution_score(values)
    assert 0 <= cs <= 1
    shares = most_value.contribution_shares({"A": 0.8, "B": 0.6, "C": 1.2})
    assert shares["C"] == pytest.approx(0.46153846153846156)
    assert sum(shares.values()) == pytest.approx(1)


def test_eav_npv_and_evidence():
    assert most_value.eav(1_000_000, 200_000, 100_000) == 700_000
    assert most_value.eav_npv([100, 100], 0.1) == pytest.approx(190.9090909090909)
    confidence, level = most_value.evidence_confidence(0.9, 0.8, 1.0, "E3")
    assert confidence == pytest.approx(0.72)
    assert level == "E3"


def test_dci_gate_kab_phi_and_lvde():
    assert most_value.dci_score(0.2) == pytest.approx(0.8)
    checks = {
        "legal_admissible": True, "consent_complete": True,
        "data_authorized": True, "conflict_of_interest_clear": True,
        "evidence_conflict_free": True, "duplicate_free": True,
    }
    assert most_value.most_value_gate(checks) == "PASS"
    assert most_value.most_value_gate(dict(checks, legal_admissible=False)) == "BLOCKED"

    kab = most_value.kab_score(36, 12, 1, 1, 1)
    assert 0 <= kab <= 100
    phi = most_value.phi_value(140000, 50000, kab, 6, 0.8, 0.9)
    assert phi > 190000
    assert most_value.latent_value_index(0.8, 0.7, 0.6, 0.9) == pytest.approx(75)
