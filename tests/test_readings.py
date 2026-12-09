"""Readings labels (twin vs ask_relevant), the "cost" ask policy and the question-sensitive planner."""
import pytest

from whatifgym import get_model
from whatifgym.env import VAGUE_REPLY, WhatIfEnv, planner_reply
from whatifgym.oracle import solve_scenario
from whatifgym.readings import MAX_READINGS, label_task, readings
from whatifgym.scoring import ASK_COST, score_episode
from whatifgym.tasks import Task

M = get_model("factory_planning")
KPIS = ["profit", "holding_cost", "sales_contribution"]


def _task(scenario: dict, answer: str = "precise", hint: str = "") -> Task:
    scenario = {"version": "0.1", "base_model": "factory_planning", **scenario}
    return Task(id="t-1", family="under_specified", model="factory_planning", question="What if we cap it?",
                scenario=scenario, reference=solve_scenario(M, scenario).to_dict(), kpi_keys=KPIS,
                clarification={"answer": answer, "question_hint": hint, "source_template": "test"})


def _cap(value: float) -> dict:
    return {"rules": [{"measure": "store", "scope": {}, "sense": "<=", "value": value, "name": "cap"}]}


def test_non_binding_cap_is_a_twin():
    label = label_task(_task(_cap(10 ** 7)))
    assert label.label == "twin" and label.valid == label.matching > 0


def test_binding_cap_is_ask_relevant():
    label = label_task(_task(_cap(550)))
    assert label.label == "ask_relevant" and label.matching < label.valid


def test_hidden_row_adds_row_readings_deterministically():
    change = {"op": "scale", "table": "max_sales", "column": "max_sales",
              "where": {"product": "Prod7", "month": "Jun"}, "factor": 0.6}
    shown = _task({"data_changes": [change]}, hint="Does the market limit go up or down?")
    hidden = _task({"data_changes": [change]}, hint="Which market limit row, and what is the new market limit?")
    factors = [r["data_changes"][0]["factor"] for r in readings(shown)]
    assert 0.6 not in factors and any(f > 1 for f in factors) and any(f < 0.6 for f in factors)  # both directions
    rows = readings(hidden)
    assert len(rows) == MAX_READINGS and rows == readings(hidden)
    assert any(r["data_changes"][0]["where"] != change["where"] for r in rows)


def test_cost_policy_arithmetic():
    ref = solve_scenario(M, {"version": "0.1", "data_changes": []}).to_dict()
    cost = lambda **kw: score_episode(ref, ref, valid_dsl=True, ask_policy="cost", **kw)  # noqa: E731
    assert cost(asked=False, ask_needed=True).reward == 1.1           # no zero for answering directly
    assert cost(asked=True, ask_needed=True).reward == round(1.1 - ASK_COST, 6)
    assert cost(asked=True, ask_needed=False).reward == round(1.1 - ASK_COST, 6)
    s = cost(asked=False, ask_needed=True)
    assert s.correct and not s.route_correct
    wrong = score_episode(ref, None, valid_dsl=True, asked=True, ask_needed=True, ask_policy="cost")
    assert wrong.reward == round(0.1 - ASK_COST, 6)
    with pytest.raises(ValueError):
        score_episode(ref, ref, valid_dsl=True, asked=False, ask_needed=False, ask_policy="nope")


def test_default_policy_is_unchanged():
    ref = solve_scenario(M, {"version": "0.1", "data_changes": []}).to_dict()
    for asked in (False, True):
        for needed in (False, True):
            a = score_episode(ref, ref, valid_dsl=True, asked=asked, ask_needed=needed)
            b = score_episode(ref, ref, valid_dsl=True, asked=asked, ask_needed=needed, ask_policy="required")
            assert a == b
    assert score_episode(ref, ref, valid_dsl=True, asked=False, ask_needed=True).reward == 0.0


def test_env_threads_the_cost_policy():
    task = _task(_cap(550))
    env = WhatIfEnv([task], ask_policy="cost")
    env.reset(task)
    _, reward, done, info = env.step({"type": "scenario", "scenario": task.scenario})
    assert done and reward == 1.1 and not info["score"]["route_correct"]


def test_ask_cost_is_configurable_and_defaults_to_the_constant():
    ref = solve_scenario(M, {"version": "0.1", "data_changes": []}).to_dict()
    cost = lambda **kw: score_episode(ref, ref, valid_dsl=True, ask_policy="cost", ask_needed=True, **kw)  # noqa: E731
    assert cost(asked=True, ask_cost=0.2).reward == pytest.approx(0.9)       # 1.1 - 0.2
    assert cost(asked=False, ask_cost=0.2).reward == pytest.approx(1.1)      # not asking is not charged
    assert cost(asked=True).reward == cost(asked=True, ask_cost=ASK_COST).reward == pytest.approx(1.05)
    wrong = score_episode(ref, None, valid_dsl=True, asked=True, ask_needed=True, ask_policy="cost", ask_cost=0.2)
    assert wrong.reward == 0.0                                                # 0.1 - 0.2, floored at 0
    required = score_episode(ref, ref, valid_dsl=True, asked=True, ask_needed=False, ask_cost=0.9)
    assert required.reward == pytest.approx(0.9)                              # "required" ignores ask_cost

    task = _task(_cap(550))
    for ask_cost, expected in ((0.2, 0.9), (None, 1.05)):
        env = WhatIfEnv([task], ask_policy="cost") if ask_cost is None else WhatIfEnv([task], ask_policy="cost",
                                                                                   ask_cost=ask_cost)
        env.reset(task)
        env.step({"type": "ask", "text": "At what level?"})
        _, reward, done, _ = env.step({"type": "scenario", "scenario": task.scenario})
        assert done and reward == pytest.approx(expected)
    for bad in (-0.1, 1.5, "0.2", True, None):
        with pytest.raises(ValueError):
            WhatIfEnv([task], ask_cost=bad)


def test_planner_cue_word_routing():
    change = {"op": "scale", "table": "max_sales", "column": "max_sales",
              "where": {"product": "Prod7", "month": "Jun"}, "factor": 0.6}
    task = _task({"data_changes": [change]}, answer="Demand for Prod7 is 40% lower in June.")
    assert "Prod7" in planner_reply(task, "Which product is it?") and "0.6" not in planner_reply(task, "Which product?")
    assert "0.6" in planner_reply(task, "By how much?") and "Prod7" not in planner_reply(task, "How much, in percent?")
    assert planner_reply(task, "Which product, and by how much?") == "Demand for Prod7 is 40% lower in June."
    assert planner_reply(task, "Can you clarify?") == VAGUE_REPLY
    rule = _task(_cap(550))
    assert "550" in planner_reply(rule, "At what level?") and "550" not in planner_reply(rule, "Where does it apply?")


def test_env_question_sensitive_option():
    task = _task(_cap(550), answer="Total stock may not exceed 550.")
    plain, sensitive = WhatIfEnv([task]), WhatIfEnv([task], question_sensitive=True)
    for env, expected in ((plain, "Total stock may not exceed 550."), (sensitive, VAGUE_REPLY)):
        env.reset(task)
        _, _, _, info = env.step({"type": "ask", "text": "Can you clarify?"})
        assert info["answer"] == expected
