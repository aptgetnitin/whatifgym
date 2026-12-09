"""Strict scorer (training/strict_score.py): perturbed copies catch non-binding differences, not equivalent ones."""
import random

from training.strict_score import (check_unit, equivalent_rewrite, mutant, perturbed_copy, strict_ok)
from whatifgym import get_model
from whatifgym.dsl.apply import scenario_hash
from whatifgym.oracle import solve_scenario
from whatifgym.readings import perturbed_data

M = get_model("factory_planning")
KPIS = M.SCORING_KPIS


def _scenario(**parts) -> dict:
    return {"version": "0.1", "base_model": "factory_planning", **parts}


def _cap(value: float) -> dict:
    return _scenario(rules=[{"measure": "sell", "scope": {}, "sense": "<=", "value": value, "name": "cap"}])


def _unit(gold: dict, *others: dict) -> tuple[dict, dict]:
    cands = {scenario_hash(s): s for s in (gold, *others)}
    unit = {"model": M.name, "gold": gold, "reference": solve_scenario(M, gold).to_dict(), "kpi_keys": KPIS,
            "candidates": cands, "original": [scenario_hash(s) for s in others], "k": 3, "time_limit": 60.0}
    return unit, check_unit(unit)


def test_non_binding_difference_passes_original_but_fails_strict():
    # Arrange: the gold caps total sales just above the base plan's total (11,588.57), so the cap does not bind;
    # the agent writes a cap that can never bind. Same outcome on the base data.
    gold, agent = _cap(11600.0), _cap(1e7)
    # Act
    _, res = _unit(gold, agent)
    out = res["results"]
    # Assert
    assert out[scenario_hash(agent)]["original"] == "match"
    assert not strict_ok(out[scenario_hash(agent)]["copies"])
    assert strict_ok(out[scenario_hash(gold)]["copies"]) and out[scenario_hash(gold)]["copies"] == ["match"] * 3
    assert all(res["data_changed"])


def test_equivalent_rewrite_set_instead_of_scale_is_not_rejected():
    gold = _scenario(data_changes=[{"op": "scale", "table": "process_hours", "column": "hours_per_unit",
                                    "where": {"machine": "grinder", "product": "Prod1"}, "factor": 1.3}])
    rewrite = equivalent_rewrite(gold, M.load_data())
    assert rewrite["data_changes"][0]["op"] == "set" and "factor" not in rewrite["data_changes"][0]
    _, res = _unit(gold, rewrite)
    r = res["results"][scenario_hash(rewrite)]
    assert r["original"] == "match" and r["copies"] == ["match"] * 3


def test_perturbed_copy_keeps_the_cells_the_gold_edits():
    data = M.load_data()
    gold = _scenario(data_changes=[{"op": "scale", "table": "process_hours", "column": "hours_per_unit",
                                    "where": {"machine": "grinder"}, "factor": 1.3},
                                   {"op": "scale_param", "name": "holding_cost", "factor": 2.0}])
    pdata = perturbed_copy(M, data, gold, 0)
    for row, prow in zip(data["process_hours"], pdata["process_hours"]):
        assert (prow["hours_per_unit"] == row["hours_per_unit"]) == (row["machine"] == "grinder")
    assert pdata["params"]["holding_cost"] == data["params"]["holding_cost"]
    assert pdata == perturbed_copy(M, data, gold, 0) != perturbed_copy(M, data, gold, 1)
    assert perturbed_data(M, data, random.Random(1)) != data   # the helper reused does perturb this model


def test_mutant_changes_one_number_deterministically():
    gold = _cap(11600.0)
    (mut, site), again = mutant(gold), mutant(gold)
    assert site == "rules.0.value" and mut["rules"][0]["value"] == 11600.0 * 1.2 and again[0] == mut
    logic = _scenario(logic=[{"at_least": 1, "of": [{"measure": "make", "scope": {"product": "Prod1"},
                                                      "sense": "<=", "value": 0}]}])
    mut, site = mutant(logic)
    assert mut != logic and site in ("logic.0.at_least", "logic.0.of.0.value")
    assert mutant(_scenario(relax=[{"constraint": "x"}])) is None


def test_strong_perturbation_jitters_integers_but_not_keys_orders_or_efficiency_above_one():
    from training.strict_score import strong_perturbed_data

    data = M.load_data()
    p = strong_perturbed_data(M, data, random.Random(3))
    assert [r["order"] for r in p["months"]] == [r["order"] for r in data["months"]]          # order-like
    assert [r["product"] for r in p["products"]] == [r["product"] for r in data["products"]]  # keys
    assert any(a["max_sales"] != b["max_sales"] for a, b in zip(p["max_sales"], data["max_sales"]))
    assert all(isinstance(r["max_sales"], int) and (r["max_sales"] > 0) == (o["max_sales"] > 0)
               for r, o in zip(p["max_sales"], data["max_sales"]))
    battery = get_model("battery_scheduling")
    bdata = battery.load_data()
    for seed in range(20):
        params = strong_perturbed_data(battery, bdata, random.Random(seed))["params"]
        assert params["discharge_efficiency"] <= 1 and params["charge_efficiency"] <= 1
