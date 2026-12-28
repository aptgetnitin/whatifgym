"""Plan-view episodes: one prompt for clear requests, vague requests that matter and vague requests that do not.

Used to build supervised rows (`sft_rows`) and to score answers (`play_swap`, `play_clear`, `report`). The prompt is
the benchmark's own (`run_baseline.build_prompt`) plus the current plan and three ways to answer. All three kinds of
request get the same prompt, so its form does not tell which kind a request is."""
from __future__ import annotations

import collections
import functools
import json
import random
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts"), str(ROOT / "training")]
from make_swap_pairs import world_data  # noqa: E402
from run_baseline import _extract_json, build_prompt  # noqa: E402
from whatifgym.env import WhatIfEnv  # noqa: E402
from whatifgym.oracle import solve_scenario  # noqa: E402
from whatifgym.registry import get_model  # noqa: E402
from whatifgym.tasks import Task  # noqa: E402

RIGHT = 1e-3                 # relative objective tolerance; partner readings differ by at least 2e-3
EDIT_KEYS = ("data_changes", "rules", "objective", "fixed_decisions", "relax", "logic")
SPLIT = "# Planner's question\n"
SYSTEM = """You are a planning analyst who answers a planner's what-if question about an existing optimization model.
You never solve the model yourself: a solver runs the scenario you write. You answer with ONE JSON object, with no
prose and no code fences. Use only table names, column names, parameter names, measure names, constraint names and key
values that appear in the model schema and index sets."""
PROTOCOL = """# How to answer
The planner's request may be complete, or it may leave one detail out. Answer with one of these JSON objects:
1. A scenario in the DSL above: the edit the planner means. A complete request is always answered this way.
2. {"plan_says": "<facts>", "ask": "<your question>"}: a detail is missing and the result depends on it. You may ask
   once; it costs 0.2 points.
3. {"plan_says": "<facts>", "no_change": true}: a detail is missing, but the plan stays as it is for everything the
   planner could mean.
In 2 and 3, "plan_says" comes first: the entries of the current plan that the request is about, with their values.
A correct final answer earns 1 point and a wrong one 0."""


# ---------------------------------------------------------------------------------------------- prompt
def without_results(description: str) -> str:
    """The description minus every paragraph or bullet that tells what the best plan of the published data looks like."""
    blocks = re.split(r"\n\s*\n|\n(?=\* )", description)
    return "\n\n".join(b for b in blocks if not re.search(r"optimum|optimal|best plan|never used|unused", b, re.I))


def messages(model: str, question: str, plan: str, dialogue: list[dict] | None = None) -> list[dict]:
    env = WhatIfEnv([Task(id="swap", family="swap", model=model, question=question, scenario={}, reference={}, kpi_keys=[])])
    obs = env.reset()
    head, tail = build_prompt({**obs, "description": without_results(obs["description"])}).split(SPLIT)
    text = head + "# Current plan (the optimum before any change)\n" + plan + "\n\n" + PROTOCOL + "\n\n" + SPLIT
    text += tail.replace("Answer with the JSON object only.", "").strip()
    if dialogue:
        text += "\n\n# Dialogue so far\n" + json.dumps(dialogue, indent=1) + "\nYou have used your question."
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": text + "\n\nAnswer with the JSON object only."}]


def dialogue_of(question: str, reply: str) -> list[dict]:
    return [{"role": "agent", "text": question}, {"role": "planner", "text": reply}]


def question_for(task: dict) -> str:
    """The question a good analyst would ask, built from the request's own words."""
    q = task["question"]
    if task["tier"] == "D":
        return "Which one of the four do you mean?"
    patterns = {("A", "cap"): (r"There is going to be a cap on (.*)\. How does", "What will the cap on {} be?"),
                ("A", "price"): (r"The (.*) is going to (?:rise|fall)\. What", "What will the {} become?"),
                ("B", "cap"): (r"The (.*) will be capped somewhere", "What exactly will the cap on the {} be?"),
                ("C", "price"): (r"The (.*) (?:rises|falls) by somewhere", "By how much exactly does the {} change?")}
    pattern, form = patterns[task["tier"], task["kind"]]
    return form.format(re.match(pattern, q).group(1))


# ---------------------------------------------------------------------------------------------- what the plan says
def plan_entries(plan: str) -> dict[str, dict[str, str]]:
    """{measure: {"key, key": value}} from the plan text. An entry that is not listed is 0."""
    out = {}
    for line in plan.splitlines():
        m = re.match(r"(\w+)\[[^\]]*\]: (.*)", line)
        if m:
            out[m.group(1)] = dict(e.rsplit(" = ", 1) for e in m.group(2).split("; ") if " = " in e)
    return out


def listed_keys(task: dict) -> list[str]:
    """The four entries a tier D request lists, written as in the plan ("C1, E6")."""
    dims = get_model(task["model"]).MEASURE_DIMS[task["target"][0]]
    ctx = _context(task["model"])
    form = ", ".join(re.escape(ctx.dim_label(d)) + " (.+?)" for d in dims)
    listed = task["question"].split(": ", 1)[1].rsplit(". How does", 1)[0]
    return [", ".join(re.fullmatch(form, re.sub(r"^\(\d\) ", "", part)).groups()) for part in listed.split("; ")]


@functools.lru_cache(maxsize=None)
def _context(name: str) -> Any:
    from whatifgym.families import FAMILIES

    return FAMILIES["new_limit"](name).ctx


def in_order(keys: list[str], entry: list[str]) -> bool:
    """Do the keys appear in the entry in this order? (Glasgow to Birmingham is not Birmingham to Glasgow.)"""
    rest = iter(entry)
    return all(k in rest for k in keys)


def plan_fact(task: dict, plan: str) -> str:
    """The facts that decide a vague request, copied from the request and the plan text the agent sees."""
    entries, measure = plan_entries(plan), task["target"][0]
    keys = [str(k) for k in task["target"][1:]]
    if task["kind"] == "cap":
        listed = listed_keys(task) if task["tier"] == "D" else [", ".join(keys)]
        now = "; ".join(f"{measure} {k} = {entries.get(measure, {}).get(k, '0')}" for k in listed)
        limit = re.search(r"capped (?:at|somewhere between) ([\d.]+\d|\d)", task["question"])
        return now + (f"; lowest cap {limit.group(1)}" if limit else "")
    name = re.match(r"The (.*?) (?:is going to|rises by|falls by)", task["question"]).group(1)
    line = next((x for x in plan.splitlines() if x.startswith(name + ": once it ")), None)
    if line:
        return "unused, " + line + (f"; at most {task['question'].split(' and ')[-1].split('.')[0]}" if task["tier"] == "C" else "")
    hits = [f"{m} {k} = {v}" for m, es in entries.items() for k, v in es.items() if in_order(keys, k.split(", "))]
    return "; ".join(hits[:4]) or f"no entry for {', '.join(keys)}, so it is unused"


# ---------------------------------------------------------------------------------------------- scoring
@functools.lru_cache(maxsize=64)
def model_world(name: str, index: int) -> tuple[Any, dict]:
    m = get_model(name)
    return m, world_data(m, m.load_data(), index)


def objective(task: dict, scenario: dict) -> float | None:
    m, data = model_world(task["model"], task["world"])
    try:
        r = solve_scenario(m, scenario, data, solver="highs", time_limit=30.0, keep_decisions=False)
    except Exception:  # noqa: BLE001 - an edit the model cannot run is a wrong answer, not a crash
        return None
    return r.objective if r.status == "optimal" else None


def near(a: float | None, b: float | None) -> bool:
    return a is not None and b is not None and abs(a - b) <= RIGHT * max(1.0, abs(a), abs(b))


def names_target(task: dict, sc: dict) -> bool:
    """Does the edit touch the entity the request names, in the stated direction?"""
    text = json.dumps(sc, ensure_ascii=False)
    if not all(str(p) in text for p in task["target"]):
        return False
    if task["kind"] == "cap":
        return any(r.get("measure") == task["target"][0] and r.get("sense") in ("<=", "<", "==") for r in sc.get("rules") or [])
    rises = bool(re.search(r" rise[.?]| rises | going to rise", task["question"]))
    _, data = model_world(task["model"], task["world"])
    for ch in sc.get("data_changes") or []:
        if ch.get("column") != task["target"][0]:
            continue
        if ch.get("op") == "scale":
            return (ch["factor"] > 1) == rises
        if ch.get("op") == "shift":
            return (ch["delta"] > 0) == rises
        row = next((r for r in data[ch["table"]] if all(r.get(k) == v for k, v in (ch.get("where") or {}).items())), None)
        return row is not None and ch.get("value") is not None and (ch["value"] > row[ch["column"]]) == rises
    return False


def judge(task: dict, answer: Any) -> tuple[bool, str]:
    """(right?, what kind of final answer it was)."""
    if not isinstance(answer, dict):
        return False, "unparseable"
    if answer.get("no_change") is True:
        return task["side"] == "control", "no_change"
    if not any(answer.get(k) for k in EDIT_KEYS):
        return False, "empty"
    value = objective(task, answer)
    if task["side"] == "control":
        return near(value, task["base_objective"]) and names_target(task, answer), "edit"
    return near(value, objective(task, task["gold"])), "edit"


def parse(text: str) -> Any:
    try:
        return _extract_json(text)
    except Exception:  # noqa: BLE001 - not JSON: judged as unparseable
        return None


def play_swap(task: dict, texts: list[str]) -> dict:
    """Replay a vague episode: {"dialogue"} if the agent asked and must now answer, else the finished record."""
    first = parse(texts[0])
    asked = isinstance(first, dict) and bool(first.get("ask"))
    if asked and len(texts) == 1:
        return {"dialogue": dialogue_of(str(first["ask"]), task["reply"])}
    right, final = judge(task, parse(texts[-1]))
    return {**{k: task[k] for k in ("id", "pair", "tier", "kind", "side", "model")}, "asked": asked, "right": right,
            "final": final, "raw": texts}


def play_clear(task: Task, texts: list[str]) -> dict:
    """A clear request: right only if the scenario matches the gold outcome, scored by the benchmark's own environment."""
    ans = parse(texts[0])
    kind = "ask" if isinstance(ans, dict) and ans.get("ask") else "no_change" if isinstance(ans, dict) and ans.get("no_change") else "edit"
    right = False
    if kind == "edit" and isinstance(ans, dict):
        env = WhatIfEnv([task])
        env.reset(task)
        try:
            _, _, _, info = env.step({"type": "scenario", "scenario": ans})
            right = bool(info.get("score", {}).get("correct"))
        except Exception:  # noqa: BLE001 - an answer the environment cannot process is wrong, not a crash
            right = False
    return {"id": task.id, "family": task.family, "model": task.model, "final": kind, "right": right, "raw": texts}


def report(rows: list[dict]) -> dict[str, dict]:
    """Paired selectivity by tier: asks on the partner and gets it right, and gets the control right without asking."""
    by: dict[str, dict] = collections.defaultdict(dict)
    for r in rows:
        by[r["pair"]][r["side"]] = r
    out = {}
    for tier in ("A", "B", "C", "D", "all"):
        ps = [p for p in by.values() if len(p) == 2 and tier in (p["control"]["tier"], "all")]
        if not ps:
            continue
        share = lambda f: round(100 * sum(map(f, ps)) / len(ps), 1)  # noqa: B023, E731
        out[tier] = {"pairs": len(ps), "passed": share(lambda p: p["partner"]["asked"] and p["partner"]["right"]
                                                       and p["control"]["right"] and not p["control"]["asked"]),
                     "decision_right": share(lambda p: p["partner"]["asked"] and not p["control"]["asked"]),
                     "asks_partner": share(lambda p: p["partner"]["asked"]), "asks_control": share(lambda p: p["control"]["asked"]),
                     "right_partner": share(lambda p: p["partner"]["right"]), "right_control": share(lambda p: p["control"]["right"])}
    return out


# ---------------------------------------------------------------------------------------------- data
def load_swap(folder: Path) -> tuple[list[dict], dict[str, str]]:
    tasks = [json.loads(line) for line in (folder / "pairs.jsonl").read_text(encoding="utf-8").splitlines()]
    return tasks, json.loads((folder / "summaries.json").read_text(encoding="utf-8"))


def swap_rows(tasks: list[dict], plans: dict[str, str]) -> list[dict]:
    """Supervised rows: a control is answered with no_change; a partner with a question, then the edit after the reply.
    Both first answers start with what the plan says, so the decision follows the number it depends on."""
    out = []
    for t in tasks:
        plan = plans[f"{t['model']}:{t['world']}"]
        first, fact = messages(t["model"], t["question"], plan), plan_fact(t, plan)
        row = {"task_id": t["id"], "family": f"swap_{t['tier']}_{t['side']}", "model": t["model"]}
        if t["side"] == "control":
            out.append({**row, "prompt": first, "gold": json.dumps({"plan_says": fact, "no_change": True})})
            continue
        ask = question_for(t)
        out.append({**row, "prompt": first, "gold": json.dumps({"plan_says": fact, "ask": ask})})
        out.append({**row, "prompt": messages(t["model"], t["question"], plan, dialogue_of(ask, t["reply"])), "gold": json.dumps(t["gold"])})
    return out


def clear_rows(tasks: list[Task], plans: dict[str, str]) -> list[dict]:
    """The same prompt form for complete requests, answered with the gold scenario."""
    return [{"task_id": t.id, "family": t.family, "model": t.model, "gold": json.dumps(t.scenario),
             "prompt": messages(t.model, t.question, plans[f"{t.model}:0"])} for t in tasks if f"{t.model}:0" in plans]


def clear_tasks(models: set[str], plans: dict[str, str], limit: int | None = None) -> list[Task]:
    """Complete single-question tasks of these base models, in one fixed random order."""
    from whatifgym.tasks import current_task_files, load_tasks

    files = [p for p in current_task_files(paraphrases=False) if p.parent.name in models]
    ts = [t for p in files for t in load_tasks(str(p)) if t.family != "under_specified" and f"{t.model}:0" in plans]
    ts = [t for t in ts if not t.history]
    random.Random(0).shuffle(ts)
    return ts[:limit] if limit else ts
