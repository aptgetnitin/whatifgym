"""Episode replay of training/score_models.py with the inference-only fixes (no GPU)."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "training"), str(ROOT / "scripts")]

import score_models  # noqa: E402
from whatifgym.tasks import current_task_files, load_tasks  # noqa: E402

BAD = json.dumps({"version": "0.1", "data_changes": [{"table": "no_such_table", "op": "set", "rows": [{"x": 1}]}]})


def _setup(retries: int, examples: str = "default"):
    f = next(str(p) for p in current_task_files(paraphrases=False) if "data_change" in p.name)
    task = load_tasks(f)[0]
    score_models._init_worker([f], examples, retries)
    return task, json.dumps(task.scenario)


def test_invalid_answer_is_re_asked_with_errors_then_scored():
    task, gold = _setup(retries=2)
    first = score_models._play((task.id, [BAD], "t"))
    assert not first["done"] and "It failed validation with these errors" in first["prompt"]
    end = score_models._play((task.id, [BAD, gold], "t"))
    assert end["done"] and end["record"]["correct"]
    assert len(end["record"]["agent_state"]["invalid_retries"]) == 1


def test_retries_run_out_and_the_last_invalid_answer_is_scored():
    task, _ = _setup(retries=2)
    end = score_models._play((task.id, [BAD, BAD, BAD], "t"))
    assert end["done"] and not end["record"]["correct"] and not end["record"]["valid_dsl"]
    assert len(end["record"]["agent_state"]["invalid_retries"]) == 2


def test_without_retries_invalid_answer_is_scored_at_once():
    task, _ = _setup(retries=0)
    end = score_models._play((task.id, [BAD], "t"))
    assert end["done"] and not end["record"]["valid_dsl"]


def test_all_examples_prompt_is_longer():
    task, _ = _setup(retries=0)
    short = score_models._play((task.id, [], "t"))["prompt"]
    _setup(retries=0, examples="all")
    full = score_models._play((task.id, [], "t"))["prompt"]
    assert len(full) > len(short)
    score_models._init_worker([], "default", 0)


def test_first_answers_scores_retried_episodes_invalid(tmp_path):
    import b2_vllm_table
    src, dst = tmp_path / "x+ex+r2", tmp_path / "x+ex"
    src.mkdir()
    recs = [{"task_id": "a", "correct": True, "valid_dsl": True, "reward": 1.0, "agent_state": {"invalid_retries": [{}]}},
            {"task_id": "b", "correct": True, "valid_dsl": True, "reward": 1.0, "agent_state": {}}]
    (src / "m.f_v0.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs))
    b2_vllm_table.first_answers(src, dst)
    out = [json.loads(line) for line in (dst / "m.f_v0.jsonl").read_text().splitlines()]
    assert (out[0]["correct"], out[0]["valid_dsl"]) == (False, False)
    assert out[1] == recs[1]
