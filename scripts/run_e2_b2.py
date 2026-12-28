#!/usr/bin/env python3
"""Resumable Ollama runs for two experiments, through scripts/run_baseline.py (same prompt, settings and scorer as the
published local baselines: JSON mode, temperature 0, seed 0, thinking off, context 16384, 32768 for drone_network).

    python scripts/run_e2_b2.py e2 --model qwen3:4b-instruct-2507-q4_K_M --condition default_examples
    python scripts/run_e2_b2.py e2 --model qwen3:14b --condition all_examples
    python scripts/run_e2_b2.py b2 --condition retry2          # retry2 | all_examples | retry2_all_examples

E2 (do untrained models ask only when it matters?): the 481 ask-relevant current under-specified tasks plus the 177
twins (5 current, 172 extra from training/results/readings_twins.jsonl), question-sensitive planner, cost ask policy.
One chunk per base model -> results/e2/<condition>/<model>/<base_model>.jsonl.

B2 (cheap non-RL fixes for the 4B model): all 2,078 template tasks of the 14 held-out base models, default ask policy
and planner. One chunk per task file -> results/b2/<condition>/<base_model>.<family>.jsonl.

A chunk whose result file exists is skipped, so an interrupted run continues where it stopped.
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import run_baseline  # noqa: E402
from whatifgym.tasks import current_task_files  # noqa: E402

LABELS = ROOT / "training" / "results" / "readings_labels.json"
TWINS = ROOT / "training" / "results" / "readings_twins.jsonl"
B2_MODEL = "qwen3:4b-instruct-2507-q4_K_M"
HELD_OUT = ("power_generation_hydro manpower_planning mining assignment_with_constraints covid19_facility_location "
            "economic_planning fantasy_basketball optimize_power_schedule railway_dispatching airline_planning "
            "drone_network jobshop_ft06 single_machine_scheduling technician_routing_scheduling").split()
LONG_PROMPT_MODELS = {"drone_network": 32768}   # prompts longer than the default 16384-token window
E2_CONDITIONS = {"default_examples": [], "all_examples": ["--prompt-examples", "all"]}
B2_CONDITIONS = {"retry2": ["--retry-invalid", "2"], "all_examples": ["--prompt-examples", "all"],
                 "retry2_all_examples": ["--retry-invalid", "2", "--prompt-examples", "all"]}


def slug(model: str) -> str:
    return model.replace(":", "-").replace("/", "-")


def e2_ids_by_model() -> dict[str, list[str]]:
    """E2 task ids by base model: current ask-relevant + current twins + extra twins."""
    labels = json.loads(LABELS.read_text(encoding="utf-8"))
    by_model: dict[str, list[str]] = collections.defaultdict(list)
    for row in labels["current"] + labels["extra_twins"]:
        by_model[row["model"]].append(row["id"])
    return dict(by_model)


def run_chunk(argv: list[str], out: Path, log: Path) -> None:
    if out.exists():
        print(f"skip   {out.relative_to(ROOT)} (exists)", flush=True)
        return
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".partial")
    t0 = time.time()
    run_baseline.main(argv + ["--out", str(tmp)])
    tmp.rename(out)   # only a complete chunk counts as done
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{out.relative_to(ROOT)}\t{time.time() - t0:.0f}s\n")
    print(f"done   {out.relative_to(ROOT)} in {time.time() - t0:.0f}s", flush=True)


def ollama_args(model: str, base_model: str) -> list[str]:
    return ["--agent", "ollama", "--model", model, "--num-ctx", str(LONG_PROMPT_MODELS.get(base_model, 16384))]


def run_e2(model: str, condition: str) -> None:
    folder = ROOT / "results" / "e2" / condition / slug(model)
    ids_dir = ROOT / "results" / "e2" / "task_ids"
    ids_dir.mkdir(parents=True, exist_ok=True)
    for base_model, ids in sorted(e2_ids_by_model().items()):
        ids_file = ids_dir / f"{base_model}.json"
        ids_file.write_text(json.dumps(ids), encoding="utf-8")
        argv = ["--tasks", str(ROOT / "tasks" / base_model / "under_specified_v0.jsonl"), "--task-file", str(TWINS),
                "--task-ids", str(ids_file), "--question-sensitive", "--ask-policy", "cost",
                *ollama_args(model, base_model), *E2_CONDITIONS[condition],
                "--save-answers", str(folder / "raw_answers" / base_model)]
        run_chunk(argv, folder / f"{base_model}.jsonl", ROOT / "results" / "e2" / "runlog.tsv")


def b2_files() -> list[Path]:
    return [f for f in current_task_files() if f.parent.name in HELD_OUT and not f.stem.endswith("_nl")]


def run_b2(condition: str) -> None:
    folder = ROOT / "results" / "b2" / condition
    for path in b2_files():
        base_model = path.parent.name
        argv = ["--tasks", str(path), *ollama_args(B2_MODEL, base_model), *B2_CONDITIONS[condition],
                "--save-answers", str(folder / "raw_answers" / base_model)]
        run_chunk(argv, folder / f"{base_model}.{path.stem}.jsonl", ROOT / "results" / "b2" / "runlog.tsv")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("experiment", choices=["e2", "b2"])
    ap.add_argument("--model", default=B2_MODEL, help="Ollama tag (e2 only; b2 always uses the 4B Instruct build)")
    ap.add_argument("--condition", required=True, help=f"e2: {sorted(E2_CONDITIONS)}; b2: {sorted(B2_CONDITIONS)}")
    args = ap.parse_args(argv)
    conditions = E2_CONDITIONS if args.experiment == "e2" else B2_CONDITIONS
    if args.condition not in conditions:
        raise SystemExit(f"unknown condition {args.condition!r} for {args.experiment}; use one of {sorted(conditions)}")
    t0 = time.time()
    if args.experiment == "e2":
        run_e2(args.model, args.condition)
    else:
        run_b2(args.condition)
    print(f"all done in {(time.time() - t0) / 60:.1f} min", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
