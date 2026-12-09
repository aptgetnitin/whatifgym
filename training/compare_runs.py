#!/usr/bin/env python3
"""Compare full-set scoring folders (score_models.py output) on the splits the paper reports.

    python training/compare_runs.py results/baselines/pod/training-base results/baselines/pod/trained-run5-seed1 ...

For each folder (one label): accuracy and valid share on the 3,722 template tasks, on the 2,078 tasks of the 14
held-out base models, on the eleven held-out models added last, on the 176 pool tasks, on the paraphrases; the
held-out split by whether the task's template occurs in the 176-task pool; valid-but-wrong share; accuracy by
family on the held-out models. Paired McNemar tests against the first folder on the held-out template tasks.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

HELD_OUT = ("power_generation_hydro manpower_planning mining assignment_with_constraints covid19_facility_location "
            "economic_planning fantasy_basketball optimize_power_schedule railway_dispatching airline_planning "
            "drone_network jobshop_ft06 single_machine_scheduling technician_routing_scheduling").split()
EARLY_HELD_OUT = {"power_generation_hydro", "manpower_planning", "mining"}
POOL_RANGE = (0.1, 0.9)


def load_records(folder: Path) -> dict[str, dict]:
    """task id -> record, for template tasks and paraphrases (paraphrase files have `_nl` in the stem)."""
    out = {}
    for f in sorted(folder.glob("*.jsonl")):
        model, rest = f.stem.split(".", 1)
        para = "_nl" in rest
        family = rest.split("_v", 1)[0]
        for line in f.open(encoding="utf-8"):
            r = json.loads(line)
            r["_para"], r["_model"], r["_family"] = para, model, family
            out[r["task_id"]] = r
    return out


def mcnemar_p(b: int, c: int) -> float:
    """Exact two-sided McNemar p-value from the discordant counts."""
    n, k = b + c, min(b, c)
    if n == 0:
        return 1.0
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n)


def pct(xs: list[bool]) -> float | None:
    return round(100 * sum(xs) / len(xs), 2) if xs else None


def summarise(label: str, recs: dict[str, dict], first: dict[str, dict] | None, pool: set[str],
              pool_templates: set[str]) -> dict:
    tmpl = [r for r in recs.values() if not r["_para"]]
    held = [r for r in tmpl if r["_model"] in HELD_OUT]
    late = [r for r in held if r["_model"] not in EARLY_HELD_OUT]
    seen = [r for r in held if r["template"] in pool_templates]
    unseen = [r for r in held if r["template"] not in pool_templates]
    fam: dict[str, list[bool]] = {}
    for r in held:
        fam.setdefault(r["_family"], []).append(r["correct"])
    row = {
        "label": label, "templates": pct([r["correct"] for r in tmpl]), "templates_n": len(tmpl),
        "valid": pct([r["valid_dsl"] for r in tmpl]),
        "valid_wrong": pct([r["valid_dsl"] and not r["correct"] for r in tmpl]),
        "heldout": pct([r["correct"] for r in held]), "heldout_n": len(held),
        "heldout_valid": pct([r["valid_dsl"] for r in held]),
        "heldout_late11": pct([r["correct"] for r in late]), "late_n": len(late),
        "heldout_seen_tmpl": pct([r["correct"] for r in seen]), "seen_n": len(seen),
        "heldout_unseen_tmpl": pct([r["correct"] for r in unseen]), "unseen_n": len(unseen),
        "pool": pct([recs[t]["correct"] for t in pool if t in recs]),
        "paraphrases": pct([r["correct"] for r in recs.values() if r["_para"]]),
        "heldout_by_family": {k: pct(v) for k, v in sorted(fam.items())},
    }
    if first is not None:
        ids = [r["task_id"] for r in held if r["task_id"] in first]
        b = sum(recs[i]["correct"] and not first[i]["correct"] for i in ids)
        c = sum(first[i]["correct"] and not recs[i]["correct"] for i in ids)
        row["vs_first_heldout"] = {"gained": b, "lost": c, "p": mcnemar_p(b, c)}
    return row


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folders", nargs="+", type=Path)
    ap.add_argument("--pass-rates", type=Path, default=ROOT / "training" / "results" / "run5_pass_rates.json")
    ap.add_argument("--out", type=Path, default=None, help="write the comparison as JSON")
    args = ap.parse_args(argv)

    rates = json.loads(args.pass_rates.read_text(encoding="utf-8"))
    pool = {t for t, p in rates.items() if POOL_RANGE[0] <= p <= POOL_RANGE[1]}
    runs = {f.name: load_records(f) for f in args.folders}
    first = next(iter(runs.values()))
    pool_templates = {first[t]["template"] for t in pool if t in first}
    rows = [summarise(label, recs, None if recs is first else first, pool, pool_templates)
            for label, recs in runs.items()]
    keys = ["templates", "valid", "valid_wrong", "heldout", "heldout_late11", "heldout_seen_tmpl",
            "heldout_unseen_tmpl", "pool", "paraphrases"]
    print("label".ljust(24) + "".join(k[:12].rjust(13) for k in keys))
    for r in rows:
        vs = r.get("vs_first_heldout")
        print(r["label"].ljust(24) + "".join(str(r[k]).rjust(13) for k in keys)
              + (f"   vs first: +{vs['gained']}/-{vs['lost']} p={vs['p']:.1e}" if vs else ""))
    if args.out:
        args.out.write_text(json.dumps(rows, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
