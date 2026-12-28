#!/usr/bin/env python3
"""E3: two-turn GRPO, so a 4B model learns to ask a clarifying question only when the answer depends on it.

    python training/grpo_multiturn.py --smoke                        # 5 steps on 20 rows: the first pod check
    python training/grpo_multiturn.py --max-steps 160 --eval-every 20 # the run (run 5 hyper-parameters)
    python training/grpo_multiturn.py --measure-pass 8               # pass rates of the new rows, then stop

Same recipe as `grpo_pilot.py` (Unsloth 4-bit Qwen3-4B-Instruct-2507, LoRA r32, TRL GRPOTrainer with the DAPO loss,
vLLM in-process), same prompt as `scripts/run_baseline.py`, but scored under ``ask_policy="cost"`` (a question costs
``--ask-cost``, default 0.05; answering without asking is scored on its result) with the question-sensitive planner.
Four kinds of rows:

* ``ask_relevant`` / ``twin`` (turn 1): an under-specified task whose readings change / do not change the answer
  (`training/results/readings_labels.json`; twins also from `readings_twins.jsonl` and any ``--extra-twins`` file);
* ``turn2``: an ask_relevant task whose prompt already holds the task's ``question_hint`` and the planner's reply;
* ``clear`` (turn 1): the run 5 pool (pass rate in [0.1, 0.9]), so single-turn skill is kept.

Reward of a turn-1 completion: a scenario earns the environment reward; a question earns the reward of the episode
it starts: the turn-2 prompt (the question and the planner's reply, rendered as the environment's observation) is
answered with ONE sample of the current policy (the live LoRA tensors handed to vLLM with
``model.load_lora(name, load_tensors=True)``, the call Unsloth's own GRPO rollout makes), and that answer is scored
(the ask cost charged). GRPO updates the turn-1 tokens only; a question's value is its realised continuation.
A second question (in a turn-2 row or a continuation) ends the episode with 0.

Training rows come from the train split of the training models only; evaluation (greedy, two turns) uses only the
held-out models: every labelled ask_relevant task and every twin of them, and the first ``--eval-tasks`` of run 5's
400 held-out evaluation tasks (clear). Per-task ``correct`` and ``asked`` strings are written for paired tests.

``--sft-ask-epochs N`` first fine-tunes the same LoRA as B1's ``grpo_pilot.py --sft-data pool_ask`` does (the run 5
pool plus asking demonstrations), saves it to ``out/lora_sft``; "before training" then scores that SFT start point.
"""
from __future__ import annotations

import argparse
import json
import multiprocessing
import random
import sys
import time
import types
from collections.abc import Callable, Iterable
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT, ROOT / "scripts", ROOT / "training"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import grpo_pilot  # noqa: E402  (stdlib-only at import time; its worker initialiser fills grpo_pilot._TASKS)
from run_baseline import SYSTEM_PROMPT, _extract_json, build_prompt  # noqa: E402
from whatifgym.env import WhatIfEnv  # noqa: E402
from whatifgym.scoring import ASK_COST  # noqa: E402
from whatifgym.tasks import Task, current_task_files, load_tasks  # noqa: E402

RESULTS = ROOT / "training" / "results"
LABELS_FILE = RESULTS / "readings_labels.json"
TWINS_FILE = RESULTS / "readings_twins.jsonl"
CLEAR_PASS_RATES = RESULTS / "run5_pass_rates.json"
RUN5_EVAL_IDS = RESULTS / "run5_seed1_eval_task_ids.json"
# The 14 base models kept out of training since run 5 (training/pod_seed_run.sh, H)
HELDOUT_MODELS = ("power_generation_hydro", "manpower_planning", "mining", "assignment_with_constraints",
                  "covid19_facility_location", "economic_planning", "fantasy_basketball", "optimize_power_schedule",
                  "railway_dispatching", "airline_planning", "drone_network", "jobshop_ft06",
                  "single_machine_scheduling", "technician_routing_scheduling")
KINDS = ("ask_relevant", "twin", "turn2", "clear")
DEFAULT_MIX = (1.0, 1.0, 2.0, 2.0)          # thirds: turn-1 vague (half each), turn-2, clear
ASK_POLICY = "cost"
DIALOGUE_TOKENS = 1024                      # room for the question and the reply on top of a turn-1 prompt
CONTINUATION_LORA = "whatifgym_continuation"

Result = dict[str, Any]
Job = tuple[str, "str | None", str]          # (task id, question already asked or None, the agent's reply)


# ------------------------------------------------------------------ prompts and rows
def make_env(task: Task, ask_cost: float = ASK_COST) -> WhatIfEnv:
    return WhatIfEnv([task], ask_policy=ASK_POLICY, question_sensitive=True, ask_cost=ask_cost)


def prompt_messages(obs: dict) -> list[dict]:
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": build_prompt(obs)}]


def turn2_observation(task: Task, question: str) -> dict:
    """The observation after the agent asked ``question``: the dialogue holds it and the planner's reply."""
    env = make_env(task)
    env.reset(task)
    obs, _, done, _ = env.step({"type": "ask", "text": question})
    assert not done, "one question never ends an episode (max_turns 3)"
    return obs


def make_row(task: Task, kind: str) -> dict:
    """A dataset row. ``question`` is "" for turn-1 rows (Arrow columns need one type)."""
    question = task.clarification["question_hint"] if kind == "turn2" else ""
    obs = turn2_observation(task, question) if question else make_env(task).reset(task)
    return {"prompt": prompt_messages(obs), "task_id": task.id, "kind": kind, "question": question,
            "family": task.family, "model": task.model, "row_id": f"{kind}:{task.id}"}


# ------------------------------------------------------------------ task pools
def load_extra_twins(paths: Iterable[str | Path]) -> list[Task]:
    """Every task of each file is a twin (e.g. `label_readings.py --twins-out`)."""
    tasks = []
    for p in paths:
        if not Path(p).is_file():
            raise SystemExit(f"--extra-twins: {p} not found (generate it with training/label_readings.py --twins-out)")
        loaded = load_tasks(p)
        if not loaded or any(t.family != "under_specified" for t in loaded):
            raise SystemExit(f"--extra-twins: {p} is empty or holds tasks that are not under_specified")
        tasks += loaded
    return tasks


def load_vague(labels_path: Path = LABELS_FILE, twins_path: Path = TWINS_FILE,
               extra_twins: Iterable[str | Path] = ()) -> tuple[list[Task], dict[str, str]]:
    """Every labelled under-specified task (current files and extra twins) and its readings label."""
    labels = json.loads(Path(labels_path).read_text(encoding="utf-8"))
    label = {r["id"]: r["label"] for r in labels["current"] + labels["extra_twins"]}
    files = [f for f in current_task_files(paraphrases=False) if f.stem.startswith("under_specified")]
    extra = load_extra_twins(extra_twins)
    label = {**label, **{t.id: "twin" for t in extra}}
    tasks = list({t.id: t for t in [t for f in files for t in load_tasks(f)] + load_tasks(twins_path) + extra}.values())
    return [t for t in tasks if label.get(t.id) in ("ask_relevant", "twin")], label


def vague_pools(tasks: Iterable[Task], label: dict[str, str], holdout: set[str], train: bool) -> dict[str, list[Task]]:
    """``train``: the training models' train split; else every task of the held-out models (any split)."""
    keep = (lambda t: t.model not in holdout and t.split == "train") if train else (lambda t: t.model in holdout)
    chosen = [t for t in tasks if keep(t)]
    return {k: [t for t in chosen if label[t.id] == k] for k in ("ask_relevant", "twin")}


def clear_pool(tasks: Iterable[Task], holdout: set[str], rates: dict[str, float], lo: float, hi: float) -> list[Task]:
    """The run 5 pool: clear training-split tasks of the training models with a pass rate in [lo, hi]."""
    return [t for t in tasks if t.family != "under_specified" and t.split == "train" and t.model not in holdout
            and lo <= rates.get(t.id, -1.0) <= hi]


# ------------------------------------------------------------------ the mix
def quotas(total: int, weights: list[float]) -> list[int]:
    """Split ``total`` rows by ``weights`` (largest remainder: the counts always sum to ``total``)."""
    if total < 0 or any(w < 0 for w in weights) or sum(weights) <= 0:
        raise ValueError(f"bad mix: total {total}, weights {weights}")
    exact = [total * w / sum(weights) for w in weights]
    counts = [int(x) for x in exact]
    by_remainder = sorted(range(len(weights)), key=lambda i: exact[i] - counts[i], reverse=True)
    for i in by_remainder[:total - sum(counts)]:
        counts[i] += 1
    return counts


def take(pool: list, n: int, rng: random.Random) -> list:
    """``n`` items: whole shuffled passes over ``pool`` (each item at most once more than any other)."""
    out: list = []
    while len(out) < n:
        out += rng.sample(pool, len(pool))
    return out[:n]


def build_mix(pools: dict[str, list[dict]], weights: dict[str, float], total: int, seed: int) -> list[dict]:
    rng = random.Random(seed)
    counts = quotas(total, [weights[k] for k in KINDS])
    empty = [k for k, n in zip(KINDS, counts) if n and not pools[k]]
    if empty:
        raise SystemExit(f"no rows of kind {empty} (after filters) for a non-zero mix weight")
    rows = [r for k, n in zip(KINDS, counts) for r in take(pools[k], n, rng)]
    return rng.sample(rows, len(rows))


# ------------------------------------------------------------------ episodes
def _failed(asked: bool) -> Result:
    return {"done": True, "reward": 0.0, "correct": False, "valid": False, "asked": asked}


def play(task: Task, question: str | None, text: str, ask_cost: float = ASK_COST) -> Result:
    """Replay one episode: the earlier question (if any), then ``text``. Never raises: unusable replies earn 0.
    A turn-1 question leaves the episode open: ``question`` and the turn-2 ``prompt`` are returned for the
    continuation. A second question ends it with 0."""
    env = make_env(task, ask_cost)
    env.reset(task)
    if question is not None:
        env.step({"type": "ask", "text": question})
    try:
        action = _extract_json(text)
    except Exception:
        return _failed(question is not None)
    if not isinstance(action, dict):
        return _failed(question is not None)
    try:
        obs, reward, done, info = env.step({"type": "scenario", "scenario": action})  # an {"ask": ...} reply is an ask
    except Exception:
        return _failed(env.asked)
    if done:
        return {"done": True, "reward": float(reward), "correct": bool(info["score"]["correct"]),
                "valid": bool(info["score"]["valid_dsl"]), "asked": env.asked}
    if info["action"] != "ask" or question is not None:
        return _failed(env.asked)
    return {"done": False, "reward": 0.0, "correct": False, "valid": False, "asked": True,
            "question": env.dialogue[-2]["text"], "prompt": prompt_messages(obs)}


def _play_job(job: Job, ask_cost: float = ASK_COST) -> Result:
    """Worker side: the tasks were loaded by grpo_pilot._init_worker."""
    task_id, question, text = job
    return play(grpo_pilot._TASKS[task_id], question, text, ask_cost)


def run_episodes(jobs: list[Job], play_many: Callable[[list[Job]], list[Result]],
                 generate: Callable[[list[list[dict]]], list[str]]) -> list[Result]:
    """Score replies; each turn-1 question is answered by ``generate`` (one continuation) and that answer scored."""
    first = play_many(jobs)
    open_ = [i for i, r in enumerate(first) if not r["done"]]
    first = [{**r, "text": job[2]} for r, job in zip(first, jobs)]
    if not open_:
        return first
    replies = generate([first[i]["prompt"] for i in open_])
    second = play_many([(jobs[i][0], first[i]["question"], t) for i, t in zip(open_, replies)])
    final = {i: {**r, "text": first[i]["text"], "question": first[i]["question"], "text2": t}
             for i, r, t in zip(open_, second, replies)}
    return [final.get(i, r) for i, r in enumerate(first)]


def episodes_from_rows(rows: list[dict], play_many, generate) -> list[Result]:
    """Answer each row's prompt with ``generate``, then run the episodes (continuations with ``generate`` too)."""
    texts = generate([r["prompt"] for r in rows])
    return run_episodes([(r["task_id"], r["question"] or None, t) for r, t in zip(rows, texts)], play_many, generate)


def save_episodes(path: Path, tag: dict, rows: list[dict], results: list[Result]) -> None:
    """Append every episode with the replies that made it: ``text`` (this turn) and, after a question, ``text2``."""
    keep = ("reward", "correct", "valid", "asked", "text", "question", "text2")
    grpo_pilot.append_jsonl(path, ({**tag, "task_id": r["task_id"], "kind": r.get("kind"), "row_question": r.get("question") or None,
                                    **{k: x[k] for k in keep if k in x}} for r, x in zip(rows, results)))


def _share(values: list[bool]) -> float:
    return round(sum(values) / len(values), 4) if values else 0.0


def summarize(results: list[Result]) -> dict:
    """Accuracy, ask rate, validity and mean cost-policy reward, plus per-task strings in row order."""
    n = len(results)
    return {"tasks": n, "accuracy": _share([r["correct"] for r in results]),
            "ask_rate": _share([r["asked"] for r in results]), "valid": _share([r["valid"] for r in results]),
            "mean_reward": round(sum(r["reward"] for r in results) / n, 4) if n else 0.0,
            "correct": "".join("1" if r["correct"] else "0" for r in results),
            "asked": "".join("1" if r["asked"] else "0" for r in results)}


def rollout_stats(kinds: list[str], results: list[Result]) -> dict:
    """One training batch, by row kind (the strings left out)."""
    stats = {}
    for k in KINDS:
        rs = [r for kind, r in zip(kinds, results) if kind == k]
        if rs:
            stats[k] = {key: v for key, v in summarize(rs).items() if key not in ("correct", "asked")}
    return stats


def pass_rates_from(rows: list[dict], results: list[Result], k: int) -> dict[str, float]:
    """``results`` holds k episodes per row, row after row."""
    return {r["row_id"]: sum(x["correct"] for x in results[i * k:(i + 1) * k]) / k for i, r in enumerate(rows)}


# ------------------------------------------------------------------ GPU side (imported lazily)
def make_generate(model, tokenizer, max_tokens: int, max_len: int, temperature: float,
                  lora: Callable[[], Any] = lambda: None) -> Callable[[list[list[dict]]], list[str]]:
    """Chat prompts -> one completion each with vLLM. ``lora()`` is called per batch (None = the base weights).
    A prompt that would overflow the engine's context gets "" (scored 0) instead of a vLLM error."""
    from vllm import SamplingParams

    def generate(prompts: list[list[dict]]) -> list[str]:
        texts = [tokenizer.apply_chat_template(m, tokenize=False, add_generation_prompt=True) for m in prompts]
        fits = [len(tokenizer(t, add_special_tokens=False)["input_ids"]) + max_tokens <= max_len for t in texts]
        todo = [t for t, ok in zip(texts, fits) if ok]
        outs = model.fast_generate(todo, sampling_params=SamplingParams(temperature=temperature, max_tokens=max_tokens),
                                   lora_request=lora()) if todo else []
        it = iter(o.outputs[0].text for o in outs)
        return [next(it) if ok else "" for ok in fits]

    return generate


def token_filter(rows: list[dict], tokenizer, max_prompt_tokens: int, name: str) -> list[dict]:
    count = lambda m: len(tokenizer.apply_chat_template(m, tokenize=True, add_generation_prompt=True))  # noqa: E731
    kept = [r for r in rows if count(r["prompt"]) <= max_prompt_tokens]
    print(f"{name}: {len(kept)} of {len(rows)} rows fit in {max_prompt_tokens} prompt tokens", flush=True)
    return kept


# ------------------------------------------------------------------ data assembly
def _rates(path: str | None) -> dict[str, float]:
    return json.loads(Path(path).read_text(encoding="utf-8")) if path else {}


def assemble(args, all_tasks: dict[str, Task]) -> tuple[dict[str, list[dict]], dict[str, list[dict]]]:
    """(training pools by kind, evaluation sets by name), before the prompt-length filter."""
    holdout = set(args.holdout_models)
    vague, label = load_vague(extra_twins=args.extra_twins)
    train_vague = vague_pools(vague, label, holdout, train=True)
    lo, hi = args.pass_range
    pools = {"ask_relevant": [make_row(t, "ask_relevant") for t in train_vague["ask_relevant"]],
             "twin": [make_row(t, "twin") for t in train_vague["twin"]],
             "turn2": [make_row(t, "turn2") for t in train_vague["ask_relevant"]],
             "clear": [make_row(t, "clear") for t in clear_pool(all_tasks.values(), holdout,
                                                                 _rates(args.clear_pass_rates), lo, hi)]}
    if args.pass_rates:   # the new rows only; the clear pool is already filtered by run 5's rates
        rates = _rates(args.pass_rates)
        pools = {k: rs if k == "clear" else [r for r in rs if lo <= rates.get(r["row_id"], -1.0) <= hi]
                 for k, rs in pools.items()}
    test_vague = vague_pools(vague, label, holdout, train=False)
    shuffled = lambda rs: random.Random(0).sample(rs, len(rs))  # noqa: E731  fixed order for every seed
    evals = {"ask_relevant": shuffled([make_row(t, "ask_relevant") for t in test_vague["ask_relevant"]]),
             "twins": shuffled([make_row(t, "twin") for t in test_vague["twin"]])}
    if RUN5_EVAL_IDS.exists() and args.eval_tasks:
        ids = json.loads(RUN5_EVAL_IDS.read_text(encoding="utf-8"))["heldout_models"][:args.eval_tasks]
        evals["clear"] = [make_row(all_tasks[i], "clear") for i in ids]
    return pools, evals


def sft_ask_rows(args, tokenizer) -> list[dict]:
    """B1's ``--sft-data pool_ask`` rows: the run 5 pool (single-turn train split of the training models, run 5 pass
    rate in ``--pass-range``) plus ``grpo_pilot.ask_demo_rows``. ``--smoke`` keeps a seeded draw of ``sft_limit``."""
    holdout = set(args.holdout_models)
    rates, (lo, hi) = _rates(args.clear_pass_rates), args.pass_range
    single = grpo_pilot.task_files(families_excluded=("under_specified",))
    rows = [r for r in grpo_pilot.build_rows(single, tokenizer, args.max_prompt_tokens, None, args.seed)
            if r["model"] not in holdout and lo <= rates.get(r["task_id"], -1.0) <= hi]
    print(f"SFT pool: {len(rows)} run 5 pool tasks", flush=True)
    rows += grpo_pilot.ask_demo_rows(tokenizer, holdout, args.max_prompt_tokens, args.seed)
    if args.sft_limit:
        rows = random.Random(args.seed).sample(rows, min(args.sft_limit, len(rows)))
    return rows


def clear_eval_fallback(files: list[str], tokenizer, args) -> list[dict]:
    """No run 5 id file: grpo_pilot's own draw (seed 0, all splits, held-out models)."""
    rows = grpo_pilot.build_rows(files, tokenizer, args.max_prompt_tokens, None, 0, split=None)
    rows = [r for r in rows if r["model"] in set(args.holdout_models) and r["family"] != "under_specified"]
    return [{**r, "kind": "clear", "question": "", "row_id": f"clear:{r['task_id']}"} for r in rows][:args.eval_tasks]


def evaluate_all(evals: dict[str, list[dict]], play_many, generate, save: tuple[Path, str] | None = None) -> dict:
    """``save`` = (file, tag): every episode is appended there with its answers."""
    out = {}
    for name, rows in evals.items():
        results = episodes_from_rows(rows, play_many, generate)
        if save:
            save_episodes(save[0], {"eval": f"{save[1]}/{name}"}, rows, results)
        out[name] = summarize(results)
    return out


def measure_pass(args, pools: dict[str, list[dict]], play_many, sample, out: Path) -> int:
    """Temperature-1 pass rates of the new rows (two-turn episodes, the base weights), keyed by row id."""
    k = args.measure_pass
    rows = [r for kind in ("ask_relevant", "twin", "turn2") for r in pools[kind]]
    results = episodes_from_rows([r for r in rows for _ in range(k)], play_many, sample)
    rates = pass_rates_from(rows, results, k)
    (out / "pass_rates.json").write_text(json.dumps(rates), encoding="utf-8")
    lo, hi = args.pass_range
    report = {"k": k}
    for kind in ("ask_relevant", "twin", "turn2"):
        idx = [i for i, r in enumerate(rows) if r["kind"] == kind]
        v = [rates[rows[i]["row_id"]] for i in idx]
        asked = [x["asked"] for i in idx for x in results[i * k:(i + 1) * k]]
        report[kind] = {"rows": len(v), "pass@1": _share(v), f"pass@{k}": _share([x > 0 for x in v]),
                        "in_range": _share([lo <= x <= hi for x in v]), "ask_rate": _share(asked)}
    print("PASS_RATES " + json.dumps(report), flush=True)
    print("PASS_RATES_FILE " + json.dumps(rates), flush=True)   # the whole file, one line: copy it off the pod
    return 0


# ------------------------------------------------------------------ training
def make_reward(policy, play_many, rollout_log: list, probe_row: dict | None, save: Path | None = None):
    """The TRL reward function. ``policy`` samples continuations with the live LoRA (on-policy)."""
    def whatifgym_reward(prompts, completions, task_id, question, kind, **kwargs):
        t0 = time.perf_counter()
        texts = [c[0]["content"] if isinstance(c, list) else str(c) for c in completions]
        jobs = [(i, q or None, t) for i, q, t in zip(task_id, question, texts)]
        if probe_row is not None:   # --smoke: one forced question, so the continuation path runs inside the trainer
            jobs.append((probe_row["task_id"], None, json.dumps({"ask": probe_row["question"]})))
        results = run_episodes(jobs, play_many, policy)
        if probe_row is not None:
            print(f"CONTINUATION_PROBE {json.dumps(results.pop())}", flush=True)
        if save:
            rows = [{"task_id": i, "question": q, "kind": k} for i, q, k in zip(task_id, question, kind)]
            save_episodes(save, {"batch": len(rollout_log)}, rows, results)
        stats = {"seconds": round(time.perf_counter() - t0, 2), **rollout_stats(list(kind), results)}
        rollout_log.append(stats)
        print(f"ROLLOUT {json.dumps(stats)}", flush=True)
        return [r["reward"] for r in results]

    return whatifgym_reward


def make_config(args, out: Path):
    from trl import GRPOConfig

    # run 5's recipe; options this TRL version does not know are dropped and listed (as in grpo_pilot)
    wanted = dict(
        output_dir=str(out), learning_rate=args.lr, optim="adamw_8bit", lr_scheduler_type="constant", warmup_ratio=0.0,
        per_device_train_batch_size=args.num_generations, gradient_accumulation_steps=args.grad_accum,
        num_generations=args.num_generations, max_prompt_length=args.max_prompt_tokens,
        max_completion_length=args.max_completion, max_steps=args.max_steps, temperature=1.0,
        loss_type="dapo", epsilon_high=0.28, beta=0.0, mask_truncated_completions=True,
        logging_steps=1, save_steps=max(args.max_steps, 1), report_to="none", seed=args.seed)
    known = GRPOConfig.__dataclass_fields__
    dropped = sorted(k for k in wanted if k not in known)
    if dropped:
        print(f"note: this TRL version has no {dropped}; running without them")
    return GRPOConfig(**{k: v for k, v in wanted.items() if k in known}), dropped


def eval_callback(args, model, evals, play_many, greedy_with, out: Path, curve: list):
    from transformers import TrainerCallback

    class EvalEvery(TrainerCallback):
        def on_step_end(self, cb_args, state, control, **kwargs):
            if state.global_step % args.eval_every or state.global_step >= args.max_steps:
                return  # the last step is the "after training" evaluation
            step_dir = str(out / f"lora_step{state.global_step}")  # a new folder each time: a path may be cached
            model.save_lora(step_dir)
            step_lora = model.load_lora(step_dir)
            point = {"step": state.global_step, **evaluate_all(evals, play_many, greedy_with(lambda: step_lora),
                                                                     (out / "answers.jsonl", f"step{state.global_step}"))}
            curve.append(point)
            print(f"EVAL step {state.global_step}: {json.dumps(point)}", flush=True)

    return EvalEvery()


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="unsloth/Qwen3-4B-Instruct-2507")
    ap.add_argument("--smoke", action="store_true", help="5 steps on 20 rows, evaluation sets cut to 20, eval every 2")
    ap.add_argument("--max-steps", type=int, default=160)
    ap.add_argument("--rows", type=int, default=None, help="dataset rows (default: max-steps x grad-accum, one pass)")
    ap.add_argument("--mix", type=float, nargs=4, default=DEFAULT_MIX, metavar=("AR", "TWIN", "TURN2", "CLEAR"),
                    help="relative weights of the row kinds: turn-1 ask_relevant, turn-1 twin, turn-2, clear")
    ap.add_argument("--num-generations", type=int, default=4, help="completions per prompt (the GRPO group)")
    ap.add_argument("--grad-accum", type=int, default=8, help="prompts per step")
    ap.add_argument("--eval-tasks", type=int, default=200, help="clear held-out tasks (first N of run 5's 400); 0 = none")
    ap.add_argument("--eval-every", type=int, default=20, metavar="N", help="0 = before and after only")
    ap.add_argument("--max-prompt-tokens", type=int, default=7000, help="longer training / eval prompts are left out")
    ap.add_argument("--max-completion", type=int, default=768)
    ap.add_argument("--lora-rank", type=int, default=32)
    ap.add_argument("--lr", type=float, default=5e-6)
    ap.add_argument("--gpu-mem", type=float, default=0.55, help="share of GPU memory vLLM may take")
    ap.add_argument("--workers", type=int, default=8, help="solver processes for the reward")
    ap.add_argument("--seed", type=int, default=3407, help="training seed; the evaluation sets do not depend on it")
    ap.add_argument("--holdout-models", nargs="*", default=list(HELDOUT_MODELS), help="never trained on; evaluated")
    ap.add_argument("--measure-pass", type=int, default=0, metavar="K",
                    help="only sample K two-turn episodes per new row (vague, turn-2), write pass_rates.json, stop")
    ap.add_argument("--pass-rates", default=None, help="pass_rates.json from --measure-pass: keep new rows ...")
    ap.add_argument("--pass-range", type=float, nargs=2, default=(0.1, 0.9), help="... with a pass rate in [LO, HI]")
    ap.add_argument("--clear-pass-rates", default=str(CLEAR_PASS_RATES), help="run 5 rates of the clear pool")
    ap.add_argument("--ask-cost", type=float, default=ASK_COST, help="reward charged once per episode that asked (cost policy)")
    ap.add_argument("--extra-twins", nargs="+", default=[], metavar="PATH",
                    help="more twin task files (every task a twin); same train-split / held-out rules as the others")
    ap.add_argument("--sft-ask-epochs", type=float, default=0,
                    help="first SFT the LoRA as B1 --sft-data pool_ask does (saved to out/lora_sft); 0 = off")
    ap.add_argument("--sft-lr", type=float, default=1e-4, help="learning rate of the SFT phase")
    ap.add_argument("--out", default=str(ROOT / "results" / "training" / "e3"))
    args = ap.parse_args(argv)
    if not 0.0 <= args.ask_cost <= 1.0:
        ap.error(f"--ask-cost must be in [0, 1], got {args.ask_cost}")
    missing = [p for p in args.extra_twins if not Path(p).is_file()]
    if missing:
        ap.error(f"--extra-twins: not found: {missing} (generate with training/label_readings.py --twins-out)")
    args.eval_limit = args.sft_limit = None
    if args.smoke:
        args.max_steps, args.rows, args.eval_limit, args.sft_limit = 5, 20, 20, 20
        args.eval_every = 2 if args.eval_every else 0
    args.rows = args.rows or args.max_steps * args.grad_accum
    return args


def main(argv=None) -> int:
    args = parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    files = grpo_pilot.task_files(families_excluded=()) + [str(TWINS_FILE)] + [str(p) for p in args.extra_twins]
    all_tasks = {t.id: t for f in files for t in load_tasks(f)}
    pools, evals = assemble(args, all_tasks)

    from unsloth import FastLanguageModel  # import before trl/transformers: Unsloth patches them

    import torch
    from datasets import Dataset
    from trl import GRPOTrainer

    max_len = args.max_prompt_tokens + DIALOGUE_TOKENS + args.max_completion
    model, tokenizer = FastLanguageModel.from_pretrained(
        model_name=args.model, max_seq_length=max_len, load_in_4bit=True, fast_inference=True,
        max_lora_rank=args.lora_rank, gpu_memory_utilization=args.gpu_mem)
    model = FastLanguageModel.get_peft_model(
        model, r=args.lora_rank, lora_alpha=args.lora_rank, use_gradient_checkpointing="unsloth", random_state=args.seed,
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"])

    pools = {k: token_filter(rs, tokenizer, args.max_prompt_tokens, f"train {k}") for k, rs in pools.items()}
    if "clear" not in evals and args.eval_tasks:
        evals["clear"] = clear_eval_fallback(files, tokenizer, args)
    evals = {n: token_filter(rs[:args.eval_limit], tokenizer, args.max_prompt_tokens, f"eval {n}")
             for n, rs in evals.items()}
    (out / "eval_task_ids.json").write_text(json.dumps({n: [r["task_id"] for r in rs] for n, rs in evals.items()}),
                                            encoding="utf-8")

    # spawn, not fork: this process already holds CUDA and vLLM threads, and a forked child can hang on them
    pool = ProcessPoolExecutor(max_workers=args.workers, initializer=grpo_pilot._init_worker, initargs=(files,),
                               mp_context=multiprocessing.get_context("spawn"))
    play_many = lambda jobs: list(pool.map(partial(_play_job, ask_cost=args.ask_cost), jobs))  # noqa: E731
    gen = lambda temperature, lora=lambda: None: make_generate(  # noqa: E731
        model, tokenizer, args.max_completion, max_len, temperature, lora)
    if args.measure_pass:
        code = measure_pass(args, pools, play_many, gen(1.0), out)
        pool.shutdown()
        return code

    rows = build_mix(pools, dict(zip(KINDS, args.mix)), args.rows, args.seed)
    mix = {k: sum(r["kind"] == k for r in rows) for k in KINDS}
    print(f"MIX {json.dumps({'rows': mix, 'unique': {k: len(v) for k, v in pools.items()}})}", flush=True)
    greedy_with = lambda lora: gen(0.0, lora)  # noqa: E731
    sft_info, start_lora = None, None
    if args.sft_ask_epochs > 0:   # B1's order: SFT trains this in-memory LoRA, which GRPO then continues
        sft_args = types.SimpleNamespace(sft_lr=args.sft_lr, sft_epochs=args.sft_ask_epochs, grad_accum=args.grad_accum,
                                         max_prompt_tokens=args.max_prompt_tokens, max_completion=args.max_completion,
                                         seed=args.seed, sft_data="pool_ask")
        sft_info = grpo_pilot.supervised_phase(model, tokenizer, sft_ask_rows(args, tokenizer), sft_args, out)
        start_lora = model.load_lora(str(out / "lora_sft"))
    answers_file = out / "answers.jsonl"      # every evaluation episode; rollouts.jsonl: every training episode
    for name in ("answers.jsonl", "rollouts.jsonl"):     # a restart appends after a new marker, it deletes nothing
        grpo_pilot.append_jsonl(out / name, [{"run_started": time.time()}])
    eval_before = evaluate_all(evals, play_many, greedy_with(lambda: start_lora), (answers_file, "before"))
    print(f"EVAL before training ({'sft_pool_ask' if sft_info else 'base'}): {json.dumps(eval_before)}", flush=True)

    # on-policy continuations: the live LoRA tensors, a fresh vLLM adapter id per batch (Unsloth's rollout call)
    policy = gen(1.0, lambda: model.load_lora(CONTINUATION_LORA, load_tensors=True))
    rollout_log: list[dict] = []
    probe = pools["turn2"][0] if args.smoke and pools["turn2"] else None
    config, dropped = make_config(args, out)
    trainer = GRPOTrainer(model=model, processing_class=tokenizer, args=config,
                          reward_funcs=[make_reward(policy, play_many, rollout_log, probe, out / "rollouts.jsonl")],
                          train_dataset=Dataset.from_list(rows))
    eval_curve: list[dict] = []
    if args.eval_every > 0:
        trainer.add_callback(eval_callback(args, model, evals, play_many, greedy_with, out, eval_curve))
    torch.cuda.reset_peak_memory_stats()
    t0 = time.perf_counter()
    trainer.train()
    wall = time.perf_counter() - t0

    model.save_lora(str(out / "lora"))
    tokenizer.save_pretrained(str(out / "lora"))
    lora = model.load_lora(str(out / "lora"))
    eval_after = evaluate_all(evals, play_many, greedy_with(lambda: lora), (answers_file, "after"))
    print(f"EVAL after training: {json.dumps(eval_after)}", flush=True)
    pool.shutdown()
    history = trainer.state.log_history
    (out / "log_history.json").write_text(json.dumps(history, indent=1), encoding="utf-8")
    summary = {
        "model": args.model, "seed": args.seed, "holdout_models": sorted(args.holdout_models),
        "ask_policy": ASK_POLICY, "ask_cost": args.ask_cost, "extra_twins": args.extra_twins, "sft": sft_info,
        "start": "sft_pool_ask" if sft_info else "base", "question_sensitive": True, "mix_weights": dict(zip(KINDS, args.mix)),
        "mix_rows": mix, "unique_rows": {k: len(v) for k, v in pools.items()}, "pass_rates": args.pass_rates,
        "pass_range": list(args.pass_range), "steps": args.max_steps, "num_generations": args.num_generations,
        "prompts_per_step": args.grad_accum, "eval_before": eval_before, "eval_after": eval_after,
        "eval_curve": eval_curve, "rollouts": rollout_log, "max_prompt_tokens": args.max_prompt_tokens,
        "max_completion": args.max_completion, "peak_gpu_memory_gb": round(torch.cuda.max_memory_reserved() / 1e9, 2),
        "gpu": torch.cuda.get_device_name(0), "seconds_total": round(wall, 1),
        "seconds_per_step": round(wall / max(args.max_steps, 1), 1),
        "reward_by_step": [round(h["reward"], 3) for h in history if "reward" in h], "dropped_config_options": dropped,
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print("SUMMARY " + json.dumps(summary), flush=True)  # one line: easy to find in a pod log
    print(f"\nadapter, log and summary in {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
