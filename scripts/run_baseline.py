#!/usr/bin/env python3
"""Run an agent over a task file through the environment and score it.

    python scripts/run_baseline.py --tasks tasks/factory_planning/data_change_v0.jsonl --agent oracle
    python scripts/run_baseline.py --tasks ... --agent noop
    python scripts/run_baseline.py --tasks ... --agent anthropic --model claude-sonnet-5-5
    python scripts/run_baseline.py --tasks ... --agent ollama --model qwen3:8b --save-answers results/raw/qwen3-8b

Agents
  oracle            submits the hidden gold scenario (pipeline sanity check: every task must score 1.1)
  noop              submits an empty but valid scenario (scores the 0.1 validity bonus only)
  ask_then_oracle   asks an unnecessary question first, then the gold scenario (expects 0.9)
  nearest_example   submits the gold scenario of the most similar training task on the same base model (word
                    overlap of the questions; the task itself and its paraphrases excluded): a leak check
  random_valid      submits a random scenario that passes validation (a column or parameter scaled, or a cap on
                    a measure), seeded by the task id: should almost never be correct
  anthropic         a frontier model through the Anthropic Messages API (needs ANTHROPIC_API_KEY and `pip install anthropic`)
  ollama            a local open-weight model served by Ollama (http://localhost:11434); the context window is
                    forced to --num-ctx (default 16384) because Ollama's default of 4096 silently truncates our
                    4-7k-token prompts, and JSON output mode is on unless --no-json-mode
  answers           replays answers collected elsewhere (one <task_id>.json per task) so any model can be scored here

Writes one JSON line per episode to --out and prints a summary table.
"""
from __future__ import annotations

import argparse
import collections
import functools
import hashlib
import json
import os
import random
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from whatifgym.env import EXAMPLES_DIR, WhatIfEnv  # noqa: E402
from whatifgym.scoring import ASK_POLICIES  # noqa: E402
from whatifgym.tasks import current_task_files, load_tasks  # noqa: E402


# What an agent submits when it has no usable answer (server error, unparseable or missing reply). None fails validation,
# so it scores 0, counts as invalid and is retried by --retry-invalid. Until Dec 27 it was an empty scenario, which
# passed validation and earned the validity bonus.
NO_ANSWER = {"type": "scenario", "scenario": None}
FAILURE_KEYS = ("request_error", "parse_error", "missing_answer")


def call_failed(state: dict) -> bool:
    """Did the final model call give no usable answer? Tests for the key: an empty reply is stored as parse_error ""."""
    return any(k in state for k in FAILURE_KEYS)


# ------------------------------------------------------------------------------------------------ agents
def agent_oracle(obs, task, _state):
    return {"type": "scenario", "scenario": task.scenario}


def agent_noop(obs, task, _state):
    return {"type": "scenario", "scenario": {"version": "0.1", "base_model": task.model, "data_changes": []}}


def agent_ask_then_oracle(obs, task, state):
    if not state.get("asked"):
        state["asked"] = True
        return {"type": "ask", "text": "Can you confirm the numbers?"}
    return {"type": "scenario", "scenario": task.scenario}


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


@functools.lru_cache(maxsize=1)
def _train_pool() -> dict[str, list]:
    """Training-split tasks of every current task file, by base model (the pool `nearest_example` copies from)."""
    pool: dict[str, list] = collections.defaultdict(list)
    for path in current_task_files():
        for t in load_tasks(path):
            if t.split == "train":
                pool[t.model].append((t, _words(t.question)))
    return pool


def agent_nearest_example(obs, task, _state):
    base_id = re.sub(r"-p\d+$", "", task.id)
    words = _words(task.question)
    best, best_sim = None, -1.0
    for t, tw in _train_pool().get(task.model, []):
        if re.sub(r"-p\d+$", "", t.id) == base_id:
            continue
        sim = len(words & tw) / max(1, len(words | tw))
        if sim > best_sim:
            best, best_sim = t, sim
    if best is None:
        return agent_noop(obs, task, _state)
    return {"type": "scenario", "scenario": best.scenario}


@functools.lru_cache(maxsize=None)
def _family_context(model_name: str):
    from whatifgym.families.base import TaskFamily  # lazy: solves the base plan once per model

    return TaskFamily(model_name).ctx


def agent_random_valid(obs, task, _state):
    from whatifgym.dsl import validate_scenario
    from whatifgym.families.base import nice

    rng = random.Random(int(hashlib.sha256(task.id.encode()).hexdigest()[:12], 16))
    ctx = _family_context(task.model)
    factors = [0.5, 0.75, 0.9, 1.1, 1.25, 1.5, 2.0]
    for _ in range(30):
        kind = rng.choice(["scale", "param", "rule"])
        if kind == "scale":
            tables = [t for t in ctx.schema["tables"] if ctx.numeric_columns(t) and ctx.data.get(t)]
            if not tables:
                continue
            table = rng.choice(tables)
            change = {"op": "scale", "table": table, "column": rng.choice(ctx.numeric_columns(table)), "factor": rng.choice(factors)}
            keys = ctx.schema["tables"][table].get("key", [])
            if keys:
                row = rng.choice(ctx.data[table])
                change["where"] = {k: row[k] for k in keys}
            body = {"data_changes": [change]}
        elif kind == "param":
            params = ctx.numeric_params()
            if not params:
                continue
            body = {"data_changes": [{"op": "scale_param", "name": rng.choice(params), "factor": rng.choice(factors)}]}
        else:
            measures = [m for m, dims in ctx.model.MEASURE_DIMS.items() if dims and ctx.measure_sum(m) > 0]
            if not measures:
                continue
            m = rng.choice(measures)
            dim = rng.choice(list(ctx.model.MEASURE_DIMS[m]))
            v = rng.choice(ctx.dim_values(m, dim))
            base = ctx.measure_sum(m, {dim: v})
            sense = rng.choice(["<=", ">="])
            body = {"rules": [{"measure": m, "scope": {dim: v}, "sense": sense, "value": nice(base * rng.choice(factors) or 1.0)}]}
        scenario = {"version": "0.1", "base_model": task.model, **body}
        if not validate_scenario(scenario, ctx.model, ctx.data, raise_on_error=False):
            return {"type": "scenario", "scenario": scenario}
    return agent_noop(obs, task, _state)


SYSTEM_PROMPT = """You are a planning analyst who turns a planner's what-if question into a machine-checkable
scenario for an existing optimization model. You never solve the model yourself. You answer with ONE JSON object
that validates against the scenario DSL schema you are given: either a scenario (data_changes, rules, objective,
fixed_decisions, relax, logic) or, only when the question cannot be made precise from the information available,
{"ask": "..."}. Use only table names, column names, parameter names, measure names, constraint names and key values
that appear in the model schema and index sets. In an objective stage, write "measure": "original" for the model's
own objective (its profit or cost); other stages name a decision measure. Output JSON only, no prose, no code fences."""


def _compact_schema(schema: dict) -> dict:
    tables = {t: {"key": s.get("key", []), "columns": {c: {k: v for k, v in cs.items() if k in ("type", "unit", "description")}
                                                        for c, cs in s.get("columns", {}).items()}}
              for t, s in schema.get("tables", {}).items()}
    return {"tables": tables, "params": schema.get("params", {}), "decision_variables": schema.get("decision_variables", {}),
            "constraints": schema.get("constraints", {})}


def all_examples() -> list[dict]:
    """Every documented example in whatifgym/dsl/examples (each part of the language plus the ask example), in file
    order; `obs["examples"]` holds only the two marked `_worked_example`."""
    exs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(EXAMPLES_DIR.glob("*.json"))]
    return [{"question": ex.get("_question", ""), "scenario": {k: v for k, v in ex.items() if not k.startswith("_")}}
            for ex in exs]


def build_prompt(obs: dict, prompt_examples: str = "default") -> str:
    parts = [
        f"# Base model: {obs['title']} (`{obs['model']}`)", obs["description"],
        "# Model schema (tables, columns, parameters)", json.dumps(_compact_schema(obs["schema"]), indent=1),
        "# Key values you may refer to", json.dumps(obs["index_sets"]),
        "# Rows that exist in each table (keys only; `set`/`scale`/`shift` need an existing row, `add` a new key)",
        json.dumps({t: [list(r.values()) for r in rows] for t, rows in obs["table_keys"].items()}, separators=(",", ":")),
        "# Parameter names", json.dumps(obs["params"]),
        "# Decision measures for rules / fixed decisions / objective stages", json.dumps(obs["measures"]),
        "# Scenario DSL JSON Schema", json.dumps(obs["dsl_schema"], separators=(",", ":")),
        "# Worked examples",
    ]
    for ex in (all_examples() if prompt_examples == "all" else obs["examples"]):
        parts += [f"Question: {ex['question']}", json.dumps(ex["scenario"], indent=1)]
    if obs.get("history"):
        parts += ["# Earlier questions and the scenarios already applied for them",
                  json.dumps(obs["history"], indent=1),
                  "Answer with the complete scenario: every earlier change that still applies, plus the new one."]
    if obs["dialogue"]:
        parts += ["# Dialogue so far", json.dumps(obs["dialogue"], indent=1)]
    parts += [f"# Planner's question\n{obs['question']}"]
    if obs.get("retry_feedback"):   # --retry-invalid: the previous reply and the validator's errors
        parts += ["# Your previous answer", obs["retry_feedback"]["answer"],
                  "# It failed validation with these errors", json.dumps(obs["retry_feedback"]["errors"], indent=1),
                  "Fix every error and answer with the complete corrected JSON object."]
    parts += ["Answer with the JSON object only."]
    return "\n\n".join(parts)


def _extract_json(text: str) -> dict:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S)
    start, end = text.find("{"), text.rfind("}")
    return json.loads(text[start:end + 1])


# USD per million tokens (input, output) from platform.claude.com/docs/en/models/overview, read 2026-10-02.
PRICES = {"claude-fable-5-1": (10.0, 50.0), "claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-5": (2.0, 10.0),
          "claude-haiku-4-5-20251001": (1.0, 5.0), "claude-haiku-4-5": (1.0, 5.0)}


def estimate_cost_usd(model_name: str, input_tokens: int, output_tokens: int) -> float | None:
    for key, (pin, pout) in PRICES.items():
        if model_name.startswith(key):
            return input_tokens / 1e6 * pin + output_tokens / 1e6 * pout
    return None


def make_anthropic_agent(model_name: str, max_tokens: int = 4000, retries: int = 3):
    try:
        import anthropic
    except ImportError as exc:
        raise SystemExit("pip install anthropic") from exc
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise SystemExit("set ANTHROPIC_API_KEY in the environment")
    client = anthropic.Anthropic()

    def agent(obs, task, state):
        t0 = time.perf_counter()
        for attempt in range(retries):
            try:
                # no temperature: the current Claude models ask to omit it, and some answer 400 when it is sent
                resp = client.messages.create(model=model_name, max_tokens=max_tokens, system=SYSTEM_PROMPT,
                                              messages=[{"role": "user", "content": build_prompt(obs)}])
                break
            except (anthropic.RateLimitError, anthropic.APIConnectionError, anthropic.InternalServerError,
                    anthropic.BadRequestError) as exc:     # a bad key or model name still stops the run
                if attempt == retries - 1 or isinstance(exc, anthropic.BadRequestError):
                    state["request_error"] = str(exc)[:300]
                    state["model"] = model_name
                    return dict(NO_ANSWER)
                time.sleep(5 * (attempt + 1))
                state["retries"] = state.get("retries", 0) + 1
        text = "".join(getattr(b, "text", "") or "" for b in resp.content if getattr(b, "type", "") == "text")
        state["latency_s"] = state.get("latency_s", 0.0) + time.perf_counter() - t0
        state["input_tokens"] = state.get("input_tokens", 0) + resp.usage.input_tokens
        state["output_tokens"] = state.get("output_tokens", 0) + resp.usage.output_tokens
        state["model"] = model_name
        state["raw_output"] = text[:4000]
        if resp.stop_reason == "max_tokens":
            state["cut_off"] = True
        try:
            scenario = _extract_json(text)
        except Exception:
            state["parse_error"] = text[:500]
            return dict(NO_ANSWER)
        return {"type": "scenario", "scenario": scenario}

    return agent


def _turn_name(task_id: str, turn: int) -> str:
    return task_id if turn == 1 else f"{task_id}.turn{turn}"


def _save_answer(save_dir, task_id: str, text: str) -> None:
    if save_dir:
        Path(save_dir).mkdir(parents=True, exist_ok=True)
        (Path(save_dir) / f"{task_id}.json").write_text(text, encoding="utf-8")


def _ollama_request(host: str, path: str, body: dict | None = None, timeout: float = 600.0) -> dict:
    import urllib.error
    import urllib.request

    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(host.rstrip("/") + path, data=data, method="POST" if body is not None else "GET",
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:500]
        raise RuntimeError(f"Ollama {path} returned HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise SystemExit(f"cannot reach Ollama at {host} ({exc.reason}); start it with `ollama serve` or the app") from exc


def make_ollama_agent(model_name: str, host: str = "http://localhost:11434", num_ctx: int = 16384, think: str = "off",
                      max_tokens: int = 2000, temperature: float = 0.0, json_mode: bool = True,
                      save_dir: str | None = None, timeout: float = 900.0, think_max_tokens: int = 8192,
                      prompt_examples: str = "default"):
    """A local open-weight model through Ollama's native /api/chat.

    Pre-flight: the server answers, the model is pulled, and its native context length is at least --num-ctx
    (Ollama's default window is 4096 tokens and it truncates silently; our prompts are 4-7k tokens, so every call
    sets `num_ctx` explicitly). Thinking is off by default for comparability and speed (`--think on`, or
    low|medium|high for gpt-oss); a model that does not support the `think` flag is retried without it.
    """
    tags = _ollama_request(host, "/api/tags", timeout=30)
    names = {m.get("name") for m in tags.get("models", [])} | {m.get("model") for m in tags.get("models", [])}
    if model_name not in names and f"{model_name}:latest" not in names:
        raise SystemExit(f"model {model_name!r} is not pulled; run `ollama pull {model_name}` (have: {sorted(n for n in names if n)})")
    show = _ollama_request(host, "/api/show", {"model": model_name}, timeout=60)
    native_ctx = next((v for k, v in (show.get("model_info") or {}).items() if k.endswith(".context_length")), None)
    if native_ctx and native_ctx < num_ctx:
        print(f"warning: {model_name} has a native context of {native_ctx} tokens, below --num-ctx {num_ctx}; prompts may be truncated")
    print(f"ollama: {model_name} ready (num_ctx={num_ctx}, think={think}, json_mode={json_mode}, native context={native_ctx})")

    think_value = {"off": False, "on": True}.get(think, think)
    send_think = {"value": True}
    # distinct label so a thinking run is not merged with the plain run (both share the Ollama model id)
    label = f"ollama/{model_name}" + ("" if think == "off" else f"+think={think}")
    # thinking tokens count against num_predict: give a thinking run room, or answers get cut off mid-JSON
    budget = max_tokens if think == "off" else max(max_tokens, think_max_tokens)

    def agent(obs, task, state):
        prompt = build_prompt(obs, prompt_examples)
        body = {"model": model_name, "stream": False,
                "messages": [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": prompt}],
                "options": {"num_ctx": num_ctx, "temperature": temperature, "num_predict": budget, "seed": 0}}
        if json_mode:
            body["format"] = "json"
        if send_think["value"]:
            body["think"] = think_value
        t0 = time.perf_counter()
        try:
            resp = _ollama_request(host, "/api/chat", body, timeout=timeout)
        except RuntimeError as exc:
            if "think" in str(exc).lower() and send_think["value"]:
                send_think["value"] = False          # model has no thinking switch: resend without it, once for all
                body.pop("think", None)
                try:
                    resp = _ollama_request(host, "/api/chat", body, timeout=timeout)
                except RuntimeError as exc2:
                    exc = exc2
                    resp = None
            else:
                resp = None
            if resp is None:
                # a per-task server error (e.g. HTTP 500 "token repeat limit reached") must not abort the whole
                # run: record it, score it as a failed answer, and move to the next task.
                state["request_error"] = str(exc)[:300]
                state["turns"] = state.get("turns", 0) + 1
                state["latency_s"] = state.get("latency_s", 0.0) + time.perf_counter() - t0
                state["model"] = label
                _save_answer(save_dir, _turn_name(task.id, state["turns"]), f"REQUEST_ERROR: {exc}")
                return dict(NO_ANSWER)
        text = (resp.get("message") or {}).get("content", "")
        state["latency_s"] = state.get("latency_s", 0.0) + time.perf_counter() - t0
        state["input_tokens"] = state.get("input_tokens", 0) + int(resp.get("prompt_eval_count") or 0)
        state["output_tokens"] = state.get("output_tokens", 0) + int(resp.get("eval_count") or 0)
        state["model"] = label
        state["raw_output"] = text[:4000]
        if (resp.get("message") or {}).get("thinking"):
            state["thinking_chars"] = len(resp["message"]["thinking"])
        if int(resp.get("prompt_eval_count") or 0) >= num_ctx - budget:
            state["truncated"] = True
            print(f"warning: {task.id}: prompt filled the context window ({resp.get('prompt_eval_count')} tokens); raise --num-ctx")
        if resp.get("done_reason") == "length":
            state["cut_off"] = True
        state["turns"] = state.get("turns", 0) + 1   # a reply after a clarifying question must not overwrite the first
        _save_answer(save_dir, _turn_name(task.id, state["turns"]), text)
        try:
            scenario = _extract_json(text)
        except Exception:
            state["parse_error"] = text[:500]
            return dict(NO_ANSWER)
        return {"type": "scenario", "scenario": scenario}

    return agent


def make_answers_agent(answers_dir: str, label: str):
    """Replay answers collected offline: one <task_id>.json (or .txt with JSON inside) per task, and
    <task_id>.turn2.json, .turn3.json ... for the later calls of an episode, as --save-answers writes them.

    Used when the model is driven by something other than this script (another harness, a human, an API
    proxy): export the prompts with --export-prompts, collect the raw replies, then score them here so the
    environment, scorer and bookkeeping stay identical across agents.
    """
    folder = Path(answers_dir)

    def agent(obs, task, state):
        state["model"] = label
        state["turns"] = state.get("turns", 0) + 1
        name = _turn_name(task.id, state["turns"])
        for ext in (".json", ".txt"):
            f = folder / f"{name}{ext}"
            if f.exists():
                text = f.read_text(encoding="utf-8")
                state["raw_output"] = text[:4000]
                try:
                    return {"type": "scenario", "scenario": _extract_json(text)}
                except Exception:
                    state["parse_error"] = text[:500]
                    return dict(NO_ANSWER)
        state["missing_answer"] = True
        return dict(NO_ANSWER)

    return agent


def export_prompts(tasks, out_dir: Path) -> int:
    """Write the exact prompt each task would receive (system + user) so an external runner can answer it."""
    out_dir.mkdir(parents=True, exist_ok=True)
    env = WhatIfEnv(tasks)
    for task in tasks:
        obs = env.reset(task)
        (out_dir / f"{task.id}.txt").write_text("SYSTEM:\n" + SYSTEM_PROMPT + "\n\nUSER:\n" + build_prompt(obs), encoding="utf-8")
    return len(tasks)


# ------------------------------------------------------------------------------------------------ driver
def _retry_invalid(env, obs, task, state, agent, action, max_retries: int):
    """--retry-invalid: while the agent's scenario fails validation, show it the validator's errors and ask again
    (at most `max_retries` times); questions pass through. Returns the last action."""
    from whatifgym.dsl import validate_scenario

    model, data = env._model(task.model)
    for _ in range(max_retries):
        kind, payload = WhatIfEnv._parse(action)
        if kind != "scenario":
            return action
        errors = validate_scenario(payload, model, data, raise_on_error=False)
        if not errors:
            return action
        answer = state.pop("raw_output", None) or ("(no reply)" if payload is None else json.dumps(payload))
        attempt = {"answer": answer, "errors": errors}
        for key in (*FAILURE_KEYS, "cut_off"):   # belong to the failed attempt, not the final one
            if key in state:
                attempt[key] = state.pop(key)
        state.setdefault("invalid_retries", []).append(attempt)
        action = agent({**obs, "retry_feedback": attempt}, task, state)
    return action


def run(tasks, agent, solver="highs", verbose=False, ask_policy="required", question_sensitive=False, retry_invalid=0):
    env = WhatIfEnv(tasks, solver=solver, ask_policy=ask_policy, question_sensitive=question_sensitive)
    records = []
    for task in tasks:
        obs = env.reset(task)
        state: dict = {}
        done, reward, info = False, 0.0, {}
        actions = []
        while not done:
            if retry_invalid:
                state.pop("raw_output", None)   # so a failed request is not shown a stale reply from an earlier turn
            action = agent(obs, task, state)
            if retry_invalid:
                action = _retry_invalid(env, obs, task, state, agent, action, retry_invalid)
            actions.append(action)
            obs, reward, done, info = env.step(action)
        rec = {"task_id": task.id, "template": task.template, "difficulty": task.difficulty, "split": task.split,
               "reward": reward, **{k: info["score"][k] for k in ("correct", "valid_dsl", "asked", "route_correct", "ask_needed")},
               "notes": info["score"].get("notes", ""), "validation_errors": info.get("validation_errors", []),
               "final_action": actions[-1], "agent_state": state}
        if question_sensitive:   # which planner replies the questions earned (E2); off by default
            rec["dialogue"] = list(env.dialogue)
        if "result" in info:
            rec["candidate_objective"] = info["result"].get("objective")
            rec["reference_objective"] = task.reference.get("objective")
        records.append(rec)
        if verbose:
            print(f"{task.id} reward={reward:.2f} {rec['notes']}")
    return records


def summarise(records) -> str:
    n = len(records)
    if not n:
        return "no episodes"
    lines = [f"episodes: {n}", f"mean reward: {sum(r['reward'] for r in records) / n:.3f}",
             f"accuracy: {sum(r['correct'] for r in records) / n:.3f}",
             f"valid DSL: {sum(r['valid_dsl'] for r in records) / n:.3f}",
             f"route correct: {sum(r['route_correct'] for r in records) / n:.3f}"]
    by = collections.defaultdict(list)
    for r in records:
        by[("difficulty", r["difficulty"])].append(r["correct"])
        by[("template", r["template"])].append(r["correct"])
    lines.append("| group | n | accuracy |")
    lines.append("|---|---|---|")
    for (kind, key), vals in sorted(by.items()):
        lines.append(f"| {kind}={key} | {len(vals)} | {sum(vals) / len(vals):.2f} |")
    tok_in = sum(r["agent_state"].get("input_tokens", 0) for r in records)
    tok_out = sum(r["agent_state"].get("output_tokens", 0) for r in records)
    lat = sum(r["agent_state"].get("latency_s", 0.0) for r in records)
    if tok_in:
        model_name = next((r["agent_state"].get("model") for r in records if r["agent_state"].get("model")), "")
        cost = estimate_cost_usd(model_name, tok_in, tok_out)
        lines.append(f"API tokens: {tok_in} in / {tok_out} out; mean latency {lat / n:.2f}s"
                     + (f"; estimated cost ${cost:.2f} ({model_name})" if cost is not None else ""))
    truncated = sum(1 for r in records if r["agent_state"].get("truncated"))
    cut_off = sum(1 for r in records if r["agent_state"].get("cut_off"))
    if truncated:
        lines.append(f"prompts that filled the context window (likely truncated): {truncated}")
    if cut_off:
        lines.append(f"answers cut off at max tokens: {cut_off}")
    request_errors, parse_errors, missing = (sum(k in r["agent_state"] for r in records) for k in FAILURE_KEYS)
    if request_errors:
        lines.append(f"server/request errors (scored as invalid): {request_errors}")
    if parse_errors:
        lines.append(f"unparseable model outputs: {parse_errors}")
    if missing:
        lines.append(f"missing answers: {missing}")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tasks", required=True)
    ap.add_argument("--task-file", action="append", default=[], metavar="PATH", help="extra task file, added after --tasks (repeatable)")
    ap.add_argument("--task-ids", default=None, metavar="PATH", help="JSON list of task ids: run only these (every id must be loaded)")
    ap.add_argument("--ask-policy", default="required", choices=ASK_POLICIES, help="scoring of questions (see whatifgym/scoring.py)")
    ap.add_argument("--question-sensitive", action="store_true", help="the simulated planner reveals only what the question asks for")
    ap.add_argument("--prompt-examples", default="default", choices=["default", "all"],
                    help="Ollama prompt: the two worked examples (default) or all 12 documented examples, the ask example included")
    ap.add_argument("--retry-invalid", type=int, default=0, metavar="N", help="re-ask up to N times with the validator's errors when a scenario is invalid")
    ap.add_argument("--split", default=None, help="train | dev | test (default: all)")
    ap.add_argument("--agent", default="oracle", choices=["oracle", "noop", "ask_then_oracle", "nearest_example", "random_valid", "anthropic", "ollama", "answers"])
    ap.add_argument("--answers-dir", default=None, help="for --agent answers: folder of <task_id>.json replies")
    ap.add_argument("--label", default=None, help="for --agent answers: how to name the model in results")
    ap.add_argument("--export-prompts", default=None, metavar="DIR", help="write each task's full prompt to DIR and exit")
    ap.add_argument("--model", default="claude-sonnet-5-5", help="model id: Anthropic API id (see PRICES) or an Ollama tag such as qwen3:8b")
    ap.add_argument("--host", default=os.environ.get("OLLAMA_HOST", "http://localhost:11434"), help="Ollama server for --agent ollama")
    ap.add_argument("--num-ctx", type=int, default=16384, help="context window forced on Ollama calls (prompts are 4-7k tokens)")
    ap.add_argument("--think", default="off", help="Ollama thinking: off | on | low | medium | high (gpt-oss levels)")
    ap.add_argument("--no-json-mode", action="store_true", help="do not constrain Ollama output to JSON")
    ap.add_argument("--max-tokens", type=int, default=2000, help="max output tokens per answer")
    ap.add_argument("--think-max-tokens", type=int, default=8192, help="output budget when thinking is on (thinking tokens count against it)")
    ap.add_argument("--save-answers", default=None, metavar="DIR", help="save each raw model reply as DIR/<task_id>.json (re-score later with --agent answers)")
    ap.add_argument("--solver", default="highs")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args(argv)

    tasks = load_tasks(args.tasks, split=args.split)
    for path in args.task_file:
        tasks = tasks + load_tasks(path, split=args.split)
    if args.task_ids:
        wanted = set(json.loads(Path(args.task_ids).read_text(encoding="utf-8")))
        missing = wanted - {t.id for t in tasks}
        if missing:
            raise SystemExit(f"{len(missing)} ids in {args.task_ids} are not in the loaded tasks, e.g. {sorted(missing)[:3]}")
        tasks = [t for t in tasks if t.id in wanted]
    if args.limit:
        tasks = tasks[:args.limit]
    if args.export_prompts:
        n = export_prompts(tasks, Path(args.export_prompts))
        print(f"wrote {n} prompts to {args.export_prompts}")
        return 0
    agent = {"oracle": agent_oracle, "noop": agent_noop, "ask_then_oracle": agent_ask_then_oracle,
             "nearest_example": agent_nearest_example, "random_valid": agent_random_valid}.get(args.agent)
    if args.agent == "anthropic":
        agent = make_anthropic_agent(args.model, max_tokens=args.max_tokens)
    elif args.agent == "ollama":
        agent = make_ollama_agent(args.model, host=args.host, num_ctx=args.num_ctx, think=args.think, max_tokens=args.max_tokens,
                                  json_mode=not args.no_json_mode, save_dir=args.save_answers, think_max_tokens=args.think_max_tokens,
                                  prompt_examples=args.prompt_examples)
    elif args.agent == "answers":
        if not args.answers_dir:
            raise SystemExit("--agent answers needs --answers-dir")
        agent = make_answers_agent(args.answers_dir, args.label or Path(args.answers_dir).name)
    records = run(tasks, agent, solver=args.solver, verbose=args.verbose, ask_policy=args.ask_policy,
                  question_sensitive=args.question_sensitive, retry_invalid=args.retry_invalid)
    if args.agent == "anthropic":
        suffix = "." + args.model
    elif args.agent == "ollama":
        suffix = "." + args.model.replace(":", "-").replace("/", "-")
    elif args.agent == "answers":
        suffix = "." + (args.label or Path(args.answers_dir).name)
    else:
        suffix = ""
    out = Path(args.out or ROOT / "results" / f"{Path(args.tasks).stem}.{args.agent}{suffix}.jsonl")
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        for r in records:
            fh.write(json.dumps(r, default=str) + "\n")
    print(summarise(records))
    print(f"\nwrote {out.relative_to(ROOT) if out.is_relative_to(ROOT) else out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
