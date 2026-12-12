import pytest

from clale_core import evo


def test_lvi_uci_eci_and_activation_probability():
    lvi = evo.latent_value_index({
        "demand": 80, "supply": 70, "regulatory": 60,
        "complementarity": 90, "geography": 50, "activation": 70,
    })
    assert lvi == pytest.approx(70.5)
    assert evo.unused_capacity(10000, 3000) == 30
    assert evo.economic_complementarity(0.9, 0.8, 0.7, 0.6) == pytest.approx(0.3024)
    assert evo.activation_probability(0.9, True, 0.8, 0.7, 0.6) == pytest.approx(0.3024)
    assert evo.activation_probability(0.9, False, 0.8, 0.7, 0.6) == 0


def test_eop_portfolio_mgi_and_ranking():
    eop = evo.opportunity_priority(70, 0.3024, 80, 90, True)
    assert 0 <= eop <= 100
    assert evo.opportunity_priority(70, 0.3024, 80, 90, False) == 0
    assert evo.portfolio_category(80, 0.9) == "Immediate"
    assert evo.portfolio_category(50, 0.5, uncertainty=0.8) == "High Uncertainty"
    assert evo.market_gap_index(0.8, 0.7, 0.6, 0.5) == pytest.approx(0.168)
    ranked = evo.rank_opportunities([
        {"id": "B", "eop": 10},
        {"id": "A", "eop": 10},
        {"id": "C", "eop": 20},
    ])
    assert [x["id"] for x in ranked] == ["C", "A", "B"]
