#!/usr/bin/env python3
"""Table of the B2 inference-only fixes on the training stack (pod_score_fixes.sh), means over seeds.

    python training/b2_vllm_table.py [--root results/baselines/pod] [--out training/results/b2_vllm_table.json]

For every `<label>+ex+r2` folder it first writes `<label>+ex`: the same records with every retried episode scored
as an invalid answer, which is what the run without retries gives (greedy decoding, so the first answer is the
same). Columns as in the paper's table: all 2,078 held-out tasks, valid, clear (1,812), new (112 clear tasks whose
template is not among the pool tasks), under-specified (266). Each fixed row also gets exact McNemar tests against
the same models without the fix, on all, clear and new tasks, pooling the paired tasks of every seed.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "training"))
from compare_runs import HELD_OUT, POOL_RANGE, load_records, mcnemar_p, summarise  # noqa: E402

N_ALL, N_US, N_NEW = 2078, 266, 112
ROWS = [("Untrained", ["training-base"]), ("GRPO", [f"trained-run5-seed{s}" for s in (1, 2, 3)]),
        ("SFT", [f"sft-pool-seed{s}" for s in (1, 2, 3)]), ("SFT -> GRPO", [f"sft-grpo-seed{s}" for s in (1, 2, 3)]),
        ("SFT + asking", [f"sft-pool-ask-seed{s}" for s in (1, 2, 3)])]
FIXES = ["", "+r2", "+ex", "+ex+r2"]


def first_answers(src: Path, dst: Path) -> None:
    """Write the no-retry version of a retry run: a retried episode ends with its first, invalid answer."""
    dst.mkdir(parents=True, exist_ok=True)
    for f in sorted(src.glob("*.jsonl")):
        with f.open(encoding="utf-8") as fin, (dst / f.name).open("w", encoding="utf-8") as fout:
            for line in fin:
                r = json.loads(line)
                if r["agent_state"].get("invalid_retries"):
                    r = {**r, "correct": False, "valid_dsl": False, "reward": 0.0, "derived_from_retry_run": True}
                fout.write(json.dumps(r) + "\n")


def columns(row: dict) -> dict:
    us = row["heldout_by_family"].get("under_specified", 0.0)
    return {"all": row["heldout"], "valid": row["heldout_valid"],
            "clear": round((row["heldout"] * N_ALL - us * N_US) / (N_ALL - N_US), 1),
            "new": round((row["heldout_unseen_tmpl"] * (N_NEW + N_US) - us * N_US) / N_NEW, 1),
            "under_specified": us, "n": row["heldout_n"]}


def paired(before: dict, after: dict, pool_templates: set[str], tally: dict) -> None:
    """Add one seed's gained/lost/n counts to tally, per subset: all held-out, clear, new."""
    held = [i for i, r in before.items() if not r["_para"] and r["_model"] in HELD_OUT]
    clear = [i for i in held if before[i]["_family"] != "under_specified"]
    new = [i for i in clear if before[i]["template"] not in pool_templates]
    for key, ids in (("all", held), ("clear", clear), ("new", new)):
        t = tally.setdefault(key, {"gained": 0, "lost": 0, "n": 0})
        t["gained"] += sum(after[i]["correct"] and not before[i]["correct"] for i in ids)
        t["lost"] += sum(before[i]["correct"] and not after[i]["correct"] for i in ids)
        t["n"] += len(ids)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, default=ROOT / "results" / "baselines" / "pod")
    ap.add_argument("--pass-rates", type=Path, default=ROOT / "training" / "results" / "run5_pass_rates.json")
    ap.add_argument("--out", type=Path, default=ROOT / "training" / "results" / "b2_vllm_table.json")
    args = ap.parse_args(argv)

    for src in sorted(args.root.glob("*+ex+r2")):
        first_answers(src, args.root / src.name.replace("+ex+r2", "+ex"))
    rates = json.loads(args.pass_rates.read_text(encoding="utf-8"))
    pool = {t for t, p in rates.items() if POOL_RANGE[0] <= p <= POOL_RANGE[1]}
    ref = load_records(args.root / "training-base")              # full set: the pool tasks give the pool templates
    pool_templates = {ref[t]["template"] for t in pool if t in ref}
    assert len(pool_templates) > 0, "the plain training-base folder must hold the full task set"

    table = []
    for name, labels in ROWS:
        for fix in FIXES:
            have = [lab for lab in labels if (args.root / (lab + fix)).is_dir()]
            if not have:
                continue
            cols, tally = [], {}
            for lab in have:
                recs = load_records(args.root / (lab + fix))
                cols.append(columns(summarise(lab + fix, recs, None, pool, pool_templates)))
                if fix:
                    paired(load_records(args.root / lab), recs, pool_templates, tally)
            assert all(c["n"] == N_ALL for c in cols), (name, fix, [c["n"] for c in cols])
            mean = {k: round(sum(c[k] for c in cols) / len(cols), 1) for k in ("all", "valid", "clear", "new", "under_specified")}
            tests = {k: {**t, "p": mcnemar_p(t["gained"], t["lost"])} for k, t in tally.items()}
            table.append({"row": name, "fix": fix or "none", "seeds": len(cols), **mean, **({"vs_none": tests} if fix else {})})
    print(f"{'row':14}{'fix':9}{'seeds':>6}{'all':>7}{'valid':>7}{'clear':>7}{'new':>7}{'under':>7}")
    for t in table:
        tests = "  ".join(f"{k} +{v['gained']}/-{v['lost']} p={v['p']:.2g}" for k, v in t.get("vs_none", {}).items())
        print(f"{t['row']:14}{t['fix']:9}{t['seeds']:>6}{t['all']:>7}{t['valid']:>7}{t['clear']:>7}{t['new']:>7}"
              f"{t['under_specified']:>7}  {tests}")
    args.out.write_text(json.dumps(table, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
