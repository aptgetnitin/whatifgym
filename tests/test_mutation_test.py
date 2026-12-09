"""Mutation test (scripts/mutation_test.py): the four mutant kinds of the paper, deterministic per task."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from mutation_test import _score_task, mutants, sample_tasks  # noqa: E402
from whatifgym import get_model  # noqa: E402
from whatifgym.oracle import solve_scenario  # noqa: E402
from whatifgym.tasks import Task  # noqa: E402

M = get_model("factory_planning")
DATA = M.load_data()


def _task(**parts) -> Task:
    scenario = {"version": "0.1", "base_model": "factory_planning", **parts}
    return Task(id="t-1", family="data_change", model="factory_planning", question="?", scenario=scenario,
                reference=solve_scenario(M, scenario).to_dict(), kpi_keys=M.SCORING_KPIS)


SCALE = {"op": "scale", "table": "max_sales", "column": "max_sales", "where": {"month": "Jan", "product": "Prod1"},
         "factor": 1.3}
CAP = {"measure": "sell", "scope": {}, "sense": "<=", "value": 1e7, "name": "cap"}


def test_each_kind_of_mutant_is_made_deterministically():
    task = _task(data_changes=[SCALE], rules=[CAP])
    ms = mutants(task, DATA, M.index_sets(DATA))
    assert ms == mutants(task, DATA, M.index_sets(DATA))
    kinds = {m["type"]: m for m in ms}
    assert set(kinds) == {"magnitude+10", "magnitude-10", "direction", "entity", "drop_part"}
    moved = kinds["entity"]["scenario"]
    assert moved != task.scenario and (moved["data_changes"][0]["where"] != SCALE["where"]
                                       or moved["rules"][0]["scope"] != CAP["scope"])
    flipped = kinds["direction"]["scenario"]
    assert flipped["data_changes"][0].get("factor") == 0.7 or flipped["rules"][0]["sense"] == ">="
    assert sum(len(kinds["drop_part"]["scenario"].get(k, [])) for k in ("data_changes", "rules")) == 1


def test_single_part_gold_has_no_drop_mutant_and_a_loose_cap_mutant_is_accepted():
    task = _task(rules=[CAP])
    recs = _score_task(task.to_dict())
    kinds = {r["type"]: r for r in recs}
    assert "drop_part" not in kinds and "entity" not in kinds      # empty scope: nothing to move
    assert kinds["magnitude+10"]["valid"] and kinds["magnitude+10"]["accepted"]   # 1.1e7 still never binds
    assert kinds["direction"]["valid"] and not kinds["direction"]["accepted"]     # sell >= 1e7 is infeasible


def test_sample_takes_the_same_share_from_every_feasible_family():
    tasks = sample_tasks(18)
    fams = {t.family for t in tasks}
    assert len(tasks) == 18 and "infeasible_request" not in fams
    assert all(t.reference["status"] == "optimal" for t in tasks) and len(fams) == 9
    assert [t.id for t in tasks] == [t.id for t in sample_tasks(18)]
