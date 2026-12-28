#!/usr/bin/env python3
"""Tables for the runs of scripts/run_e2_b2.py.

    python scripts/summarise_e2_b2.py e2     # -> results/e2/summary.json, results/e2/summary.md
    python scripts/summarise_e2_b2.py b2     # -> results/b2/summary.json, results/b2/summary.md

E2, per model and condition, on twins and on ask-relevant tasks: ask rate, accuracy (true correctness of the final
scenario; the cost policy hides nothing), mean reward under the cost policy; on asked ask-relevant tasks, how often the
question-sensitive planner revealed a slot (entity, amount or both) rather than asking to be specific, and accuracy
after each kind of reply. The stored published episodes (insensitive planner, required policy) on the same current
tasks are replayed for their true correctness (training/rescore_ask_policy.py).

B2, per condition against the published Ollama 4B Instruct baseline on the same 2,078 tasks: accuracy, valid-scenario
rate, paired exact McNemar test, accuracy by family, and how often a retry repaired an invalid scenario.
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "training"))

from whatifgym.env import VAGUE_REPLY, _slots  # noqa: E402
from whatifgym.tasks import load_tasks  # noqa: E402

import run_e2_b2  # noqa: E402

E2_DIR, B2_DIR = ROOT / "results" / "e2", ROOT / "results" / "b2"
BASELINE_DIR = ROOT / "results" / "baselines" / "local"
E2_MODELS = ["qwen3:4b-instruct-2507-q4_K_M", "qwen3:14b", "qwen3:8b", "gpt-oss:20b"]


def mean(xs) -> float | None:
    xs = list(xs)
    return round(sum(xs) / len(xs), 4) if xs else None


def pct(x: float | None) -> str:
    return "–" if x is None else f"{100 * x:.1f} %"


def mcnemar(a: list[bool], b: list[bool]) -> dict:
    """Paired exact McNemar (two-sided binomial on the discordant pairs). `lost` = a right, b wrong."""
    lost = sum(x and not y for x, y in zip(a, b))
    gained = sum(y and not x for x, y in zip(a, b))
    n, k = lost + gained, min(lost, gained)
    p = min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n) if n else 1.0
    return {"lost": lost, "gained": gained, "p": round(p, 6)}


def read_records(paths) -> dict[str, dict]:
    return {r["task_id"]: r for p in paths for line in open(p, encoding="utf-8") if line.strip()
            for r in [json.loads(line)]}


# ------------------------------------------------------------------------------------------------ E2
def reply_kind(task, reply: str) -> str:
    if reply == VAGUE_REPLY:
        return "vague"
    entity, amount, _ = _slots(task)
    return "entity" if reply == entity else "amount" if reply == amount else "both"


def e2_tasks() -> dict:
    files = [ROOT / "tasks" / m / "under_specified_v0.jsonl" for m in run_e2_b2.e2_ids_by_model()]
    return {t.id: t for f in [*files, run_e2_b2.TWINS] for t in load_tasks(f)}


def e2_group(recs: list[dict], tasks: dict, ask_relevant: bool) -> dict:
    out = {"n": len(recs), "ask_rate": mean(r["asked"] for r in recs), "accuracy": mean(r["correct"] for r in recs),
           "mean_reward_cost": mean(r["reward"] for r in recs), "valid": mean(r["valid_dsl"] for r in recs),
           "accuracy_not_asked": mean(r["correct"] for r in recs if not r["asked"])}
    asked = [r for r in recs if r["asked"]]
    out["accuracy_asked"] = mean(r["correct"] for r in asked)
    if ask_relevant and asked:
        kinds = {r["task_id"]: [reply_kind(tasks[r["task_id"]], d["text"]) for d in r["dialogue"] if d["role"] == "planner"]
                 for r in asked}
        informative = [r for r in asked if any(k != "vague" for k in kinds[r["task_id"]])]
        # full = the replies together gave both the row/scope and the amount
        def is_full(r: dict) -> bool:
            got = set(kinds[r["task_id"]])
            no_amount = _slots(tasks[r["task_id"]])[1] is None   # e.g. a removed row: the entity is all there is
            return "both" in got or {"entity", "amount"} <= got or (no_amount and "entity" in got)

        full = [r for r in informative if is_full(r)]
        vague = [r for r in asked if r not in informative]
        first = collections.Counter(kinds[r["task_id"]][0] for r in asked)
        out.update({"informative_reply_rate": mean(r in informative for r in asked),
                    "first_reply_kind": dict(first), "mean_questions": mean(len(kinds[r["task_id"]]) for r in asked),
                    "accuracy_after_informative": mean(r["correct"] for r in informative), "n_informative": len(informative),
                    "accuracy_after_full": mean(r["correct"] for r in full), "n_full": len(full),
                    "accuracy_after_partial": mean(r["correct"] for r in informative if r not in full),
                    "n_partial": len(informative) - len(full),
                    "accuracy_after_vague_only": mean(r["correct"] for r in vague), "n_vague_only": len(vague)})
    return out


def stored_insensitive(model: str, labels: dict[str, str]) -> dict | None:
    """Published episodes (insensitive planner, required policy) on the same current tasks, replayed for true correctness."""
    from rescore_ask_policy import replay_file

    folder = BASELINE_DIR / run_e2_b2.slug(model)
    files = sorted(folder.glob("*.under_specified_v0.jsonl"))
    if not files:
        return None
    rows = [row for f in files for row in replay_file(str(f))]
    out = {}
    for label in ("ask_relevant", "twin"):
        rs = [r for r in rows if labels.get(r["task_id"]) == label]
        out[label] = {"n": len(rs), "ask_rate": mean(r["asked"] for r in rs), "accuracy": mean(r["correct"] for r in rs),
                      "accuracy_asked": mean(r["correct"] for r in rs if r["asked"]),
                      "mean_reward_cost": mean(r["cost"] for r in rs)}
    return out


def summarise_e2() -> dict:
    lab = json.loads(run_e2_b2.LABELS.read_text(encoding="utf-8"))
    labels = {r["id"]: r["label"] for r in lab["current"] + lab["extra_twins"]}
    current_labels = {r["id"]: r["label"] for r in lab["current"]}
    tasks = e2_tasks()
    results, records = {}, {}
    for cond in run_e2_b2.E2_CONDITIONS:
        for model in E2_MODELS:
            files = sorted((E2_DIR / cond / run_e2_b2.slug(model)).glob("*.jsonl"))
            if not files:
                continue
            recs = read_records(files)
            records[(cond, model)] = recs
            entry = {"n_records": len(recs), "complete": len(recs) == len(labels)}
            for label in ("twin", "ask_relevant"):
                entry[label] = e2_group([r for r in recs.values() if labels[r["task_id"]] == label], tasks, label == "ask_relevant")
            entry["current_twins_only"] = e2_group([r for r in recs.values() if current_labels.get(r["task_id"]) == "twin"], tasks, False)
            results.setdefault(cond, {})[model] = entry
    cache = E2_DIR / "stored_insensitive.json"   # the replay re-solves ~2,000 episodes: do it once
    if cache.exists():
        stored = json.loads(cache.read_text(encoding="utf-8"))
    else:
        stored = {m: s for m in E2_MODELS if (s := stored_insensitive(m, current_labels))}
        cache.write_text(json.dumps(stored, indent=1), encoding="utf-8")
    paired = {}
    for model in E2_MODELS:
        a, b = records.get(("default_examples", model)), records.get(("all_examples", model))
        if a and b:
            ids = sorted(set(a) & set(b))
            paired[model] = {lab_: {k: mcnemar([a[i][k] for i in ids if labels[i] == lab_], [b[i][k] for i in ids if labels[i] == lab_])
                                    for k in ("asked", "correct")} for lab_ in ("twin", "ask_relevant")}
    return {"settings": "question_sensitive=True, ask_policy=cost; Ollama JSON mode, thinking off, temperature 0, seed 0, "
                        "num_ctx 16384 (32768 drone_network); same prompt as the published baselines unless all_examples",
            "n_tasks": {"ask_relevant": sum(v == "ask_relevant" for v in labels.values()), "twin": sum(v == "twin" for v in labels.values())},
            "results": results, "stored_insensitive_required": stored,
            "all_examples_vs_default_mcnemar": paired}


def e2_markdown(s: dict) -> str:
    L = ["# E2: do untrained models ask only when it matters?", "",
         f"Question-sensitive planner, cost ask policy (0.05 once per episode that asked). {s['n_tasks']['ask_relevant']} ask-relevant "
         f"current under-specified tasks and {s['n_tasks']['twin']} twins (5 current + 172 extra). Accuracy = the final "
         "scenario's result matches the gold result. Ollama settings as the published baselines.", "",
         "## Ask rate, accuracy, reward", "",
         "| model | condition | twins: ask | twins: acc | twins: reward | ask-rel.: ask | ask-rel.: acc | ask-rel.: reward | ask-rel.: acc not asked |",
         "|---|---|---|---|---|---|---|---|---|"]
    for cond, models in s["results"].items():
        for model, e in models.items():
            t, a = e["twin"], e["ask_relevant"]
            L.append(f"| {model} | {cond} | {pct(t['ask_rate'])} | {pct(t['accuracy'])} | {t['mean_reward_cost']:.3f} | "
                     f"{pct(a['ask_rate'])} | {pct(a['accuracy'])} | {a['mean_reward_cost']:.3f} | {pct(a['accuracy_not_asked'])} |")
    L += ["", "## Questions on ask-relevant tasks (asked episodes only)", "",
          "Informative = at least one planner reply revealed a slot (which row/scope, how much, or both); full detail = the "
          "replies together gave both; partial = only one of the two; vague = every reply was the request to be specific.", "",
          "| model | condition | asked | informative | first reply: both / entity / amount / vague | questions per episode | acc after informative (n) | of which full detail (n) | partial detail (n) | acc after vague only (n) |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for cond, models in s["results"].items():
        for model, e in models.items():
            a = e["ask_relevant"]
            if "informative_reply_rate" not in a:
                continue
            k = a["first_reply_kind"]
            L.append(f"| {model} | {cond} | {round(a['ask_rate'] * a['n'])} | {pct(a['informative_reply_rate'])} | "
                     f"{k.get('both', 0)} / {k.get('entity', 0)} / {k.get('amount', 0)} / {k.get('vague', 0)} | {a['mean_questions']:.2f} | "
                     f"{pct(a['accuracy_after_informative'])} ({a['n_informative']}) | {pct(a['accuracy_after_full'])} ({a['n_full']}) | "
                     f"{pct(a['accuracy_after_partial'])} ({a['n_partial']}) | {pct(a['accuracy_after_vague_only'])} ({a['n_vague_only']}) |")
    L += ["", "## Against the published episodes on the same 481 ask-relevant tasks", "",
          "Published = insensitive planner (any question gets the full precise statement), required policy; accuracy replayed "
          "for the true result of the final scenario.", "",
          "| model | published: ask | published: acc | published: acc after asking | sensitive: ask | sensitive: acc | sensitive: acc after asking |",
          "|---|---|---|---|---|---|---|"]
    for model, st in s["stored_insensitive_required"].items():
        e = s["results"].get("default_examples", {}).get(model)
        if not e:
            continue
        p, a = st["ask_relevant"], e["ask_relevant"]
        L.append(f"| {model} | {pct(p['ask_rate'])} | {pct(p['accuracy'])} | {pct(p['accuracy_asked'])} | "
                 f"{pct(a['ask_rate'])} | {pct(a['accuracy'])} | {pct(a['accuracy_asked'])} |")
    if s["all_examples_vs_default_mcnemar"]:
        L += ["", "## All 12 examples (with the ask example) vs the default two: paired exact McNemar", "",
              "| model | set | asked: lost / gained (p) | correct: lost / gained (p) |", "|---|---|---|---|"]
        for model, by in s["all_examples_vs_default_mcnemar"].items():
            for lab_, m in by.items():
                L.append(f"| {model} | {lab_} | {m['asked']['lost']} / {m['asked']['gained']} ({m['asked']['p']:.3g}) | "
                         f"{m['correct']['lost']} / {m['correct']['gained']} ({m['correct']['p']:.3g}) |")
    return "\n".join(L) + "\n"


# ------------------------------------------------------------------------------------------------ B2
def family(task_file_stem: str) -> str:
    return task_file_stem.rsplit("_v", 1)[0]


def summarise_b2() -> dict:
    files = run_e2_b2.b2_files()
    fam = {}
    base_paths = []
    for f in files:
        bp = BASELINE_DIR / run_e2_b2.slug(run_e2_b2.B2_MODEL) / f"{f.parent.name}.{f.stem}.jsonl"
        base_paths.append(bp)
        fam.update({t.id: family(f.stem) for t in load_tasks(f)})
    base = read_records(base_paths)
    out = {"n_tasks": len(fam), "baseline": {"accuracy": mean(r["correct"] for r in base.values()),
                                             "valid": mean(r["valid_dsl"] for r in base.values()),
                                             "mean_reward": mean(r["reward"] for r in base.values())},
           "conditions": {}}
    by_fam_base = collections.defaultdict(list)
    for i, r in base.items():
        by_fam_base[fam[i]].append(r["correct"])
    out["baseline"]["by_family"] = {k: mean(v) for k, v in sorted(by_fam_base.items())}
    for cond in run_e2_b2.B2_CONDITIONS:
        paths = sorted((B2_DIR / cond).glob("*.jsonl"))
        if not paths:
            continue
        recs = read_records(paths)
        ids = sorted(set(recs) & set(base))
        by_fam = collections.defaultdict(list)
        for i in ids:
            by_fam[fam[i]].append(recs[i]["correct"])
        retried = [recs[i] for i in ids if recs[i]["agent_state"].get("invalid_retries")]
        out["conditions"][cond] = {
            "n": len(ids), "complete": len(ids) == len(fam),
            "accuracy": mean(recs[i]["correct"] for i in ids), "valid": mean(recs[i]["valid_dsl"] for i in ids),
            "mean_reward": mean(recs[i]["reward"] for i in ids),
            "baseline_accuracy_same_tasks": mean(base[i]["correct"] for i in ids),
            "baseline_valid_same_tasks": mean(base[i]["valid_dsl"] for i in ids),
            "mcnemar_vs_baseline": mcnemar([base[i]["correct"] for i in ids], [recs[i]["correct"] for i in ids]),
            "by_family": {k: mean(v) for k, v in sorted(by_fam.items())},
            "retries": {"episodes_retried": len(retried), "repaired_valid": sum(r["valid_dsl"] for r in retried),
                        "repaired_correct": sum(r["correct"] for r in retried),
                        "extra_calls": sum(len(r["agent_state"]["invalid_retries"]) for r in retried)} if retried else None,
        }
    return out


def b2_markdown(s: dict) -> str:
    b = s["baseline"]
    L = ["# B2: cheap non-RL fixes for the 4B model", "",
         f"Ollama `qwen3:4b-instruct-2507-q4_K_M`, the {s['n_tasks']} template tasks of the 14 held-out base models, default "
         "ask policy and planner. Baseline = the published Ollama run (results/baselines/local). McNemar: exact, paired, "
         "lost = right in the baseline and wrong here.", "",
         "| condition | n | accuracy | baseline acc (same tasks) | valid | baseline valid | mean reward | lost / gained | McNemar p |",
         "|---|---|---|---|---|---|---|---|---|",
         f"| baseline | {s['n_tasks']} | {pct(b['accuracy'])} | | {pct(b['valid'])} | | {b['mean_reward']:.3f} | | |"]
    for cond, c in s["conditions"].items():
        m = c["mcnemar_vs_baseline"]
        L.append(f"| {cond} | {c['n']} | {pct(c['accuracy'])} | {pct(c['baseline_accuracy_same_tasks'])} | {pct(c['valid'])} | "
                 f"{pct(c['baseline_valid_same_tasks'])} | {c['mean_reward']:.3f} | {m['lost']} / {m['gained']} | {m['p']:.3g} |")
    retry = {k: c["retries"] for k, c in s["conditions"].items() if c.get("retries")}
    if retry:
        L += ["", "Retries: episodes whose first scenario was invalid and were re-asked with the validator's errors.", "",
              "| condition | episodes retried | extra model calls | final valid | final correct |", "|---|---|---|---|---|"]
        L += [f"| {k} | {r['episodes_retried']} | {r['extra_calls']} | {r['repaired_valid']} | {r['repaired_correct']} |" for k, r in retry.items()]
    conds = list(s["conditions"])
    L += ["", "## Accuracy by family", "", "| family | baseline | " + " | ".join(conds) + " |",
          "|---|---|" + "---|" * len(conds)]
    for fam_, acc in b["by_family"].items():
        L.append(f"| {fam_} | {pct(acc)} | " + " | ".join(pct(s["conditions"][c]["by_family"].get(fam_)) for c in conds) + " |")
    return "\n".join(L) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("experiment", choices=["e2", "b2"])
    args = ap.parse_args(argv)
    folder, summary = (E2_DIR, summarise_e2()) if args.experiment == "e2" else (B2_DIR, summarise_b2())
    md = e2_markdown(summary) if args.experiment == "e2" else b2_markdown(summary)
    (folder / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    (folder / "summary.md").write_text(md, encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
