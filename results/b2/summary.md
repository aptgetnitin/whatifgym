# B2: cheap non-RL fixes for the 4B model

Ollama `qwen3:4b-instruct-2507-q4_K_M`, the 2078 template tasks of the 14 held-out base models, default ask policy and planner. Baseline = the published Ollama run (results/baselines/local). McNemar: exact, paired, lost = right in the baseline and wrong here.

| condition | n | accuracy | baseline acc (same tasks) | valid | baseline valid | mean reward | lost / gained | McNemar p |
|---|---|---|---|---|---|---|---|---|
| baseline | 2078 | 41.4 % | | 66.8 % | | 0.473 | | |
| retry2 | 2078 | 49.2 % | 41.4 % | 82.9 % | 66.8 % | 0.566 | 13 / 176 | 0 |
| all_examples | 2078 | 46.0 % | 41.4 % | 63.6 % | 66.8 % | 0.521 | 171 / 267 | 5e-06 |
| retry2_all_examples | 2078 | 54.3 % | 41.4 % | 81.3 % | 66.8 % | 0.619 | 126 / 394 | 0 |

Retries: episodes whose first scenario was invalid and were re-asked with the validator's errors.

| condition | episodes retried | extra model calls | final valid | final correct |
|---|---|---|---|---|
| retry2 | 680 | 1096 | 337 | 158 |
| retry2_all_examples | 723 | 1162 | 368 | 172 |

## Accuracy by family

| family | baseline | retry2 | all_examples | retry2_all_examples |
|---|---|---|---|---|
| chained_scenario | 65.3 % | 69.5 % | 60.3 % | 63.7 % |
| data_change | 68.2 % | 74.9 % | 65.9 % | 76.0 % |
| fixed_decision | 50.6 % | 57.5 % | 52.9 % | 57.5 % |
| infeasible_request | 33.0 % | 42.3 % | 44.5 % | 53.3 % |
| logical_rule | 14.1 % | 17.6 % | 19.0 % | 24.4 % |
| new_limit | 64.1 % | 72.7 % | 65.1 % | 72.7 % |
| objective_change | 42.3 % | 50.0 % | 53.1 % | 63.8 % |
| relative_rule | 7.5 % | 30.0 % | 3.3 % | 24.2 % |
| relax_remove | 58.9 % | 75.0 % | 67.9 % | 73.2 % |
| under_specified | 17.3 % | 17.7 % | 42.5 % | 47.7 % |
