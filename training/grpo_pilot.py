#!/usr/bin/env python3
"""GRPO pilot: train a small LLM against the WhatIfGym reward on one consumer GPU (12 GB).

    python training/grpo_pilot.py --smoke                 # 5 steps on 20 tasks: memory, speed, reward (about 10 min)
    python training/grpo_pilot.py --max-steps 50          # the pilot (20 to 50 steps)

What it does:
* builds a dataset from the training split: the same system prompt and user prompt as `scripts/run_baseline.py`,
  so a trained model is measured on exactly the prompt the baselines saw;
* loads the model in 4 bit with a LoRA adapter (Unsloth) and generates with vLLM inside the same process;
* scores every completion with the environment: the oracle solves the scenario, the scorer compares it with the
  hidden reference, and the reward is the environment's (1.1 correct and valid, 0.1 valid only, 0 otherwise);
  a pool of worker processes does the solves, so the GPU does not wait for one solver at a time;
* scores a fixed set of test tasks (greedy) before and after training, with the same environment reward;
* writes the LoRA adapter, the log history and a summary (peak GPU memory, seconds per step, reward per step).

Single-turn pilot: `under_specified` tasks (they need a second turn) are left out, and a clarifying question on a
clear task earns 0. The multi-turn ask action is in `training/grpo_multiturn.py`.

Supervised baseline (B1): `--sft-epochs N` first fine-tunes the same LoRA on the gold scenarios of the training rows
(`--sft-data pool`: the pass-rate-filtered pool; `candidates`: every candidate before the filter; `pool_ask`: the
pool plus asking demonstrations, see `ask_demo_rows`), scores the
evaluation sets (`eval_after_sft`), then runs GRPO from there. `--max-steps 0` stops after the supervised phase.
"""
from __future__ import annotations

import argparse
import json
import multiprocessing
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

_TASKS: dict = {}


# ------------------------------------------------------------------ reward workers (separate processes)
def _init_worker(task_files: list[str]) -> None:
    global _TASKS
    from whatifgym.tasks import load_tasks

    _TASKS = {t.id: t for f in task_files for t in load_tasks(f)}


def _score(job: tuple[str, str]) -> float:
    """Reward of one completion for one task. Never raises: anything unusable earns 0."""
    task_id, text = job
    from run_baseline import _extract_json
    from whatifgym.env import WhatIfEnv

    task = _TASKS[task_id]
    try:
        action = _extract_json(text)
    except Exception:
        return 0.0
    if not isinstance(action, dict):
        return 0.0
    env = WhatIfEnv([task])
    env.reset(task)
    try:
        _, reward, done, _ = env.step({"type": "scenario", "scenario": action})
    except Exception:
        return 0.0
    return float(reward) if done else 0.0       # a question on a clear task: no second turn in this pilot


# ------------------------------------------------------------------ data
def task_files(families_excluded: tuple[str, ...]) -> list[str]:
    from whatifgym.tasks import current_task_files

    return [str(p) for p in current_task_files(paraphrases=False) if p.stem.rsplit("_v", 1)[0] not in families_excluded]


def build_rows(files: list[str], tokenizer, max_prompt_tokens: int, limit: int | None, seed: int,
               split: str | None = "train") -> list[dict]:
    import random

    from run_baseline import SYSTEM_PROMPT, build_prompt
    from whatifgym.env import WhatIfEnv
    from whatifgym.tasks import load_tasks

    rows, too_long = [], 0
    for f in files:
        for t in load_tasks(f, split=split):
            obs = WhatIfEnv([t]).reset(t)
            messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": build_prompt(obs)}]
            n = len(tokenizer.apply_chat_template(messages, tokenize=True, add_generation_prompt=True))
            if n > max_prompt_tokens:
                too_long += 1
                continue
            rows.append({"prompt": messages, "task_id": t.id, "family": t.family, "model": t.model,
                         "gold": json.dumps(t.scenario)})
    random.Random(seed).shuffle(rows)
    print(f"dataset ({split}): {len(rows)} tasks fit in {max_prompt_tokens} prompt tokens; {too_long} longer ones left out")
    return rows[:limit] if limit else rows


def append_jsonl(path: Path, rows) -> None:
    with path.open("a", encoding="utf-8") as fh:
        fh.writelines(json.dumps(r) + "\n" for r in rows)


def evaluate(model, tokenizer, rows: list[dict], pool, max_tokens: int, lora_request=None, *, save: tuple[Path, str]) -> dict:
    """Greedy answers to one fixed task set, scored by the environment: the before/after number of the gate.
    ``save`` = (file, tag): every answer is appended there with its reward."""
    from vllm import SamplingParams

    texts = [tokenizer.apply_chat_template(r["prompt"], tokenize=False, add_generation_prompt=True) for r in rows]
    outs = model.fast_generate(texts, sampling_params=SamplingParams(temperature=0.0, max_tokens=max_tokens),
                               lora_request=lora_request)
    answers = [o.outputs[0].text for o in outs]
    rewards = list(pool.map(_score, [(r["task_id"], a) for r, a in zip(rows, answers)]))
    append_jsonl(save[0], ({"eval": save[1], "task_id": r["task_id"], "reward": x, "text": a}
                           for r, x, a in zip(rows, rewards, answers)))
    by_family: dict[str, list[bool]] = {}
    for r, x in zip(rows, rewards):
        by_family.setdefault(r["family"], []).append(x >= 1.0)
    n = len(rows)
    return {"tasks": n, "accuracy": round(sum(x >= 1.0 for x in rewards) / n, 4),
            "valid": round(sum(x > 0 for x in rewards) / n, 4), "mean_reward": round(sum(rewards) / n, 4),
            "accuracy_by_family": {f: round(sum(v) / len(v), 3) for f, v in sorted(by_family.items())},
            "correct": "".join("1" if x >= 1.0 else "0" for x in rewards)}  # per task, in eval order: paired tests


def pass_rates(model, tokenizer, rows: list[dict], pool, k: int, max_tokens: int) -> dict[str, float]:
    """Share of k sampled answers (temperature 1, the training setting) that are correct, for each task."""
    from vllm import SamplingParams

    texts = [tokenizer.apply_chat_template(r["prompt"], tokenize=False, add_generation_prompt=True) for r in rows]
    outs = model.fast_generate(texts, sampling_params=SamplingParams(n=k, temperature=1.0, max_tokens=max_tokens))
    jobs = [(r["task_id"], c.text) for r, o in zip(rows, outs) for c in o.outputs]
    rewards = list(pool.map(_score, jobs, chunksize=16))
    return {r["task_id"]: sum(x >= 1.0 for x in rewards[i * k:(i + 1) * k]) / k for i, r in enumerate(rows)}


def ask_demo_rows(tokenizer, holdout: set[str], max_prompt_tokens: int, seed: int) -> list[dict]:
    """Two supervised rows per under-specified train-split task of the training models, in the episode form that
    `score_models.py` plays: (1) the vague prompt, answered with {"ask": <the task's question hint>}; (2) the next
    turn's prompt (the dialogue with the planner's stored reply, default environment), answered with the gold."""
    import random

    from run_baseline import SYSTEM_PROMPT, build_prompt
    from whatifgym.env import WhatIfEnv
    from whatifgym.tasks import load_tasks

    files = [f for f in task_files(families_excluded=()) if Path(f).stem.rsplit("_v", 1)[0] == "under_specified"]
    out, too_long = [], 0
    for f in files:
        for t in load_tasks(f, split="train"):
            if t.model in holdout or not t.clarification:
                continue
            env = WhatIfEnv([t])
            obs1 = env.reset(t)
            question = t.clarification["question_hint"]
            obs2, _, done, _ = env.step({"type": "ask", "text": question})
            if done:
                continue
            pair = []
            for obs, answer in ((obs1, json.dumps({"ask": question})), (obs2, json.dumps(t.scenario))):
                messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": build_prompt(obs)}]
                n = len(tokenizer.apply_chat_template(messages, tokenize=True, add_generation_prompt=True))
                pair.append({"prompt": messages, "task_id": t.id, "family": t.family, "model": t.model,
                             "gold": answer, "_tokens": n})
            if any(p["_tokens"] > max_prompt_tokens for p in pair):
                too_long += 1
                continue
            out += [{k: v for k, v in p.items() if k != "_tokens"} for p in pair]
    random.Random(seed).shuffle(out)
    print(f"asking demonstrations: {len(out) // 2} under-specified tasks, {len(out)} rows; {too_long} too long", flush=True)
    return out


def two_skill_rows(tokenizer, holdout: set[str], task_ids: set[str], max_prompt_tokens: int) -> list[dict]:
    """Plan-view rows (swap_episodes.py): state-swap pairs of the training models, and the complete pool tasks in the
    same prompt, so that the form of the prompt does not tell the model whether to edit or to ask."""
    from swap_episodes import clear_rows, clear_tasks, load_swap, swap_rows

    tasks, plans = load_swap(ROOT / "training" / "swap" / "train")
    if {t["model"] for t in tasks} & holdout:
        raise SystemExit("training/swap/train holds tasks of a held-out base model")
    models = {t["model"] for t in tasks} | {k.split(":")[0] for k in plans}
    clear = [t for t in clear_tasks(models - holdout, plans) if t.id in task_ids]
    rows = swap_rows(tasks, plans) + clear_rows(clear, plans)
    fits = [r for r in rows if len(tokenizer.apply_chat_template(r["prompt"], tokenize=True, add_generation_prompt=True)) <= max_prompt_tokens]
    print(f"plan-view rows: {len(fits)} of {len(rows)} fit ({len(clear)} complete requests)", flush=True)
    return fits


def longest_prompt(args) -> int:
    return max(args.max_prompt_tokens, args.plan_prompt_tokens if args.sft_data == "two_skill" else 0)


def supervised_phase(model, tokenizer, rows: list[dict], args, out: Path) -> dict:
    """Fine-tune the LoRA on the gold scenario of each row (loss on the answer only), then save it to out/lora_sft.

    The target is the gold scenario as compact JSON, the exact form the system prompt asks for."""
    import time as _time

    from datasets import Dataset
    from trl import SFTConfig, SFTTrainer

    data = Dataset.from_list([{"prompt": r["prompt"], "completion": [{"role": "assistant", "content": r["gold"]}]}
                              for r in rows])
    wanted = dict(output_dir=str(out / "sft"), learning_rate=args.sft_lr, num_train_epochs=args.sft_epochs,
                  per_device_train_batch_size=1, gradient_accumulation_steps=args.grad_accum, optim="adamw_8bit",
                  lr_scheduler_type="constant", warmup_ratio=0.0, max_length=longest_prompt(args) + args.max_completion,
                  completion_only_loss=True, packing=False, logging_steps=1, save_strategy="no", report_to="none",
                  seed=args.seed)
    known = SFTConfig.__dataclass_fields__
    dropped = sorted(k for k in wanted if k not in known)
    if dropped:
        print(f"note: this TRL version's SFTConfig has no {dropped}; running without them", flush=True)
    trainer = SFTTrainer(model=model, processing_class=tokenizer, train_dataset=data,
                         args=SFTConfig(**{k: v for k, v in wanted.items() if k in known}))
    t0 = _time.perf_counter()
    trainer.train()
    seconds = round(_time.perf_counter() - t0, 1)
    model.save_lora(str(out / "lora_sft"))
    tokenizer.save_pretrained(str(out / "lora_sft"))
    losses = [h["loss"] for h in trainer.state.log_history if "loss" in h]
    info = {"rows": len(rows), "data": args.sft_data, "epochs": args.sft_epochs, "lr": args.sft_lr, "seconds": seconds,
            "loss_first": losses[0] if losses else None, "loss_last": losses[-1] if losses else None,
            "dropped_config_options": dropped}
    print("SFT " + json.dumps(info), flush=True)
    return info


# ------------------------------------------------------------------ main
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="unsloth/Qwen3-4B-Instruct-2507", help="Hugging Face id (Unsloth builds load fastest)")
    ap.add_argument("--smoke", action="store_true", help="5 steps on 20 tasks, then a memory and speed report")
    ap.add_argument("--max-steps", type=int, default=50)
    ap.add_argument("--tasks-limit", type=int, default=None, help="use only the first N training tasks (after shuffling)")
    ap.add_argument("--num-generations", type=int, default=4, help="completions per prompt (the GRPO group)")
    ap.add_argument("--grad-accum", type=int, default=8, help="prompts per step (one prompt per micro-batch)")
    ap.add_argument("--eval-tasks", type=int, default=200, help="test tasks scored before and after training; 0 skips")
    ap.add_argument("--eval-every", type=int, default=0, metavar="N",
                    help="also score the evaluation tasks every N training steps (the learning curve); 0 = before and after only")
    ap.add_argument("--max-prompt-tokens", type=int, default=7000, help="tasks with longer prompts are left out")
    ap.add_argument("--plan-prompt-tokens", type=int, default=9000, help="the same limit for the plan-view rows of two_skill")
    ap.add_argument("--max-completion", type=int, default=768)
    ap.add_argument("--lora-rank", type=int, default=32)
    ap.add_argument("--lr", type=float, default=5e-6)
    ap.add_argument("--gpu-mem", type=float, default=0.55, help="share of GPU memory vLLM may take for generation")
    ap.add_argument("--workers", type=int, default=8, help="solver processes for the reward")
    ap.add_argument("--seed", type=int, default=3407, help="training seed; the evaluation tasks do not depend on it")
    ap.add_argument("--holdout-models", nargs="*", default=[], help="base models kept out of training, scored apart")
    ap.add_argument("--measure-pass", type=int, default=0, metavar="K",
                    help="only sample K answers per training task, write pass_rates.json and stop")
    ap.add_argument("--pass-rates", default=None, help="pass_rates.json from --measure-pass: train only on tasks ...")
    ap.add_argument("--pass-range", type=float, nargs=2, default=(0.1, 0.9), help="... with a pass rate in [LO, HI]")
    ap.add_argument("--sft-epochs", type=float, default=0, help="supervised epochs on gold scenarios before GRPO; 0 = none")
    ap.add_argument("--sft-lr", type=float, default=1e-4, help="learning rate of the supervised phase")
    ap.add_argument("--sft-data", choices=("pool", "candidates", "pool_ask", "two_skill"), default="pool",
                    help="supervised rows: the pass-rate-filtered pool, every candidate before the filter, or the "
                         "pool plus asking demonstrations on the training models' under-specified tasks; two_skill adds "
                         "the plan-view rows of swap_episodes.py")
    ap.add_argument("--out", default=str(ROOT / "results" / "training" / "pilot"))
    args = ap.parse_args(argv)
    if args.smoke:
        args.max_steps, args.tasks_limit, args.eval_tasks = 5, args.tasks_limit or 20, min(args.eval_tasks, 20)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    from unsloth import FastLanguageModel  # import before trl/transformers: Unsloth patches them

    import torch
    from datasets import Dataset
    from trl import GRPOConfig, GRPOTrainer

    model, tokenizer = FastLanguageModel.from_pretrained(
        model_name=args.model, max_seq_length=longest_prompt(args) + args.max_completion, load_in_4bit=True,
        fast_inference=True, max_lora_rank=args.lora_rank, gpu_memory_utilization=args.gpu_mem)
    model = FastLanguageModel.get_peft_model(
        model, r=args.lora_rank, lora_alpha=args.lora_rank, use_gradient_checkpointing="unsloth", random_state=args.seed,
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"])

    files = task_files(families_excluded=("under_specified",))
    holdout = set(args.holdout_models)
    rows = [r for r in build_rows(files, tokenizer, args.max_prompt_tokens, None, args.seed) if r["model"] not in holdout]
    candidates = list(rows)
    if args.pass_rates:
        rates = json.loads(Path(args.pass_rates).read_text(encoding="utf-8"))
        lo, hi = args.pass_range
        before = len(rows)
        rows = [r for r in rows if lo <= rates.get(r["task_id"], -1.0) <= hi]
        print(f"pass-rate filter [{lo}, {hi}]: {len(rows)} of {before} training tasks kept", flush=True)
    rows = rows[:args.tasks_limit] if args.tasks_limit else rows
    # One fixed draw (seed 0), so every training seed is scored on the same tasks
    eval_sets = {
        "test": [r for r in build_rows(files, tokenizer, args.max_prompt_tokens, None, 0, split="test")
                 if r["model"] not in holdout][:args.eval_tasks],
        "heldout_models": [r for r in build_rows(files, tokenizer, args.max_prompt_tokens, None, 0, split=None)
                           if r["model"] in holdout][:args.eval_tasks],
    } if args.eval_tasks else {}
    eval_sets = {name: rs for name, rs in eval_sets.items() if rs}
    (out / "eval_task_ids.json").write_text(json.dumps({n: [r["task_id"] for r in rs] for n, rs in eval_sets.items()}),
                                            encoding="utf-8")

    # spawn, not fork: this process already holds CUDA and vLLM threads, and a forked child can hang on them
    pool = ProcessPoolExecutor(max_workers=args.workers, initializer=_init_worker, initargs=(files,),
                               mp_context=multiprocessing.get_context("spawn"))
    if args.measure_pass:
        rates = pass_rates(model, tokenizer, rows, pool, args.measure_pass, args.max_completion)
        pool.shutdown()
        (out / "pass_rates.json").write_text(json.dumps(rates), encoding="utf-8")
        by_family: dict[str, list[float]] = {}
        for r in rows:
            by_family.setdefault(r["family"], []).append(rates[r["task_id"]])
        lo, hi = args.pass_range
        stats = lambda v: {"tasks": len(v), "pass@1": round(sum(v) / len(v), 3),  # noqa: E731
                           f"pass@{args.measure_pass}": round(sum(x > 0 for x in v) / len(v), 3),
                           "in_range": round(sum(lo <= x <= hi for x in v) / len(v), 3)}
        report = {"k": args.measure_pass, "all": stats(list(rates.values())),
                  "by_family": {f: stats(v) for f, v in sorted(by_family.items())}}
        print("PASS_RATES " + json.dumps(report), flush=True)
        print("PASS_RATES_FILE " + json.dumps(rates), flush=True)  # the whole file, one line: copy it off the pod
        return 0
    dataset = Dataset.from_list(rows)
    answers_file = out / "answers.jsonl"      # every evaluation answer; rollouts.jsonl: every training completion
    for name in ("answers.jsonl", "rollouts.jsonl"):     # a restart appends after a new marker, it deletes nothing
        append_jsonl(out / name, [{"run_started": time.time()}])
    eval_before = {n: evaluate(model, tokenizer, rs, pool, args.max_completion, save=(answers_file, f"before/{n}")) for n, rs in eval_sets.items()}
    print(f"EVAL before training: {json.dumps(eval_before)}", flush=True)
    eval_after_sft, sft_info = None, None
    if args.sft_epochs > 0:
        sft_rows = {"pool": rows, "candidates": candidates}.get(args.sft_data)
        if args.sft_data in ("pool_ask", "two_skill"):
            sft_rows = rows + ask_demo_rows(tokenizer, holdout, args.max_prompt_tokens, args.seed)
        if args.sft_data == "two_skill":
            sft_rows += two_skill_rows(tokenizer, holdout, {r["task_id"] for r in rows}, args.plan_prompt_tokens)
        if args.tasks_limit:       # the longest rows, so that a smoke test also checks the memory a full run needs
            sft_rows = sorted(sft_rows, key=lambda r: len(r["prompt"][1]["content"]))[-args.tasks_limit:]
        sft_info = supervised_phase(model, tokenizer, sft_rows, args, out)
        sft_lora = model.load_lora(str(out / "lora_sft"))
        eval_after_sft = {n: evaluate(model, tokenizer, rs, pool, args.max_completion, lora_request=sft_lora, save=(answers_file, f"after_sft/{n}"))
                          for n, rs in eval_sets.items()}
        print(f"EVAL after SFT: {json.dumps(eval_after_sft)}", flush=True)
    if args.max_steps <= 0:  # supervised baseline only
        import shutil

        shutil.copytree(out / "lora_sft", out / "lora", dirs_exist_ok=True)
        pool.shutdown()
        summary = {"model": args.model, "seed": args.seed, "holdout_models": sorted(holdout), "steps": 0,
                   "tasks": len(rows), "sft": sft_info, "eval_before": eval_before, "eval_after_sft": eval_after_sft,
                   "eval_after": eval_after_sft, "gpu": torch.cuda.get_device_name(0)}
        (out / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
        print("SUMMARY " + json.dumps(summary), flush=True)
        return 0
    reward_seconds: list[float] = []

    def whatifgym_reward(prompts, completions, task_id, **kwargs):
        t0 = time.perf_counter()
        texts = [c[0]["content"] if isinstance(c, list) else str(c) for c in completions]
        rewards = list(pool.map(_score, zip(task_id, texts)))
        append_jsonl(out / "rollouts.jsonl", ({"batch": len(reward_seconds), "task_id": i, "reward": r, "text": t}
                                              for i, r, t in zip(task_id, rewards, texts)))
        reward_seconds.append(time.perf_counter() - t0)
        return rewards

    # The recipe of the plan, cut down for 12 GB. Options that this TRL version does not know are dropped and listed.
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
    config = GRPOConfig(**{k: v for k, v in wanted.items() if k in known})

    trainer = GRPOTrainer(model=model, processing_class=tokenizer, reward_funcs=[whatifgym_reward],
                          args=config, train_dataset=dataset)
    eval_curve: list[dict] = []
    if args.eval_every > 0:
        from transformers import TrainerCallback

        class EvalEvery(TrainerCallback):
            def on_step_end(self, cb_args, state, control, **kwargs):
                if state.global_step % args.eval_every or state.global_step >= args.max_steps:
                    return  # the last step is the "after training" evaluation below
                step_dir = str(out / f"lora_step{state.global_step}")  # a new folder each time: an adapter path may be cached
                model.save_lora(step_dir)
                step_lora = model.load_lora(step_dir)
                point = {"step": state.global_step,
                         **{n: evaluate(model, tokenizer, rs, pool, args.max_completion, lora_request=step_lora,
                                        save=(answers_file, f"step{state.global_step}/{n}"))
                            for n, rs in eval_sets.items()}}
                eval_curve.append(point)
                print(f"EVAL step {state.global_step}: {json.dumps(point)}", flush=True)

        trainer.add_callback(EvalEvery())
    torch.cuda.reset_peak_memory_stats()
    t0 = time.perf_counter()
    trainer.train()
    wall = time.perf_counter() - t0

    model.save_lora(str(out / "lora"))
    tokenizer.save_pretrained(str(out / "lora"))
    lora = model.load_lora(str(out / "lora"))
    eval_after = {n: evaluate(model, tokenizer, rs, pool, args.max_completion, lora_request=lora, save=(answers_file, f"after/{n}"))
                  for n, rs in eval_sets.items()}
    print(f"EVAL after training: {json.dumps(eval_after)}", flush=True)
    pool.shutdown()
    history = trainer.state.log_history
    (out / "log_history.json").write_text(json.dumps(history, indent=1), encoding="utf-8")
    rewards = [h["reward"] for h in history if "reward" in h]
    summary = {
        "model": args.model, "seed": args.seed, "holdout_models": sorted(holdout), "pass_rates": args.pass_rates,
        "pass_range": list(args.pass_range) if args.pass_rates else None,
        "steps": args.max_steps, "tasks": len(rows), "num_generations": args.num_generations,
        "sft": sft_info, "eval_after_sft": eval_after_sft,
        "prompts_per_step": args.grad_accum, "eval_before": eval_before, "eval_after": eval_after, "eval_curve": eval_curve,
        "max_prompt_tokens": args.max_prompt_tokens, "max_completion": args.max_completion,
        "peak_gpu_memory_gb": round(torch.cuda.max_memory_reserved() / 1e9, 2),
        "gpu": torch.cuda.get_device_name(0), "seconds_total": round(wall, 1),
        "seconds_per_step": round(wall / max(args.max_steps, 1), 1),
        "reward_seconds_per_step": round(sum(reward_seconds) / max(len(reward_seconds), 1), 2),
        "reward_by_step": [round(r, 3) for r in rewards], "dropped_config_options": dropped,
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    print("\n" + json.dumps(summary, indent=1))
    print("SUMMARY " + json.dumps(summary), flush=True)  # one line: easy to find in a pod log
    print(f"\nadapter, log and summary in {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
