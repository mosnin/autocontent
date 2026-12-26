from marketer.revenue.experiments import conclusion, result


def row(ref, wins):
    return {
        "reference": ref,
        "gate": "eligible",
        "buyers": 100,
        "early_usd_cents": wins * 100,
        "rate_low": (wins - 5) / 100,
        "rate_high": (wins + 5) / 100,
        "early_won_buyers": wins,
        "per_buyer_cents": wins,
    }


def test_compare_only_registered_versions():
    rows = [row("a", 50), row("b", 10), row("c", 90)]
    score = result(rows, "a", "b", True)
    assert score["result"] == "supported"
    assert len(score["versions"]) == 2
    assert result(rows, "b", "a", True)["result"] == "reversed"
    assert result(rows, "b", "a", False)["result"] == "incomplete_spend"
    rows[0]["gate"] = "claim_review"
    assert result(rows, "a", "b", True) == {"result": "claim_review"}


def test_current_evidence_can_withdraw_a_conclusion():
    periods = [{"result": "supported"}] * 3
    assert conclusion(periods) == "consistent"
    for state, expected in [
        ("pending", "observing"),
        ("uncertain_rates", "inconclusive"),
        ("reversed", "reconsider"),
        ("claim_review", "claim_review"),
    ]:
        assert conclusion(periods[:2] + [{"result": state}]) == expected
