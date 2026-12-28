"""The what-if environment: reset/step over tasks, with the oracle as the only solver.

Observation (the OptiGuide stance: structure and keys, never raw numbers):
    model, description, schema, index_sets, table_keys (which rows exist), params (names), measures,
    dsl_schema, examples, history (chained tasks only), question, dialogue, turns_left
Actions:
    {"type": "ask", "text": "..."}                    one clarifying question (the simulator answers from the task)
    {"type": "scenario", "scenario": {...DSL...}}     ends the episode; the oracle solves and the scorer scores
A bare scenario dict (optionally with an `ask` key) is accepted as an action too.
The episode also ends after ``max_turns`` actions without a scenario (reward 0).

Options: ``ask_policy`` is passed to the scorer ("required", the published rules, or "cost", charging ``ask_cost``
once per episode that asked); with
``question_sensitive=True`` the simulated planner answers only what the question asks for (``planner_reply``)
instead of giving the full precise statement to any question.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .dsl import SCHEMA, validate_scenario
from .oracle import solve_scenario
from .registry import get_model
from .scoring import ASK_COST, ASK_POLICIES, score_episode
from .tasks import Task

EXAMPLES_DIR = Path(__file__).parent / "dsl" / "examples"

# Question-sensitive planner: cue words (matched as whole words or phrases, case ignored) that say which hidden slot
# a clarifying question targets. The entity cues also include the names of the gold change's row and scope keys and
# table (e.g. "product", "month", "item"), so "Which product?" and "For what month?" both ask for the entity.
ENTITY_CUES = ("which", "what product", "what row", "what item", "who", "where", "for what", "for whom")
AMOUNT_CUES = ("how much", "how many", "by how", "value", "percent", "percentage", "%", "level",
               "amount", "how big", "how large", "how high", "how low", "what limit", "up or down", "increase",
               "decrease", "bound")
VAGUE_REPLY = "Could you be more specific? Ask me which row or limit you mean, or how much it changes."
_AMOUNT_TEXT = {"scale": "is multiplied by {factor}", "scale_param": "is multiplied by {factor}",
                "shift": "changes by {delta}", "shift_param": "changes by {delta}",
                "set": "becomes {value}", "set_param": "becomes {value}"}


def worked_examples() -> list[dict[str, Any]]:
    out = []
    for p in sorted(EXAMPLES_DIR.glob("*.json")):
        ex = json.loads(p.read_text(encoding="utf-8"))
        if ex.get("_worked_example"):
            out.append({"question": ex.get("_question", ""), "scenario": {k: v for k, v in ex.items() if not k.startswith("_")}})
    return out


class WhatIfEnv:
    def __init__(self, tasks: list[Task], solver: str = "highs", max_turns: int = 3, time_limit: float | None = 60.0,
                 ask_policy: str = "required", question_sensitive: bool = False, ask_cost: float = ASK_COST):
        if not tasks:
            raise ValueError("no tasks")
        if ask_policy not in ASK_POLICIES:
            raise ValueError(f"unknown ask_policy {ask_policy!r}; use one of {ASK_POLICIES}")
        if isinstance(ask_cost, bool) or not isinstance(ask_cost, (int, float)) or not 0.0 <= ask_cost <= 1.0:
            raise ValueError(f"ask_cost must be a number in [0, 1], got {ask_cost!r}")
        self.ask_policy = ask_policy
        self.ask_cost = float(ask_cost)
        self.question_sensitive = question_sensitive
        self.tasks = tasks
        self.solver = solver
        self.max_turns = max_turns
        self.time_limit = time_limit
        self._models: dict[str, Any] = {}
        self._data: dict[str, Any] = {}
        self.task: Task | None = None
        self.dialogue: list[dict[str, str]] = []
        self.turn = 0
        self.asked = False
        self.done = True

    # ----------------------------------------------------------------- helpers
    def _model(self, name: str):
        if name not in self._models:
            self._models[name] = get_model(name)
            self._data[name] = self._models[name].load_data()
        return self._models[name], self._data[name]

    def observation(self) -> dict[str, Any]:
        assert self.task is not None
        model, data = self._model(self.task.model)
        return {
            "task_id": self.task.id,
            "model": model.name,
            "title": model.title,
            "description": model.description(),
            "schema": model.schema(),
            "index_sets": model.index_sets(data),
            "table_keys": model.table_keys(data),
            "params": sorted(data.get("params", {})) if isinstance(data.get("params"), dict) else [],
            "measures": {k: list(v) for k, v in model.MEASURE_DIMS.items()},
            "dsl_schema": SCHEMA,
            "examples": worked_examples(),
            "history": list(self.task.history or []),   # chained tasks: earlier scenarios, already applied
            "question": self.task.question,
            "dialogue": list(self.dialogue),
            "turns_left": self.max_turns - self.turn,
        }

    # ----------------------------------------------------------------- gym API
    def reset(self, task: Task | int | str | None = None) -> dict[str, Any]:
        if task is None:
            task = self.tasks[0]
        elif isinstance(task, int):
            task = self.tasks[task]
        elif isinstance(task, str):
            task = next(t for t in self.tasks if t.id == task)
        self.task = task
        self.dialogue = []
        self.turn = 0
        self.asked = False
        self.done = False
        return self.observation()

    def step(self, action: dict[str, Any]) -> tuple[dict[str, Any], float, bool, dict[str, Any]]:
        if self.done or self.task is None:
            raise RuntimeError("call reset() first")
        self.turn += 1
        kind, payload = self._parse(action)
        info: dict[str, Any] = {"action": kind, "turn": self.turn}

        if kind == "ask":
            self.asked = True
            if self.question_sensitive and self.task.clarification:
                answer = planner_reply(self.task, payload)
            else:
                answer = (self.task.clarification or {}).get("answer") or \
                    "The question is fully specified; nothing to add."
            self.dialogue += [{"role": "agent", "text": payload}, {"role": "planner", "text": answer}]
            info["answer"] = answer
            if self.turn >= self.max_turns:
                return self._finish(None, valid_dsl=False, info=info)
            return self.observation(), 0.0, False, info

        if kind == "scenario":
            model, data = self._model(self.task.model)
            errors = validate_scenario(payload, model, data, raise_on_error=False)
            if errors:
                info["validation_errors"] = errors
                return self._finish(None, valid_dsl=False, info=info)
            try:
                result = solve_scenario(model, payload, data, solver=self.solver, time_limit=self.time_limit,
                                        keep_decisions=False)
            except Exception as exc:  # a scenario the validator missed must cost the episode, not the run
                info["error"] = f"{type(exc).__name__}: {exc}"
                return self._finish(None, valid_dsl=False, info=info)
            info["result"] = result.to_dict()
            return self._finish(result.to_dict(), valid_dsl=True, info=info)

        info["error"] = f"unknown action {kind!r}"
        if self.turn >= self.max_turns:
            return self._finish(None, valid_dsl=False, info=info)
        return self.observation(), 0.0, False, info

    # ----------------------------------------------------------------- internals
    @staticmethod
    def _parse(action: dict[str, Any]) -> tuple[str, Any]:
        if "type" in action:
            if action["type"] == "ask":
                return "ask", action.get("text", "")
            if action["type"] == "scenario":
                action = action.get("scenario", {})
                if not isinstance(action, dict):
                    return "scenario", action
            else:
                return action["type"], action
        # an ask-only object is a clarifying question, however the agent wrapped it (LLM agents return every
        # parsed reply as a scenario; treating {"ask": ...} as a scenario would score every question 0)
        if "ask" in action and len([k for k in action if k not in ("version", "base_model", "note")]) == 1:
            return "ask", action["ask"]
        return "scenario", action

    def _finish(self, candidate: dict[str, Any] | None, valid_dsl: bool, info: dict[str, Any]):
        assert self.task is not None
        score = score_episode(self.task.reference, candidate, valid_dsl=valid_dsl, asked=self.asked,
                              ask_needed=self.task.ask_needed, kpi_keys=self.task.kpi_keys,
                              ask_policy=self.ask_policy, ask_cost=self.ask_cost)
        info["score"] = score.to_dict()
        info["reference"] = {k: self.task.reference.get(k) for k in ("status", "objective", "kpis")}
        self.done = True
        return self.observation(), score.reward, True, info


# ----------------------------------------------------------------- question-sensitive planner
def _has_cue(text: str, cues) -> bool:
    return any(re.search(rf"(?<!\w){re.escape(c)}(?!\w)", text) for c in cues)


def _selector_text(sel: dict | None) -> str:
    return ", ".join(f"{k} = {' / '.join(map(str, v)) if isinstance(v, list) else v}" for k, v in (sel or {}).items())


def _slots(task: Task) -> tuple[str, str | None, set[str]]:
    """(entity reply, amount reply or None, entity cue words) from the gold scenario's single change or its rules."""
    gold = task.scenario
    if gold.get("rules"):
        rules = gold["rules"]
        scopes = sorted({_selector_text(r.get("scope")) or "the total over everything" for r in rules})
        values = sorted({f"{r['sense']} {r['value']}" for r in rules if "value" in r})
        names = {k for r in rules for k in (r.get("scope") or {})}
        return (f"The limit applies to {'; '.join(scopes)} (measure {rules[0]['measure']}).",
                f"The limit is {' / '.join(values)}." if values else None, names)
    ch = gold["data_changes"][0]
    op, target = ch["op"], ch.get("column") or ch.get("name") or ch.get("table")
    names = set(ch.get("where") or {}) | ({ch["table"]} if "table" in ch else set())
    if op == "add":
        row = ch["rows"][0]
        return f"A new row is added to the {ch['table']} table.", f"Its values: {_selector_text(row)}.", names
    if op == "remove":
        return f"The row with {_selector_text(ch['where'])} is removed.", None, names
    entity = (f"It is the row with {_selector_text(ch['where'])}." if ch.get("where") else
              f"It applies to every row of the {ch['table']} table." if "table" in ch else f"It is the {target}.")
    return entity, f"The {target} {_AMOUNT_TEXT[op].format(**ch)}.", names


def planner_reply(task: Task, question: str) -> str:
    """Answer only the slot(s) the question targets: the entity (which row / scope), the amount (factor, value,
    bound), both (the full precise statement), or neither (a request to be specific)."""
    entity, amount, names = _slots(task)
    q = question.lower()
    wants_entity = _has_cue(q, ENTITY_CUES + tuple(n.replace("_", " ") for n in names))
    wants_amount = _has_cue(q, AMOUNT_CUES)
    if wants_entity and wants_amount:
        return (task.clarification or {}).get("answer") or f"{entity} {amount or ''}".strip()
    if wants_entity:
        return entity
    if wants_amount and amount:
        return amount
    return VAGUE_REPLY
