#!/usr/bin/env python3
"""Score the training base and trained adapters on plan-view episodes: state-swap pairs and complete requests.

    python training/score_swap.py --adapters two-skill-seed1=results/training/x/lora --out /root/out_swap
    python training/score_swap.py --fake gold --limit 3        # no GPU: checks the episode logic

Sets: training/swap/test (held-out base models), training/swap/test_seen (training models, new worlds), and complete
requests of the held-out models in the same prompt (does the model still edit, or does it now ask?). Greedy answers.
Writes OUT/<label>.<set>.jsonl and OUT/swap_summary.json."""
from __future__ import annotations

import argparse
import json
import multiprocessing
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts"), str(ROOT / "training")]
from compare_runs import HELD_OUT  # noqa: E402
from swap_episodes import clear_tasks, load_swap, messages, play_clear, play_swap, question_for, report  # noqa: E402

Generate = Callable[[list[list[dict]]], list[str]]
SETS = {"heldout": ROOT / "training/swap/test", "seen": ROOT / "training/swap/test_seen"}


def score_pairs(tasks: list[dict], plans: dict[str, str], generate: Generate, pool: ProcessPoolExecutor) -> list[dict]:
    plan = lambda t: plans[f"{t['model']}:{t['world']}"]  # noqa: E731
    texts = [[a] for a in generate([messages(t["model"], t["question"], plan(t)) for t in tasks])]
    results = list(pool.map(play_swap, tasks, texts, chunksize=4))
    todo = [i for i, r in enumerate(results) if "dialogue" in r]
    if todo:
        second = generate([messages(tasks[i]["model"], tasks[i]["question"], plan(tasks[i]), results[i]["dialogue"]) for i in todo])
        done = pool.map(play_swap, [tasks[i] for i in todo], [[*texts[i], a] for i, a in zip(todo, second)], chunksize=4)
        results = [r for r in results if "dialogue" not in r] + list(done)
    return results


def score_clear(tasks: list, plans: dict[str, str], generate: Generate, pool: ProcessPoolExecutor) -> list[dict]:
    answers = generate([messages(t.model, t.question, plans[f"{t.model}:0"]) for t in tasks])
    return list(pool.map(play_clear, tasks, [[a] for a in answers], chunksize=4))


def clear_report(rows: list[dict]) -> dict:
    share = lambda f: round(100 * sum(map(f, rows)) / len(rows), 1)  # noqa: E731
    return {"tasks": len(rows), "right": share(lambda r: r["right"]), "asks": share(lambda r: r["final"] == "ask"),
            "no_change": share(lambda r: r["final"] == "no_change")}


def fake_generate(kind: str, tasks: list[dict], clear: list) -> Generate:
    """gold: ask and edit as the stored answers say; ask / never: always or never ask."""
    by_question = {(t["question"], t["side"]): t for t in tasks}
    gold_clear = {t.question: t.scenario for t in clear}

    def generate(prompts: list[list[dict]]) -> list[str]:
        out = []
        for i, m in enumerate(prompts):
            q = m[1]["content"].split("# Planner's question\n")[1].split("\n\n")[0]
            second = "# Dialogue so far" in m[1]["content"]
            if q in gold_clear:
                ans = gold_clear[q]
            else:
                partner = by_question[q, "partner"]
                side = "partner" if second or i % 2 else "control"
                ask = {"gold": side == "partner", "ask": True, "never": False}[kind]
                ans = {"ask": question_for(partner)} if ask and not second else partner["gold"] if side == "partner" else {"no_change": True}
            out.append(json.dumps(ans))
        return out
    return generate


def vllm_generate(args: argparse.Namespace) -> Callable[[str | None], Generate]:
    from unsloth import FastLanguageModel  # import before transformers: Unsloth patches it
    from vllm import SamplingParams

    model, tokenizer = FastLanguageModel.from_pretrained(
        model_name=args.model, max_seq_length=args.max_prompt_tokens + args.max_completion, load_in_4bit=True,
        fast_inference=True, max_lora_rank=args.lora_rank, gpu_memory_utilization=args.gpu_mem)
    model = FastLanguageModel.get_peft_model(
        model, r=args.lora_rank, lora_alpha=args.lora_rank, random_state=0,
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"])
    params = SamplingParams(temperature=0.0, max_tokens=args.max_completion)

    def make(folder: str | None) -> Generate:
        lora = model.load_lora(folder) if folder else None

        def generate(prompts: list[list[dict]]) -> list[str]:
            texts = [tokenizer.apply_chat_template(m, tokenize=False, add_generation_prompt=True) for m in prompts]
            fits = [len(tokenizer(t)["input_ids"]) <= args.max_prompt_tokens for t in texts]
            if not all(fits):
                print(f"{fits.count(False)} prompts too long: scored as no answer", flush=True)
            outs = iter(model.fast_generate([t for t, ok in zip(texts, fits) if ok], sampling_params=params, lora_request=lora))
            return [next(outs).outputs[0].text if ok else "" for ok in fits]
        return generate
    return make


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--model", default="unsloth/Qwen3-4B-Instruct-2507")
    ap.add_argument("--adapters", nargs="*", default=[], metavar="LABEL=DIR")
    ap.add_argument("--no-base", action="store_true")
    ap.add_argument("--clear", type=int, default=400, help="complete requests of the held-out models")
    ap.add_argument("--limit", type=int, default=None, help="pairs per set (smoke test)")
    ap.add_argument("--max-prompt-tokens", type=int, default=16000)
    ap.add_argument("--max-completion", type=int, default=768)
    ap.add_argument("--lora-rank", type=int, default=32)
    ap.add_argument("--gpu-mem", type=float, default=0.85)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--fake", choices=["gold", "ask", "never"])
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    runs = [] if args.no_base else [("training-base", None)]
    runs += [tuple(spec.split("=", 1)) for spec in args.adapters]
    data = {}
    for name, folder in SETS.items():
        tasks, plans = load_swap(folder)
        keep = set(list(dict.fromkeys(t["pair"] for t in tasks))[:args.limit])
        data[name] = ([t for t in tasks if t["pair"] in keep], plans)
    clear = clear_tasks(set(HELD_OUT), data["heldout"][1], args.limit or args.clear)
    args.out.mkdir(parents=True, exist_ok=True)
    make = None if args.fake else vllm_generate(args)
    summary = {}
    # spawn, not fork: this process may hold CUDA and vLLM threads
    with ProcessPoolExecutor(args.workers, mp_context=multiprocessing.get_context("spawn")) as pool:
        for label, folder in runs:
            res = {}
            for name, (tasks, plans) in data.items():
                rows = score_pairs(tasks, plans, make(folder) if make else fake_generate(args.fake, tasks, []), pool)
                (args.out / f"{label}.{name}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
                res[name] = report(rows)
            rows = score_clear(clear, data["heldout"][1], make(folder) if make else fake_generate("gold", [], clear), pool)
            (args.out / f"{label}.clear.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
            res["clear"] = clear_report(rows)
            summary[label] = res
            (args.out / "swap_summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
            print("SWAP_SCORED " + json.dumps({label: res}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
