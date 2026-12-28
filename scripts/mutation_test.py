#!/usr/bin/env python3
"""Mutation test of the scorer (paper Table 12): how often does a wrong scenario still score correct?

    python scripts/mutation_test.py                              # mutants, original scorer, summary
    python scripts/mutation_test.py --strict default strong      # also re-check accepted mutants strictly

As the paper describes it: the gold scenarios of 500 feasible tasks (the same share from every family; template
tasks of the current set, reference status optimal) are mutated, one mutant of each type per task where the type
applies:

* ``magnitude+10`` / ``magnitude-10``: one number of the scenario (a factor, delta or value of a data change, a
  rule's bound or factor, a fixed decision's value, a logical condition's value) times 1.1 / 0.9; whole numbers
  are rounded and a number that rounding leaves unchanged (or a zero) is not a site;
* ``direction``: one change turned the other way: a scale factor f becomes 2 - f (1 / f when 2 - f <= 0), a
  shift's delta is negated, a ``set`` moves the other way from the current value, a rule's or logical
  condition's sense ``<=`` / ``>=`` is swapped, an objective stage's ``min`` / ``max`` is swapped;
* ``entity``: one change moved to another entity: a data change's ``where`` to another row of the table, a
  single-valued scope dimension of a rule, fixed decision, logical condition, objective stage or relaxed
  constraint to another member of that index set, or an unscoped relaxation to another constraint family;
* ``drop_part``: one part of a multi-part scenario (any list entry of data_changes, rules, fixed_decisions,
  logic, relax, objective, when there are two or more) left out.

Sites, alternatives and the task sample come from generators seeded by fixed strings, so a rerun gives the same
mutants. Every mutant is validated, solved with the oracle (60 s limit, as the environment) and compared to the
task's reference with the scorer's ``compare_results``: ``accepted`` means the original scorer would score it
correct. A mutant identical to the gold is discarded. The ``base_plan_matches`` check says whether the unchanged
base plan also matches the reference of a task with an accepted mutant (it should never: else the task itself
would be trivial).

Outputs in OUT (default results/mutation): mutants.jsonl (one record per mutant), summary.json, summary.md; with
--strict, strict_units.jsonl (cache) and the strict columns.
"""
from __future__ import annotations

import argparse
import collections
import copy
import json
import random
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from whatifgym.dsl.apply import _matches, constraint_families, scenario_hash  # noqa: E402
from whatifgym.oracle import solve_scenario  # noqa: E402
from whatifgym.registry import get_model  # noqa: E402
from whatifgym.scoring import compare_results  # noqa: E402
from whatifgym.tasks import Task, current_task_files, load_tasks  # noqa: E402

N_TASKS = 500
TIME_LIMIT = 60.0
SEED = "mutation_test"
TYPES = ("magnitude+10", "magnitude-10", "direction", "entity", "drop_part")
PART_KEYS = ("data_changes", "rules", "fixed_decisions", "logic", "relax", "objective")
_AMOUNTS = ("factor", "delta", "value")
_FLIP = {"<=": ">=", ">=": "<=", "min": "max", "max": "min"}
OUT = ROOT / "results" / "mutation"


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


# ------------------------------------------------------------------ sites of each mutation type
def _magnitude_sites(gold: dict) -> list[tuple]:
    sites = []
    for i, ch in enumerate(gold.get("data_changes", [])):
        sites += [("data_changes", i, k) for k in _AMOUNTS if _is_number(ch.get(k))]
    for i, r in enumerate(gold.get("rules", [])):
        sites += [("rules", i, k) for k in ("value", "factor") if _is_number(r.get(k))]
    sites += [("fixed_decisions", i, "value") for i, fd in enumerate(gold.get("fixed_decisions", []))
              if _is_number(fd.get("value"))]
    for i, lr in enumerate(gold.get("logic", [])):
        sites += [("logic", i, "of", j, "value") for j, c in enumerate(lr["of"]) if _is_number(c.get("value"))]
    return sites


def _get(node: Any, path: tuple) -> Any:
    for p in path:
        node = node[p]
    return node


def _set(scenario: dict, path: tuple, value: Any) -> dict:
    out = copy.deepcopy(scenario)
    _get(out, path[:-1])[path[-1]] = value
    return out


def _scaled(value: Any, factor: float) -> Any | None:
    """``value`` times ``factor``; None when that is no change (zero, or a whole number rounding back)."""
    if not value:
        return None
    if isinstance(value, int):
        new = int(round(value * factor))
        return new if new != value else None
    return round(value * factor, 9)


def magnitude(gold: dict, factor: float, rng: random.Random) -> tuple[dict, str] | None:
    sites = [s for s in _magnitude_sites(gold) if _scaled(_get(gold, s), factor) is not None]
    if not sites:
        return None
    site = rng.choice(sites)
    return _set(gold, site, _scaled(_get(gold, site), factor)), ".".join(map(str, site))


def _current_value(ch: dict, data: dict) -> Any:
    if ch["op"] == "set_param":
        return data.get("params", {}).get(ch["name"])
    rows = [r for r in data.get(ch["table"], []) if _matches(r, ch.get("where"))]
    return rows[0].get(ch["column"]) if rows else None


def _reversed_change(ch: dict, data: dict) -> dict | None:
    op = ch["op"]
    if op in ("scale", "scale_param") and _is_number(ch.get("factor")) and ch["factor"] != 1:
        f = ch["factor"]
        return {**ch, "factor": round(2 - f if 2 - f > 0 else 1 / f, 9)}
    if op in ("shift", "shift_param") and _is_number(ch.get("delta")) and ch["delta"]:
        return {**ch, "delta": -ch["delta"]}
    if op in ("set", "set_param") and _is_number(ch.get("value")):
        cur = _current_value(ch, data)
        if not _is_number(cur) or cur == ch["value"]:
            return None
        new = cur - (ch["value"] - cur)
        if cur > 0 >= new:             # a positive quantity moves the other way by the same ratio instead
            new = cur * cur / ch["value"] if ch["value"] else None
        if new is None:
            return None
        new = int(round(new)) if isinstance(ch["value"], int) and isinstance(cur, int) else round(new, 9)
        return {**ch, "value": new} if new not in (cur, ch["value"]) else None
    return None


def direction(gold: dict, data: dict, rng: random.Random) -> tuple[dict, str] | None:
    options: list[tuple[tuple, Any]] = []
    for i, ch in enumerate(gold.get("data_changes", [])):
        rev = _reversed_change(ch, data)
        if rev is not None:
            options.append((("data_changes", i), rev))
    for key in ("rules", "objective"):
        options += [((key, i, "sense"), _FLIP[p["sense"]]) for i, p in enumerate(gold.get(key, []))
                    if p.get("sense") in _FLIP]
    for i, lr in enumerate(gold.get("logic", [])):
        options += [(("logic", i, "of", j, "sense"), _FLIP[c["sense"]]) for j, c in enumerate(lr["of"])
                    if c.get("sense") in _FLIP]
    if not options:
        return None
    path, value = rng.choice(options)
    return _set(gold, path, value), ".".join(map(str, path))


def _scope_options(path: tuple, scope: dict, index_sets: dict) -> list[tuple[tuple, Any]]:
    out = []
    for dim, val in (scope or {}).items():
        if not isinstance(val, list):
            out += [((*path, "scope", dim), m) for m in index_sets.get(dim, []) if m != val]
    return out


def entity(gold: dict, data: dict, index_sets: dict, families: list[str], rng: random.Random) -> tuple[dict, str] | None:
    """Pick a movable part first (so parts with many entities are not favoured), then another entity for it."""
    parts: list[list[tuple[tuple, Any]]] = []
    for i, ch in enumerate(gold.get("data_changes", [])):
        if ch["op"] != "add" and ch.get("where"):
            cols = list(ch["where"])
            rows = {tuple(r.get(c) for c in cols) for r in data.get(ch["table"], []) if not _matches(r, ch["where"])}
            parts.append([(("data_changes", i, "where"), dict(zip(cols, v))) for v in sorted(rows, key=str)])
    for key in ("rules", "fixed_decisions", "objective"):
        parts += [_scope_options((key, i), p.get("scope"), index_sets) for i, p in enumerate(gold.get(key, []))]
    for i, lr in enumerate(gold.get("logic", [])):
        parts += [_scope_options(("logic", i, "of", j), c.get("scope"), index_sets) for j, c in enumerate(lr["of"])]
    for i, rx in enumerate(gold.get("relax", [])):
        parts.append(_scope_options(("relax", i), rx["scope"], index_sets) if rx.get("scope") else
                     [(("relax", i, "constraint"), f) for f in families if f != rx["constraint"]])
    parts = [p for p in parts if p]
    if not parts:
        return None
    path, value = rng.choice(rng.choice(parts))
    return _set(gold, path, value), ".".join(map(str, path)) + f"={value}"


def drop_part(gold: dict, rng: random.Random) -> tuple[dict, str] | None:
    parts = [(k, i) for k in PART_KEYS for i in range(len(gold.get(k) or []))]
    if len(parts) < 2:
        return None
    key, i = rng.choice(parts)
    out = copy.deepcopy(gold)
    out[key] = [p for j, p in enumerate(out[key]) if j != i]
    if not out[key]:
        del out[key]
    return out, f"{key}.{i}"


def mutants(task: Task, data: dict, index_sets: dict) -> list[dict]:
    """Every applicable mutant of the task's gold, deterministic per task id and type."""
    gold = task.scenario
    families = sorted(constraint_families(get_model(task.model)))
    rng = lambda kind: random.Random(f"{SEED}:{task.id}:{kind}")  # noqa: E731
    made = {"magnitude+10": magnitude(gold, 1.1, rng("magnitude+10")),
            "magnitude-10": magnitude(gold, 0.9, rng("magnitude-10")),
            "direction": direction(gold, data, rng("direction")),
            "entity": entity(gold, data, index_sets, families, rng("entity")),
            "drop_part": drop_part(gold, rng("drop_part"))}
    gold_hash = scenario_hash(gold)
    return [{"task_id": task.id, "family": task.family, "model": task.model, "type": kind, "site": m[1],
             "scenario": m[0]} for kind, m in made.items() if m is not None and scenario_hash(m[0]) != gold_hash]


# ------------------------------------------------------------------ sample and scoring
def sample_tasks(n: int = N_TASKS) -> list[Task]:
    """``n`` feasible template tasks, the same share from every family (the remainder to the first families)."""
    by_family: dict[str, list[Task]] = collections.defaultdict(list)
    for f in current_task_files(paraphrases=False):
        for t in load_tasks(f):
            if t.reference.get("status") == "optimal":
                by_family[t.family].append(t)
    fams = sorted(by_family)
    share, extra = divmod(n, len(fams))
    out = []
    for i, fam in enumerate(fams):
        pool = sorted(by_family[fam], key=lambda t: t.id)
        out += random.Random(f"{SEED}:{fam}").sample(pool, min(len(pool), share + (i < extra)))
    return out


def _score_task(task_dict: dict) -> list[dict]:
    """Mutate one task and score each mutant with the original scorer (runs in a worker)."""
    task = Task.from_dict(task_dict)
    model = get_model(task.model)
    data = model.load_data()
    out = []
    for m in mutants(task, data, model.index_sets(data)):
        try:
            res = solve_scenario(model, m["scenario"], data, time_limit=TIME_LIMIT, keep_decisions=False)
            status = res.status
        except Exception as exc:  # noqa: BLE001 - a model may reject edited data in build()
            res, status = None, f"error: {type(exc).__name__}"
        m["valid"] = status != "invalid"
        m["status"] = status
        m["accepted"] = bool(res is not None and status not in ("invalid", "error")
                             and compare_results(task.reference, res.to_dict(), task.kpi_keys).match)
        out.append(m)
    return out


def base_plan_matches(tasks: list[Task]) -> dict[str, bool]:
    """Per task: does the unchanged base plan match the task's reference?"""
    base: dict[str, dict] = {}
    out = {}
    for t in tasks:
        if t.model not in base:
            empty = {"version": "0.1", "base_model": t.model, "data_changes": []}
            base[t.model] = solve_scenario(get_model(t.model), empty, time_limit=TIME_LIMIT,
                                           keep_decisions=False).to_dict()
        out[t.id] = compare_results(t.reference, base[t.model], t.kpi_keys).match
    return out


def _tally(records: list[dict], key: str) -> dict[str, dict]:
    groups: dict[str, list[dict]] = collections.defaultdict(list)
    for r in records:
        groups[r[key]].append(r)
        groups["all"].append(r)
    return {g: {"mutants": len(rs), "valid": sum(r["valid"] for r in rs), "accepted": sum(r["accepted"] for r in rs),
                "accepted_pct_of_valid": round(100 * sum(r["accepted"] for r in rs) / max(1, sum(r["valid"] for r in rs)), 1),
                **({f"strict_rejected_{m}": sum(r["accepted"] and r.get(f"strict_{m}") is False for r in rs)
                    for m in ("default", "strong") if any(f"strict_{m}" in r for r in rs)})}
            for g, rs in sorted(groups.items())}


# ------------------------------------------------------------------ strict re-check of accepted mutants
def strict_recheck(tasks: list[Task], records: list[dict], modes: list[str], out: Path, jobs: int) -> dict:
    """Add ``strict_<mode>`` (True / False / None = no copy compared) to every accepted mutant record. Returns,
    per mode, the gold re-solved against itself on the same copies (the false-rejection floor)."""
    from training.strict_score import run_units, strict_ok, unit_key

    by_id = {t.id: t for t in tasks}
    floors = {}
    for mode in modes:
        units = {}
        for tid in sorted({r["task_id"] for r in records if r["accepted"]}):
            t = by_id[tid]
            cands = {scenario_hash(t.scenario): t.scenario}
            cands.update({scenario_hash(r["scenario"]): r["scenario"] for r in records if r["task_id"] == tid and r["accepted"]})
            unit = {"model": t.model, "gold": t.scenario, "reference": t.reference, "kpi_keys": t.kpi_keys,
                    "candidates": cands, "original": [], "k": 3, "time_limit": TIME_LIMIT, "perturb": mode}
            units[unit_key(unit)] = unit
        results = run_units(units, out / "strict_units.jsonl", jobs)
        verdicts = {}
        for k, u in units.items():
            for h, v in results[k]["results"].items():
                verdicts[(scenario_hash(u["gold"]), h)] = v["copies"]
        selfs = [results[k]["results"][scenario_hash(u["gold"])]["copies"] for k, u in units.items()]
        floors[mode] = {"groups": len(selfs), "rejected": sum(strict_ok(c) is False for c in selfs),
                        "skipped": sum(strict_ok(c) is None for c in selfs)}
        for r in records:
            if r["accepted"]:
                copies = verdicts[(scenario_hash(by_id[r["task_id"]].scenario), scenario_hash(r["scenario"]))]
                r[f"strict_{mode}"] = strict_ok(copies)
                r[f"copies_{mode}"] = copies
    return floors


def write_markdown(s: dict, path: Path) -> None:
    modes = [m for m in ("default", "strong") if f"strict_rejected_{m}" in s["by_type"]["all"]]
    head = "| {} | mutants | valid | accepted | accepted % of valid |" + "".join(f" strict {m} rejects |" for m in modes)
    sep = "|---|---|---|---|---|" + "---|" * len(modes)
    lines = [f"# Mutation test: {s['tasks']} feasible tasks ({s['tasks_per_family']} per family)", "",
             f"Unchanged base plan matches the reference of a task with an accepted mutant: {s['base_plan_matches_accepted']} "
             f"(of {s['tasks_with_accepted']} such tasks).", ""]
    for title, key in (("By mutant type", "by_type"), ("By family", "by_family")):
        lines += [f"## {title}", "", head.format(key[3:]), sep]
        for g, c in s[key].items():
            lines.append(f"| {g} | {c['mutants']} | {c['valid']} | {c['accepted']} | {c['accepted_pct_of_valid']} |"
                         + "".join(f" {c.get(f'strict_rejected_{m}', '')} |" for m in modes))
        lines.append("")
    for m in modes:
        g = s.get(f"gold_self_{m}")
        if g:
            lines.append(f"Gold against itself ({m}): {g['rejected']} of {g['groups']} rejected, {g['skipped']} with no copy compared.")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tasks", type=int, default=N_TASKS)
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--strict", nargs="*", default=[], choices=("default", "strong"),
                    help="re-check accepted mutants with training/strict_score.py under these perturbations")
    ap.add_argument("--out", default=str(OUT))
    args = ap.parse_args(argv)
    t0 = time.perf_counter()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    tasks = sample_tasks(args.tasks)
    with ProcessPoolExecutor(args.jobs) as pool:
        records = [m for ms in pool.map(_score_task, [t.to_dict() for t in tasks]) for m in ms]
    accepted_tasks = [t for t in tasks if any(r["accepted"] and r["task_id"] == t.id for r in records)]
    base = base_plan_matches(accepted_tasks)
    floors = strict_recheck(tasks, records, args.strict, out, args.jobs) if args.strict else {}
    with (out / "mutants.jsonl").open("w", encoding="utf-8") as fh:
        fh.writelines(json.dumps(r) + "\n" for r in records)
    fam_counts = collections.Counter(t.family for t in tasks)
    summary = {"tasks": len(tasks), "tasks_per_family": dict(sorted(fam_counts.items())),
               "tasks_with_accepted": len(accepted_tasks), "base_plan_matches_accepted": sum(base.values()),
               "by_type": _tally(records, "type"), "by_family": _tally(records, "family"),
               "seconds": round(time.perf_counter() - t0, 1)}
    summary.update({f"gold_self_{m}": f for m, f in floors.items()})
    (out / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    write_markdown(summary, out / "summary.md")
    print((out / "summary.md").read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
