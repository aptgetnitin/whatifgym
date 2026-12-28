# GRPO smoke test on Runpod

The setup that worked on Nov 1, 2026: an RTX 4090 (24 GB) on Secure Cloud at $0.89/hr, Runpod PyTorch template, host driver 595.91.07 with CUDA 13.2.

Versions that worked together: torch 2.13.0+cu132, vllm 0.32.0, unsloth 2026.10.11, trl 1.15.0, datasets 4.8.5, pulp 3.3.2.

```text
# ---- 0. Runpod console (browser, no commands) ----
# Sign up with a personal email; add $10 credit; auto-pay OFF       -> the most you can spend is $10
# Pods -> Deploy -> Secure Cloud, CUDA >= 12.8 filter, RTX 4090      -> Community Cloud had no cheap GPUs in stock
# Template: Runpod PyTorch; container disk 50 GB; volume disk 0 GB   -> no storage that bills after the pod is gone
# Deploy On-Demand (not Spot)                                         -> Spot pods can be shut down mid-run
# Connect -> Web Terminal                                             -> a shell inside the pod

# ---- 1. Keep the session alive ----
apt-get update && apt-get install -y tmux      # a terminal that survives a closed browser tab
tmux new -s pilot                              # open a session named "pilot"
# tmux attach -t pilot                         # (later) reconnect after the tab closes

# ---- 2. Get the code ----
git clone https://github.com/aptgetnitin/whatifgym && cd whatifgym   # the public repo

# ---- 3. Check the driver's CUDA version ----
nvidia-smi | head -4                           # top right, "CUDA Version: 13.2" -> uv picks the matching builds below

# ---- 4. Python environment with matching builds ----
pip install uv                                 # a fast installer that resolves all packages together
uv venv .venv-train --python 3.12              # an isolated Python 3.12 environment
source .venv-train/bin/activate                # use it in this shell
uv pip install vllm --torch-backend=auto       # "auto" reads the driver and picks the torch build for it
uv pip install unsloth trl datasets -r requirements.txt --torch-backend=auto   # training libraries + WhatIfGym's own
uv pip install vllm-bnb-plugin --torch-backend=auto   # vLLM >= 0.28 needs it for 4-bit loading (else: RuntimeError at model load)

# ---- 5. Verify ----
python training/check_gpu.py                   # expect the torch build, "matmul ok", all 6 libraries, READY
uv pip freeze > training/env-lock.txt          # exact versions, for the paper's compute report

# ---- 6. Smoke test ----
python training/grpo_pilot.py --smoke --workers 6   # 5 GRPO steps on 20 tasks; --workers = pod vCPUs - 2
cat results/training/pilot/summary.json             # the results

# ---- 7. Pilot, 50 steps (same pod: no second install) ----
# Already inside tmux? Run it there. "tmux new" inside tmux says "sessions should be nested with care".
python training/grpo_pilot.py --max-steps 50 --workers 6 --out results/training/pilot50   # --out keeps the smoke results
# Ctrl+b then d: leave it running; "tmux attach": come back
cat results/training/pilot50/summary.json

# ---- 8. Pilot with a before/after evaluation (the gate measure) ----
# The training reward cannot show learning (each step sees new questions). This run scores the same 200 test
# tasks, greedy, before and after training; 8 questions per step (--grad-accum 8, now the default).
git pull                                        # needs the commit with --eval-tasks
python training/grpo_pilot.py --max-steps 80 --workers 6 --eval-tasks 200 --out results/training/pilot80
# look for two lines: "EVAL before training: {...}" and "EVAL after training: {...}"
grep -h "^SUMMARY" -r results/ 2>/dev/null || true   # (the one-line summary is also printed at the end)

# ---- 9. When done ----
# Console -> pod menu -> Terminate; check that Pods is empty         -> "Stop" alone still bills for the disk
```

**What did not work.** `pip install torch --index-url .../cu128` followed by `pip install -r ...` mixed builds: pip took the CUDA 13 vLLM and torchvision from PyPI over a CUDA 12.8 torch, and `unsloth` and `vllm` did not import. Use `uv ... --torch-backend=auto` and let it choose all three.

Set `--workers` from the vCPU count on the pod page, not from `nproc`: inside a container, `nproc` can show the CPUs of the whole host.

## Results

| Run | Date | Steps | s/step | Solver s/step | Peak GPU | Reward by step | Dropped TRL options |
|---|---|---|---|---|---|---|---|
| Smoke (`--smoke`, 20 tasks) | Nov 1, 2026 | 5 | 39.3 | 0.25 (0.6 %) | 20.16 GB of 24 | 0.688, 0.975, 0.05, 1.1, 0.55 | `max_prompt_length`, `warmup_ratio` |
| Pilot (`--max-steps 50`, 1,078 tasks) | Nov 1, 2026 | 50 | 16.5 | 0.12 (0.7 %) | 18.19 GB of 24 | mean 0.554; steps 1–25: 0.475, steps 26–50: 0.634 | `max_prompt_length`, `warmup_ratio` |
| Pilot80 (8 prompts a step, eval on 200 test tasks) | Nov 1, 2026 | 80 | 54.3 | 0.28 (0.5 %) | 19.64 GB of 24 | test accuracy 0.515 → **0.560**; train reward steps 1–40: 0.553, 41–80: 0.652 | `max_prompt_length`, `warmup_ratio` |

Smoke: the pipeline works end to end, and the solver is not the bottleneck (the plan's limit is a quarter of each step). Five steps of 2 prompts each are too few to show learning. Peak memory is mostly vLLM's advance reservation (55 % of the card), so it does not yet say whether a 12 GB GPU fits. Both dropped options are harmless here: prompts are already filtered to 7,000 tokens, and warmup was 0.

Pilot: 823.9 s of training (the smoke run's 39.3 s/step included the first-step compile). The mean reward rose from 0.475 (steps 1–25) to 0.634 (steps 26–50), but the slope is +0.002 a step and a permutation test gives p = 0.29: not a real trend yet. Each step sees only 2 questions, so its reward mostly says how hard those two were (9 steps were near 0, 7 were 1.1). Answers were about 130 tokens and none hit the 768 limit. The training reward cannot show learning at this size; the next run needs a fixed evaluation set scored before and after training.

Per-step rewards: 0.688, 0.038, 0.562, 0.55, 0.55, 0.975, 0.7, 0.062, 0.6, 0.963, 0.05, 0.55, 0.562, 0.562, 0.013, 1.1, 0.55, 0.275, 0.3, 0.963, 0.55, 0.138, 0.025, 0.0, 0.55, 0.413, 1.1, 0.85, 0.0, 1.1, 1.1, 0.6, 1.1, 0.55, 0.55, 0.575, 1.1, 0.963, 0.825, 0.013, 0.175, 0.575, 0.038, 0.6, 0.963, 0.275, 0.575, 0.688, 1.1, 0.013.

Cost: RTX 4090 at $0.89/hr; smoke 196.6 s and pilot 823.9 s of training, plus installs and start-up.

Printing results: long pasted one-liners and heredocs broke in the web terminal (it wraps lines and indents pasted lines, so `EOF` is not seen). Print the summary with a short line: `cd results/training/pilot50 && python -c "import json;print(json.load(open('summary.json')))"`.

## Run 3: pilot80 with before/after evaluation (started by the agent through the Runpod MCP plugin)

The same steps as above, run as one start command, so nobody needs a terminal. Pod `hot6j5n75jxl6v`, `whatifgym-pilot80`: RTX 4090, 16 vCPU, EUR-IS-2, host CUDA 13.2, $0.89/hr, image `runpod/pytorch:1.0.2-cu1281-torch280-ubuntu2404` (official template "Runpod Pytorch 2.8.0"), 50 GB container disk, no volume, no ports. Created 2026-11-01 21:53 UTC. The first create (EU-CZ-1, at least 8 vCPU) was refused for capacity; the second, with no data center or vCPU filter, placed.

```text
# what the pod runs at start (entrypoint /bin/bash -c); the same as steps 2, 4, 5 and 8 by hand
cd / && git clone --depth 1 https://github.com/aptgetnitin/whatifgym && cd whatifgym
pip install -q uv
uv venv .venv-train --python 3.12 && . .venv-train/bin/activate
uv pip install -q vllm --torch-backend=auto
uv pip install -q -r requirements.txt -r training/requirements.txt --torch-backend=auto
python training/check_gpu.py; nvidia-smi | head -4
python training/grpo_pilot.py --max-steps 80 --workers 6 --eval-tasks 200 --out results/training/pilot80
echo RUN_DONE; sleep infinity        # keeps the pod up so its log can be read; then terminate it
```

Timeline (UTC): 21:53 pod created; 21:55 install done (uv took about 2 min); 21:57:54 vLLM ready (100 s, of which 47 s compile); 21:58:23 datasets built (train 1,078 tasks; test 235 fit in 7,000 tokens, 200 drawn); 21:58:57 evaluation before training done (30 s for 200 prompts); 21:59 training started. Step 1 took 181 s (compile), steps 3–6 took 58, 88, 41, 60 s: about 62 s a step, so 80 steps take about 80 min.

**Before training** (200 test tasks, greedy): accuracy **0.515**, valid 0.73, mean reward 0.588. By family: fixed_decision 0.80, relax_remove 0.75, data_change 0.688, new_limit 0.667, infeasible_request 0.591, relative_rule 0.52, chained_scenario 0.44, objective_change 0.125, logical_rule 0.077.

Watch `frac_reward_zero_std` in the step logs: the share of question groups whose 4 answers all scored the same. Such a group teaches nothing. In steps 1–6 it was 0.375 to 0.875.

**Result** (23:12 UTC; pod terminated about 23:13, `list-pods` empty after; about 80 min of pod time, about $1.18):

| 200 test tasks, greedy | Before | After 80 steps | Change |
|---|---|---|---|
| **Accuracy** | **0.515** | **0.560** | **+4.5 points (+9 tasks)** |
| Valid scenario | 0.73 | 0.79 | +6 |
| Mean reward | 0.588 | 0.639 | +0.051 |
| data_change | 0.688 | 0.781 | +9.3 |
| infeasible_request | 0.591 | 0.727 | +13.6 |
| new_limit | 0.667 | 0.714 | +4.7 |
| relative_rule | 0.52 | 0.56 | +4 |
| logical_rule | 0.077 | 0.115 | +3.8 |
| fixed_decision, relax_remove, objective_change, chained_scenario | 0.80, 0.75, 0.125, 0.44 | the same | 0 |

No family went down. The training reward rose too: steps 1–40 mean 0.553, steps 41–80 mean 0.652 (by 20-step quarter 0.52, 0.586, 0.672, 0.632); slope +0.0021 a step, permutation p = 0.006. Training: 4,345.6 s, 54.3 s a step, solver 0.28 s a step (0.5 %), peak GPU 19.64 GB, `frac_reward_zero_std` 0.375–0.875 a step.

What it does and does not show: the direction is right and consistent (more valid scenarios, gains in 5 families, none lost), but it is one seed, 200 tasks and one 4-bit 4B model. +9 tasks of 200 is not yet a significant gain by itself; the per-task results were lost with the pod, so no paired test is possible for this run. `grpo_pilot.py` now stores them (`"correct"`, one character per task) for the next run.

Per-step training reward: 0.459, 0.503, 0.575, 0.562, 0.491, 0.206, 0.728, 0.7, 0.659, 0.725, 0.316, 0.622, 0.428, 0.159, 0.491, 0.603, 0.441, 0.378, 0.791, 0.562, 0.716, 0.587, 0.775, 0.338, 0.531, 0.656, 0.472, 0.622, 0.694, 0.284, 0.522, 0.894, 0.572, 0.641, 0.834, 0.319, 0.469, 0.156, 0.725, 0.906, 0.741, 0.794, 0.653, 0.513, 0.25, 0.659, 0.522, 0.581, 0.763, 0.812, 0.756, 0.566, 0.869, 0.828, 0.831, 0.584, 0.734, 0.597, 0.6, 0.781, 0.775, 0.419, 0.675, 0.553, 0.584, 0.641, 0.713, 0.669, 0.369, 0.963, 0.606, 0.472, 0.794, 0.587, 0.609, 0.756, 0.503, 0.697, 0.703, 0.559.

## Run 4 (planned): pass-rate filter, held-out base models, 3 seeds

Changes since run 3: the task set is cleaned (`_v1` files, `tasks/superseded.txt`, probe 1.7 %); three base models are held out of training (`power_generation_hydro`, `manpower_planning`, `mining`); training uses only tasks the untrained model solves 10–90 % of the time; every seed is scored on the same tasks, with per-task results saved.

```text
# on the pod, after steps 1–4 (install)
git pull                                                     # needs commit 1eed81c or later
H="--holdout-models power_generation_hydro manpower_planning mining"
# a) pass rates: 8 sampled answers per training task (also the plan's pass@8 number); no training
python training/grpo_pilot.py $H --measure-pass 8 --workers 14 --out results/training/pass8
# look for: PASS_RATES {...}  (pass@1, pass@8 and the share in [0.1, 0.9], by family)
# b) three seeds on the filtered tasks; each scores "test" (200, trained models) and "heldout_models" (200)
for s in 1 2 3; do
  python training/grpo_pilot.py $H --pass-rates results/training/pass8/pass_rates.json \
      --max-steps 80 --workers 14 --seed $s --out results/training/run4_seed$s
done
# look for: EVAL before training / EVAL after training, and SUMMARY, for each seed
```

Three base models (`food_supply`, `farm_planning`, `car_rental_2`) have no task whose prompt fits in 7,000 tokens, so no run trains or scores on them.

Started by the agent (MCP plugin), as one start command running a) and then b): pod `du2ke49fph6irm`, `whatifgym-run4`, RTX 4090, 16 vCPU, EU-RO-1, host CUDA 13.2, $0.89/hr, same image, 50 GB disk, no volume, no ports; code at `df92ff6`. Created 2026-11-02 00:14:30 UTC. Budget cap $4.50: terminate by 05:17 UTC whatever the state.

Timeline (UTC): 00:16:45 datasets (train 1,006 tasks fit in 7,000 tokens; after the 3 held-out models, 671); 00:17 sampling 8 answers for each of 671 tasks; 00:27:06 pass rates done (about 10 min); 00:27:12 seed 1 starts; 00:27:54 filter keeps 171 of 671; 00:28:56 evaluation before training done, training starts.

**Pass rates** (`--measure-pass 8`, temperature 1, 671 training tasks):

| Family | Tasks | pass@1 | pass@8 | In [0.1, 0.9] |
|---|---|---|---|---|
| all | 671 | 0.508 | 0.624 | **0.255 (171 kept)** |
| fixed_decision | 73 | 0.868 | 0.918 | 0.11 |
| data_change | 131 | 0.637 | 0.74 | 0.206 |
| new_limit | 77 | 0.631 | 0.792 | 0.364 |
| relax_remove | 24 | 0.604 | 0.667 | 0.208 |
| infeasible_request | 61 | 0.549 | 0.639 | 0.262 |
| chained_scenario | 108 | 0.544 | 0.667 | 0.25 |
| relative_rule | 86 | 0.314 | 0.535 | 0.465 |
| logical_rule | 79 | 0.15 | 0.266 | 0.253 |
| objective_change | 32 | **0.0** | **0.0** | 0.0 |

Three quarters of the training tasks are always or never solved. `objective_change`: 0 of 256 sampled answers correct on the training models; to check (the trivial agents are exact on these files, so the references hold). The full `pass_rates.json` stays on the pod: its one-line copy in the log is cut at 16,384 characters.

**Before training, seed 1** (greedy): test (training models) 131 tasks, accuracy **0.519**, valid 0.725; held-out models (power_generation_hydro, manpower_planning, mining) 200 tasks, accuracy **0.550**, valid 0.725. Only 131 test tasks of the training models fit in 7,000 tokens.

**Seed 1 result** (training 00:29–01:41 UTC; 54.0 s a step; solver 0.06 s a step; peak GPU 19.11 GB):

| Greedy, same tasks before and after | Before | After | Gained / lost tasks | Paired test (McNemar) | 95 % bootstrap CI of the change |
|---|---|---|---|---|---|
| **Held-out base models** (200 tasks; never trained on) | 0.550 | **0.680** | 29 / 3 | p = 2.6e-6 | +8.0 to +18.5 points |
| Test tasks of the training models (131) | 0.519 | **0.634** | 16 / 1 | p = 0.00027 | +6.1 to +17.6 points |
| Valid scenario, held-out / test | 0.725 / 0.725 | 0.87 / 0.84 | | | |

Held-out models by family, before → after: data_change 0.696 → 0.826, new_limit 0.704 → 0.852, relative_rule 0.52 → 0.80, chained 0.346 → 0.50, logical_rule 0.217 → 0.304, relax 0.444 → 0.611, fixed 0.88 → 0.92, infeasible 0.571 → 0.667, objective 0.5 → 0.5. Test tasks: infeasible 0.636 → 1.0, data_change 0.71 → 0.839, chained 0.471 → 0.588, new_limit 0.462 → 0.692, objective 0 → 0.

Training reward rose from 0.668 (mean of steps 1–10) to 0.979 (steps 71–80): the model learned its 171 tasks (3.8 passes), and the gain carried over to base models it never saw. Per-task results: `training/results/run4_seed1_correct.json`.

Per-step training reward: 0.641, 0.781, 0.769, 0.703, 0.453, 0.656, 0.675, 0.897, 0.45, 0.659, 0.694, 0.356, 0.812, 0.438, 0.728, 0.519, 0.378, 0.725, 0.641, 0.791, 0.863, 0.859, 0.622, 0.738, 0.7, 0.656, 0.528, 0.759, 0.778, 0.463, 0.966, 0.728, 0.631, 0.65, 0.969, 0.678, 0.725, 0.634, 0.931, 0.966, 0.897, 0.869, 1.003, 0.906, 0.731, 0.938, 0.966, 0.906, 0.975, 0.797, 0.875, 0.628, 0.772, 0.963, 0.812, 0.938, 1.003, 0.997, 0.825, 1.031, 0.997, 0.828, 0.797, 1.034, 1.1, 0.809, 0.897, 0.881, 0.634, 1.1, 1.066, 1.031, 0.791, 1.069, 0.963, 1.034, 1.069, 0.966, 0.941, 0.859.

Seed 2 started 01:41:57 UTC.

**Seed 2 result** (ended about 02:45 UTC; 43.7 s a step):

| Greedy, same tasks | Before | After | Gained / lost | McNemar | 95 % CI of the change |
|---|---|---|---|---|---|
| **Held-out base models** (200) | 0.560 | **0.670** | 23 / 1 | p = 3e-6 | +6.5 to +15.5 points |
| Test tasks of the training models (131) | 0.527 | **0.634** | 14 / 0 | p = 0.00012 | +6.1 to +16.0 points |
| Valid scenario, held-out / test | 0.71 / 0.733 | 0.85 / 0.855 | | | |

Training reward 0.627 (steps 1–10) to 0.948 (steps 71–80). The before-training scores differ slightly between seeds (held-out 0.550 vs 0.560) although the untrained model is the same: greedy decoding in vLLM is not bit-exact across batches. Per-task results: `training/results/run4_seed2_correct.json`. Seed 3 started about 02:45 UTC. **Stopped by the user at 02:46 UTC (6:46 PM Pacific): pod terminated, `list-pods` empty; seed 3 not run. Run 4 cost about $2.30 (about 2.6 h at $0.89/hr).** To finish later: one pod with the run 4 commands and `--seed 3` only (pass rates can be re-measured in about 10 min, or skipped by reusing the same filter step).

**Why `objective_change` is 0 % on the training models** (checked on the Mac with Ollama qwen3:4b, 24 tasks of the `_v1` files): the scenario language names the model's own objective `"measure": "original"`, but the model writes its natural name (`"profit"`), which the validator rejects (`unknown measure 'profit'`). All 9 answers that came back used `profit` instead of `original`; stage order, sense and the second measure were mostly right (15 others failed with a local Ollama request error, not related). `original` appears only inside the 20,000-character schema; neither worked example is an objective change; the validator's message does not mention it. So the 0 % is mostly a prompt artifact, and RL cannot learn it (no correct sample, so the filter drops all 32 tasks). Fix after run 4 (so all three seeds share one prompt): (1) the validator's message names `original`; (2) one line on `original` in the system prompt. Then re-run the untrained ladder on the current set. **Fixed Nov 1** (`whatifgym/dsl/validate.py`, `scripts/run_baseline.py`). Check with Ollama qwen3:4b on the same 24 tasks: 2 of the 9 answers that came back are now correct (before: 0 of 9), and 3 objective stages use `original` (before: 0); most still write `profit`, often for a stage that comes second ("minimize X, then the most profit"). The other 15 failed again with a local Ollama request error, to look into. Next step if needed: an objective-change worked example in the prompt.

## Run 4, seed 3 (separate pod)

Pod `z6o2u9zodp6cr9`, RTX 4090, 15 vCPU, EUR-NO-1, $0.89/hr, created 2026-11-02 05:40 UTC. To match seeds 1–2 it checks out `df92ff6` (the code of run 4, before the objective-prompt fix) and re-measures the pass rates (the first pod's `pass_rates.json` was lost when it was terminated), then trains seed 3 only.

**Seed 3 result** (training ended 07:01 UTC; 46.2 s a step; the re-measured filter kept 177 tasks, against 171 on the first pod, because sampling is not bit-exact):

| Greedy, same tasks | Before | After | Gained / lost | McNemar | 95 % CI of the change |
|---|---|---|---|---|---|
| **Held-out base models** (200) | 0.560 | **0.660** | 21 / 1 | p = 1.1e-5 | +6.0 to +14.5 points |
| Test tasks of the training models (131) | 0.511 | **0.611** | 14 / 1 | p = 0.00098 | +4.6 to +16.0 points |

Training reward 0.637 (steps 1–10) to 0.975 (steps 71–80). The pod idled 30 min after `RUN_DONE` before the agent noticed; terminated 07:32 UTC (`list-pods` empty). Seed-3 pod cost about $1.65. Per-task results: `training/results/run4_seed3_correct.json`.

**Run 4, all three seeds, held-out base models:** 55.0/56.0/56.0 % before, 68.0/67.0/66.0 % after; mean gain **+11.3 points** (sd 1.5); every seed p ≤ 1.1e-5.

## Untrained-model comparison on a pod (Nov 12)

Not training: the four local Ollama models answer every current task (3,806 tasks in 224 files, 25 base models) so the comparison table covers the 11 newest models and the Nov 1 prompt. On the Mac this would take over a day (5 files took 30 min), so it runs on one pod. Budget cap from the user: $4.

Before the pod, on the Mac:

```bash
git mv results/baselines/local results/archive/local_2026-10    # October results (14 models, old prompt) kept, out of the way
python scripts/make_audit_pack.py                                # the 200-task hand-audit sample -> audit/audit_v1.{md,csv,jsonl}
# scripts/run_local_baselines.py gained --jobs N (N task files at once); tested on 4 tasks; pushed as a4032b9
```

Pod `fapbrfssre299k`, `whatifgym-ladder`: RTX 5090 (32 GB), 32 vCPU, EU-RO-1, secure cloud, host CUDA 13.2, **$1.39/hr**, image `runpod/pytorch:1.0.2-cu1281-torch280-ubuntu2404`, 60 GB disk, no volume, port `8000/http` (to copy the results back). Created 2026-11-12 21:52:56 UTC (1:52 PM Pacific), after four creates were refused for capacity. $4 buys 2 h 52 min: terminate by 00:45 UTC (4:45 PM Pacific) whatever the state.

Driven with the plugin's `exec-pod` (no SSH). Set-up, about 2.5 min:

```bash
apt-get install -y zstd pciutils
curl -fsSL https://ollama.com/install.sh | OLLAMA_VERSION=0.35.1 sh      # the Mac's Ollama version
OLLAMA_NUM_PARALLEL=8 OLLAMA_KEEP_ALIVE=30m nohup ollama serve &
ollama pull qwen3:4b && ollama pull qwen3:8b && ollama pull qwen3:14b && ollama pull gpt-oss:20b
git clone --depth 1 https://github.com/aptgetnitin/whatifgym && cd whatifgym    # a4032b9
python3 -m venv .venv && .venv/bin/pip install -e .
python3 -m http.server 8000 --directory results/baselines &                  # results are public data; the URL is unauthenticated
```

The run, one model after the other (the server is restarted with the matching `OLLAMA_NUM_PARALLEL` before each):

```bash
.venv/bin/python scripts/run_local_baselines.py --models qwen3:4b    --jobs 8
.venv/bin/python scripts/run_local_baselines.py --models qwen3:8b    --jobs 8
.venv/bin/python scripts/run_local_baselines.py --models qwen3:14b   --jobs 4
.venv/bin/python scripts/run_local_baselines.py --models gpt-oss:20b --jobs 4
```

The three qwen3 tags have the same ids as on the Mac (`359d7dd4bcda`, `500a1f067a9f`, `bdbd181c33f2`). `gpt-oss:20b` is `f38aa0c53da5` on the pod and `17052f91a42e` on the Mac (pulled 5 weeks earlier): the tag was updated, so its numbers are not comparable with October's. All four models of the new table come from the pod.

Timeline (UTC): 21:52:56 pod created; 21:55:25 qwen3:4b starts, about 2.5 answers a second (8 at once, GPU at 88 %, 22 GB used).

**Restart at 22:02 on reworded questions.** While the pod ran, two reviewer agents read the 200-task audit sample (`audit/audit_v1.md`): no wrong label, 5 ambiguous questions, 26 awkward ones. The templates were fixed and the same text changes applied to 747 existing questions; 5 tasks were dropped (commit `9423377`, ids in `tasks/reworded_2026-11-12.txt`). So that no model answers the old wording, the run was stopped after 55 files of qwen3:4b, the 28 finished result files whose task file changed were deleted, and the run restarted on the new commit (it skips the 27 files kept). About 7 min of pod time were repeated.

```bash
pkill -f '[r]un\.sh'; pkill -f '[r]un_local_base'                 # stop the driver and the workers
git fetch --depth=2 origin main && git reset --hard FETCH_HEAD     # 9423377
for f in $(git diff --name-only HEAD~1 HEAD -- tasks | grep jsonl); do   # result files of changed task files
  rm -f results/baselines/local/qwen3-4b/$(echo $f | cut -d/ -f2).$(basename $f .jsonl).jsonl; done
nohup bash /root/run.sh > /root/run.log 2>&1 &                     # the four runs above, in order
```

About 12 % of qwen3:4b's first 250 answers ended in `HTTP 500: prediction aborted, token repeat limit reached`: the model repeats one token until Ollama stops it. They are scored as wrong and counted in the summary's "request errors" column.

**qwen3:4b, first pass** (22:02:12 to 22:28:16, 26 min for 3,801 answers with 8 at once): accuracy 25.3 %, valid scenario 72 %. 22.6 % of its answers were aborted by the repeat limit (16.6 % in October on the Mac, so this is the model, not the pod).

**drone_network needs a larger context window.** 137 of its 151 prompts filled the 16,384-token window and were cut (the first base model whose prompt is that long). Its files are therefore answered again with `--num-ctx 32768` for every model, and left out of the main pass of the two models still to run:

```bash
# for each model, after its main pass (the server restarted with OLLAMA_NUM_PARALLEL=4, or 2 for the two larger models)
.venv/bin/python scripts/run_local_baselines.py --models qwen3:4b --jobs 4 --num-ctx 32768 --force --tasks tasks/drone_network/*.jsonl
# main pass of qwen3:14b and gpt-oss:20b: every current task file except drone_network's
.venv/bin/python scripts/run_local_baselines.py --models qwen3:14b --jobs 4 --tasks $REST
```

The user raised the cap to $5.50: terminate by 01:50 UTC (5:50 PM Pacific).

**The pod scored with a newer HiGHS.** `pip install -e .` took highspy 1.16.0; the Mac, where every reference was made, has 1.15.1. The test suite run on the pod (765 passed, 1 failed, 28 min) showed it: one gold answer in `tests/test_training_eval.py` no longer scored as correct. A scan of all gold answers on the pod found 8 of 3,801 that 1.16.0 does not reproduce and 1.15.1 on the same pod does:

```
drone_network-infeasible_request-000-0003         farm_planning-new_limit-000-0002
optimize_power_schedule-new_limit-000-0011        railway_dispatching-new_limit-000-0005
railway_dispatching-relative_rule-000-0010, -0011 technician_routing_scheduling-objective_change-000-0005, -0013
```

So at most 8 answers per model were at risk. Fix: highspy 1.15.1 installed in the run's environment at 23:09 UTC (task files started later score with it), `highspy<1.16` pinned in `pyproject.toml` and `requirements.txt` (commit `501705f`), and every result file replayed through the scorer with 1.15.1 (no model call; the records keep each final scenario):

```bash
python3 -m venv /root/venv2 && /root/venv2/bin/pip install -e . 'highspy==1.15.1'
/root/venv2/bin/python scripts/rescore_results.py results/baselines/local/qwen3-4b results/baselines/local/qwen3-8b --jobs 8
```

Open item: these 8 labels depend on the solver release (degenerate optima, or a MIP gap in two cases); check them and drop or regenerate them.

Timeline, continued: 22:02:12 qwen3:4b restarts; 22:28:23 qwen3:8b starts; 22:54:33 it ends (26 min); 22:54:40 to 23:02:51 drone_network again for both models with the 32k window; 23:02:58 qwen3:14b starts (4 at once).

Timeline, end (UTC): 23:33:22 qwen3:14b ends (30 min); 23:33:29 to 23:36:06 its drone_network pass; 23:36:13 gpt-oss:20b starts; 01:03:02 it ends (87 min); 01:03:09 to 01:09:44 its drone_network pass. Then the pod re-scored all four folders with HiGHS 1.15.1 (`RESCORED 15204 records in 896 files: 6 now better, 1 now worse`), rebuilt the summaries and packed `final.tgz`.

**Result** (3,756 template tasks): qwen3:4b 25.0 %, qwen3:8b 58.4 %, qwen3:14b 71.8 %, gpt-oss:20b 88.8 %. Tables in README section 11 and `results/baselines/local/summary.md`.

**Cost, and a mistake.** The work was done at 01:09 UTC (5:09 PM PST), 3 h 17 min after the pod started: about $4.60, inside the $5.50 cap. The pod was terminated only at about 03:40 UTC (7:40 PM PST), so it billed about 5 h 50 min: **about $8.10, about $2.60 over the cap**. (The billing read timed out; this is time x $1.39.) Cause: the watcher on the Mac that should have fetched the results and woken the agent was

```bash
until curl -s -f $U/FINAL_DONE.txt -o /dev/null || [ "$(date -u +%H%M)" \> "0134" -a "$(date -u +%H)" = "01" ]; do sleep 45; done
```

zsh rejects `\>` inside `[ ]` (`condition expected: >`), so the time limit never fired, and the loop saw the finish only at 03:32 UTC, most likely because the Mac slept. Rules from now on:

1. Put the deadline on the pod, not on the Mac: start every run with `(sleep <seconds>; runpodctl remove pod $RUNPOD_POD_ID) &` or the pod's own stop command, so the pod ends itself.
2. Test the time check of a watcher once before relying on it (`[[ $(date -u +%H%M) > 0134 ]]` is the zsh form).
3. Do not rely on a sleeping laptop to stop a paid machine.

Terminated with `delete-pod`; `list-pods` then returned no pods.

**Second pre-audit pass, same evening (free, on the Mac).** 34 tasks dropped (the 8 solver-dependent ones above; 26 if-then questions that asked for 2 or more of one yes/no decision) and 82 questions reworded in place, commit `b31571b`. The records of the dropped tasks were removed from the four result folders. The four models then re-answered the 82 reworded questions on the Mac (M4 Max, Ollama 0.35.1, same settings; drone_network with the 32k window), 21:32 to 23:19 Pacific, and the new records replaced the old ones (field `reanswered`):

```bash
# .reworded_tmp/<base model>/<file>.jsonl held only the reworded tasks of each file
python scripts/run_local_baselines.py --models qwen3:4b --tasks .reworded_tmp/*/*.jsonl --label-suffix=-reworded --force   # and the other three
python scripts/summarise_results.py results/baselines/local --out results/baselines/local/summary.md
```

Correct on those 82, before and after rewording: qwen3:4b 16 and 18, qwen3:8b 24 and 30, qwen3:14b 56 and 54, gpt-oss:20b 70 and 70. **Final result (3,722 template tasks): qwen3:4b 25.3 %, qwen3:8b 59.1 %, qwen3:14b 72.2 %, gpt-oss:20b 89.4 %.** Full test suite on the changed files: 766 passed, 7 skipped.

## Run 5: learning curve with 14 held-out base models (Nov 12 evening)

Decided Nov 12: the base models stay at 25 and the training pool stays at the original 11. The 11 base models added in November join the 3 of run 4 as held-out models, so one run gives both the learning curve and a wider held-out score. The run 4 adapters were not kept, so this is a fresh training run. Task set: commit `b31571b` (3,722 template tasks, after the second pre-audit pass).

Pod `75vu749lvra9kl`, `whatifgym-curve`: RTX 4090, 32 vCPU, EU-RO-1, secure cloud, host CUDA 13.2, **$0.89/hr**, image `runpod/pytorch:1.0.2-cu1281-torch280-ubuntu2404`, 50 GB disk, no volume, port `8000/http`. Created 2026-11-13 05:48:20 UTC (Nov 12, 9:48 PM Pacific). Cap $3.50.

Deadlines, set before any work (lesson of the afternoon run):

```bash
# on the pod: ends the pod 3 h 40 min after creation, whatever the state
runpodctl config --apiKey "$RUNPOD_API_KEY"       # the pod's own key; "runpodctl get pod" answers Unauthorized with it,
printf '#!/bin/sh\nsleep 13100\nrunpodctl remove pod $RUNPOD_POD_ID || runpodctl stop pod $RUNPOD_POD_ID\n' > /root/deadline.sh
nohup /root/deadline.sh > /root/deadline.log 2>&1 &   # so this guard is NOT verified; the guard on the Mac is the one relied on
# on the Mac: wakes the agent 3 h 25 min after creation; caffeinate keeps the Mac awake
caffeinate -i sleep 12300; echo GUARD
```

Set-up (steps 2 to 5 of the top of this file, plus `uv pip install 'highspy==1.15.1'`): 2 minutes; torch 2.14.0+cu132; `check_gpu.py` READY.

```bash
H="--holdout-models power_generation_hydro manpower_planning mining assignment_with_constraints covid19_facility_location \
   economic_planning fantasy_basketball optimize_power_schedule railway_dispatching airline_planning drone_network \
   jobshop_ft06 single_machine_scheduling technician_routing_scheduling"
# smoke test of --eval-every (new code): 5 steps, evaluation at steps 2 and 4
python training/grpo_pilot.py $H --smoke --eval-every 2 --workers 28 --out results/training/smoke      # SMOKE_EXIT 0, 371 s, peak 18.5 GB
# a) pass rates on the training tasks
python training/grpo_pilot.py $H --measure-pass 8 --workers 28 --out results/training/pass8
# b) 160 steps; "test" and "heldout_models" (up to 400 tasks each) scored before, every 20 steps, and after
python training/grpo_pilot.py $H --pass-rates results/training/pass8/pass_rates.json --max-steps 160 --eval-every 20 \
    --eval-tasks 400 --workers 28 --seed 1 --out results/training/run5_seed1
```

Timeline (UTC): 05:48:20 pod created; 05:50:34 set-up done; 05:50 to 05:59 smoke test; 06:00:10 pass rates start; 06:11:38 training start; 08:57:11 training end (exit 0); 08:57:37 results downloaded (106 MB, size checked against the pod's file); 08:58 pod terminated with `delete-pod`, `list-pods` returned no pods. In Pacific time: created Nov 12, 9:48 PM; terminated Nov 13, 12:58 AM.

**Cost: about $2.81** (3 h 10 min at $0.89/hr), under the $3.50 cap. The two deadline guards were not needed (pod guard due 09:27 UTC, Mac guard 09:13 UTC; the Mac guard was stopped after the pod was gone).

**Pass rates** (669 training tasks of the 11 training models, 8 samples each): pass@1 54.8 %, pass@8 67.3 %; 176 tasks (26.3 %) inside [0.1, 0.9] and used for training.

**Result, seed 1** (greedy; 400 tasks of the 14 held-out base models, 131 test tasks of the training models):

| Step | Held-out: correct | Held-out: valid | Held-out: mean reward | Training models, test: correct | Test: valid |
|---|---|---|---|---|---|
| 0 | 52.5 % | 71.5 % | 0.597 | 54.2 % | 72.5 % |
| 20 | 56.2 % | 73.8 % | 0.636 | 57.2 % | 77.9 % |
| 40 | 57.5 % | 78.2 % | 0.653 | 60.3 % | 81.7 % |
| 60 | 62.0 % | 81.0 % | 0.701 | 62.6 % | 85.5 % |
| 80 | 64.0 % | 81.8 % | 0.722 | 65.6 % | 85.5 % |
| 100 | 65.8 % | 83.2 % | 0.741 | 66.4 % | 87.0 % |
| 120 | 67.0 % | 85.2 % | 0.755 | 67.9 % | 87.8 % |
| 140 | 66.5 % | 84.5 % | 0.750 | 68.7 % | 88.5 % |
| 160 | **67.5 %** | 85.0 % | 0.760 | **68.7 %** | 89.3 % |

- Held-out models: **+15.0 points**, 63 tasks gained and 3 lost, exact McNemar p = 1.3e-15, 95 % bootstrap interval of the change +11.2 to +18.8 points.
- Training models, test tasks: +14.5 points, 20 gained and 1 lost, p = 2.1e-5, interval +8.4 to +21.4.
- Held-out models by family, before → after: relative rule 17.5 → 61.4 %, objective change 50.0 → 65.6 %, infeasible request 47.5 → 60.0 %, chained scenario 60.7 → 72.1 %, fixed decision 75.5 → 86.8 %, new limit 71.1 → 82.2 %, data change 68.4 → 78.9 %, logical rule 24.4 → 26.8 %, relax or remove 50.0 → 50.0 %.
- Training reward: 0.634 (steps 1–20) to 1.042 (steps 141–160). 60.2 s per step including the evaluations; peak GPU memory 19.3 GB.
- The curve is flat from step 120, so 160 steps are enough for this pool.

Kept: `training/results/run5_seed1_summary.json` (curve, per-task `correct` strings, reward per step), `run5_seed1_eval_task_ids.json`, `run5_pass_rates.json`. The LoRA adapter (137 MB) is kept on the Mac outside the repository this time.

Seeds 2 and 3: done Nov 15 night, see the section "Run 5, seeds 2 and 3" below.

## Shared scoreboard: training base on the whole current set (Nov 15)

Goal: score the training base (Qwen3-4B-Instruct-2507, 4-bit) and the run 5 adapter on all 4,636 current tasks (3,722 templates + 914 paraphrases), so they share one table with the Ollama models. New script `training/score_models.py` (no training; plays whole episodes, so `under_specified` is scored; prompts up to 31,000 tokens, so `drone_network` is included).

Pod `lsv9gfqgyqqjqh`, `whatifgym-scoreboard`: RTX 4090 (48 GB variant), 36 vCPU, EU-CZ-1, secure cloud, host CUDA 13.2, **$0.89/hr**, same image, 50 GB disk, no volume, port `8000/http`. Created 2026-11-15 22:01:29 UTC (2:01 PM Pacific). Hard stop $1.50; on-pod deadline 5,500 s after start (`runpodctl remove pod`), Mac guard at 85 min.

Timeline (UTC): 22:01:29 created; 22:04:39 set-up done; adapter uploaded over HTTPS to a one-time secret path (132,188,392 bytes, sha256 checked); 22:04:37 to 22:07:49 smoke test (8 tasks, both models, exit 0); 22:07:50 full run starts; 22:25 training base done (887 s: 722 s for 4,636 first answers, then 305 second and third turns); 22:33:54 its results downloaded (sha256 checked); about 22:35:30 pod terminated at the user's request (laptop had to close), with the trained model at 3,072 of 4,636 first answers; `list-pods` empty. **Cost: about $0.50** (34 min).

```bash
python training/score_models.py --adapters trained-run5-seed1=/root/adapter --workers 30 --out /root/out
```

**Result, training base** (`results/baselines/pod/training-base/`): 49.4 % on the 3,722 template tasks, 52.2 % on the 914 paraphrases, valid scenario 72.9 %, no prompt too long. By family: data_change 68, new_limit 68, relative_rule 34, objective_change 46, fixed_decision 78, relax_remove 56, logical_rule 16, infeasible_request 53, chained_scenario 62, under_specified 16. Check against run 5's before-training numbers on the same task ids: 51.75 % on the 400 held-out tasks (run 5: 52.5 %), 53.4 % on the 131 test tasks (run 5: 54.2 %); the small gap is 3 and 1 tasks (different vLLM memory share and batch composition).

**Second pod, trained model** (Nov 15, 10:46 PM Pacific). Pod `w7e6k49dvznsey`, `whatifgym-scoreboard-2`: RTX 4090 (24 GB), 21 vCPU, US-IL-1, secure cloud, host CUDA 13.2, **$0.89/hr**, same image and settings; on-pod deadline 2,280 s, Mac guard at 33 min. Timeline (UTC, Nov 16): 06:46:28 created; 06:47:30 set-up done (one minute: the host had the wheels cached); 06:47:58 adapter uploaded and sha256 checked on the pod; 07:07:57 scoring done (997 s, exit 0); 07:08:13 results downloaded (sha256 checked); 07:08:40 pod terminated, `list-pods` empty. **Cost: about $0.33** (22 min). Both pods together: about $0.83.

```bash
python training/score_models.py --no-base --adapters trained-run5-seed1=/root/adapter --workers 19 --out /root/out
```

**Result, trained model** (`results/baselines/pod/trained-run5-seed1/`): 63.1 % on the 3,722 template tasks (base 49.4 %), 65.1 % on the 914 paraphrases (base 52.2 %), valid scenario 87.3 % (base 73.2 %). On the 2,078 template tasks of the 14 held-out base models: 48.3 % → 61.6 %, 310 gained and 33 lost (exact McNemar p = 1.4e-57). On the training models: 50.8 % → 65.0 % (1,644 tasks, 176 of them training tasks). By family, base → trained: data_change 68 → 80, new_limit 68 → 82, relative_rule 34 → 71, objective_change 46 → 70, fixed_decision 78 → 86, relax_remove 56 → 71, logical_rule 16 → 22, infeasible_request 53 → 75, chained_scenario 62 → 70, under_specified 16 → 16 (it asks first on 26 % of them, the base on 38 %). drone_network: 49.0 % → 57.8 %. Check against run 5 on the same task ids: 68.5 % on the 400 held-out tasks (run 5: 67.5 %), 67.9 % on the 131 test tasks (run 5: 68.7 %).

**Same model under Ollama** (free, Mac, Nov 15): `qwen3:4b-instruct-2507-q4_K_M` scores 44.1 % on the 3,722 template tasks, with no request errors. The default tag `qwen3:4b` used before is Qwen3-4B-Thinking-2507; with thinking off it scores 25.3 % and repeats itself, so the Instruct build replaces it as the 4B baseline.

## Run 5, seeds 2 and 3: two pods side by side (Nov 15 night, Pacific)

Goal: two more seeds of the run 5 recipe, and each adapter scored on the whole current set. One script per pod, `training/pod_seed_run.sh SEED WORKERS SECRET` (set-up, training with `--pass-rates training/results/run5_pass_rates.json`, then `score_models.py --no-base` on the new adapter, then one archive served on port 8000 under a one-time secret path). Two pods in parallel cost the same as one after the other and finish in half the time.

| | Seed 2 | Seed 3 |
|---|---|---|
| Pod | `l9dtv0flqvh1bl`, `whatifgym-run5-seed2` | `kpkmed365zauxc`, `whatifgym-run5-seed3` |
| Machine | RTX 4090, 16 vCPU, US-NC-1, secure cloud | RTX 4090, 19 vCPU, secure cloud |
| Price | $0.89/hr | $0.89/hr |
| Created (UTC, Nov 16) | 07:42:16 (11:42 PM Pacific, Nov 15) | 07:42:17 |
| Set-up done | 07:42:57 (20 s) | 07:54:51 (11 min: slow package download) |
| Training exit 0 | 10:26:47 | 10:43:15 |
| Scoring exit 0 | 10:44:57 | 11:02:48 |
| Archive on the Mac, sha256 checked | 10:45 (106,640,780 bytes) | 11:03 (106,628,101 bytes) |
| Terminated | 10:45 (2:45 AM Pacific) | 11:03 (3:03 AM Pacific) |
| Billed (`list-pod-billing`) | $2.13 | $2.13 |

Guards: on-pod deadline 12,880 s on each pod (cap $6.38 for both), Mac guard at 3 h 25 min; neither fired. `list-pods` empty after the second termination. Total **$4.25** (quoted about $5.60, hard stop $6.50).

Problems: (1) `create-pod` with `minVcpuCountPerGpu: 24` was refused for capacity; 16 worked. (2) On the seed 3 pod the first `exec-pod` timed out during `git clone` and the script did not start; a second call started it.

**Result, 160 steps, same 400 held-out and 131 test tasks as seed 1** (`eval_task_ids.json` identical on all three):

| | Seed 1 | Seed 2 | Seed 3 | Mean |
|---|---|---|---|---|
| Held-out models (400), before | 52.5 % | 53.0 % | 53.0 % | 52.8 % |
| Held-out models (400), after | 67.5 % | 68.2 % | 68.0 % | 67.9 % |
| Gain, points | +15.0 | +15.2 | +15.0 | +15.1 (sd 0.1) |
| Gained / lost, exact McNemar p | 63 / 3, 1.3e-15 | 63 / 2, 1.2e-16 | 62 / 2, 2.3e-16 | |
| Training models, test (131), before → after | 54.2 → 68.7 % | 54.2 → 68.7 % | 54.2 → 67.9 % | 54.2 → 68.4 % |
| All 3,722 template tasks | 63.1 % | 62.6 % | 62.3 % | 62.7 % (sd 0.4) |
| 2,078 tasks of the 14 held-out models | 61.6 % | 61.0 % | 60.2 % | 60.9 % (sd 0.7) |
| 914 paraphrases | 65.1 % | 65.8 % | 65.2 % | 65.4 % |
| Valid scenario, all 4,636 | 87.2 % | 87.2 % | 87.5 % | 87.3 % |
| Minutes of training with 9 evaluations | 161 | 156 | 158 | |

- The step-0 score on the 400 differs by 2 tasks between seed 1 (52.5 %) and seeds 2 and 3 (53.0 %), with the same model and tasks. Cause not verified; batched 4-bit inference is the likely one.
- Against the untrained Qwen3 8B on the 2,078 held-out tasks (60.2 %): trained-only / 8B-only correct = 308 / 278, 309 / 292, 303 / 304 (p = 0.23, 0.51, 1.00). The trained 4B model matches the 8B there; it does not pass it.
- Of the 2,078 held-out tasks, 1,203 are solved by all three seeds, 745 by none, 130 by one or two.
- Scoring-time check on the curve's task sets (full-set run): seed 2 gives 68.75 % / 68.7 %, seed 3 gives 67.0 % / 69.47 % (training-time: 68.25 / 68.7 and 68.0 / 67.94), so the two code paths agree within 4 tasks of 400.

Kept: `training/results/run5_seed{2,3}_summary.json`, `results/baselines/pod/trained-run5-seed{2,3}/`. The two adapters (about 132 MB each) are on the Mac outside the repository.

## B1: supervised baseline, then GRPO from it (Dec 8, Pacific)

Goal: the comparison the ICML review ranked first. Does solver-reward RL add anything over supervised fine-tuning on the gold scenarios of the same pool? Code: `grpo_pilot.py --sft-epochs N --sft-data pool|candidates` (commit `e1ef6761`) and one script per pod, `training/pod_b1_run.sh SEED WORKERS SECRET [smoke]`:

1. SFT on the 176 pool tasks' gold scenarios (3 epochs, lr 1e-4, loss on the answer only), scored on the run 5 evaluation sets (`eval_after_sft`), then GRPO 160 steps from there (run 5 recipe);
2. SFT on all 669 candidates before the pass-rate filter (2 epochs), no GRPO;
3. full-set scoring (`score_models.py --no-base`) of the three adapters `sft-pool`, `sft-grpo`, `sft-cand`.

Budget: Runpod balance $25.75 (`get-balance`, Dec 8). Community-cloud RTX 4090 at **$0.34/hr** (catalog read) instead of secure at $0.89/hr, so B1 and E3 together fit the balance.

**Smoke test.** Pod `eqkzmken33f2ag`, `whatifgym-b1-smoke`: RTX 4090, 25 vCPU, community cloud, host CUDA 13.0, $0.34/hr, image `runpod/pytorch:1.0.2-cu1281-torch280-ubuntu2404`, 50 GB disk, port `8000/http`. Created 2026-12-08 23:40:06 UTC (3:40 PM Pacific). On-pod deadline 3,600 s (`runpodctl remove pod`), set before any work. `bash training/pod_b1_run.sh 1 20 <secret> smoke` started 23:40:37.

**Community hosts could not give PyTorch the GPU.** Three community RTX 4090 hosts (CUDA 13.0, drivers 580.178 and 580.196) showed the GPU in `nvidia-smi`, but `torch.cuda.is_available()` was False with "CUDA unknown error", both for the image's own torch 2.8 (cu128) and for the venv's torch, and both from `exec-pod` and from the container start command. Pods `eqkzmken33f2ag`, `k0hblr7q1n4jq3`, `63ppm8838oveym`, each terminated within minutes. Community hosts with CUDA 13.2, or with 12.8/12.9, had no capacity. Back to secure cloud ($0.89/hr), where it works.

From now on the pod job starts from the container start command (`entrypoint ["/bin/bash","-c"]`, `cmd` = deadline timer, a GPU check written to the served folder, `git clone`, the pod script, then `sleep infinity`), so no `exec-pod` call is needed and a broken host shows up in the first minute (`gpucheck.txt`).

**Smoke test, secure.** Pod `qv4zwvk2jy51ib`, `whatifgym-b1-smoke5`: RTX 4090, 16 vCPU, EU-RO-1, secure, host CUDA 13.2, $0.89/hr. Created 23:51:23 UTC; GPU check True; set-up started 23:51:33. On-pod deadline 3,600 s.

Smoke result (all exit 0): set-up 29 s; SFT 20 rows × 1 epoch in 48 s (loss 1.53 → 1.02); `eval_after_sft` written; GRPO from the SFT adapter 52 s per step; candidates SFT with `--max-steps 0`; scoring of three adapters, 3 tasks per file. TRL 1.15's SFTConfig has no `warmup_ratio` (dropped, harmless with a constant schedule). Pod terminated 00:17 UTC.

**Three seeds, side by side** (code `a1d0c07c`, start command as above):

| | Seed 1 | Seed 2 | Seed 3 |
|---|---|---|---|
| Pod | `nxgdq6fi421c94`, `whatifgym-b1-seed1` | `3jp04y2vyw8ip2`, `whatifgym-b1-seed2` | `om17l3243nennn`, `whatifgym-b1-seed3` |
| Machine | RTX 4090, 16 vCPU, US-TX-3, secure, CUDA 13.2 | RTX 4090, 16 vCPU, EU-RO-1, secure, CUDA 13.2 | RTX 4090, 16 vCPU, EU-RO-1, secure, CUDA 13.2 |
| Price | $0.89/hr | $0.89/hr | $0.89/hr |
| Runs | SFT pool + GRPO 160, SFT candidates | SFT pool + GRPO 160 (`CAND=no`) | SFT pool + GRPO 160 (`CAND=no`) |
| Created (UTC, Dec 9) | 00:02:24 | 00:02:26 | 00:02:28 |
| On-pod deadline | 21,600 s (cap $5.34) | 18,000 s (cap $4.45) | 18,000 s (cap $4.45) |

The http proxy answered only about 15 minutes after creation, although the server ran from the first minute (checked with `exec-pod`).

Timeline (UTC, Dec 9): seed 2 training exit 0 01:36:03, scoring exit 0 01:58:07, archive 01:58:24 (212,109,126 bytes, sha256 `4796a7d0…3dfd25`, checked on the Mac 02:11), terminated 02:12. Seed 3 training exit 0 01:38:25, scoring exit 0 02:00:40, archive 02:00:56 (212,097,560 bytes, sha256 `ac810a36…4b0d170`, checked), terminated 02:14. Seed 1: training exit 0 01:41:04, candidates SFT exit 0 02:10:43, then scoring of three adapters. The http proxy timed out on the status files for most of the run (16 solver workers on 16 vCPUs starve the small server); `exec-pod` read the status instead, and the archives downloaded normally once training ended.

SFT: 176 rows × 3 epochs in 585 s and 598 s, loss 2.16 → 0.07 and 1.85 → 0.08. GRPO after SFT: 160 steps.

Seed 1 (Dec 9): scoring exit 0 02:45:46, archive 02:46:29 (424,354,948 bytes, sha256 `9e438899…7d1b316`). The proxy dropped the 424 MB download at 87 MB three times (curl exit 56); the pod split the archive into 40 MB parts (`split -b 40000000`), which downloaded and reassembled to the same sha256 at 03:23. Terminated 03:24.

**SFT with asking demonstrations** (`SFT_DATA=pool_ask GRPO_STEPS=0 CAND=no`, code `0234db90`): pods `y8giyzo4rlqjr1` (seed 1), `bqv4rj1q0yjzv5` (seed 2, EUR-IS-1), `dm63vd6r46eake` (seed 3, US-IL-1), secure RTX 4090, $0.89/hr, created 02:27 UTC, on-pod deadline 5,400 s. One create was refused ("This machine does not have the resources"); a second placed. SFT on 408 rows (176 pool + 232 asking rows from 116 under-specified tasks; 45 too long) × 3 epochs: 1,246 to 1,356 s. Archives checked (sha256 `9222a2c9…`, `2d0de95c…`, `7d21d20a…`); all three terminated by 03:25. `list-pods` empty afterwards.

**Cost:** balance $25.75 before the smoke test, **$15.94** after the last termination (`get-balance`), so B1, the asking variant, the smoke test and the community-host attempts together cost **$9.81**.

**Results** (full-set scoring, `training/compare_runs.py`; means over seeds; `training/results/b1_table.json`, `b1_compare.json`):

| | All 3,722 | 2,078 held-out | 11 later held-out | Clear held-out | New clear templates (112) | Under-specified held-out | Asks first | Valid but wrong |
|---|---|---|---|---|---|---|---|---|
| Training base | 49.4 | 48.3 | 46.6 | 52.7 | 29.5 | 18.4 | 38 % | 23.8 |
| GRPO (run 5) | 62.7 | 60.9 | 60.1 | 67.2 | 36.6 | 18.0 | 24 % | 24.7 |
| SFT, 176 pool tasks | 73.9 | 73.1 | 71.0 | 83.8 | 38.7 | 0.0 | 0 % | 19.1 |
| SFT → GRPO 160 steps | 76.0 | 75.6 | 73.6 | 86.6 | 39.6 | 0.1 | 0 % | 18.3 |
| SFT, 669 candidates (seed 1) | 80.5 | 79.0 | 77.9 | 90.6 | – | 0.0 | 0 % | 16.3 |
| SFT + asking demonstrations | 87.2 | 86.4 | 85.3 | 85.5 | 48.8 | 92.6 | 97 % | 8.1 |

- GRPO on top of SFT, held-out tasks gained/lost: 56/21, 109/26, 66/28 (exact McNemar p = 8.2e-5, 2.8e-13, 1.1e-4).
- Every SFT model without asking demonstrations asks on 0 of 486 under-specified tasks. With them it asks on 97 % and on 0 of 3,236 clear tasks, but also on 4 of the 5 current twins.
- On the 400 held-out tasks scored during training: SFT 84.8 / 85.8 / –, SFT → GRPO 88.0 / 88.3 / – (seeds 2 / 3).

Kept: score records in `results/baselines/pod/sft-*`, summaries `training/results/b1_*_summary.json`; adapters (about 130 MB each) in `private/adapters/b1/` on the Mac, outside the repository.

## E3: two-turn GRPO from the SFT + asking model (Dec 8 night, Pacific)

Goal: does the solver reward teach *when* to ask? Start point: SFT with asking demonstrations (B1's `pool_ask`, run in the same process), which asks on 97 % of under-specified tasks but also on 4 of 5 twins. Then GRPO 160 steps on a mix of ask-relevant under-specified tasks (115), twins (140, including 248 new training-model twins from `readings_twins_s101.jsonl`, of which the train split and prompts under 7,000 tokens are kept), turn-2 rows (115) and the run 5 clear pool (176). Reward: `ask_policy="cost"` with **ask cost 0.2** (at 0.05 a correct answer after a question scores 1.05 against 1.1, too weak a signal) and the question-sensitive planner. Code `487bc4a6`; `ASK_COST=0.2 SFT_ASK_EPOCHS=3 EXTRA_TWINS=training/results/readings_twins_s101.jsonl bash training/pod_multiturn_run.sh SEED 14 <secret>`.

Smoke: pod `5lr9x9iqzukii0`, EUR-IS-1, secure, $0.89/hr, created 03:51:05 UTC; set-up 03:52 to 03:56; SFT on 20 rows (smoke cut) 110 s; `CONTINUATION_PROBE` done (a question is continued inside the reward function); rollouts 4 to 9 s per step; step evaluations every 2 steps. The 20-row SFT damages the format (valid 25 % on clear tasks, 0 % on twins), as expected for so few rows; the full runs use all 408 rows, as B1 did (95 % valid).

Three seeds: pods `93b1cskgi2qd3p` (seed 1), `nabllba1qo7kqi` (seed 2), `2uohp32ibeofeo` (seed 3), RTX 4090, 21 vCPU, US-IL-1, secure, $0.89/hr, created 04:11 UTC (8:11 PM Pacific). On-pod deadline 18,000 s (cap $4.45 each).

Timings (status lines, UTC): set-up done 04:12; `TRAIN_EXIT 0` at 06:14:14, 06:14:36 and 06:18:05; `TAR_DONE` 06:14:38, 06:15:02 and 06:18:34 (archives about 212 MB, sha256 verified on the Mac). GRPO 160 steps took 5,359 to 5,525 s (33.5 to 34.5 s per step), peak GPU memory 16.7 GB. The archives were downloaded in 40 MB parts.

**Overrun:** nobody was watching when the runs ended, so the three pods sat idle for about 55 minutes after `TAR_DONE` and were terminated at about 07:10 UTC (11:10 PM Pacific). The on-pod deadline would have stopped them at 09:11 UTC. Cost: balance $15.94 → $8.02, so **E3 cost about $7.92** including the smoke run and about $2.40 of idle time. `list-pods` was empty afterwards.

Results (`training/results/e3_table.json`; start = SFT + asking, after = 160 GRPO steps; accuracy, ask rate; gained/lost tasks, exact McNemar p):

| Seed | Ask-relevant (244) | Twins (125) | Clear (200) |
|---|---|---|---|
| 1 | 80.3 → 51.2 %, asks 98 → 52 %; +3/−74, p = 1e-18 | 86.4 → 79.2 %, asks 97 → 37 %; +7/−16, p = 0.09 | 85.0 → 89.5 %; +10/−1, p = 0.012 |
| 2 | 74.6 → 75.8 %, asks 100 → 100 %; +7/−4, p = 0.55 | 84.0 → 92.8 %, asks 93 → 94 %; +12/−1, p = 0.003 | 79.0 → 83.0 %; +9/−1, p = 0.021 |
| 3 | 77.5 → 76.6 %, asks 99 → 93 %; +5/−7, p = 0.77 | 83.2 → 91.2 %, asks 94 → 90 %; +13/−3, p = 0.021 | 81.5 → 84.5 %; +7/−1, p = 0.07 |
| Mean | 77.5 → 67.9 %, asks 99 → 82 % | 84.5 → 87.7 %, asks 94 → 74 % | 81.8 → 85.7 % |

Reading: **no seed learns to ask selectively.** Seed 1 learns "ask less" everywhere (ask rate 52 % where asking is needed against 37 % on twins) and loses 29 points on ask-relevant tasks. Seeds 2 and 3 barely change how often they ask. Their twin accuracy rises 8 to 9 points (significant in both) with the ask rate unchanged, so the gain is better scenarios after the reply, not fewer questions. Clear-task accuracy rises 3 to 4.5 points in every seed. Likely causes: an ask cost of 0.2 against a "be specific" reply to vague questions makes asking unprofitable on average (seed 1), and with 4 samples per prompt almost every group asks or almost every group does not, so there is little within-group contrast on the ask decision (seeds 2 and 3).

Kept: summaries and log histories in `training/results/e3_seed{1,2,3}_*.json`; adapters (`lora`, `lora_sft`) in `private/adapters/e3/seed{N}/`; raw archives and train logs in `private/e3/`, outside the repository.

## B2 on the training stack: inference-only fixes for the trained models (Dec 9, Pacific)

Goal: score the training base and the kept adapters with the B2 fixes (two retries with the validator's errors, all twelve documented examples in the prompt), on the 2,078 held-out template tasks, on the same 4-bit vLLM stack as training, so the inference-only and training rows of the paper's table share one stack and show whether the gains add. No training. Code `7d4a4f12`: `score_models.py --held-out --prompt-examples all --retry-invalid 2`; `training/pod_score_fixes.sh SECRET WORKERS GROUP` (group a: base with retries only, then base, GRPO run 5 ×3 and SFT + asking ×3 with both; group b: SFT ×3 and SFT → GRPO ×3 with both). "Examples only" is read off the "both" run: the first answer is the same greedy answer, so an episode that was retried counts as invalid. Adapters uploaded from `private/adapters/` as `.tgz` with PUT to `training/pod_file_server.py` behind a one-time secret path, `SHA256SUMS` last and checked on the pod.

Budget: balance $7.80 (`get-balance`); secure RTX 4090 $0.89/hr (catalog read; stock "low", EUR-IS-1 only); on-pod deadline 7,200 s per pod (cap $1.78 each).

Pods: `ao0li78kens1ut` (US-IL-1, created 19:00:59 UTC = 11:00 AM Pacific) had `GPU_CHECK False` ("CUDA unknown error", as on the Dec 8 community hosts) and was terminated at 11:01 (about $0.02). Second group-b create refused twice for capacity. Group a: `o17qj5ucwejl6n` (secure, 16 vCPU, created 19:02:16 UTC, GPU check True, 14 workers); group b: `ixsgqb242s71nf` (EU-RO-1, 16 vCPU, created 19:04:01 UTC, GPU check True, 12 workers). Uploads (6 adapters, about 674 MB per pod) took under 2 minutes each, every PUT first try.

Group b finished (`SCORE_EXIT 0` at 19:55:57 UTC), was downloaded with its sha256 checked (766,875 bytes) and terminated; the six `*+ex+r2` folders and the derived `+ex` folders are in `results/baselines/pod/`. Held-out means over 3 seeds (`training/b2_vllm_table.py`):

| Model | Fix | All | Valid | Clear | New (112) |
|---|---|---|---|---|---|
| SFT | none | 73.1 | 92.4 | 83.8 | 38.7 |
| SFT | examples | 72.2 | 92.0 | 82.4 | 44.6 |
| SFT | both | 73.3 | 99.1 | 83.7 | 45.8 |
| SFT → GRPO | none | 75.6 | 93.8 | 86.6 | 39.6 |
| SFT → GRPO | examples | 73.5 | 92.6 | 83.7 | 44.6 |
| SFT → GRPO | both | 74.5 | 99.3 | 84.9 | 45.5 |

Group a was lost. Setup ran slowly (done 19:11:54 UTC); base with retries ended at 19:30:08 (58.04 % held-out, 90.62 % valid) and base with both fixes later reached 59.0 % (89.8 % valid) in the status file, then it moved on to the six adapters. Billing for `o17qj5ucwejl6n` stops at about 20:35 UTC (12:35 PM Pacific), 27 minutes before the on-pod deadline, with no `TAR_DONE` and no failure line; at 1:34 PM `list-pods` was empty and the status URL returned nothing. The cause is not known: the pod script never removes the pod, so it was the host or the platform. Nothing from group a reached the Mac (only status lines were seen), so the base, GRPO and SFT + asking rows with the fixes are missing. The watcher kept polling a vanished pod for an hour; it should treat an unreachable status URL as a failure, and the pod should publish each model's results as soon as it finishes rather than one archive at the end.

Cost: pod A $1.37 (`list-pod-billing`); balance $7.80 → $5.20, so $2.60 in all for the three pods.

Rerun of group a (user's go at 2:03 PM): `training/pod_score_fixes.sh` now serves each scored model as `LABEL.tgz` with a `PART LABEL SHA256 BYTES` status line as soon as it is scored (`8995ff3c`), and the Mac's watcher fetches each part and gives up after 5 failed status polls in a row. Pod `49n3z984yz47zl` (secure, US-IL-1, 21 vCPU, created 22:04:44 UTC = 2:04 PM Pacific, GPU check True, 14 workers): setup 25 s, uploads 20 s, base with retries done 22:20, every model 12 to 15 minutes, `ALL_PUBLISHED` 23:51:17 UTC (3:51 PM), all 8 parts sha256-checked, terminated at 3:52 PM (204, `list-pods` empty). Base with retries scored 58.52 % here against 58.04 % on the lost pod (same code and flags): vLLM batching is not bit-exact, so half a point is run-to-run noise. Balance $5.20 → $3.65 ($1.55); the B2 training-stack scoring cost $4.15 in all.

Full table (`training/b2_vllm_table.py`, which writes `training/results/b2_vllm_table.json`): held-out means over seeds, and exact McNemar against the same models without the fix, pooling each seed's paired tasks (all 2,078 / clear 1,812 / new 112 per seed):

| Model | Fix | All | Valid | Clear | New | Under | vs none: all; clear; new |
|---|---|---|---|---|---|---|---|
| Untrained | none | 48.3 | 72.9 | 52.7 | 29.5 | 18.4 | |
| Untrained | retries | 58.5 | 91.2 | 64.2 | 34.8 | 19.6 | +228/−16, p = 4e-49; +221/−12; +7/−1, p = 0.07 |
| Untrained | both | 59.0 | 89.8 | 64.2 | 43.8 | 23.7 | +359/−137, p = 6e-24; +320/−112; +20/−4, p = 0.002 |
| GRPO | none | 60.9 | 85.6 | 67.2 | 36.6 | 18.0 | |
| GRPO | both | 65.9 | 92.5 | 71.9 | 51.5 | 25.2 | +730/−420, p = 5e-20; +594/−341, p = 1e-16; +52/−2, p = 2e-13 |
| SFT | both | 73.3 | 99.1 | 83.7 | 45.8 | 2.6 | +343/−328, p = 0.59; +322/−328, p = 0.84; +34/−10, p = 4e-4 |
| SFT → GRPO | both | 74.5 | 99.3 | 84.9 | 45.5 | 3.9 | +269/−335, p = 0.008; +239/−335, p = 7e-5; +31/−11, p = 0.003 |
| SFT + asking | none | 86.4 | 94.1 | 85.6 | 48.8 | 92.6 | |
| SFT + asking | both | 86.9 | 97.3 | 85.6 | 52.9 | 95.9 | +264/−234, p = 0.19; +226/−222, p = 0.89; +22/−8, p = 0.016 |

Reading: the twelve examples raise accuracy on new kinds of question for every model (4 to 15 points, all p < 0.02 pooled); retries turn invalid answers valid. Together they add 5 points overall to GRPO and 10.7 to the untrained model, nothing overall to SFT or SFT + asking, and cost SFT → GRPO about 1 point (1.7 on clear tasks). Examples without retries cost every model 1 to 3 points on clear tasks. Pooling seeds treats three seeds' answers to one task as separate pairs, so the p-values are optimistic where seeds agree.

## One model for editing and selective asking: SFT on two_skill data (Dec 27, Pacific)

Goal: one 4B model that writes the edit when the request is clear, asks when the missing detail changes the answer, and says "no change" without asking when it does not. `SFT_DATA=two_skill GRPO_STEPS=0 CAND=no bash training/pod_b1_run.sh 1 14 SECRET [smoke]`, code `9afe064f`, started from the container start command. Approved cap for both pods: $4.45. Guards: on-pod deadline plus RunPod's own `stopAt`.

**Smoke test.** Pod `91sv74abxcr17k`: RTX 4090, 16 vCPU, EU-RO-1, secure, host CUDA 13.2, $0.89/hr, 50 GB disk; created 06:12:24 UTC (Dec 27, 10:12 PM Pacific), on-pod deadline 3,600 s. Setup done 06:13:29, training 06:19:12, benchmark scoring 06:26:04, pair scoring 06:28:30, archive 06:28:56, all exit 0. The 20 longest rows (up to 9,000 prompt tokens) trained without a memory error, 61 s for one epoch; plan-view rows 874 of 943 fit. Terminated about 06:33 UTC; archive not kept (20 rows, 1 epoch: the scores mean nothing). Balance $23.60 -> $23.29, so **$0.31**.

**Full run, seed 1.** Pod `ldussylxws4t2b`: same type, place and price; created 06:33:35 UTC (10:33 PM Pacific), on-pod deadline 14,400 s (cap $3.56). GPU check True, setup done 06:34:36. Expected about 2.5 hours. Results of the full run (seed 1; training 95 min, all steps exit 0, pod ended 12:59 AM Pacific Dec 28, balance $23.29 to $21.13 = $2.16):

| | Untrained 4B | SFT + asking (seeds 1, 2, 3) | Two-skill, seed 1 |
|---|---|---|---|
| Benchmark, held-out templates | 48.3 | 86.2, 84.7, 88.5 | 88.9 |
| State-swap pairs passed, held-out models (173) | 0.0 | not run | 2.9 |
| State-swap pairs passed, training models, new worlds (102) | 0.0 | not run | 1.0 |
| Clear requests in the plan-view prompt (400) | 45.5 | not run | 82.8 |

- Editing held up. Selective asking was not learned: the model answers "no change" to nearly every vague plan-view request, on both
  sides of a pair (held-out: asks on 6.4 % of partners and 6.9 % of controls). 100 % right on controls is that fixed answer, not skill.
- Not a data fault: 308 partners and 308 controls before the length filter, and on all 111 held-out cap pairs of tiers A and B a
  plain lookup of one number in the plan text separates the two sides.
- 22 of the 400 clear requests (drone_network) were longer than 16,000 tokens and count as wrong; 331 of the 378 that fit are right (87.6 %).
- Archive download: the proxy sometimes ignores a Range request and sends the whole file (HTTP 200), so size-checked parts loop.
  Next time fetch the file whole and check its sha256.

**Second run: write the plan value first (Dec 28, Pacific).** The only change: answers to vague plan-view requests start with
`"plan_says"`, the plan entries the request is about, copied from the plan text the model sees; then `ask` or `no_change`. The
prompt asks for the same. The written fact alone separates every cap and threshold pair of all three sets (tested). Same data,
seed, epochs and guards. Approved cap for trial and full run: $4.45. If this also fails, asking stays the short section.

## Problems hit, in order

1. `check_gpu.py` said `not sm_89` on the RTX 4090: a false alarm, fixed in `da6e3a8` (an `sm_86` build runs on `sm_89`).
2. `unsloth` and `vllm` did not import: mixed CUDA builds from `pip`. Fix: a fresh venv with `uv ... --torch-backend=auto`.
3. `RuntimeError: Unsloth: vLLM >= 0.28 moved bitsandbytes out of tree`: fix `uv pip install vllm-bnb-plugin`; in `training/requirements.txt` since `472daa5`.
4. `sessions should be nested with care`: already inside tmux; run the command there.
