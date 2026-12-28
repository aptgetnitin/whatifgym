#!/usr/bin/env python3
"""Stricter scorer (R1): a correct answer must also match the gold on perturbed copies of the base data.

    python training/strict_score.py                    # every agent under results/baselines/{local,pod}
    python training/strict_score.py --limit 20 --out /tmp/r1   # smoke run on 20 gold scenarios

Why: the scorer compares only results, so a scenario that differs from the gold in a part that does not bind
(a too-loose rule, an edit to a row the plan ignores, a logical rule the optimum already satisfies) still matches.
A small change to the data can make that part bind, and then the two outcomes part.

Rule: an answer the stored record scored correct is *strictly* correct when, on each of K seeded perturbed copies
of the base data, the agent's scenario gives the gold scenario's outcome on that copy (``compare_results``: status,
objective, the family's KPIs, the conflict if infeasible, rel. tol. 1e-3). A copy is made with
``readings.perturbed_data`` (float inputs times 1 +- 10 %, integers and share columns left alone), except that
cells the gold scenario edits keep their original value: otherwise ``scale by 1.25`` and the equivalent ``set to
1.25 x the current value`` would part on every copy. A copy where the gold or the agent's solve times out is
skipped and counted, never scored wrong; a copy where the gold does not solve (error, invalid) is skipped too.
An agent scenario that errors or turns invalid on a copy where the gold solved is a mismatch (counted apart).

Work is grouped by distinct gold scenario (paraphrases share one): the gold is solved once per copy, and every
distinct agent scenario that was scored correct on it is solved once per copy. Each group also carries:
* the gold itself, solved again (the false-rejection floor: a deterministic solver should always match);
* an equivalent rewrite of the gold (rules / fixed decisions / logic conditions in reverse order, single-cell
  ``scale`` / ``shift`` turned into ``set``), checked on the original data and then strictly;
* one mutant of the gold (one number changed, seeded by the gold): the mutation test. A mutant the original
  scorer accepts is a non-equivalent answer accepted; the strict scorer should reject it.

Outputs (OUT, default results/r1): units.jsonl (cache of finished groups, resumed on a rerun), records.jsonl
(one line per correct agent record), summary.json and summary.md.
"""
from __future__ import annotations

import argparse
import collections
import copy
import hashlib
import json
import random
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from whatifgym.dsl.apply import _matches, scenario_hash  # noqa: E402
from whatifgym.oracle import solve_scenario  # noqa: E402
from whatifgym.readings import _SHARE_WORDS, N_PERTURBATIONS, perturbed_data  # noqa: E402
from whatifgym.registry import get_model  # noqa: E402
from whatifgym.scoring import compare_results  # noqa: E402

TIME_LIMIT = 60.0                       # the environment's per-solve limit
TIMEOUT_STATUSES = ("time_limit", "not_solved")
UNSOLVED_STATUSES = ("invalid", "error", "undefined", "ask")
WRONG = ("mismatch", "error")           # copy verdicts that make an answer strictly wrong
RESULT_ROOTS = (ROOT / "results" / "baselines" / "local", ROOT / "results" / "baselines" / "pod")
CACHE_VERSION = "r1-v1"
_ROW_OPS = ("scale", "shift", "set")
_PARAM_OPS = ("set_param", "scale_param", "shift_param")
PERTURB_MODES = ("default", "strong")
STRONG_FLOAT_REL = 0.25                 # strong mode: floats times 1 +- 25 %
STRONG_INT_REL = 0.20                   # strong mode: integers times 1 +- 20 %, rounded, never to 0 or across 0
_CLAMP_WORDS = ("efficiency",)          # strong mode: a value <= 1 in such a column stays <= 1


def _jitter_strong(v: Any, rng: random.Random, clamp: bool) -> Any:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return v
    if isinstance(v, int):
        if v in (0, 1):
            return v
        new = int(round(v * (1 + rng.uniform(-STRONG_INT_REL, STRONG_INT_REL))))
        return new if new * v > 0 else (1 if v > 0 else -1)
    new = v * (1 + rng.uniform(-STRONG_FLOAT_REL, STRONG_FLOAT_REL))
    return min(new, 1.0) if clamp and v <= 1 else new


def _index_like(values: list) -> bool:
    """Whole numbers that are 0/1 flags or distinct consecutive values (an order or position): left alone."""
    ints = [v for v in values if v is not None]
    if not ints or not all(isinstance(v, int) and not isinstance(v, bool) for v in ints):
        return False
    return set(ints) <= {0, 1} or (len(set(ints)) == len(ints) > 1 and max(ints) - min(ints) == len(ints) - 1)


def strong_perturbed_data(model, data: dict, rng: random.Random) -> dict:
    """Like ``readings.perturbed_data`` but stronger: floats +- 25 %, integers +- 20 % (rounded, never to zero or
    across zero), key, 0/1 and order-like columns and share columns left alone, efficiencies kept <= 1."""
    out = copy.deepcopy(data)
    for table, spec in model.schema()["tables"].items():
        rows, keys = out.get(table, []), set(spec.get("key", []))
        for c, cs in spec["columns"].items():
            text = f"{c} {cs.get('label', '')}".lower()
            if c in keys or cs.get("editable") is False or any(w in text for w in _SHARE_WORDS):
                continue
            if _index_like([r.get(c) for r in rows if c in r]):
                continue
            clamp = any(w in text for w in _CLAMP_WORDS)
            for r in rows:
                if c in r:
                    r[c] = _jitter_strong(r[c], rng, clamp)
    if isinstance(out.get("params"), dict):
        out["params"] = {k: v if any(w in k.lower() for w in _SHARE_WORDS)
                         else _jitter_strong(v, rng, any(w in k.lower() for w in _CLAMP_WORDS))
                         for k, v in out["params"].items()}
    return out


# ------------------------------------------------------------------ perturbed data and solves
def perturbed_copy(model, data: dict, gold: dict, k: int, mode: str = "default") -> dict:
    """Copy ``k`` of ``data`` for ``gold``: ``perturbed_data`` (or ``strong_perturbed_data``) seeded by the gold,
    with the gold's edited cells restored to their original values (so absolute and relative spellings of the same
    edit stay equivalent)."""
    perturb = strong_perturbed_data if mode == "strong" else perturbed_data
    pdata = perturb(model, data, random.Random(f"strict:{model.name}:{scenario_hash(gold)}:{k}"))
    for ch in gold.get("data_changes", []):
        if ch["op"] in _PARAM_OPS and ch["name"] in data.get("params", {}):
            pdata["params"][ch["name"]] = data["params"][ch["name"]]
        elif ch["op"] in _ROW_OPS and ch.get("table") in data:
            for row, prow in zip(data[ch["table"]], pdata[ch["table"]]):
                if _matches(row, ch.get("where")) and ch["column"] in row:
                    prow[ch["column"]] = row[ch["column"]]
    return pdata


def outcome(model, scenario: dict, data: dict, time_limit: float) -> tuple[str, dict | None]:
    """("solved", result dict) | ("timeout", None) | ("error", None)."""
    try:
        res = solve_scenario(model, scenario, data, time_limit=time_limit, keep_decisions=False)
    except Exception:  # noqa: BLE001 - a model may reject edited data in build(); that is an unsolved scenario
        return "error", None
    if res.status in TIMEOUT_STATUSES:
        return "timeout", None
    if res.status in UNSOLVED_STATUSES:
        return "error", None
    return "solved", res.to_dict()


def verdict(gold_state: str, gold_res: dict | None, state: str, res: dict | None, kpi_keys: list[str]) -> str:
    """One copy: match | mismatch | timeout | error | gold_timeout | gold_error."""
    if gold_state != "solved":
        return f"gold_{gold_state}"
    if state != "solved":
        return state
    return "match" if compare_results(gold_res, res, kpi_keys).match else "mismatch"


def strict_ok(copies: list[str]) -> bool | None:
    """False = parted from the gold on a copy, True = matched on every copy compared, None = unchecked: no copy
    could be compared (all skipped), so the answer is neither confirmed nor rejected."""
    if any(v in WRONG for v in copies):
        return False
    return True if "match" in copies else None


def check_unit(unit: dict) -> dict:
    """Solve one gold group. ``unit``: model, gold, reference, kpi_keys, candidates {hash: scenario},
    original [hashes to check on the original data first], k, time_limit. Returns per-hash original verdict
    (None = not checked) and per-copy verdicts (empty when the original check failed)."""
    t0 = time.perf_counter()
    model = get_model(unit["model"])
    data = model.load_data()
    tl, kpis = unit["time_limit"], unit["kpi_keys"]
    out: dict[str, dict[str, Any]] = {h: {"original": None, "copies": []} for h in unit["candidates"]}
    for h in unit["original"]:
        state, res = outcome(model, unit["candidates"][h], data, tl)
        out[h]["original"] = verdict("solved", unit["reference"], state, res, kpis)
    live = [h for h in unit["candidates"] if out[h]["original"] in (None, "match")]
    changed = []
    for k in range(unit["k"]):
        pdata = perturbed_copy(model, data, unit["gold"], k, unit.get("perturb", "default"))
        changed.append(pdata != data)
        gold_state, gold_res = outcome(model, unit["gold"], pdata, tl)
        for h in live:
            state, res = outcome(model, unit["candidates"][h], pdata, tl) if gold_state == "solved" else ("skip", None)
            out[h]["copies"].append(verdict(gold_state, gold_res, state, res, kpis))
    return {"results": out, "data_changed": changed, "seconds": round(time.perf_counter() - t0, 2)}


# ------------------------------------------------------------------ rewrite and mutant of a gold scenario
def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _as_set(ch: dict, data: dict, touched: collections.Counter) -> dict:
    """A single-cell ``scale`` / ``shift`` (or param op) as the equivalent ``set`` on ``data``; else unchanged."""
    amount = "factor" if "factor" in ch else "delta"
    apply = (lambda v: v * ch["factor"]) if amount == "factor" else (lambda v: v + ch["delta"])  # noqa: E731
    if ch["op"] in ("scale_param", "shift_param") and touched[("params", ch["name"])] == 1:
        base = data.get("params", {}).get(ch["name"])
        if _is_number(base):
            return {k: v for k, v in ch.items() if k != amount} | {"op": "set_param", "value": apply(base)}
    if ch["op"] in ("scale", "shift") and touched[(ch["table"], ch["column"])] == 1:
        rows = [r for r in data.get(ch["table"], []) if _matches(r, ch.get("where"))]
        if len(rows) == 1 and _is_number(rows[0].get(ch["column"])):
            return {k: v for k, v in ch.items() if k != amount} | {"op": "set", "value": apply(rows[0][ch["column"]])}
    return ch


def equivalent_rewrite(gold: dict, data: dict) -> dict | None:
    """The gold spelled differently with the same meaning on ``data``; None when nothing can be rewritten."""
    out = copy.deepcopy(gold)
    for key in ("rules", "fixed_decisions"):
        if out.get(key):
            out[key] = out[key][::-1]
    if out.get("logic"):
        out["logic"] = [{**lr, "of": lr["of"][::-1]} for lr in out["logic"][::-1]]
    changes = out.get("data_changes", [])
    touched = collections.Counter(("params", c["name"]) if c["op"] in _PARAM_OPS else (c.get("table"), c.get("column"))
                                  for c in changes)
    if changes:
        out["data_changes"] = [_as_set(c, data, touched) for c in changes]
    return out if out != gold else None


def _numeric_sites(gold: dict) -> list[tuple]:
    sites = []
    for i, ch in enumerate(gold.get("data_changes", [])):
        sites += [("data_changes", i, key) for key in ("factor", "delta", "value") if _is_number(ch.get(key))]
    for i, r in enumerate(gold.get("rules", [])):
        sites += [("rules", i, key) for key in ("value", "factor") if _is_number(r.get(key))]
    sites += [("fixed_decisions", i, "value") for i, fd in enumerate(gold.get("fixed_decisions", []))
              if _is_number(fd.get("value"))]
    for i, lr in enumerate(gold.get("logic", [])):
        sites.append(("logic", i, "at_least"))
        sites += [("logic", i, "of", j, "value") for j in range(len(lr["of"]))]
    return sites


def _bump(value: Any, site: tuple) -> Any:
    if site[-1] == "at_least":
        return value - 1 if value > 1 else value + 1
    if isinstance(value, int):
        return 1 - value if value in (0, 1) else value + max(1, round(0.2 * abs(value)))
    return value * 1.2 if value else 1.0


def mutant(gold: dict) -> tuple[dict, str] | None:
    """One number of the gold changed (site chosen with a generator seeded by the gold); objective-only golds get
    their first stage's sense flipped. Returns (mutant, site) or None when the gold has nothing to mutate."""
    out = copy.deepcopy(gold)
    sites = _numeric_sites(gold)
    if sites:
        site = random.Random(scenario_hash(gold)).choice(sites)
        node = out
        for p in site[:-1]:
            node = node[p]
        node[site[-1]] = _bump(node[site[-1]], site)
        return out, ".".join(map(str, site))
    stages = out.get("objective") or []
    flippable = [s for s in stages if s.get("sense") in ("min", "max")]
    if not flippable:
        return None
    flippable[0]["sense"] = "max" if flippable[0]["sense"] == "min" else "min"
    return out, "objective.sense"


# ------------------------------------------------------------------ inputs
def load_records(roots=RESULT_ROOTS) -> tuple[list[dict], dict[str, int]]:
    """Every stored record: agent, task id, correct, and the final scenario of a correct one. Also counts correct
    records whose final action holds no scenario, per agent (those cannot be re-checked)."""
    records, missing = [], collections.Counter()
    for root in roots:
        for agent_dir in sorted(d for d in root.iterdir() if d.is_dir()):
            for path in sorted(agent_dir.glob("*.jsonl")):
                for line in path.open(encoding="utf-8"):
                    r = json.loads(line) if line.strip() else None
                    if not r:
                        continue
                    fa = r.get("final_action") or {}
                    scenario = fa.get("scenario") if fa.get("type") == "scenario" else None
                    if r.get("correct") and not isinstance(scenario, dict):
                        missing[agent_dir.name] += 1
                    records.append({"agent": agent_dir.name, "task_id": r["task_id"], "correct": bool(r.get("correct")),
                                    "scenario": scenario if r.get("correct") and isinstance(scenario, dict) else None})
    return records, dict(missing)


def unit_key(unit: dict) -> str:
    """Stable cache key of a unit (the default perturbation keeps the key it had before modes existed)."""
    mode = unit.get("perturb", "default")
    parts = [CACHE_VERSION, unit["model"], scenario_hash(unit["gold"]), sorted(unit["candidates"]),
             sorted(unit["original"]), unit["k"], unit["time_limit"]] + ([mode] if mode != "default" else [])
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:20]


def build_units(tasks: dict, records: list[dict], k: int, time_limit: float, limit: int | None,
                perturb: str = "default") -> dict[str, dict]:
    """One unit per distinct (model, gold scenario). Keys are stable hashes, so a rerun reuses finished units."""
    groups: dict[tuple, dict] = {}
    for t in tasks.values():   # paraphrases share their template's gold; family fixes the KPIs compared
        groups.setdefault(unit_id(t), {"task": t, "agents": {}})
    for r in records:
        if r["scenario"] is not None:
            groups[unit_id(tasks[r["task_id"]])]["agents"][scenario_hash(r["scenario"])] = r["scenario"]
    data_cache: dict[str, dict] = {}
    units = {}
    for (model_name, _family, gold_hash), g in sorted(groups.items())[:limit]:
        t = g["task"]
        data = data_cache.setdefault(model_name, get_model(model_name).load_data())
        cands = {**g["agents"], gold_hash: t.scenario}
        roles = {"gold": gold_hash}
        rw = equivalent_rewrite(t.scenario, data)
        if rw is not None:
            roles["rewrite"] = scenario_hash(rw)
            cands[roles["rewrite"]] = rw
        mt = mutant(t.scenario)
        if mt is not None:
            roles["mutant"], roles["mutant_site"] = scenario_hash(mt[0]), mt[1]
            cands[roles["mutant"]] = mt[0]
        original = [roles[r] for r in ("rewrite", "mutant") if r in roles]
        unit = {"model": model_name, "gold": t.scenario, "reference": t.reference, "kpi_keys": t.kpi_keys,
                "candidates": cands, "original": original, "k": k, "time_limit": time_limit,
                "family": t.family, "roles": roles, "uid": [model_name, _family, gold_hash], "perturb": perturb}
        units[unit_key(unit)] = unit
    return units


def unit_id(task) -> tuple[str, str, str]:
    return task.model, task.family, scenario_hash(task.scenario)


def run_units(units: dict[str, dict], cache: Path, jobs: int) -> dict[str, dict]:
    """Solve every unit not yet in the cache file, appending each as it finishes."""
    done = {}
    if cache.exists():
        for line in cache.open(encoding="utf-8"):
            if line.strip():
                rec = json.loads(line)
                done[rec["key"]] = rec["result"]
    todo = [k for k in units if k not in done]
    print(f"{len(units)} units, {len(units) - len(todo)} cached, {len(todo)} to solve", flush=True)
    t0 = time.perf_counter()
    with ProcessPoolExecutor(jobs) as pool, cache.open("a", encoding="utf-8") as fh:
        futures = {pool.submit(check_unit, units[k]): k for k in todo}
        for n, fut in enumerate(as_completed(futures), 1):
            key = futures[fut]
            done[key] = fut.result()
            fh.write(json.dumps({"key": key, "result": done[key]}) + "\n")
            fh.flush()
            if n % 100 == 0 or n == len(todo):
                print(f"  {n}/{len(todo)} units, {time.perf_counter() - t0:.0f} s", flush=True)
    return done


# ------------------------------------------------------------------ summary
def _pct(a: int, b: int) -> float | None:
    return round(100 * a / b, 2) if b else None


def score_records(tasks: dict, records: list[dict], units: dict, results: dict) -> list[dict]:
    """Per stored record: original and strict correctness with the copy verdicts (correct records only)."""
    by_uid = {tuple(u["uid"]): results[key] for key, u in units.items() if key in results}
    rows = []
    for r in records:
        t = tasks[r["task_id"]]
        row = {"agent": r["agent"], "task_id": t.id, "family": t.family, "correct": r["correct"], "strict": False}
        if r["correct"]:
            res = by_uid.get(unit_id(t))
            copies = res["results"][scenario_hash(r["scenario"])]["copies"] if res and r["scenario"] else None
            row["copies"], row["strict"] = copies, (strict_ok(copies) if copies is not None else None)
        rows.append(row)
    return rows


def agent_tables(rows: list[dict]) -> dict:
    per: dict[str, dict] = {}
    for agent in sorted({r["agent"] for r in rows}):
        rs = [r for r in rows if r["agent"] == agent]
        fams = {}
        for fam in sorted({r["family"] for r in rs}):
            fr = [r for r in rs if r["family"] == fam]
            o, st = sum(r["correct"] for r in fr), sum(bool(r["strict"]) for r in fr)
            fams[fam] = {"n": len(fr), "original": _pct(o, len(fr)), "strict": _pct(st, len(fr)),
                         "drop_pp": round(_pct(o - st, len(fr)), 2), "rejected": sum(r["correct"] and r["strict"] is False for r in fr),
                         "unchecked": sum(r["correct"] and r["strict"] is None for r in fr)}
        correct = [r for r in rs if r["correct"]]
        o, st = len(correct), sum(bool(r["strict"]) for r in rs)
        copies = [r.get("copies") or [] for r in correct]
        per[agent] = {"n": len(rs), "original_correct": o, "strict_correct": st,
                      "original": _pct(o, len(rs)), "strict": _pct(st, len(rs)), "drop_pp": round(_pct(o - st, len(rs)), 2),
                      "rejected_share_of_correct": _pct(sum(r["strict"] is False for r in correct), o),
                      "unchecked": sum(r["strict"] is None for r in correct),
                      "with_timeout": sum(any("timeout" in v for v in c) for c in copies),
                      "rejected_by_error": sum(strict_ok([v for v in c if v != "error"]) is not False and "error" in c for c in copies),
                      "by_family": fams}
    return per


def _role_stats(units: dict, results: dict, role: str) -> dict:
    stats: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for key, u in units.items():
        h = u["roles"].get(role)
        if h is None or key not in results:
            continue
        r = results[key]["results"][h]
        for fam in (u["family"], "all"):
            c = stats[fam]
            c["n"] += 1
            if r["original"] not in (None, "match"):
                c[f"original_{r['original']}"] += 1
                continue
            c["original_match"] += 1
            c["strict_rejected"] += strict_ok(r["copies"]) is False
            if strict_ok(r["copies"]) is None:
                c["unchecked"] += 1
            c["with_timeout"] += any("timeout" in v for v in r["copies"])
    return {fam: dict(c) for fam, c in sorted(stats.items())}


def summarize(tasks: dict, records: list[dict], units: dict, results: dict, missing: dict, args, seconds: float):
    rows = score_records(tasks, records, units, results)
    agents = agent_tables(rows)
    rank = lambda field: sorted(agents, key=lambda a: -agents[a][field])  # noqa: E731
    unchanged = [k for k, u in units.items() if k in results and not any(results[k]["data_changed"])]
    summary = {
        "k": args.k, "time_limit_s": args.time_limit, "perturb": args.perturb, "units": len(units), "units_solved": len(results),
        "run_seconds": round(seconds, 1), "solve_seconds_sum": round(sum(r["seconds"] for r in results.values()), 1),
        "correct_records_without_scenario": missing,
        "units_where_perturbation_changes_nothing": len(unchanged),
        "agents": agents, "ranking_original": rank("original"), "ranking_strict": rank("strict"),
        "mutants": _role_stats(units, results, "mutant"),
        "gold_self_check": _role_stats(units, results, "gold"),
        "equivalent_rewrite": _role_stats(units, results, "rewrite"),
    }
    summary["ranking_changes"] = summary["ranking_original"] != summary["ranking_strict"]
    return summary, rows


def write_markdown(s: dict, path: Path) -> None:
    fams = sorted({f for a in s["agents"].values() for f in a["by_family"]})
    lines = [f"# R1: strict scorer ({s.get('perturb', 'default')} perturbation, K = {s['k']} copies, "
             f"{s['time_limit_s']:.0f} s per solve)", "",
             f"{s['units']} gold groups; perturbation changes nothing in {s['units_where_perturbation_changes_nothing']}"
             f" of them (no float input outside the gold's edits: strict = original there). Run {s['run_seconds']:.0f} s.",
             "", "## Accuracy per agent (all tasks, templates and paraphrases)", "",
             "| agent | n | original % | strict % | drop pp | rejected / correct % | with timeout | unchecked (not counted as strict) | rejected by error |",
             "|---|---|---|---|---|---|---|---|---|"]
    for name, a in s["agents"].items():
        lines.append(f"| {name} | {a['n']} | {a['original']} | {a['strict']} | {a['drop_pp']} | "
                     f"{a['rejected_share_of_correct']} | {a['with_timeout']} | {a['unchecked']} | {a['rejected_by_error']} |")
    lines += ["", f"Ranking original: {', '.join(s['ranking_original'])}",
              f"Ranking strict:   {', '.join(s['ranking_strict'])}",
              f"Ranking changes: {s['ranking_changes']}", "", "## By family: original % / strict % (drop pp)", "",
              "| agent | " + " | ".join(fams) + " |", "|---|" + "---|" * len(fams)]
    for name, a in s["agents"].items():
        cells = [f"{a['by_family'][f]['original']} / {a['by_family'][f]['strict']} ({a['by_family'][f]['drop_pp']})"
                 if f in a["by_family"] else "" for f in fams]
        lines.append(f"| {name} | " + " | ".join(cells) + " |")
    for title, key in (("Mutation test (one mutant per gold group)", "mutants"),
                       ("False-rejection floor: the gold re-solved against itself", "gold_self_check"),
                       ("Equivalent rewrites of the gold", "equivalent_rewrite")):
        lines += ["", f"## {title}", "", "| family | n | original match | strict rejected | with timeout | other |",
                  "|---|---|---|---|---|---|"]
        for fam, c in s[key].items():
            other = {k: v for k, v in c.items() if k not in ("n", "original_match", "strict_rejected", "with_timeout")}
            lines.append(f"| {fam} | {c.get('n', 0)} | {c.get('original_match', 0)} | {c.get('strict_rejected', 0)} | "
                         f"{c.get('with_timeout', 0)} | {other or ''} |")
    lines += ["", f"Correct records without a stored scenario: {s['correct_records_without_scenario'] or 'none'}"]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--k", type=int, default=N_PERTURBATIONS, help="perturbed copies per gold")
    ap.add_argument("--time-limit", type=float, default=TIME_LIMIT, help="seconds per solve")
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--limit", type=int, default=None, help="first N gold groups only (smoke run)")
    ap.add_argument("--perturb", choices=PERTURB_MODES, default="default",
                    help="default: readings.perturbed_data (floats +-10 %%); strong: floats +-25 %%, integers +-20 %%")
    ap.add_argument("--out", default=str(ROOT / "results" / "r1"))
    args = ap.parse_args(argv)
    from whatifgym.tasks import current_task_files, load_tasks

    t0 = time.perf_counter()
    tasks = {t.id: t for f in current_task_files(paraphrases=True) for t in load_tasks(f)}
    records, missing = load_records()
    units = build_units(tasks, records, args.k, args.time_limit, args.limit, args.perturb)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    results = run_units(units, out / "units.jsonl", args.jobs)
    if args.limit is not None:
        keep = {tuple(u["uid"]) for u in units.values()}
        records = [r for r in records if unit_id(tasks[r["task_id"]]) in keep]
    summary, rows = summarize(tasks, records, units, results, missing, args, time.perf_counter() - t0)
    (out / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    with (out / "records.jsonl").open("w", encoding="utf-8") as fh:
        fh.writelines(json.dumps(r) + "\n" for r in rows if r["correct"])
    write_markdown(summary, out / "summary.md")
    print((out / "summary.md").read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
