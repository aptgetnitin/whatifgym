#!/usr/bin/env python3
"""Label every under-specified task as ``twin`` or ``ask_relevant`` (``whatifgym.readings``), and make more twins.

    python training/label_readings.py                     # current set + 40 extra draws per base model
    python training/label_readings.py --extra 0 --robust  # current set only, robust twins checked on perturbed data
    python training/label_readings.py --skip-current --models factory_planning mining --extra 200 --seed 101 \
        --labels-out training/results/readings_labels_s101.json --twins-out training/results/readings_twins_s101.jsonl

Part 1 labels the under-specified tasks of the current benchmark (``whatifgym.tasks.current_task_files``).
Part 2 draws more tasks from the same under-specified wrapping with ``EXTRA_SEED`` (ids never collide with the
benchmark's seed-0 ids) and without the "must change the plan" filter, labels them, and keeps the twins in
``training/results/readings_twins.jsonl``. The task files under ``tasks/`` are only read.

Writes ``training/results/readings_labels.json`` (per task: id, base model, source template, label, counts) and
prints twin / ask_relevant counts per base model and per source template.
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from whatifgym.families import FAMILIES  # noqa: E402
from whatifgym.readings import label_task  # noqa: E402
from whatifgym.tasks import Task, current_task_files, load_tasks, save_tasks  # noqa: E402

FAMILY = "under_specified"
EXTRA_SEED = 100
EXTRA_PER_MODEL = 40
EXTRA_MAX_SECONDS = 600.0
OUT = ROOT / "training" / "results" / "readings_labels.json"
TWINS_OUT = ROOT / "training" / "results" / "readings_twins.jsonl"


def _record(args: tuple[Task, bool]) -> dict:
    task, robust = args
    return {"id": task.id, "model": task.model, "source_template": (task.clarification or {}).get("source_template"),
            **label_task(task, robust=robust).to_dict()}


def _extra_for_model(args: tuple[str, int, int]) -> list[Task]:
    """Draw ``n`` more under-specified tasks for one model, keeping those that do not change the plan too."""
    model, n, seed = args
    try:
        return FAMILIES[FAMILY](model).generate(n, seed=seed, max_seconds=EXTRA_MAX_SECONDS, require_effect=False)
    except Exception as exc:  # noqa: BLE001 - one model failing must not lose the others
        print(f"{model}: generation failed: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return []


def _summary(records: list[dict], key: str) -> dict[str, dict[str, int]]:
    out: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for r in records:
        out[r[key]][r["label"]] += 1
    return {k: dict(v) for k, v in sorted(out.items())}


def _print_table(title: str, table: dict[str, dict[str, int]]) -> None:
    print(f"\n{title}")
    print(f"  {'':40s} {'twin':>6s} {'ask_rel':>8s} {'unlab':>6s}")
    for k, c in table.items():
        print(f"  {str(k)[:40]:40s} {c.get('twin', 0):6d} {c.get('ask_relevant', 0):8d} {c.get('unlabelled', 0):6d}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--extra", type=int, default=EXTRA_PER_MODEL, help="extra draws per base model (0 = none)")
    ap.add_argument("--robust", action="store_true", help="also check twins on perturbed data (slower)")
    ap.add_argument("--jobs", type=int, default=8)
    ap.add_argument("--seed", type=int, default=EXTRA_SEED, help="seed of the extra draws (ids carry it, so seeds never collide)")
    ap.add_argument("--models", nargs="*", default=None, help="draw extras only for these base models (default: all)")
    ap.add_argument("--skip-current", action="store_true", help="do not relabel the current set")
    ap.add_argument("--labels-out", type=Path, default=OUT)
    ap.add_argument("--twins-out", type=Path, default=TWINS_OUT)
    args = ap.parse_args(argv)
    t0 = time.time()

    files = [p for p in current_task_files(paraphrases=False) if p.stem.startswith(FAMILY)]
    tasks = [t for p in files for t in load_tasks(p)]
    models = sorted({t.model for t in tasks} if args.models is None else set(args.models))
    with ProcessPoolExecutor(args.jobs) as pool:
        current = [] if args.skip_current else list(pool.map(_record, [(t, args.robust) for t in tasks]))
        drawn = [t for ts in pool.map(_extra_for_model, [(m, args.extra, args.seed) for m in models if args.extra > 0])
                 for t in ts]
        extra = list(pool.map(_record, [(t, args.robust) for t in drawn]))
    twins = [t for t, r in zip(drawn, extra) if r["label"] == "twin"]
    seconds = round(time.time() - t0, 1)

    extra_twins = [r for r in extra if r["label"] == "twin"]
    args.labels_out.write_text(json.dumps({"current": current, "extra_twins": extra_twins, "extra_generated": len(extra),
                                           "extra_seed": args.seed, "robust_checked": args.robust, "seconds": seconds},
                                          indent=1), encoding="utf-8")
    save_tasks(twins, args.twins_out)

    counts = collections.Counter(r["label"] for r in current)
    print(f"current under-specified tasks: {len(current)} in {len(files)} files -> {dict(counts)}")
    _print_table("current set, per base model", _summary(current, "model"))
    _print_table("current set, per source template", _summary(current, "source_template"))
    if args.robust:
        print(f"robust twins (current): {sum(1 for r in current if r['robust'])}")
    print(f"\nextra draws: {len(extra)} -> {dict(collections.Counter(r['label'] for r in extra))}; "
          f"{len(extra_twins)} twins kept in {args.twins_out}")
    _print_table("extra twins, per base model", _summary(extra_twins, "model"))
    _print_table("extra twins, per source template", _summary(extra_twins, "source_template"))
    print(f"\nwrote {args.labels_out} in {seconds}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
