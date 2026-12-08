"""The GPU-free parts of training/grpo_multiturn.py: rows, turn-2 prompts, reward routing, the mix, held-out exclusion."""
import json
import random
import sys
import types
from functools import lru_cache
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "training"))
sys.path.insert(0, str(ROOT / "scripts"))
sys.modules.setdefault("vllm", types.SimpleNamespace(SamplingParams=lambda **k: k))  # stand-in: no GPU here

import grpo_multiturn as g  # noqa: E402
from run_baseline import build_prompt  # noqa: E402
from whatifgym.env import WhatIfEnv, planner_reply  # noqa: E402
from whatifgym.tasks import load_tasks  # noqa: E402

FAST_MODEL = "factory_planning"   # a small LP: every solve below takes milliseconds


@lru_cache(maxsize=1)
def vague():
    return g.load_vague()


def ask_relevant_task():
    tasks, label = vague()
    return next(t for t in tasks if t.model == FAST_MODEL and label[t.id] == "ask_relevant")


def clear_task():
    return load_tasks(ROOT / "tasks" / FAST_MODEL / "data_change_v0.jsonl")[0]


def local_play_many(tasks):
    by_id = {t.id: t for t in tasks}
    return lambda jobs: [g.play(by_id[i], q, text) for i, q, text in jobs]


# ------------------------------------------------------------------ rows and prompts
def test_turn1_row_is_the_baseline_prompt():
    task = ask_relevant_task()
    row = g.make_row(task, "ask_relevant")
    assert row["prompt"][0]["content"] == g.SYSTEM_PROMPT
    assert row["prompt"][1]["content"] == build_prompt(WhatIfEnv([task]).reset(task))   # same prompt as evaluation
    assert (row["question"], row["kind"], row["row_id"]) == ("", "ask_relevant", f"ask_relevant:{task.id}")


def test_turn2_row_holds_the_hint_and_the_question_sensitive_reply():
    task = ask_relevant_task()
    hint = task.clarification["question_hint"]
    row = g.make_row(task, "turn2")
    env = WhatIfEnv([task], ask_policy="cost", question_sensitive=True)
    env.reset(task)
    obs, _, done, _ = env.step({"type": "ask", "text": hint})
    assert not done and row["question"] == hint
    assert row["prompt"][1]["content"] == build_prompt(obs)   # exactly the environment's observation
    assert "# Dialogue so far" in row["prompt"][1]["content"]
    assert json.dumps(planner_reply(task, hint))[1:-1] in row["prompt"][1]["content"]


# ------------------------------------------------------------------ episodes
def test_play_scores_a_scenario_and_opens_a_second_turn_for_a_question():
    task = ask_relevant_task()
    gold = json.dumps(task.scenario)
    direct = g.play(task, None, gold)
    assert direct == {"done": True, "reward": 1.1, "correct": True, "valid": True, "asked": False}  # no zero for not asking

    opened = g.play(task, None, json.dumps({"ask": "By how much does it change?"}))
    assert not opened["done"] and opened["asked"] and opened["question"] == "By how much does it change?"
    assert "By how much does it change?" in opened["prompt"][1]["content"]

    after = g.play(task, opened["question"], gold)
    assert after["done"] and after["correct"] and after["reward"] == pytest.approx(1.05)   # the ask cost
    assert g.play(task, opened["question"], json.dumps({"ask": "again?"}))["reward"] == 0.0  # no third turn
    assert g.play(task, None, "not json")["reward"] == 0.0
    assert g.play(task, None, "[1, 2]")["reward"] == 0.0


def test_run_episodes_continues_only_the_questions_with_the_generator():
    ar, clear = ask_relevant_task(), clear_task()
    play_many = local_play_many([ar, clear])
    seen = []

    def generate(prompts):   # stand-in for the current policy: answers the gold scenario
        seen.extend(prompts)
        return [json.dumps(ar.scenario)] * len(prompts)

    jobs = [(clear.id, None, json.dumps(clear.scenario)),          # scenario: scored directly
            (ar.id, None, json.dumps({"ask": "How much?"})),         # question: continued
            (clear.id, None, json.dumps({"ask": "Sure?"})),          # question on a clear task: continued, wrong answer
            (ar.id, "How much?", json.dumps(ar.scenario))]           # turn-2 row: scored directly
    results = g.run_episodes(jobs, play_many, generate)
    assert [r["reward"] for r in results] == pytest.approx([1.1, 1.05, 0.05, 1.05])
    assert [r["asked"] for r in results] == [False, True, True, True]
    assert len(seen) == 2 and all("# Dialogue so far" in p[1]["content"] for p in seen)
    assert "The question is fully specified" in seen[1][1]["content"]

    calls = []
    assert g.run_episodes(jobs[:1], play_many, lambda p: calls.append(p) or [])[0]["reward"] == 1.1
    assert calls == []   # no question, no generation


def test_make_reward_routes_trl_completions_and_logs_by_kind():
    ar, clear = ask_relevant_task(), clear_task()
    log = []
    reward = g.make_reward(lambda prompts: ["junk"] * len(prompts), local_play_many([ar, clear]), log,
                           probe_row=g.make_row(ar, "turn2"))
    completions = [[{"role": "assistant", "content": json.dumps(ar.scenario)}],
                   [{"role": "assistant", "content": json.dumps({"ask": "Which?"})}],
                   [{"role": "assistant", "content": json.dumps(clear.scenario)}]]
    out = reward(prompts=[None] * 3, completions=completions, task_id=[ar.id, ar.id, clear.id],
                 question=["", "", ""], kind=["ask_relevant", "ask_relevant", "clear"], trainer_state=None)
    assert out == pytest.approx([1.1, 0.0, 1.1])    # the probe's extra episode is not returned
    assert log[0]["ask_relevant"]["ask_rate"] == 0.5 and log[0]["clear"]["accuracy"] == 1.0


def test_summarize_and_pass_rates():
    rs = [{"done": True, "reward": 1.05, "correct": True, "valid": True, "asked": True},
          {"done": True, "reward": 0.1, "correct": False, "valid": True, "asked": False}]
    s = g.summarize(rs)
    assert (s["accuracy"], s["ask_rate"], s["mean_reward"], s["correct"], s["asked"]) == (0.5, 0.5, 0.575, "10", "10")
    rows = [{"row_id": "a"}, {"row_id": "b"}]
    assert g.pass_rates_from(rows, rs + rs[::-1], 2) == {"a": 0.5, "b": 0.5}


def test_make_generate_skips_prompts_that_overflow_and_uses_the_lora_per_batch():
    class Tok:
        def apply_chat_template(self, m, tokenize=False, add_generation_prompt=True):
            return m[0]["content"]

        def __call__(self, text, add_special_tokens=False):
            return {"input_ids": text.split()}

    class Model:
        def fast_generate(self, texts, sampling_params, lora_request=None):
            self.call = (texts, sampling_params, lora_request)
            return [types.SimpleNamespace(outputs=[types.SimpleNamespace(text=f"out:{t}")]) for t in texts]

    model, loras = Model(), []
    gen = g.make_generate(model, Tok(), max_tokens=3, max_len=6, temperature=1.0, lora=lambda: loras.append(1) or "L")
    assert gen([[{"content": "a b"}], [{"content": "a b c d"}], [{"content": "c"}]]) == ["out:a b", "", "out:c"]
    assert model.call[2] == "L" and model.call[1]["temperature"] == 1.0 and loras == [1]


# ------------------------------------------------------------------ the mix and the held-out models
def test_quotas_and_take():
    assert g.quotas(1280, list(g.DEFAULT_MIX)) == [213, 213, 427, 427]
    assert sum(g.quotas(7, [1, 1, 1])) == 7
    with pytest.raises(ValueError):
        g.quotas(10, [0, 0])
    picked = g.take(list(range(3)), 8, random.Random(0))
    assert len(picked) == 8 and all(picked.count(x) in (2, 3) for x in range(3))


def test_build_mix_proportions_and_empty_pools():
    pools = {k: [{"kind": k, "i": i} for i in range(5)] for k in g.KINDS}
    rows = g.build_mix(pools, dict(zip(g.KINDS, g.DEFAULT_MIX)), 60, seed=1)
    assert {k: sum(r["kind"] == k for r in rows) for k in g.KINDS} == {"ask_relevant": 10, "twin": 10, "turn2": 20,
                                                                       "clear": 20}
    assert rows == g.build_mix(pools, dict(zip(g.KINDS, g.DEFAULT_MIX)), 60, seed=1)
    no_twins = {**pools, "twin": []}
    assert len(g.build_mix(no_twins, {**dict(zip(g.KINDS, g.DEFAULT_MIX)), "twin": 0}, 30, seed=1)) == 30
    with pytest.raises(SystemExit):
        g.build_mix(no_twins, dict(zip(g.KINDS, g.DEFAULT_MIX)), 30, seed=1)


def test_training_pools_never_touch_held_out_models():
    tasks, label = vague()
    holdout = set(g.HELDOUT_MODELS)
    train = g.vague_pools(tasks, label, holdout, train=True)
    test = g.vague_pools(tasks, label, holdout, train=False)
    for kind in ("ask_relevant", "twin"):
        assert train[kind] and test[kind]
        assert all(t.model not in holdout and t.split == "train" and label[t.id] == kind for t in train[kind])
        assert all(t.model in holdout and label[t.id] == kind for t in test[kind])
    rates = {t.id: 0.5 for t in tasks} | {clear_task().id: 0.5}
    pool = g.clear_pool(tasks + [clear_task()], holdout, rates, 0.1, 0.9)
    assert all(t.family != "under_specified" and t.model not in holdout and t.split == "train" for t in pool)
    assert len(g.HELDOUT_MODELS) == 14


def test_smoke_and_default_arguments():
    a = g.parse_args([])
    assert (a.max_steps, a.rows, a.eval_every, a.lr, a.num_generations, a.grad_accum) == (160, 1280, 20, 5e-6, 4, 8)
    s = g.parse_args(["--smoke"])
    assert (s.max_steps, s.rows, s.eval_limit, s.eval_every) == (5, 20, 20, 2)
