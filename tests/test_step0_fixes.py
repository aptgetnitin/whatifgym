"""The Dec 27 fixes: failed calls are invalid (not empty scenarios), a reused objective keeps its direction, blank
cells cannot be scaled, later turns replay, unchecked answers are not passed, relaxations are mutated."""
from __future__ import annotations

import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

import mutation_test as mt  # noqa: E402
import run_baseline as rb  # noqa: E402
import summarise_results  # noqa: E402
from training.grpo_multiturn import save_episodes  # noqa: E402
from training.strict_score import strict_ok  # noqa: E402
from whatifgym import get_model  # noqa: E402
from whatifgym.dsl import validate_scenario  # noqa: E402
from whatifgym.dsl.apply import constraint_families  # noqa: E402
from whatifgym.tasks import load_tasks  # noqa: E402

CLEAR = load_tasks(ROOT / "tasks" / "factory_planning" / "data_change_v0.jsonl")[0]
VAGUE = load_tasks(ROOT / "tasks" / "factory_planning" / "under_specified_v0.jsonl")[0]


def _errors(model, scenario, data=None):
    return validate_scenario({"version": "0.1", **scenario}, model, data or model.load_data(), raise_on_error=False)


def test_failed_calls_score_zero_are_invalid_and_are_retried(tmp_path):
    (tmp_path / f"{CLEAR.id}.json").write_text("")                            # an empty reply (gpt-oss, 197 times)
    [rec] = rb.run([CLEAR], rb.make_answers_agent(str(tmp_path), "x"))
    assert (rec["reward"], rec["valid_dsl"], rec["correct"]) == (0.0, False, False)
    assert rb.call_failed(rec["agent_state"]) and "unparseable model outputs: 1" in rb.summarise([rec])
    (tmp_path / f"{CLEAR.id}.turn2.json").write_text(json.dumps(CLEAR.scenario))   # what the retry got
    [fixed] = rb.run([CLEAR], rb.make_answers_agent(str(tmp_path), "x"), retry_invalid=1)
    assert fixed["correct"] and not rb.call_failed(fixed["agent_state"])
    assert fixed["agent_state"]["invalid_retries"][0]["answer"] == "(no reply)"


def test_replay_reads_the_later_turns(tmp_path):
    (tmp_path / f"{VAGUE.id}.json").write_text('{"ask": "Which product, and by how much?"}')
    (tmp_path / f"{VAGUE.id}.turn2.json").write_text(json.dumps(VAGUE.scenario))
    [rec] = rb.run([VAGUE], rb.make_answers_agent(str(tmp_path), "x"))
    assert rec["asked"] and rec["correct"]


def test_failure_table_counts_an_empty_reply_once(tmp_path):
    (tmp_path / f"{CLEAR.id}.json").write_text("")
    [rec] = rb.run([CLEAR], rb.make_answers_agent(str(tmp_path), "m"))
    out = tmp_path / "factory_planning.data_change_v0.jsonl"
    out.write_text(json.dumps(rec) + "\n")
    table = summarise_results.build_tables(summarise_results.load_records([out]))
    assert "| `m` | 0 | 0 | 1 | 0 | 0 | 0 |" in table      # unparseable, not also invalid DSL or wrong


def test_the_reused_objective_keeps_the_models_direction():
    m = get_model("factory_planning")   # maximises profit
    assert not _errors(m, {"objective": [{"sense": "max", "measure": "original"}]})
    [err] = _errors(m, {"objective": [{"sense": "min", "measure": "original"}]})
    assert err["path"] == "/objective/0/sense" and "max" in err["message"]


def test_scaling_only_blank_cells_is_rejected():
    m = get_model("factory_planning")
    data = m.load_data()
    row = data["max_sales"][0]
    where = {k: row[k] for k in ("month", "product")}
    row["max_sales"] = None
    change = {"table": "max_sales", "column": "max_sales", "where": where}
    [err] = _errors(m, {"data_changes": [{"op": "scale", "factor": 2.0, **change}]}, data)
    assert "blank" in err["message"]
    assert not _errors(m, {"data_changes": [{"op": "set", "value": 5, **change}]}, data)
    assert not _errors(m, {"data_changes": [{"op": "scale", "factor": 2.0, "table": "max_sales", "column": "max_sales"}]}, data)


def test_strict_ok_has_three_answers():
    assert strict_ok(["match", "timeout"]) is True
    assert strict_ok(["match", "mismatch"]) is False and strict_ok(["error"]) is False
    assert strict_ok(["timeout", "gold_error"]) is None and strict_ok([]) is None


def test_relaxations_get_entity_mutants():
    m = get_model("factory_planning")
    fams, sets = sorted(constraint_families(m)), m.index_sets(m.load_data())
    fam, dims = next((f, d) for f, d in constraint_families(m).items() if d and d[0] in sets)
    scoped = {"version": "0.1", "relax": [{"constraint": fam, "scope": {dims[0]: sets[dims[0]][0]}}]}
    moved = mt.entity(scoped, {}, sets, fams, random.Random(0))[0]["relax"][0]
    assert moved["constraint"] == fam and moved["scope"] != scoped["relax"][0]["scope"]
    moved = mt.entity({"version": "0.1", "relax": [{"constraint": fam}]}, {}, sets, fams, random.Random(0))[0]["relax"][0]
    assert moved["constraint"] != fam


def test_two_turn_answers_are_saved(tmp_path):
    f = tmp_path / "a.jsonl"
    save_episodes(f, {"eval": "after/twins"}, [{"task_id": "t", "kind": "twin", "question": ""}],
                  [{"reward": 0.9, "correct": True, "valid": True, "asked": True, "done": True, "text": "q", "question": "Q?", "text2": "s"}])
    [row] = [json.loads(line) for line in f.read_text().splitlines()]
    assert (row["eval"], row["text"], row["text2"], row["row_question"]) == ("after/twins", "q", "s", None)


def test_anthropic_agent_records_a_failed_request_and_a_cut_off_reply(monkeypatch):
    """Runs without the package: a stand-in module with the error classes the agent names."""
    import types
    names = ("RateLimitError", "APIConnectionError", "InternalServerError", "BadRequestError")
    fake = types.ModuleType("anthropic")
    for n in names:
        setattr(fake, n, type(n, (Exception,), {}))
    reply = types.SimpleNamespace(content=[types.SimpleNamespace(type="text", text='{"version": ')], stop_reason="max_tokens",
                                  usage=types.SimpleNamespace(input_tokens=1, output_tokens=2))
    answers = [fake.BadRequestError("too long"), reply]

    def create(**kw):
        assert "temperature" not in kw
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    fake.Anthropic = lambda: types.SimpleNamespace(messages=types.SimpleNamespace(create=create))
    monkeypatch.setitem(sys.modules, "anthropic", fake)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    agent = rb.make_anthropic_agent("claude-x")
    [bad] = rb.run([CLEAR], agent)
    [cut] = rb.run([CLEAR], agent)
    assert bad["agent_state"]["request_error"] == "too long" and not bad["valid_dsl"]
    assert cut["agent_state"]["cut_off"] and rb.call_failed(cut["agent_state"]) and cut["reward"] == 0.0
