"""Ask only when it matters: label an under-specified task by whether its ambiguity changes the answer.

An under-specified task (``families/under_specified.py``) hides some detail of a precise scenario: the magnitude
and direction of a data change, the row it applies to, the values of a new row, the row removed, or the bound and
scope of a new limit. ``readings`` enumerates up to ``MAX_READINGS`` other precise scenarios that the vague
question could equally mean, varying exactly the hidden detail and nothing else:

* scale / shift / set and the ``*_param`` ops (the vague text never gives magnitude or direction): the gold
  *change* ``gold - anchor`` times each of ``CHANGE_FACTORS``; the anchor is what "no change" means (factor 1,
  delta 0, the cell's or parameter's current value). Negative factors read the change in the other direction; a
  reading that would take a positive quantity to zero or below is left out.
* the same ops when the vague text also hides the row (its hint asks "Which ... row"): the gold change applied to
  every other row of the table instead, with the gold magnitude;
* ``add`` (the values are hidden): the gold row with every numeric non-key value times each of ``VALUE_FACTORS``;
* ``remove`` (the row is hidden): every other row of the table;
* new-limit rules (bound and scope are always hidden): every bound times each of ``VALUE_FACTORS``, and every
  other member of each scope dimension that all the rules share as a single value, at the gold bound.

Magnitude readings come first; row and scope readings fill the remaining slots, sampled with a generator seeded
by the task id when there are more than fit, so the readings of a task never change between runs.

``label_task`` solves every reading with the oracle and compares it to the task's reference with the scorer's
``compare_results``: ``twin`` when every reading that validated and solved gives the gold outcome (asking cannot
change the answer, so answering directly is right), ``ask_relevant`` otherwise, ``unlabelled`` when no reading
validated and solved. With ``robust=True`` a twin is checked again on ``N_PERTURBATIONS`` seeded copies of the
base data in which every float input (non-key, editable table columns and parameters; shares left alone)
is multiplied by a factor in ``1 +- PERTURB_REL``: ``robust`` is true when gold and every reading still agree.
"""
from __future__ import annotations

import copy
import json
import math
import random
from dataclasses import asdict, dataclass
from typing import Any

from .dsl.apply import _matches
from .oracle import solve_scenario
from .registry import get_model
from .scoring import compare_results
from .tasks import Task

MAX_READINGS = 12
CHANGE_FACTORS = (-1.0, -0.5, 0.5, 0.75, 1.25, 1.5)   # multipliers of the gold change; negative = other direction
VALUE_FACTORS = (0.5, 0.75, 0.9, 1.1, 1.25, 1.5)     # multipliers of a gold absolute value (bound, new row)
SOLVED = ("optimal", "infeasible")                  # statuses a reading must reach to count
READING_TIME_LIMIT = 60.0
N_PERTURBATIONS = 3
PERTURB_REL = 0.10
_SHARE_WORDS = ("share", "fraction", "probability", "proportion")   # columns that must keep summing to one
_ANCHOR = {"scale": 1.0, "scale_param": 1.0, "shift": 0.0, "shift_param": 0.0}
_AMOUNT = {"scale": "factor", "scale_param": "factor", "shift": "delta", "shift_param": "delta",
           "set": "value", "set_param": "value"}


@dataclass(frozen=True)
class ReadingsLabel:
    label: str                      # twin | ask_relevant | unlabelled
    tried: int                      # readings generated
    valid: int                      # readings that validated and solved (optimal or infeasible)
    matching: int                   # valid readings whose outcome matches the gold reference
    robust: bool | None = None      # twins only, when asked for: still a twin on every perturbed dataset

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _scaled(gold: Any, anchor: float, g: float, integral: bool) -> Any:
    change = (gold - anchor) * g
    if not integral:
        return round(anchor + change, 6)
    # whole units: round half away from zero, and move at least one unit, so small counts do not collapse onto gold
    return int(anchor + math.copysign(max(1, math.floor(abs(change) + 0.5)), change)) if change else int(anchor)


def _amount_variants(change: dict, data: dict) -> list[dict]:
    """Same target, other magnitudes and directions of the change."""
    op, key = change["op"], _AMOUNT.get(change["op"])
    if key is None or not _is_number(change.get(key)):
        return []
    gold = change[key]
    if op == "set_param":
        anchor = data.get("params", {}).get(change["name"])
    elif op == "set":
        rows = [r for r in data.get(change["table"], []) if _matches(r, change.get("where"))]
        anchor = rows[0].get(change["column"]) if rows else None
    else:
        anchor = _ANCHOR[op]
    if not _is_number(anchor):
        anchor = 0.0
    integral = key != "factor" and isinstance(gold, int) and isinstance(anchor, int)
    out = []
    for g in CHANGE_FACTORS:
        value = _scaled(gold, anchor, g, integral)
        if value <= 0 < min(gold, anchor):   # a positive quantity that "changes" does not vanish or turn negative
            continue
        if value != gold and value != anchor:   # neither the gold reading nor "no change"
            out.append({**change, key: value})
    return out


def _row_variants(change: dict, data: dict) -> list[dict]:
    """The same change on every other row, keyed by the columns the gold ``where`` uses."""
    cols = list(change["where"])
    seen, out = set(), []
    for row in data.get(change["table"], []):
        values = tuple(row.get(c) for c in cols)
        if values in seen or _matches(row, change["where"]):
            continue
        seen.add(values)
        out.append({**change, "where": dict(zip(cols, values))})
    return out


def _add_variants(change: dict, keys: list[str]) -> list[dict]:
    row = change["rows"][0]
    out = []
    for g in VALUE_FACTORS:
        new = {k: (v if k in keys or not _is_number(v) else _scaled(v, 0.0, g, isinstance(v, int)))
               for k, v in row.items()}
        if new != row:
            out.append({**change, "rows": [new]})
    return out


def _remove_variants(change: dict, data: dict, keys: list[str]) -> list[dict]:
    return [{**change, "where": {k: r[k] for k in keys}} for r in data.get(change["table"], [])
            if not _matches(r, change["where"])]


def _bound_variants(rules: list[dict]) -> list[list[dict]]:
    out = []
    for g in VALUE_FACTORS:
        new = [{**r, "value": _scaled(r["value"], 0.0, g, isinstance(r["value"], int))} for r in rules]
        if new != rules:
            out.append(new)
    return out


def _scope_variants(rules: list[dict], index_sets: dict) -> list[list[dict]]:
    """Other members of each scope dimension that every rule pins to the same single value."""
    shared = {d: v for d, v in rules[0].get("scope", {}).items()
              if not isinstance(v, list) and all(r.get("scope", {}).get(d) == v for r in rules)}
    out = []
    for dim, gold in shared.items():
        for member in index_sets.get(dim, []):
            if member != gold:
                out.append([{**r, "scope": {**r["scope"], dim: member}} for r in rules])
    return out


def readings(task: Task, data: dict | None = None) -> list[dict]:
    """Up to ``MAX_READINGS`` alternative precise scenarios for an under-specified task (see the module doc)."""
    model = get_model(task.model)
    data = data if data is not None else model.load_data()
    gold = task.scenario
    hint = (task.clarification or {}).get("question_hint", "")
    if gold.get("data_changes"):
        change = gold["data_changes"][0]
        op = change["op"]
        keys = model.schema()["tables"].get(change.get("table", ""), {}).get("key", [])
        if op == "add":
            amounts, entities = _add_variants(change, keys), []
        elif op == "remove":
            amounts, entities = [], _remove_variants(change, data, keys)
        else:
            amounts = _amount_variants(change, data)
            row_hidden = op in ("scale", "shift", "set") and change.get("where") and hint.startswith("Which")
            entities = _row_variants(change, data) if row_hidden else []
        wrap = lambda ch: {**gold, "data_changes": [ch]}   # noqa: E731
    elif gold.get("rules"):
        amounts, entities = _bound_variants(gold["rules"]), _scope_variants(gold["rules"], model.index_sets(data))
        wrap = lambda rs: {**gold, "rules": rs}   # noqa: E731
    else:
        return []
    amounts = _unique(amounts)[:MAX_READINGS]   # integer rounding can map two factors to one reading
    room = MAX_READINGS - len(amounts)
    if len(entities) > room:
        entities = random.Random(task.id).sample(entities, room)
    return [wrap(x) for x in amounts + entities]


def _unique(items: list) -> list:
    seen: set[str] = set()
    out = []
    for x in items:
        key = json.dumps(x, sort_keys=True, default=str)
        if key not in seen:
            seen.add(key)
            out.append(x)
    return out


def _solve(model, scenario: dict, data: dict, solver: str) -> dict | None:
    """Oracle result dict, or None when the reading is invalid, crashes the build, or does not solve."""
    try:
        res = solve_scenario(model, scenario, data, solver=solver, time_limit=READING_TIME_LIMIT, keep_decisions=False)
    except Exception:  # noqa: BLE001 - a model may reject edited data in build(); the reading is dropped
        return None
    return res.to_dict() if res.status in SOLVED else None


def perturbed_data(model, data: dict, rng: random.Random) -> dict:
    """A copy of ``data`` with every float input (non-key editable columns, parameters) scaled by 1 +- PERTURB_REL.
    Integers are left alone: they are counts, sizes and indices that a model may use structurally."""
    out = copy.deepcopy(data)
    jitter = lambda v: v * (1 + rng.uniform(-PERTURB_REL, PERTURB_REL)) if isinstance(v, float) else v  # noqa: E731
    for table, spec in model.schema()["tables"].items():
        keys = set(spec.get("key", []))
        cols = [c for c, cs in spec["columns"].items()
                if c not in keys and cs.get("editable") is not False
                and not any(w in f"{c} {cs.get('label', '')}".lower() for w in _SHARE_WORDS)]
        for row in out.get(table, []):
            for c in cols:
                if c in row:
                    row[c] = jitter(row[c])
    if isinstance(out.get("params"), dict):
        out["params"] = {k: jitter(v) for k, v in out["params"].items()}
    return out


def label_task(task: Task, solver: str = "highs", robust: bool = False) -> ReadingsLabel:
    """Solve every reading and label the task ``twin`` / ``ask_relevant`` / ``unlabelled`` (see the module doc)."""
    model = get_model(task.model)
    data = model.load_data()
    scenarios = readings(task, data)
    results = [_solve(model, s, data, solver) for s in scenarios]
    valid = [(s, r) for s, r in zip(scenarios, results) if r is not None]
    matching = sum(compare_results(task.reference, r, task.kpi_keys).match for _, r in valid)
    label = "unlabelled" if not valid else ("twin" if matching == len(valid) else "ask_relevant")
    is_robust = None
    if robust and label == "twin":
        is_robust = all(_robust_on(model, task, [s for s, _ in valid], data, solver, i) for i in range(N_PERTURBATIONS))
    return ReadingsLabel(label=label, tried=len(scenarios), valid=len(valid), matching=matching, robust=is_robust)


def _robust_on(model, task: Task, scenarios: list[dict], data: dict, solver: str, i: int) -> bool:
    pdata = perturbed_data(model, data, random.Random(f"{task.id}:{i}"))
    reference = _solve(model, task.scenario, pdata, solver)
    if reference is None:
        return False
    results = [_solve(model, s, pdata, solver) for s in scenarios]
    return all(r is not None and compare_results(reference, r, task.kpi_keys).match for r in results)
