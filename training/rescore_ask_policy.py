#!/usr/bin/env python3
"""Re-score saved under-specified episodes under both ask policies, split by readings label.

    python training/label_readings.py          # first: writes training/results/readings_labels.json
    python training/rescore_ask_policy.py      # every model folder under results/baselines/{local,pod}

Each saved record keeps the agent's final scenario and whether it asked, so the episode is replayed through the
environment (no model is called) and its oracle result scored twice: ``required`` (the published rule: answering
without asking scores 0) and ``cost`` (a flat ``ASK_COST`` once per episode that asked). ``acc`` is the true correctness of the
final scenario, which the ``required`` record hides when the agent did not ask. Columns per model and label:
episodes, accuracy, mean reward under each policy, asking rate.
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

sys.path.insert(0, str(ROOT / "scripts"))

from run_baseline import NO_ANSWER, call_failed  # noqa: E402
from whatifgym.env import WhatIfEnv  # noqa: E402
from whatifgym.scoring import ASK_POLICIES, score_episode  # noqa: E402
from whatifgym.tasks import load_tasks  # noqa: E402

LABELS = ROOT / "training" / "results" / "readings_labels.json"
RESULT_ROOTS = (ROOT / "results" / "baselines" / "local", ROOT / "results" / "baselines" / "pod")
FILE_GLOB = "*.under_specified_v0.jsonl"


def replay_file(path: str) -> list[dict]:
    """One row per record: agent folder, task id, asked, correct, reward under each policy."""
    model_name, stem = Path(path).name[: -len(".jsonl")].split(".", 1)
    tasks = {t.id: t for t in load_tasks(ROOT / "tasks" / model_name / f"{stem}.jsonl")}
    env = WhatIfEnv(list(tasks.values()))
    rows = []
    for line in open(path, encoding="utf-8"):
        if not line.strip():
            continue
        r = json.loads(line)
        task = tasks[r["task_id"]]
        env.reset(task)
        if r["asked"]:
            env.step({"type": "ask", "text": "replayed question"})
        action = NO_ANSWER if call_failed(r.get("agent_state", {})) else r["final_action"]
        done = False
        while not done:   # a final action that is itself a question ends the episode at the turn limit
            _, _, done, info = env.step(action)
        scores = {p: score_episode(task.reference, info.get("result"), valid_dsl=info["score"]["valid_dsl"],
                                   asked=r["asked"], ask_needed=task.ask_needed, kpi_keys=task.kpi_keys, ask_policy=p)
                  for p in ASK_POLICIES}
        rows.append({"agent": Path(path).parent.name, "task_id": task.id, "asked": r["asked"],
                     "correct": scores["cost"].correct, **{p: s.reward for p, s in scores.items()}})
    return rows


def _report(rows: list[dict], labels: dict[str, str]) -> None:
    groups: dict[tuple[str, str], list[dict]] = collections.defaultdict(list)
    for r in rows:
        label = labels.get(r["task_id"], "unlabelled")
        groups[(r["agent"], label)].append(r)
        groups[(r["agent"], "all")].append(r)
    mean = lambda xs: sum(xs) / len(xs) if xs else float("nan")   # noqa: E731
    print(f"{'agent':32s} {'label':13s} {'n':>4s} {'acc':>6s} {'R_req':>6s} {'R_cost':>6s} {'ask%':>6s}")
    for (agent, label), rs in sorted(groups.items()):
        print(f"{agent:32s} {label:13s} {len(rs):4d} {mean([r['correct'] for r in rs]):6.3f} "
              f"{mean([r['required'] for r in rs]):6.3f} {mean([r['cost'] for r in rs]):6.3f} "
              f"{100 * mean([r['asked'] for r in rs]):6.1f}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folders", nargs="*", help="agent folders (default: every folder under results/baselines/{local,pod})")
    ap.add_argument("--jobs", type=int, default=8)
    args = ap.parse_args(argv)
    if not LABELS.exists():
        print(f"missing {LABELS.relative_to(ROOT)}: run training/label_readings.py first", file=sys.stderr)
        return 1
    labels = {r["id"]: r["label"] for r in json.loads(LABELS.read_text(encoding="utf-8"))["current"]}
    folders = [Path(f) for f in args.folders] or [d for root in RESULT_ROOTS for d in sorted(root.iterdir()) if d.is_dir()]
    files = [str(f) for d in folders for f in sorted(d.glob(FILE_GLOB))]
    if not files:
        print("no saved under-specified episodes found", file=sys.stderr)
        return 1
    with ProcessPoolExecutor(args.jobs) as pool:
        rows = [row for rs in pool.map(replay_file, files) for row in rs]
    _report(rows, labels)
    return 0


if __name__ == "__main__":
    sys.exit(main())
