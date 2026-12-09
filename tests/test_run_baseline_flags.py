"""scripts/run_baseline.py: the default prompt is byte-identical to the one behind the published baselines, and the
E2/B2 flags (--prompt-examples, --retry-invalid, --task-file, --task-ids, --ask-policy) do what they say."""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import run_baseline as rb  # noqa: E402
from whatifgym.env import WhatIfEnv  # noqa: E402
from whatifgym.tasks import load_tasks  # noqa: E402

US_FILE = ROOT / "tasks" / "factory_planning" / "under_specified_v0.jsonl"
CHAINED_FILE = ROOT / "tasks" / "factory_planning" / "chained_scenario_v0.jsonl"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def test_default_prompt_is_unchanged():
    # hashes taken from scripts/run_baseline.py before the E2/B2 flags were added (Dec 8)
    assert _sha(rb.SYSTEM_PROMPT) == "8f1fe34bb8d6543ef44dbc35d48a4a5bdae86666d0c53a95e5c188bd45536396"
    task = load_tasks(US_FILE)[0]
    env = WhatIfEnv([task])
    obs = env.reset(task)
    assert _sha(rb.build_prompt(obs)) == "2f89195f02fd35783337a6b9386930beea3ee0c9b3ab2c99db5610554779efcb"
    assert rb.build_prompt(obs, "default") == rb.build_prompt(obs)
    obs2, _, _, _ = env.step({"type": "ask", "text": "Which product and how much?"})
    assert _sha(rb.build_prompt(obs2)) == "63aa33e0eb17b2e7910f41c0483c9eeaa2618e3bd7fcf8781cfe35bc7b223cb6"
    chained = load_tasks(CHAINED_FILE)[0]
    obs3 = WhatIfEnv([chained]).reset(chained)
    assert _sha(rb.build_prompt(obs3)) == "2a5470f68184432cc2c9673a7ffcb0c7142535306770bda81159705463d41901"


def test_all_examples_cover_every_part_and_the_ask():
    exs = rb.all_examples()
    assert len(exs) == 12
    keys = {k for ex in exs for k in ex["scenario"]}
    assert {"data_changes", "rules", "objective", "fixed_decisions", "relax", "logic", "ask"} <= keys
    task = load_tasks(US_FILE)[0]
    prompt = rb.build_prompt(WhatIfEnv([task]).reset(task), "all")
    assert all(ex["question"] in prompt for ex in exs)


def test_retry_invalid_shows_errors_and_scores_the_last_attempt():
    task = load_tasks(CHAINED_FILE)[0]
    seen = []

    def agent(obs, t, state):
        seen.append(obs.get("retry_feedback"))
        if len(seen) == 1:
            return {"type": "scenario", "scenario": {"version": "0.1", "base_model": t.model,
                                                     "data_changes": [{"op": "scale", "table": "nope", "factor": 2}]}}
        return {"type": "scenario", "scenario": t.scenario}

    [plain] = rb.run([task], agent)
    assert not plain["valid_dsl"] and not plain["correct"]
    seen.clear()
    [fixed] = rb.run([task], agent, retry_invalid=2)
    assert fixed["correct"] and len(seen) == 2
    assert seen[1]["errors"] and "Fix every error" in rb.build_prompt({**WhatIfEnv([task]).reset(task), "retry_feedback": seen[1]})
    assert len(fixed["agent_state"]["invalid_retries"]) == 1


def test_task_file_and_task_ids_and_ask_policy(tmp_path):
    twins = ROOT / "training" / "results" / "readings_twins.jsonl"
    keep = [load_tasks(US_FILE)[0].id, load_tasks(twins)[0].id]
    ids = tmp_path / "ids.json"
    ids.write_text(json.dumps(keep))
    out = tmp_path / "out.jsonl"
    rb.main(["--tasks", str(US_FILE), "--task-file", str(twins), "--task-ids", str(ids), "--agent", "oracle",
             "--ask-policy", "cost", "--out", str(out)])
    recs = [json.loads(line) for line in out.read_text().splitlines()]
    assert [r["task_id"] for r in recs] == keep
    assert all(r["correct"] and r["reward"] == 1.1 for r in recs)   # oracle never asks: cost policy scores the result


def test_question_sensitive_records_the_dialogue():
    task = load_tasks(US_FILE)[0]
    [rec] = rb.run([task], rb.agent_ask_then_oracle, ask_policy="cost", question_sensitive=True)
    assert rec["asked"] and len(rec["dialogue"]) == 2 and rec["dialogue"][1]["role"] == "planner"
    [plain] = rb.run([task], rb.agent_ask_then_oracle)
    assert "dialogue" not in plain   # default records keep their published format


def test_exact_mcnemar():
    import summarise_e2_b2 as s

    assert s.mcnemar([True] * 5, [True] * 5) == {"lost": 0, "gained": 0, "p": 1.0}
    m = s.mcnemar([True, True, True, False], [False, False, False, False])   # 3 lost, 0 gained: p = 2 / 2**3
    assert m == {"lost": 3, "gained": 0, "p": 0.25}
