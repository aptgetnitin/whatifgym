# whatifgym

**Start here:** run `./setup.sh` (about 5 minutes). It installs the solvers, runs the tests and checks every model.

whatifgym is a clean-room benchmark and reinforcement-learning environment for **LLM what-if agents over optimization models**. A planner asks a question such as *"what if demand for Prod5 drops 20 % in May?"*. The agent translates the question into a formal scenario. A solver, not the agent, solves the model again. The agent gets a reward only when the new result matches a hidden reference.

> **State on Nov 1, 2026**
>
> | Item | Now |
> |---|---|
> | Base models | 25 of 30, verified on HiGHS, SCIP and CBC |
> | Task families | 10 of 10 |
> | Tasks (current set) | 3,722 template tasks + 914 verified paraphrases (2 for each of the 457 fully specified test tasks), in 386 files; shared outcomes removed (`_v1`, section 11) |
> | Tests | 774 pass, 7 slow tests skipped |
> | Untrained LLMs (current set, Nov 12) | Qwen3 4B 25.3 %, 8B 59.1 %, 14B 72.2 %, gpt-oss 20B 89.4 % (section 11) |
> | Training result | GRPO on the training base (Qwen3-4B-Instruct-2507, 4-bit; not the Ollama Qwen3 4B of the baseline table), one GPU. Three base models held out, 80 steps: 55.7 % → 67.0 % on the held-out models (+11.3 points, 3 seeds). 14 base models held out, 160 steps: 52.8 % → 67.9 % (+15.1 points, 3 seeds; section 11) |

---

## Contents

1. [Quick start](#1-quick-start)
2. [How it works](#2-how-it-works)
3. [Clean-room rule](#3-clean-room-rule)
4. [Glossary](#4-glossary)
5. [Repository layout](#5-repository-layout)
6. [Base models](#6-base-models)
7. [The scenario DSL](#7-the-scenario-dsl)
8. [Oracle and scoring](#8-oracle-and-scoring)
9. [The environment](#9-the-environment)
10. [Task families and task files](#10-task-families-and-task-files)
11. [Results so far](#11-results-so-far)
12. [Run everything](#12-run-everything)
13. [Extend: new model, family or template](#13-extend-new-model-family-or-template)
14. [Conventions and known problems](#14-conventions-and-known-problems)
15. [Status and roadmap](#15-status-and-roadmap)
16. [Licence](#16-licence)

---

## 1. Quick start

Total time: about 10 minutes.

1. Get the code (1 minute):
   ```bash
   git clone https://github.com/aptgetnitin/whatifgym && cd whatifgym
   ```
2. Set up and check (about 5 minutes): `./setup.sh`, then `source .venv/bin/activate`.
3. Run the tests (about 30 minutes): `python -m pytest -q`. Expect `819 passed, 7 skipped`.
4. Score the trivial agents on one file (10 seconds):
   ```bash
   python scripts/run_baseline.py --tasks tasks/mining/new_limit_v0.jsonl --agent oracle   # mean reward 1.100
   ```
5. On Apple Silicon, install a native CBC (1 minute): `brew install cbc`. PuLP's own CBC binary is Intel-only.

---

## 2. How it works

The agent never solves anything. Its only job is to turn words into a scenario that a solver can check.

```mermaid
flowchart LR
    BM["Base model<br/>CSV tables + build()"] --> T["Family template<br/>picks an edit"]
    T --> G["Hidden gold scenario"]
    T --> Q["Question in words"]
    G --> O1["Oracle solves"] --> REF["Reference result<br/>status, objective, KPIs"]
    Q --> A["Agent"]
    A -- "scenario JSON" --> O2["Oracle solves"] --> C{"Same result<br/>within 1e-3?"}
    REF --> C
    C -- yes --> R1["Reward 1.0 + 0.1"]
    C -- no --> R0["Reward 0 (+0.1 if valid)"]
    A -- "ask" --> P["Simulated planner<br/>answers"] --> A
```

One episode, turn by turn:

```mermaid
sequenceDiagram
    participant E as Environment
    participant A as Agent
    participant P as Planner (simulated)
    participant S as Solver (HiGHS)
    E->>A: description, schema, keys, DSL, 2 examples, question
    alt question is vague
        A->>E: {"ask": "..."}
        E->>P: forward the question
        P-->>A: answer from the hidden spec
    end
    A->>E: scenario JSON
    E->>E: validate (schema, then model semantics)
    E->>S: apply the scenario, solve again
    S-->>E: status, objective, KPIs
    E-->>A: reward and score breakdown
```

The agent sees **structure, not numbers**: table keys, never table values. Thus it cannot read the answer off the data.

---

## 3. Clean-room rule

- Every model comes from a **public, permissively licensed repository** (Apache-2.0 or MIT). Two of them pass on third-party data whose original terms we have not checked: `fantasy_basketball` (Kaggle) and `airline_planning` (ROADEF 2009); see `ATTRIBUTION.md`.
- Every model is **rebuilt from scratch** here.
- No employer or client code, data, scenarios or names are used, now or later.
- Each model records its source, licence and reference optimum in `whatifgym/models/<name>/reference.json`.
- `ATTRIBUTION.md` lists every source with its notice. `docs/base_models.md` lists the 30-model shortlist.

---

## 4. Glossary

Each term has one meaning in this repository.

| Term | Meaning |
|---|---|
| **base model** | A `BaseModel` class in `whatifgym/models/<name>/model.py`, with `data/*.csv`, `schema.json`, `description.md` and `reference.json`. `build(data)` rebuilds the PuLP problem from the data every time. Thus a scenario is a **data edit, not a code edit**. |
| **data** | `model.load_data()`: one list of row dicts per CSV table, plus `data["params"]` (scalar parameters). This is the entire editable surface. |
| **schema** | `schema.json`: keys, column types, units, labels, parameters, measures and constraint families. Labels make the generic questions. `"editable": false` marks a structural column. `"min"`/`"max"` bound a parameter. |
| **measure** | A named family of decision variables with dimensions, for example `make[month, product]`. The DSL refers to measures, never to raw solver variables. |
| **constraint family** | A named group of constraints in the schema, for example `capacity[month, machine]`. The `relax` part of the DSL removes members of a family. |
| **KPI** | A business number from `kpis(prob, data)`. `SCORING_KPIS` lists the KPIs that are unique at the optimum; only those are scored. |
| **scenario** | One JSON object in the DSL: `data_changes`, `rules`, `objective`, `fixed_decisions`, `relax`, `logic`, or a lone `ask`. |
| **oracle** | `solve_scenario()`: validate, apply, build, solve. It makes the references and scores the agents. |
| **task** | One question with its hidden scenario, reference, split and optional `clarification`. One JSON line in `tasks/<model>/<family>_v0.jsonl`. |
| **family** | A kind of what-if: a `TaskFamily` subclass in `whatifgym/families/`. |
| **template** | One question pattern in a family: `(rng, ctx) -> (question, scenario, slots, difficulty)` or `None`. |
| **split** | `train` / `dev` / `test` (70/15/15), from a hash of the task id. A task never changes split. |
| **trivial agent** | A fixed agent that checks the reward scale or probes for leaks (section 11). |
| **conflict** | For an infeasible result: the irreducible set of base-model constraints the scenario clashes with. The scorer compares it. |
| **history** | For a chained task: earlier questions with the scenarios already applied. The answer must be the complete scenario. |

---

## 5. Repository layout

```
whatifgym/                      the package
  base.py                       BaseModel contract, Measure, CSV loading, solve()
  solvers.py                    PuLP solvers (highs | scip | cbc), CP-SAT helpers, native-CBC detection
  registry.py                   list_models(), get_model(name)
  models/<name>/                one folder per base model (section 6)
  dsl/
    schema.json, SPEC.md        the DSL grammar and its meaning
    validate.py                 syntax, then semantics against the model
    apply.py                    apply data changes, relax, rules, fixed decisions, logic; run objective stages
    examples/01..12.json        worked examples (two go into every observation)
  oracle.py, scoring.py         solve_scenario(); compare_results() and the reward
  env.py                        WhatIfEnv: reset()/step(), ask handling, 3 turns
  tasks.py                      Task, JSONL I/O, deterministic splits, current_task_files()
  families/                     base.py (generator and filters) + one file per family (10)
scripts/
  make_tasks.py                 generate task files
  paraphrase_tasks.py           natural-language rewrites with a round-trip check
  run_baseline.py               run one agent on one task file
  run_trivial_baselines.py      the five trivial agents on every file
  run_local_baselines.py        Ollama LLMs on every file, resumable
  summarise_results.py          comparison tables
  verify_models.py              every model x every solver vs reference.json
training/
  grpo_pilot.py                 GRPO on one GPU (Unsloth + TRL + vLLM), scored before and after training
  check_gpu.py                  is this GPU and software ready?
  README.md, RUNPOD.md          laptop setup; the Runpod log of every run, command and result
tasks/<model>/*.jsonl           generated tasks (_v0; _v1 replaces a _v0 file); _nl = paraphrases
tasks/frozen.txt                files that published results cite (never overwritten)
tasks/superseded.txt            files left out of the current set (shared outcomes); kept on disk
results/                        trivial_baselines_v1.md (current set), trivial_baselines.md (_v0),
                                baselines/ (frontier and local LLM runs, on _v0)
tests/                          pytest, 774 tests
docs/                           base_models.md (shortlist), PORTING_GUIDE.md
```

---

## 6. Base models

Twenty-five public models are ported. Each one gives the published optimum on HiGHS, SCIP and CBC (`scripts/verify_models.py`). For the ten newest, the original notebook or script was run again (Gurobi 13, or OR-Tools CP-SAT) to record the reference.

| model | origin (data values only) | type | vars / cons / int | sense | reference optimum | measures |
|---|---|---|---|---|---|---|
| `factory_planning` | Gurobi examples, Factory Planning I | LP | 126 / 79 / 0 | max | 93 715.18 | make, store, sell |
| `factory_planning_2` | Gurobi, Factory Planning II | MILP | 156 / 84 / 30 | max | 108 855 | make, store, sell, repair |
| `food_manufacture` | Gurobi, Food Manufacture I | LP | 96 / 70 / 0 | max | 107 842.59 | buy, consume, store, produce |
| `mining` | Gurobi, Mining | MILP | 65 / 71 / 40 | max | 146 861 974.36 | extract, operate, open, blend |
| `manpower_planning` | Gurobi, Manpower Planning | LP | 72 / 30 / 0 | min | 841.80 | recruit, retrain, downgrade, redundant, … |
| `power_generation_hydro` | Gurobi, Electrical Power Generation 2 | MILP | 75 / 85 / 50 | min | 1 000 630 | ngen, output, nstart, hydro_on, … |
| `car_rental` | Gurobi, Car Rental 1 | LP | 289 / 97 / 0 | max | 121 160.21 | fleet_size, rentals, repairs, … |
| `car_rental_2` | Gurobi, Car Rental 2 | MILP | 294 / 118 / 5 | max | 132 341.47 | car_rental's + expand |
| `farm_planning` | Gurobi, Farm Planning | LP | 131 / 116 / 0 | max | 121 719.17 | herd, grow_grain, raise_heifers, … |
| `battery_scheduling` | Gurobi, Battery Scheduling | LP | 72 / 25 / 0 | max | 1.56625 | charge, discharge, soc |
| `food_supply` | Gurobi, Food Supply (WFP) | LP | 1 397 / 437 / 0 | min | 400 812 394.00 | ration, purchase, flow |
| `multiple_knapsack` | OR-Tools samples | IP | 75 / 20 / 75 | max | 395 | x |
| `bin_packing` | OR-Tools samples | IP | 132 / 22 / 132 | min | 4 | x, y |
| `wedding_seating` | PuLP case study (set partitioning) | IP | 3 213 / 18 / 3 213 | min | 12 | x |
| `economic_planning` | Gurobi, Economic Planning (Williams, example 9) | LP | 51 / 33 / 0 | max | 1 902.22 | production, stock, extra_capacity |
| `fantasy_basketball` | Gurobi, Fantasy basketball line-up under a salary cap | IP | 96 / 97 / 96 | max | 171.92 | pick |
| `assignment_with_constraints` | OR-Tools example (CP-SAT, ported as a 0-1 IP) | IP | 99 / 57 / 99 | min | 239 | assign, works, team |
| `covid19_facility_location` | Gurobi, COVID-19 healthcare facility capacity | MILP | 225 / 32 / 9 | min | 1 521 653.42 | assign, build, extra_beds |
| `railway_dispatching` | Gurobi, Railway dispatching after a delay | MILP | 218 / 367 / 180 | min | 47 | entry_time, finish_time, goes_first, meet |
| `optimize_power_schedule` | Gurobi, Power generation schedule (unit commitment) | MILP | 960 / 1 722 / 720 | min | 4 495 153.46 | output, on, start, stop |
| `technician_routing_scheduling` | Gurobi, Technician routing and scheduling (scenario Sce3) | MILP | 660 / 217 / 630 | min | 12 410 | assign, use, route, start_time, … |
| `drone_network` | Gurobi, Drone network for cardiac-arrest response | MILP | 966 / 1 987 / 483 | min | 37.32 | open, assign, queue_load, linked_load |
| `airline_planning` | Gurobi, Airline planning after a disruption | IP | 1 930 / 536 / 1 930 | min | 561 087 | operate, connect |
| `jobshop_ft06` | OR-Tools example (CP-SAT, ported as a big-M MILP) | MILP | 163 / 252 / 90 | min | 55 | start, end, makespan, goes_first |
| `single_machine_scheduling` | OR-Tools example (CP-SAT, ported as a strengthened MILP) | MILP | 601 / 980 / 345 | min | 112 605 | follows, runs_before, start_time, end_time |

Every model obeys one contract (`whatifgym/base.py`):

```python
class FactoryPlanning(BaseModel):
    MEASURE_DIMS = {"make": ("month", "product"), ...}  # decision measures and their dimensions
    SCORING_KPIS = ["profit", "holding_cost", "sales_contribution"]   # unique at the optimum
    def build(self, data) -> pulp.LpProblem             # rebuild from data; name constraints family_i_j
    def kpis(self, prob, data) -> dict
    def measures(self, prob) -> dict[str, Measure]
```

---

## 7. The scenario DSL

A scenario is the only thing an agent produces. Spec: `whatifgym/dsl/SPEC.md`. Grammar: `whatifgym/dsl/schema.json` (version `0.1`).

```mermaid
flowchart TB
    S["Scenario (one JSON object)"]
    S --> D["data_changes<br/>scale · shift · set · add · remove<br/>set_param · scale_param · shift_param"]
    S --> R["rules<br/>sum of a measure ≤ ≥ = a value<br/>or factor × another sum"]
    S --> O["objective<br/>up to 3 lexicographic stages"]
    S --> F["fixed_decisions<br/>pin a measure in a scope"]
    S --> X["relax<br/>remove a constraint family<br/>in full or over a scope"]
    S --> L["logic<br/>at least k of n conditions hold"]
    S -.->|"or, alone"| K["ask<br/>one clarifying question"]
```

| Part | Example |
|---|---|
| `data_changes` | `{"op": "scale", "table": "max_sales", "column": "max_sales", "where": {"product": "Prod5", "month": ["May", "Jun"]}, "factor": 0.8}` |
| `rules` | `{"measure": "make", "scope": {"product": "Prod1"}, "sense": "<=", "value": 1000}` |
| `objective` | `[{"sense": "max", "measure": "original"}, {"sense": "min", "measure": "store"}]` |
| `fixed_decisions` | `{"measure": "make", "scope": {"month": "Jan", "product": "Prod3"}, "value": 100}` |
| `relax` | `{"constraint": "capacity", "scope": {"month": "Mar"}}` |
| `logic` | `{"at_least": 1, "of": [{"measure": "make", "scope": {"product": "Prod1"}, "sense": "<=", "value": 0}, {"measure": "make", "scope": {"product": "Prod1"}, "sense": ">=", "value": 300}]}` |
| `ask` | `{"version": "0.1", "ask": "Which product do you mean?"}` |

How `logic` covers what planners say:

| Planner says | `logic` |
|---|---|
| A or B | at least 1 of [A, B] |
| never both A and B | at least 1 of [not A, not B] |
| none, or at least q | at least 1 of [sum ≤ 0, sum ≥ q] |
| if A then B | at least 1 of [not A, B] |
| at most k of n | at least n − k of [x_i ≤ 0] |

The oracle adds one binary per condition. Its big-M is the exact range of the condition over the LP relaxation, so no feasible plan is cut off. A test on four models proves that each logical rule gives the best of the plain-rule branches it allows.

Validation has two stages, so every error is actionable:

```mermaid
flowchart LR
    IN["Scenario"] --> SY{"Stage 1<br/>JSON Schema"}
    SY -- "shape error" --> E["Error list<br/>{path, message}"]
    SY -- ok --> SE{"Stage 2<br/>semantics vs the model"}
    SE -- "unknown table, column, key,<br/>measure, constraint family;<br/>text for a number; ..." --> E
    SE -- ok --> OK["Valid: the oracle applies it"]
```

`whatifgym/dsl/examples/` holds 12 valid examples. `tests/dsl_bad/` holds 26 planted bad ones; the schema must reject all of them.

---

## 8. Oracle and scoring

The scorer compares **results, never text**. Thus `scale` by 0.8 and `set` to the same numbers get the same score.

```mermaid
flowchart TD
    A["Agent action"] --> Q{"Did the task<br/>need a question?"}
    Q -- "yes, and the agent<br/>did not ask" --> Z["0"]
    Q -- "no, but the agent asked" --> P["−0.2 penalty, then continue"]
    Q -- "route correct" --> V{"Valid DSL?"}
    P --> V
    V -- no --> Z2["0"]
    V -- yes --> M{"Status, objective and<br/>scoring KPIs match<br/>within relative 1e-3?"}
    M -- yes --> R["1.0 + 0.1 = 1.1<br/>(0.9 after a needless question)"]
    M -- no --> W["0 + 0.1 = 0.1"]
```

- `solve_scenario()` returns a `ScenarioResult`: status, objective, stage values, KPIs, sizes, timings and a scenario hash.
- Status values: `optimal`, `infeasible`, `unbounded`, `not_solved`, `time_limit`, `error`, `invalid`, `ask`.
- If the solve step fails on a scenario that passed validation, the episode scores as invalid. It does not stop the run.
- **Infeasible results carry a `conflict`.** A deletion filter finds the base-model constraints the scenario clashes with: first whole families, then single constraints, in sorted order. The result is deterministic, and HiGHS computes it for every solver.
- **For an infeasible reference, the conflict must match too.** Thus an unrelated impossible scenario scores 0.1, not 1.1.

---

## 9. The environment

`WhatIfEnv(tasks)` has `reset(task) -> obs` and `step(action) -> (obs, reward, done, info)`.

| Observation contains | Observation never contains |
|---|---|
| description, full schema, constraint families | table values |
| key values of every dimension, which rows exist | the gold scenario |
| measures and their dimensions | the reference result |
| DSL schema and 2 worked examples | |
| history of applied scenarios (chained tasks only) | |
| question, dialogue so far, turns left | |

Actions:

1. `{"type": "ask", "text": "..."}`: the simulated planner answers from the hidden spec, or says the question is clear.
2. `{"type": "scenario", "scenario": {...}}`: ends the episode; the oracle solves and the scorer compares.
3. A bare DSL object also works. **An ask-only object counts as a question, in any wrapper** (fix of Oct 6, see section 11).

An episode lasts at most 3 turns. `info` carries the full score breakdown and any validation errors.

Two options, both off by default (the published numbers use the defaults):

| Option | Default | Alternative |
|---|---|---|
| `WhatIfEnv(..., ask_policy=)` | `"required"`: a needed question not asked scores 0; a needless one costs 0.2 | `"cost"`: asking costs 0.05, once per episode; an answer without a question is scored on its result |
| `WhatIfEnv(..., question_sensitive=)` | `False`: the planner returns the stored precise statement to any question | `True`: the planner reveals only what the question asks for (which row, how much, or both), by cue words; a vague question gets a request to be specific |

---

## 10. Task families and task files

### How a family is built

Building a family has three steps. Only step 2 is automatic.

```mermaid
flowchart LR
    W["1. Write the family<br/>(Claude coding agent,<br/>reviewed by the author)<br/>templates in Python"] --> G["2. Generate<br/>(automatic)<br/>make_tasks.py + filters"]
    G --> C["3. Check<br/>(automatic)<br/>trivial agents, probes, tests"]
    C -- "a probe scores high,<br/>or a test fails" --> W
```

1. **Write.** A template is a Python function. It reads the base plan and draws one question with its gold scenario, so that a new limit binds and the question is not a no-op. A Claude coding agent wrote every family in this repository; the author selected and reviewed them. No LLM runs during generation: the templates are deterministic code, so one seed always gives the same tasks.
2. **Generate.** `make_tasks.py` calls the templates many times. Every candidate goes through the filters below.
3. **Check.** The trivial agents must score exactly on every new file, the probes must stay low, and the tests must pass.

### Step 2: the filters

Each candidate must pass every filter, in this order. A failed candidate is dropped and counted.

```mermaid
flowchart LR
    T["Template draws<br/>a candidate"] --> H{"Seen before?"}
    H -- yes --> X["drop: duplicate<br/>(no solve)"]
    H -- no --> V{"Valid?"}
    V -- no --> BUG["stop: template bug"]
    V -- yes --> S{"Solves to the<br/>family's status?"}
    S -- no --> X2["drop"]
    S -- yes --> E{"Result differs<br/>from the base plan?"}
    E -- no --> X3["drop: no effect"]
    E -- yes --> C{"Same result on<br/>HiGHS, SCIP, CBC?"}
    C -- no --> X4["drop: solver disagreement"]
    C -- yes --> D{"Outcome new?"}
    D -- no --> X5["drop: shared outcome"]
    D -- yes --> F{"Family check"}
    F -- no --> X6["drop: family filter"]
    F -- yes --> K["keep: write the task"]
```

How each family adjusts the filters:

| Family | Status it needs | Extra family check |
|---|---|---|
| first five, `under_specified` | optimal | (`objective_change`: the plan must move) |
| `relax_remove` | optimal | a two-part task: each part changes the result |
| `logical_rule` | optimal | none; templates pick conditions the base plan violates |
| `infeasible_request` | **infeasible** | the conflict is not empty |
| `chained_scenario` | optimal | (inside the template) the history matters: see the family's rules below |

"Outcome new" and "all three solvers" apply to every family except `under_specified`. The five older families got them in the `_v1` files (section 11); their `_v0` files were made without them.

### The ten families

| Family | Real question from the benchmark | DSL part | Status |
|---|---|---|---|
| `data_change` | "No borers are down in March after all. How much is that worth?" | `data_changes` | built |
| `new_limit` | "What if the total number of mine-years kept open may not exceed 10?" | `rules` | built |
| `relative_rule` | "Suppose at most 5% of the total units sold may go to month Mar." | `rules` + `relative_to` | built |
| `objective_change` | "Among all plans that keep profit at its maximum, pick the one with the least oil in storage." | `objective` | built |
| `fixed_decision` | "Saturday, depot Manchester gets 6 cars repaired, no more and no less. Re-plan everything else." | `fixed_decisions` | built |
| `relax_remove` | "Suppose the machine-hours limit is lifted for machine type borer only." | `relax` | built Oct 6 |
| `logical_rule` | "The tons of ore extracted at Mine4 in Year4 must be either zero or at least 7,500,000." | `logic` | built Oct 6 |
| `under_specified` | "What if the market limit for Prod7 in June changes?" Planner: "Demand for Prod7 is 40% lower in June." | `ask`, then any | built |
| `infeasible_request` | "Commit to exactly 12,500,000 tons of ore extracted at Mine2 in Year4." (conflict: `capacity_Year4_Mine2`) | any; must be infeasible for the same reason | built Oct 7 |
| `chained_scenario` | Applied: "What if total stock may not exceed 800?" Now: "Correction: make that limit 1040, not 800." | any + `history` | built Oct 7 |

Rules that keep the families honest:

| Family | Rule |
|---|---|
| `data_change` | adds or removes rows only in *entity* tables (items, guests, mines); never edits a column marked `"editable": false` |
| `new_limit`, `relative_rule` | take values from the base plan, so the new limit binds |
| `relax_remove` | lifts only *policy* constraints (capacities, specifications, targets, caps), from a per-model list |
| `logical_rule` | picks conditions that the base plan violates, so the rule binds |
| `infeasible_request` | asks for 2 to 10 times the base plan; keeps a task only if it is infeasible with a non-empty conflict that no other task has |
| `chained_scenario` | *add*: the result differs from each change alone. *correct*: it differs from the old change and from both stacked. *replace*: it differs from both together |
| `under_specified` | reuses a precise task and hides what is needed; a guess without a question scores 0 |

### The task files

A dash means the family has nothing to say about that model.

Column names: data = `data_change`, limit = `new_limit`, relative = `relative_rule`, objective = `objective_change`, fixed = `fixed_decision`, relax = `relax_remove`, logic = `logical_rule`, infeasible = `infeasible_request`, chained = `chained_scenario`, vague = `under_specified`.

| base model | data | limit | relative | objective | fixed | relax | logic | infeasible | chained | vague | total |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `airline_planning` | 20 | 20 | 20 | 2 | 20 | – | 13 | – | 20 | 20 | 135 |
| `assignment_with_constraints` | 20 | 9 | 20 | – | 20 | 4 | 11 | – | 20 | 20 | 124 |
| `battery_scheduling` | 20 | 20† | 20 | 8† | 20 | 1 | 20 | 20 | 20 | 20 | 169 |
| `bin_packing` | 20 | 1† | 7† | – | – | – | – | – | 20 | 20 | 68 |
| `car_rental` | 20 | 20 | 20 | 13† | 20 | – | 20 | 2 | 20 | 20 | 155 |
| `car_rental_2` | 20 | 20 | 20 | 20† | 20 | 14 | 20 | 20 | 20 | 20 | 194 |
| `covid19_facility_location` | 20 | 20 | 20 | 1 | 20 | 20 | 20 | 20 | 20 | 20 | 181 |
| `drone_network` | 20 | 18 | 20 | 14 | 20 | – | 12 | 3 | 20 | 20 | 147 |
| `economic_planning` | 20 | 20 | 20 | 14 | 20 | – | 20 | 20 | 20 | 20 | 174 |
| `factory_planning` | 60 | 20 | 20 | 3 | 20 | 20 | 20 | 20 | 20 | 20 | 223 |
| `factory_planning_2` | 20 | 20 | 20 | 7† | 20 | 7 | 20 | 20 | 20 | 20 | 174 |
| `fantasy_basketball` | 20 | – | 6 | – | 20 | – | 3 | – | 20 | 20 | 89 |
| `farm_planning` | 20 | 19 | 20 | 20 | 20 | 7 | 20 | 20 | 20 | 20 | 186 |
| `food_manufacture` | 20† | 20 | 20† | 11† | 20 | 1 | 20 | 20 | 20 | 20 | 172 |
| `food_supply` | 20 | 20 | 20 | 4 | 20 | – | 20 | 20 | 20 | 20 | 164 |
| `jobshop_ft06` | 20 | 13 | 20 | 20 | 20 | – | 14 | 20 | 20 | 20 | 167 |
| `manpower_planning` | 20 | 20 | 20 | 20 | 20 | 12 | 20 | 20 | 20 | 20 | 192 |
| `mining` | 20 | 20 | 20 | 2† | 20 | 20 | 17 | 20 | 20 | 20 | 179 |
| `multiple_knapsack` | 20 | 6† | 20† | 1 | 2† | 1 | 16 | – | 20 | 20 | 106 |
| `optimize_power_schedule` | 20 | 19 | 16 | 2 | 20 | – | 19 | 20 | 20 | 20 | 156 |
| `power_generation_hydro` | 20 | 20 | 20 | 14† | 20 | – | 19 | 19 | 20 | 20 | 172 |
| `railway_dispatching` | 20 | 7 | 18 | 20 | 20 | – | 18 | 20 | 20 | 20 | 163 |
| `single_machine_scheduling` | 7 | 3 | – | 8 | 1 | – | – | 18 | 2 | 6 | 45 |
| `technician_routing_scheduling` | 20 | 20 | 20 | 13 | 20 | – | 19 | 2 | 20 | 20 | 154 |
| `wedding_seating` | 5† | – | – | – | – | 1 | – | – | 7 | 20 | 33 |
| **total** | 512 | 375 | 427 | 217 | 423 | 108 | 381 | 324 | 469 | 486 | **3722** |

† a `_v1` file: regenerated on Nov 1 with the shared-outcome filter (the `_v0` file had more tasks). The table counts the current set; the `_v0` set of 14 models had 2,290.

- Command: `python scripts/make_tasks.py --family all --model all --n 20 --seed 0`.
- The same seed gives the same file. `--force` regenerates a file. The `_v1` files: `--seed 1 --version v1`.
- `tasks/frozen.txt` lists files that published results cite. `make_tasks.py` does not overwrite them without `--force-frozen`.
- Every oracle solve during generation has a 60-second limit.

### Natural-language paraphrases (`*_nl.jsonl`)

Template questions are precise but sound like a database. A paraphrase is kept only after a round trip through the solver:

```mermaid
flowchart LR
    T["Template task"] --> P["LLM 1 rewrites<br/>the question"]
    P --> V["LLM 2 (independent)<br/>writes a scenario"]
    V --> O["Oracle solves"]
    O --> C{"Same result as<br/>the reference?"}
    C -- yes --> K["Keep, with provenance"]
    C -- no --> D["Drop"]
```

Example: *"An overall cap of 55 applies to the damaged cars transferred in total."* became *"Cap damaged-car transfers at 55 in total, all days and routes combined."* The first batch has 78 rewrites, on the test split of five models: paraphraser Claude Opus, verifier Claude Sonnet, 78 of 78 accepted. 4 of its 10 files shared outcomes and left the current set, which keeps 45. Do not report results on the paraphrases for the model that verified them.

The current paraphrases (Nov 14–15) cover the whole test split uniformly: each of the 457 fully specified test tasks (all 25 base models, 9 families) has exactly two rewrites, one short and one formal. Paraphraser Claude Fable 5.2, verifier Claude Sonnet (no access to the gold scenarios), 914 of 914 accepted; 40 deliberately wrong answers were all rejected by the same check. These rewrites keep measure and entity names exact, so they change sentence form and tone more than vocabulary. The 45 October rewrites that were still current (3 per task, 15 tasks) are now in `tasks/superseded.txt`, replaced by `*_v0_b_nl.jsonl` files; their results moved to `results/archive/local_2026-11-12_october_paraphrases/`.

---

## 11. Results so far

### Trivial agents: the reward scale is exact

The current set, 131 files, 2,239 tasks ([results/trivial_baselines_v1.md](results/trivial_baselines_v1.md); the `_v0` set: [results/trivial_baselines.md](results/trivial_baselines.md)):

| Agent | What it does | Expected | Measured |
|---|---|---|---|
| `oracle` | submits the gold scenario | 1.100 (0 on under-specified) | exact on every file |
| `noop` | submits an empty valid scenario | 0.100 (0) | exact on every file |
| `ask_then_oracle` | asks one question, then the gold scenario | 0.900 (1.100) | exact on every file |
| `random_valid` | submits a random valid scenario | near 0 correct | 0.1 % correct (`_v0`: 0.3 %) |
| `nearest_example` | copies the gold scenario of the most similar training task | low | 1.7 % correct (`_v0`: 5.8 %) |

Where `nearest_example` scores high, several questions share one scored outcome. Example: lift the weight limit on *any* knapsack, and all items fit. The four newest families filter this out. In the `_v0` files, 21 scored above 10 %: 16 template files of the older families, 4 paraphrase files, and `wedding_seating` chained. Fix (Nov 1): the 16 files are regenerated as `_v1` with the same filter (176 tasks instead of 272: the rest shared an outcome); the 4 paraphrase files are dropped. `tasks/superseded.txt` lists the 20 `_v0` files; they stay on disk because published results cite them, and the scripts leave them out (`current_task_files()`). On the current set (2,239 tasks, 131 files) `nearest_example` is **1.7 %**. One file is above 10 %: `wedding_seating/data_change_v1`, 1 of 5 tasks, which copies a vague `under_specified` question of the same model ([results/trivial_baselines_v1.md](results/trivial_baselines_v1.md)).

### Frontier models

On the 60 `factory_planning` data-change tasks: Claude Sonnet 59/60, Claude Opus 60/60, every answer valid DSL. This family is saturated for frontier models. It shows that the pipeline and the reward work.

### Untrained open LLMs (Ollama)

Complete run of Nov 12 on the current set: all 3,722 template tasks (the paraphrases are scored separately, below), 25 base models, every task the same for every LLM. After the run, 34 tasks were dropped and 82 questions reworded (second pre-audit pass); the four models re-answered those 82 on an Apple M4 Max with the same Ollama version and settings, so every score below is for the current wording. Run on one rented RTX 5090 (Ollama 0.35.1, four requests at once, thinking off); commands in [training/RUNPOD.md](training/RUNPOD.md). The October runs on the first task-set version are in `results/archive/local_2026-10/`.

| Family | Tasks | Qwen3 4B | Qwen3 8B | Qwen3 14B | gpt-oss 20B |
|---|---|---|---|---|---|
| data_change | 512 | 51 % | 82 % | 76 % | 95 % |
| new_limit | 375 | 45 % | 74 % | 91 % | 98 % |
| relative_rule | 427 | 18 % | 58 % | 81 % | 91 % |
| objective_change | 217 | 20 % | 59 % | 78 % | 91 % |
| fixed_decision | 423 | 16 % | 60 % | 90 % | 94 % |
| relax_remove | 108 | 6 % | 54 % | 86 % | 98 % |
| **logical_rule** | 381 | **16 %** | **25 %** | **31 %** | **78 %** |
| infeasible_request | 324 | 9 % | 69 % | 87 % | 93 % |
| chained_scenario | 469 | 48 % | 72 % | 78 % | 97 % |
| under_specified | 486 | 1 % | 33 % | 42 % | 68 % |
| **all 3,722 template tasks** | | **25.3 %** | **59.1 %** | **72.2 %** | **89.4 %** |
| valid scenario | | 72 % | 82 % | 87 % | 96 % |
| answers the server aborted (repeat limit) | | 23 % | 0 % | 0 % | 0 % |

**One scoreboard, six models** (Nov 15). All 3,722 template tasks, same prompt and scorer. The 4B baseline is now the Instruct build (`qwen3:4b-instruct-2507-q4_K_M`): Ollama's default `qwen3:4b` in the table above is the Thinking build run with thinking off, which repeats itself and understates a 4B model. "Base" and "Trained" are the model of the training sections (the same 4B Instruct model in 4 bits on vLLM, before and after the 160-step run), scored on a pod with `training/score_models.py`; 176 of the tasks are its training tasks.

| Family | Tasks | Qwen3 4B | Qwen3 8B | Qwen3 14B | gpt-oss 20B | Base | Trained |
|---|---|---|---|---|---|---|---|
| data_change | 512 | 67 % | 82 % | 76 % | 95 % | 68 % | 80 % |
| new_limit | 375 | 70 % | 74 % | 91 % | 98 % | 68 % | 82 % |
| relative_rule | 427 | 10 % | 58 % | 81 % | 91 % | 34 % | 71 % |
| objective_change | 217 | 46 % | 59 % | 78 % | 91 % | 46 % | 70 % |
| fixed_decision | 423 | 57 % | 60 % | 90 % | 94 % | 78 % | 86 % |
| relax_remove | 108 | 55 % | 54 % | 86 % | 98 % | 56 % | 71 % |
| logical_rule | 381 | 14 % | 25 % | 31 % | 78 % | 16 % | 22 % |
| infeasible_request | 324 | 43 % | 69 % | 87 % | 93 % | 53 % | 75 % |
| chained_scenario | 469 | 64 % | 72 % | 78 % | 97 % | 62 % | 70 % |
| under_specified | 486 | 20 % | 33 % | 42 % | 68 % | 16 % | 16 % |
| **all 3,722 template tasks** | | **44.1 %** | **59.1 %** | **72.2 %** | **89.4 %** | **49.4 %** | **63.1 %** |
| 14 held-out base models | 2,078 | 41.4 % | 60.2 % | 74.2 % | 87.9 % | 48.3 % | 61.6 % |
| 914 paraphrases | | 44.0 % | 62.6 % | 74.4 % | 92.7 % | 52.2 % | 65.1 % |
| valid scenario | | 68 % | 82 % | 87 % | 96 % | 73 % | 87 % |

- **Training lifts the 4B model to the level of the untrained 8B.** The Trained column is seed 1. Over three seeds: 62.7 % on all tasks (63.1, 62.6, 62.3; 8B: 59.1 %) and 60.9 % on the base models it never trained on (61.6, 61.0, 60.2; 8B: 60.2 %). On those held-out models no seed differs significantly from the 8B (paired exact McNemar p = 0.23, 0.51, 1.00), so "matches", not "passes". Against its own base every seed gains about 300 tasks and loses 33 to 47.
- **Seeds agree task by task:** of the 2,078 held-out template tasks, 1,203 are solved by all three seeds, 745 by none and 130 by one or two.
- **The gain holds on reworded questions** (52.2 % → 65.1, 65.8, 65.2 %) and on `drone_network`, whose prompts were too long for training (49.0 % → 57.8, 57.1, 55.8 %).
- **Not learned:** `logical_rule` (16 % → 22 %) and `under_specified` (16 %; single-turn training never rewards a useful question, and the trained model asks less often).
- **Serving matters:** the same 4B model scores 44.1 % under Ollama (Q4_K_M) and 49.4 % in 4 bits under vLLM.

**Template wording against the rewrites** (Nov 15, Apple M4 Max, same Ollama settings). Paired on the 457 fully specified test tasks: each model answers the template question and both rewrites of it (914 rewrites, section "Natural-language paraphrases").

| Model | Template | Short rewrite | Formal rewrite | Short: lost / gained (p) | Formal: lost / gained (p) |
|---|---|---|---|---|---|
| Qwen3 4B | 27.1 % | 24.5 % | 28.4 % | 53 / 41 (0.26) | 38 / 44 (0.58) |
| Qwen3 8B | 65.2 % | 60.0 % | 65.2 % | 58 / 34 (0.016) | 49 / 49 (1.00) |
| Qwen3 14B | 74.6 % | 73.5 % | 75.3 % | 30 / 25 (0.59) | 29 / 32 (0.80) |
| gpt-oss 20B | 94.1 % | 92.1 % | 93.2 % | 26 / 17 (0.22) | 22 / 18 (0.64) |

"Lost" = right on the template, wrong on the rewrite; p from the exact McNemar test. Only Qwen3 8B on the short rewrite is below 0.05, and it does not survive a correction for the 8 comparisons (threshold 0.006). Totals hide churn: 9 to 21 % of single answers flip between the template and a rewrite, in both directions. By family the largest drops are on `logical_rule` (Qwen3 8B 29 % → 17 %, gpt-oss 20B 87 % → 79 %, mean of both rewrites). These rewrites keep measure and entity names exact, so this tests sentence form and tone, not vocabulary. The 45 October rewrites and their results are in `results/archive/local_2026-11-12_october_paraphrases/`.

```mermaid
xychart-beta
    title "Accuracy on all 3,722 template tasks (%)"
    x-axis ["Qwen3 4B", "Qwen3 8B", "Qwen3 14B", "gpt-oss 20B"]
    y-axis "accuracy (%)" 0 --> 100
    bar [25.3, 59.1, 72.2, 89.4]
```

What this shows:

1. **The benchmark separates the models:** from 25 % to 89 %.
2. **`logical_rule` is the hardest family** for the three larger models. Qwen3 14B gets 31 %, gpt-oss 20B 78 %.
3. **Qwen3 4B fails most families** (6 to 9 % on relax and infeasible). Ollama ended 23 % of its answers because the model repeated itself. This is the headroom for RL.
4. **Natural wording:** rewording the question moves no model by more than 5 points (table below).
5. **Notes on the run:** `drone_network` prompts are longer than 16,384 tokens, so that model was answered with a 32,768-token window. All answers are scored with HiGHS 1.15.1 (`scripts/rescore_results.py`).

### Asking

On the 486 under-specified tasks:

| | Qwen3 4B | Qwen3 8B | Qwen3 14B | gpt-oss 20B |
|---|---|---|---|---|
| Asked first | 17 % | 47 % | 48 % | 99 % |
| Correct after asking | 4 % | 71 % | 86 % | 68 % |
| Correct overall | 1 % | 33 % | 42 % | 68 % |
| Needless questions (of 3,236 clear tasks) | 0 | 0 | 6 | 38 |

1. **The decision to ask and the answer after it are two skills.** gpt-oss asks almost always, but answers well only 68 % of the time. Qwen3 14B asks half the time, but answers well 86 % of the time.
2. **Qwen3 4B almost never benefits from asking.** It asks on 17 % of the tasks and then answers 4 % of them correctly.
3. **Asking is cheap to get right on clear tasks:** at most 38 needless questions in 3,236.

Claude, Qwen3 32B and Qwen3 8B with thinking never asked, so their earlier results do not change.

#### When does asking matter? Readings and twins (Dec 8)

`whatifgym/readings.py` re-solves up to 12 plausible precise readings of a vague request (the hidden amount, row or bound varied over a fixed grid). If every reading reaches the gold outcome, asking cannot change the answer: the task is a **twin**. Otherwise it is **ask-relevant**. `--robust` also requires the twin to hold when float inputs are jittered by up to 10 % (3 seeds).

```bash
python training/label_readings.py --robust --jobs 14     # about 30 min on 14 processes
python training/rescore_ask_policy.py                    # stored episodes under both ask policies
```

| Set | Twins | Ask-relevant |
|---|---|---|
| Current under-specified tasks (486) | 5 (all robust) | 481 |
| Extra draws with the no-effect filter off (959, seed 100) | 172 (159 robust) | 787 |

Almost every current task needs its question, because every benchmark task must change the plan. Twins come from requests whose plausible readings leave the plan unchanged; the 172 extra twins are in `training/results/readings_twins.jsonl` (load with `load_tasks`), the labels in `training/results/readings_labels.json`.

### Training: first GRPO pilot (Nov 1)

Qwen3-4B-Instruct-2507, 4-bit with a LoRA adapter (rank 32), GRPO with the environment's reward, 80 steps of 8 questions with 4 answers each, one RTX 4090 (about 80 minutes, about $1.20). Scored on the same 200 test tasks, greedy, before and after training (single-turn families, prompts up to 7,000 tokens, `_v0` set):

| | Before | After | Change |
|---|---|---|---|
| Correct | 51.5 % | **56.0 %** | +4.5 points (9 tasks) |
| Valid scenario | 73 % | 79 % | +6 |
| Biggest family gains | infeasible 59 %, data 69 % | infeasible 73 %, data 78 % | +14, +9 |

Five families gained, none lost. It is one seed on 200 tasks, so not significant alone. In 37–88 % of question groups all four answers scored the same, which gives GRPO no signal. The later runs therefore train only on tasks of medium difficulty (pass rate 0.1–0.9 over 8 samples) and keep whole base models out of training.

### Training: filtered tasks, three held-out base models, 3 seeds (Nov 1–2)

Same model and settings, 80 steps, 171 training tasks inside the pass-rate range. Power generation, manpower planning and mining are never seen in training.

| | Seed 1 | Seed 2 | Seed 3 |
|---|---|---|---|
| Held-out models (200 tasks), before → after | 55.0 % → **68.0 %** | 56.0 % → **67.0 %** | 56.0 % → **66.0 %** |
| Training models, test tasks (131), before → after | 51.9 % → 63.4 % | 52.7 % → 63.4 % | 51.1 % → 61.1 % |

Mean gain on the held-out models: **+11.3 points** (standard deviation 1.5); every seed p ≤ 1.1e-5 (exact McNemar test).

### Training: learning curve, 14 held-out base models (Nov 12)

Three seeds, 160 steps each, on the final task set (3,722 tasks). The training pool is the same 11 base models (176 tasks inside the pass-rate range, of 669). The 14 held-out base models are the 3 above plus the 11 added in November. Both test sets are scored before training, every 20 steps and after (greedy; 400 held-out tasks, 131 test tasks of the training models). The 400 are one fixed random draw from the held-out tasks whose prompt fits in 7,000 tokens; they come from 13 of the 14 held-out models, because every `drone_network` prompt is longer. **Three names, to keep the models apart.** *Ollama Qwen3 4B* is the baseline in the table of untrained LLMs: Ollama's `qwen3:4b`, which is Qwen3-4B-Thinking-2507 at Q4_K_M, run with thinking off. The *training base* is Qwen3-4B-Instruct-2507 in 4 bits (bitsandbytes), served by vLLM on the pod. The *trained model* is the training base plus the LoRA adapter from a run. Every training result compares the trained model with the training base on the same tasks; neither is comparable with the Ollama Qwen3 4B score of 25.3 %, which comes from another variant, another serving stack and another task sample.

| Step | Held-out: seed 1 | seed 2 | seed 3 | Held-out: mean correct | Held-out: mean valid | Training models, test: mean correct |
|---|---|---|---|---|---|---|
| 0 | 52.5 | 53.0 | 53.0 | 52.8 % | 71.7 % | 54.2 % |
| 20 | 56.2 | 55.2 | 53.2 | 54.9 % | 73.4 % | 56.0 % |
| 40 | 57.5 | 59.5 | 57.5 | 58.2 % | 77.8 % | 59.5 % |
| 60 | 62.0 | 62.0 | 61.0 | 61.7 % | 80.3 % | 62.3 % |
| 80 | 64.0 | 64.0 | 63.2 | 63.8 % | 81.8 % | 65.6 % |
| 100 | 65.8 | 65.5 | 65.2 | 65.5 % | 83.4 % | 66.4 % |
| 120 | 67.0 | 68.0 | 67.5 | 67.5 % | 84.5 % | 67.9 % |
| 140 | 66.5 | 68.8 | 67.0 | 67.4 % | 84.6 % | 68.4 % |
| 160 | 67.5 | 68.2 | 68.0 | **67.9 %** | 85.2 % | **68.4 %** |

1. **Held-out models: +15.1 points** on average (52.8 % → 67.9 %; per seed +15.0, +15.2, +15.0). Each seed gains 62 or 63 tasks and loses 2 or 3 (every p ≤ 1.3e-15, exact McNemar test). Training models: +14.2 points (54.2 % → 68.4 %; 19 or 20 gained, 1 lost).
2. **The three seeds end within 0.8 points of each other** (67.5, 68.2, 68.0 %). The step-0 scores differ by 0.5 points (2 tasks of 400) although the model is the same; the cause is not verified (batched 4-bit inference is the likely one).
3. **Most of the gain comes in the first 100 steps;** the curve is flat from step 120 in every seed.
4. **Relative rules gain the most** on the held-out models (about 20 % → 63 %). Logical rules stay hard (about 23 % → 25 %).

About 2.7 hours of one RTX 4090 per seed for training and the 9 evaluations (pod cost $2.81 for seed 1, $2.13 each for seeds 2 and 3, which also include the full-set scoring below). Per-task results: `training/results/run5_seed{1,2,3}_summary.json`. Setup, commands, every run and its numbers: [training/RUNPOD.md](training/RUNPOD.md).

---

## 12. Run everything

### Tests and model checks (about 3 minutes)

```bash
python -m pytest -q                       # 774 passed, 7 skipped
python scripts/verify_models.py           # every model x every solver vs reference.json
```

### Solve a scenario and step the environment (seconds)

```python
from whatifgym.oracle import solve_scenario
from whatifgym.env import WhatIfEnv
from whatifgym.tasks import load_tasks

r = solve_scenario("factory_planning", {"version": "0.1",
    "relax": [{"constraint": "capacity", "scope": {"month": "Mar"}}]})
print(r.status, r.objective)

tasks = load_tasks("tasks/mining/new_limit_v0.jsonl", split="test")
env = WhatIfEnv(tasks)
obs = env.reset(tasks[0])
obs, reward, done, info = env.step({"type": "scenario", "scenario": {"version": "0.1", "rules": [
    {"measure": "extract", "scope": {"year": "Year3"}, "sense": "<=", "value": 1950000}]}})
```

### Generate tasks

| Goal | Command | Time |
|---|---|---|
| All missing files | `python scripts/make_tasks.py --family all --model all --n 20` | 30–60 min |
| One family, one model | `python scripts/make_tasks.py --family logical_rule --model mining --n 20 --force --check-solvers` | 1–5 min |
| A frozen file (only if you mean it) | add `--force-frozen` | – |

The script prints the split counts, the template mix and why candidates were dropped.

### Run agents

| Agent | Command |
|---|---|
| All trivial agents, all files (about 15 min) | `python scripts/run_trivial_baselines.py` |
| One trivial agent | `python scripts/run_baseline.py --tasks <file> --agent oracle` (or `noop`, `nearest_example`, `random_valid`) |
| Claude through the API | `ANTHROPIC_API_KEY=... python scripts/run_baseline.py --tasks <file> --split test --agent anthropic --model claude-sonnet-5-5` |
| Answers made elsewhere | `--export-prompts DIR`, collect one reply per task, then `--agent answers --answers-dir DIR` |
| Local LLM ladder (about one night per 4 LLMs) | `caffeinate -i python scripts/run_local_baselines.py --models qwen3:4b qwen3:8b qwen3:14b gpt-oss:20b` (default: the current set) |
| GRPO training on a GPU | see [training/README.md](training/README.md) (laptop) and [training/RUNPOD.md](training/RUNPOD.md) (cloud) |

The local runner obeys these rules, because each one silently corrupted results before:

1. It sets the context window to `--num-ctx` (16,384). Ollama's default of 4,096 cuts our 4–7k-token prompts without an error.
2. JSON output mode is on. Use `--no-json-mode` to measure raw format compliance.
3. Thinking is off by default. Thinking runs get `--think-max-tokens` (8,192), because thinking tokens count against the output budget.
4. A server error on one task scores that task as wrong. It does not stop the run.
5. The run resumes: it skips every result file that exists. Stop it between files to lose no work.

Results go to `results/baselines/local/<model>/`. Raw replies go to `raw_answers/`; turns after a question go to `<task_id>.turn<k>.json`. `python scripts/summarise_results.py` builds the tables in `results/baselines/summary.md`.

---

## 13. Extend: new model, family or template

### A new base model (about half a day)

1. Port a public, permissively licensed model: numbers in `data/*.csv` and `params.csv`, the class in `model.py` (section 6).
2. Write `schema.json` with a label on every table, column, parameter, measure and constraint family. Name constraints `family_index1_index2` so `relax` can find them.
3. Record the original optimum in `reference.json`; write `description.md`.
4. Register the class in `whatifgym/registry.py`; add tests and a row in `ATTRIBUTION.md`.
5. Run `scripts/verify_models.py`, then `make_tasks.py --model <name>`. The generic templates work at once from the labels.

Full recipe: `docs/PORTING_GUIDE.md`.

### A new template (about an hour)

1. Write `(rng, ctx) -> (question, scenario, slots, difficulty) | None`.
2. Add it to the family's `specific_templates[model]` or `generic_templates`.
3. Return `None` when it does not apply. Never return an invalid scenario: generation stops on one, on purpose.
4. Name keys in the question, never values the agent cannot see.

### A new family (about a day)

1. Subclass `TaskFamily` in `whatifgym/families/`; set `name`, `description` and the templates.
2. Set `distinct_outcomes = True` and `check_all_solvers = True` for new work.
3. Add it to `FAMILIES` in `whatifgym/families/__init__.py` and to `tests/test_families.py`.

---

## 14. Conventions and known problems

### Solvers

- **Import solvers lazily.** On Linux, `highspy` and `ortools` both bundle `libhighs.so.1`; importing both in one process fails. Use PuLP solvers or CP-SAT in one process, not both.
- **PuLP is pinned to `<4`.** PuLP 4.0 changed the modelling API.
- **CBC on Apple Silicon.** PuLP's bundled CBC is Intel-only. Install `brew install cbc`; `solvers.py` uses a native `cbc` on PATH first.
- **Big-M bounds come from HiGHS.** PuLP's CBC interface fails on some changed objectives.

### Tasks and scoring

- **Compare results, never text.** Do not add text matching to the scorer.
- **Failed calls are invalid (since Dec 27).** The stored results of earlier runs count a failed call as a valid empty scenario, so their *valid* rates are too high (gpt-oss 20B: 96 % stored, 91 % corrected; untrained 4B after retries: 91 % and 87 %). Their accuracy moves by at most 0.3 points, because an objective stage that reuses the original objective in the wrong direction is now invalid too. `scripts/rescore_results.py` applies the new rules in place.
- **Anonymous copy for review:** `python scripts/make_anonymous_bundle.py out.zip` zips the last commit without names and stops if one is left.
- **Do not regenerate frozen files** silently. New generations go to new files (`--version v1`).
- **Generation is deterministic.** A candidate seen before is skipped without a solve; output does not change.
- **Score only unique KPIs.** Frequent `solver disagreement` means a listed KPI is not unique at the optimum.

### Schema and observation

- `"editable": false` keeps a column out of data changes; `"removable": false` keeps a table's rows fixed.
- `"min"`/`"max"` on a parameter bound the values that tasks may set.
- Labels are short noun phrases; questions are made from them.
- The observation shows keys, never values. Every new field must keep this.

---

## 15. Status and roadmap

```mermaid
flowchart TB
    subgraph D["Done"]
        direction LR
        D1["14 models, 3 solvers"]
        D2["DSL v0.1 + relax + logic"]
        D3["10 families, 2,239 tasks<br/>(shared outcomes removed)"]
        D4["5 trivial agents"]
        D5["4 LLMs on every task"]
        D6["GRPO, held-out base models:<br/>52.8 % → 67.9 % (3 seeds)"]
    end
    subgraph X["Next"]
        direction LR
        X1["Frontier APIs on<br/>all 10 families"]
        X4["Hand audit<br/>(200 tasks)"]
    end
    D --> X
```

| State | Item |
|---|---|
| done | 14 base models on HiGHS, SCIP and CBC; 3 also on CP-SAT; 4 also against Gurobi 13 |
| done | DSL v0.1: 12 examples, 26 planted bad scenarios, `relax` and `logic` |
| done | 10 families; current set 2,194 tasks + 45 paraphrases (`_v0`: 2,290 + 78) |
| done | Trivial agents exact on every file; probes 0.1 % and 1.7 % on the current set |
| done | Frontier baseline (Sonnet 59/60, Opus 60/60); LLM ladder on the first 399 tasks |
| done | Untrained LLMs on the current set (3,722 tasks, 25 base models, Nov 12): Qwen3 4B 25.3 %, 8B 59.1 %, 14B 72.2 %, gpt-oss 20B 89.4 % |
| next | Frontier models on all 10 families, with pinned ids: DeepSeek V4 (open weights) and Claude Fable 5.2 on a subset |
| done | Readings and twins: 5 of 486 current under-specified tasks are twins; 172 extra twins generated; `ask_policy="cost"` and a question-sensitive planner (Dec 8) |
| done | Supervised baselines (Dec 8–9, 3 seeds each): on the 2,078 held-out tasks SFT on the 176 pool tasks reaches 73.1 % (GRPO 60.9 %, base 48.3 %), SFT then GRPO 75.6 %, SFT on 669 candidates 79.0 % (1 seed), SFT with asking demonstrations 86.4 %; SFT without asking demonstrations never asks. Details in `training/RUNPOD.md` (B1) |
| done | Two-turn GRPO from SFT + asking (E3, Dec 8, 3 seeds, ask cost 0.2, question-sensitive planner): no seed learns when to ask. One seed stops asking everywhere (ask-relevant accuracy 80 → 51 %); two barely change asking, gain 8–9 points on twins and 3–4.5 on clear tasks. Details in `training/RUNPOD.md` (E3) |
| done | Asking under a question-sensitive planner, untrained 4B–20B Ollama models (E2, Dec 8): none asks only when it matters (twins vs ask-relevant ask rate 20/33 %, 36/51 %, 42/48 %, 98/99 %); questions naming one of two missing details rarely succeed, so accuracy after asking roughly halves. `results/e2/summary.md` |
| done | Cheap non-RL fixes for the untrained 4B model (B2, Dec 9, Ollama, 2,078 held-out tasks, baseline 41.4 %): two retries with the validator's errors 49.2 % (valid 66.8 → 82.9 %), all 12 prompt examples 46.0 %, both 54.3 % (+12.9 points, about GRPO's +12.6 on another stack). `results/b2/summary.md` |
| done | B2 on the training stack (Dec 9, vLLM 4-bit, 2,078 held-out tasks, 3 seeds): both fixes take the untrained model 48.3 → 59.0 % and GRPO 60.9 → 65.9 %, add nothing overall to SFT (73.1 → 73.3 %) or SFT + asking (86.4 → 86.9 %), and lift new kinds of question for every model (GRPO 36.6 → 51.5 %, SFT 38.7 → 45.8 %). `training/results/b2_vllm_table.json`, `training/RUNPOD.md` |
| done | Reproducible mutation test (`scripts/mutation_test.py`: 191 of 1,460 non-equivalent mutants accepted, 13.1 %; 15.0 % before the Dec 27 validator fix) and a stricter perturbed-data scorer (`training/strict_score.py --perturb strong`: rejects 27 % of those, rankings unchanged) |
| next | Two-turn GRPO on under-specified tasks and twins, with `ask_policy="cost"` and the question-sensitive planner |
| done | All 10 families: `infeasible_request` and `chained_scenario` built Oct 7 |
| done | Shared outcomes removed: 16 files regenerated as `_v1`, 4 paraphrase files dropped; probe 1.7 % (Nov 1) |
| done | GRPO pilot on one RTX 4090: Qwen3 4B, 51.5 % → 56.0 % on 200 test tasks, one seed (Nov 1) |
| done | GRPO with a pass-rate filter, three held-out base models and 3 seeds: 55.7 % → 67.0 % on the held-out models, +11.3 points (Nov 1–2) |
| done | GRPO learning curve, 160 steps, 14 held-out base models, 3 seeds: 52.8 % → 67.9 % on the held-out models, +15.1 points (Nov 12 and 16) |
| done | 6 more base models (economic planning, fantasy basketball, assignment, COVID-19 facilities, railway dispatching, power schedule): 20 models, 3,093 tasks (Nov 2) |
| done | 5 more base models (technician routing, drone network, airline planning, job-shop ft06, single-machine scheduling): 25 models, 3,761 tasks (Nov 2) |
| done | Hand-audit sample drawn (`audit/audit_v1.md`, 200 tasks, `scripts/make_audit_pack.py`). A first read by two reviewer agents found no wrong label, 5 ambiguous questions and 26 awkward ones; the templates were fixed, 747 questions reworded in place (`tasks/reworded_2026-11-12.txt`) and 5 tasks dropped: 3,722 tasks (Nov 12). The audit by a person is still to do. A second pass the same day dropped 34 more tasks (8 whose gold answer depends on the HiGHS release, 26 unreachable if-then thresholds; `tasks/dropped_2026-11-12.txt`) and reworded 82 questions (`tasks/reworded_2026-11-12b.txt`); the sample was redrawn. Audit page for the person's read: private claude.ai artifact. |
| next | Port 5 more models (the gate needs 25) |
| later | New families: explanation ("why") questions, goal seeking, nearest feasible alternative, scenario comparison, sensitivity and robustness |

---

## 16. Licence

Code, questions, scenarios and labels: MIT (see `LICENSE`). Ported data values are reused under their sources' licences, listed in `ATTRIBUTION.md`, with full texts in `LICENSES/`.
