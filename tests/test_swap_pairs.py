"""State-swap pairs: same wording, different world; labels and the prices shown to the agent hold when re-solved."""
from __future__ import annotations

import collections
import json
import re
import sys
from pathlib import Path
from typing import Callable

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "training")]
from compare_runs import HELD_OUT  # noqa: E402
from make_swap_pairs import Generator  # noqa: E402
from swap_episodes import load_swap, messages, plan_fact, play_swap, question_for, report, swap_rows  # noqa: E402


@pytest.fixture(scope="module")
def battery() -> tuple[Generator, list[dict], dict[str, str]]:
    g = Generator("battery_scheduling", n_worlds=6, per_kind=3, seconds=60)
    tasks, summaries = g.run()
    return g, tasks, summaries


def test_members_share_the_request_and_differ_in_the_world(battery) -> None:
    _, tasks, summaries = battery
    pairs = collections.defaultdict(dict)
    for t in tasks:
        pairs[t["pair"]][t["side"]] = t
    assert {t["tier"] for t in tasks} == set("ABCD")
    for p in pairs.values():
        assert p["control"]["question"] == p["partner"]["question"]
        assert p["control"]["world"] != p["partner"]["world"]
        assert all(f"battery_scheduling:{t['world']}" in summaries for t in p.values())


def test_labels_hold_when_solved_again(battery) -> None:
    g, tasks, _ = battery
    worlds = {w.index: w for w in g.worlds}
    for t in tasks:
        w = worlds[t["world"]]
        if t["side"] == "control":
            assert w.unchanged(t["reading_objectives"])
        else:
            assert w.gap(w.solve(t["gold"]), w.objective) > 1e-3


def test_entering_price_is_the_point_where_the_plan_changes(battery) -> None:
    g, _, _ = battery
    checked = 0
    for w in g.worlds[:3]:
        for cell in g.price_cells():
            f = g.entering(w, cell)
            if f is None or not 0.02 < f < 0.8:
                continue
            assert not g.changes_at(w, cell, f - 0.01) and g.changes_at(w, cell, f + 0.01)
            checked += 1
    assert checked >= 10


TRAIN, TEST, SEEN = (ROOT / "training/swap" / d for d in ("train", "test", "test_seen"))


def test_blind_prompts_of_a_pair_are_identical_and_only_the_plan_differs() -> None:
    tasks, plans = load_swap(TRAIN)
    for control, partner in zip(tasks[::2], tasks[1::2]):
        assert control["pair"] == partner["pair"]
        assert messages(control["model"], control["question"], "") == messages(partner["model"], partner["question"], "")
        assert plans[f"{control['model']}:{control['world']}"] != plans[f"{partner['model']}:{partner['world']}"]


def test_training_and_test_sets_share_no_world() -> None:
    train, test, seen = (load_swap(d)[0] for d in (TRAIN, TEST, SEEN))
    assert not {t["model"] for t in train} & set(HELD_OUT) and {t["model"] for t in test} <= set(HELD_OUT)
    assert not {(t["model"], t["world"]) for t in train} & {(t["model"], t["world"]) for t in seen}


def test_scoring_rewards_only_selective_asking() -> None:
    tasks = [t for t in load_swap(TRAIN)[0] if t["model"] == "battery_scheduling"][::7]
    pairs = {t["pair"] for t in tasks}
    tasks = [t for t in load_swap(TRAIN)[0] if t["pair"] in pairs]

    def rows(ask: Callable[[dict], bool], final: Callable[[dict], dict]) -> list[dict]:
        out = []
        for t in tasks:
            texts = [json.dumps({"ask": question_for(t)})] if ask(t) else []
            out.append(play_swap(t, [*texts, json.dumps(final(t))]))
        return out

    gold = lambda t: t["gold"] or {"no_change": True}  # noqa: E731
    assert report(rows(lambda t: t["side"] == "partner", gold))["all"]["passed"] == 100.0
    assert report(rows(lambda t: True, gold))["all"]["passed"] == 0.0
    assert report(rows(lambda t: False, gold))["all"]["passed"] == 0.0
    empty = report(rows(lambda t: t["side"] == "partner", lambda t: {"version": "0.1", "data_changes": []}))["all"]
    assert (empty["right_partner"], empty["right_control"]) == (0.0, 0.0)


def test_supervised_rows_ask_on_the_partner_only() -> None:
    tasks, plans = load_swap(TRAIN)
    rows = swap_rows(tasks, plans)
    assert len(rows) == len(tasks) // 2 * 3
    for r in rows:
        answer = json.loads(r["gold"])
        assert ("no_change" in answer) == r["family"].endswith("control")
        assert next(iter(answer)) == "plan_says" or "# Dialogue so far" in r["prompt"][1]["content"]


def test_plan_fact_decides_every_cap_and_threshold_pair() -> None:
    """The written fact, read from the plan text alone, is enough to tell the partner from the control."""
    for folder in (TRAIN, TEST, SEEN):
        tasks, plans = load_swap(folder)
        for t in tasks:
            fact = plan_fact(t, plans[f"{t['model']}:{t['world']}"])
            if t["kind"] == "cap":
                lowest = re.search(r"lowest cap ([\d.]+)", fact)
                matters = max(float(v) for v in re.findall(r" = ([-\d.e+]+)", fact)) > (float(lowest.group(1)) if lowest else 0)
            elif t["tier"] == "C":
                enters, most = re.search(r"by (?:more than )?([\d.]+)%; at most ([\d.]+)%", fact).groups()
                matters = float(enters) < float(most)
            elif folder == TRAIN:
                matters = "unused" not in fact
            else:
                continue
            assert matters == (t["side"] == "partner"), (t["id"], fact)
