# R1: strict scorer (strong perturbation, K = 3 copies, 60 s per solve)

3718 gold groups; perturbation changes nothing in 22 of them (no float input outside the gold's edits: strict = original there). Run 7210 s.

## Accuracy per agent (all tasks, templates and paraphrases)

| agent | n | original % | strict % | drop pp | rejected / correct % | with timeout | all copies skipped | rejected by error |
|---|---|---|---|---|---|---|---|---|
| gpt-oss-20b | 4636 | 90.03 | 89.62 | 0.41 | 0.46 | 9 | 0 | 0 |
| qwen3-14b | 4636 | 72.63 | 72.0 | 0.63 | 0.86 | 4 | 0 | 0 |
| qwen3-4b | 4636 | 25.52 | 24.78 | 0.73 | 2.87 | 6 | 0 | 0 |
| qwen3-4b-instruct-2507-q4_K_M | 4636 | 44.09 | 43.49 | 0.6 | 1.37 | 2 | 0 | 0 |
| qwen3-8b | 4636 | 59.75 | 58.78 | 0.97 | 1.62 | 3 | 0 | 0 |
| trained-run5-seed1 | 4636 | 63.5 | 62.83 | 0.67 | 1.05 | 3 | 0 | 0 |
| trained-run5-seed2 | 4636 | 63.24 | 62.62 | 0.63 | 0.99 | 3 | 0 | 0 |
| trained-run5-seed3 | 4636 | 62.88 | 62.23 | 0.65 | 1.03 | 3 | 0 | 0 |
| training-base | 4636 | 49.96 | 49.37 | 0.58 | 1.17 | 2 | 0 | 0 |

Ranking original: gpt-oss-20b, qwen3-14b, trained-run5-seed1, trained-run5-seed2, trained-run5-seed3, qwen3-8b, training-base, qwen3-4b-instruct-2507-q4_K_M, qwen3-4b
Ranking strict:   gpt-oss-20b, qwen3-14b, trained-run5-seed1, trained-run5-seed2, trained-run5-seed3, qwen3-8b, training-base, qwen3-4b-instruct-2507-q4_K_M, qwen3-4b
Ranking changes: False

## By family: original % / strict % (drop pp)

| agent | chained_scenario | data_change | fixed_decision | infeasible_request | logical_rule | new_limit | objective_change | relative_rule | relax_remove | under_specified |
|---|---|---|---|---|---|---|---|---|---|---|
| gpt-oss-20b | 97.0 / 96.17 (0.83) | 95.32 / 94.71 (0.6) | 93.69 / 93.51 (0.19) | 93.1 / 92.61 (0.49) | 78.5 / 77.32 (1.18) | 97.57 / 97.57 (0.0) | 91.76 / 91.76 (0.0) | 90.88 / 90.88 (0.0) | 97.83 / 97.83 (0.0) | 67.9 / 67.7 (0.21) |
| qwen3-14b | 79.2 / 78.7 (0.5) | 75.68 / 75.53 (0.15) | 89.42 / 88.87 (0.56) | 87.68 / 87.68 (0.0) | 30.37 / 26.23 (4.14) | 91.48 / 91.48 (0.0) | 74.91 / 74.91 (0.0) | 79.7 / 79.52 (0.19) | 84.78 / 84.78 (0.0) | 41.56 / 41.56 (0.0) |
| qwen3-4b | 45.92 / 45.59 (0.33) | 49.7 / 48.34 (1.36) | 18.55 / 18.18 (0.37) | 9.61 / 8.87 (0.74) | 14.99 / 12.03 (2.96) | 41.18 / 41.18 (0.0) | 20.6 / 19.85 (0.75) | 17.32 / 17.13 (0.19) | 6.52 / 6.52 (0.0) | 0.62 / 0.62 (0.0) |
| qwen3-4b-instruct-2507-q4_K_M | 61.56 / 61.23 (0.33) | 67.22 / 66.47 (0.76) | 56.22 / 55.66 (0.56) | 43.84 / 43.6 (0.25) | 14.2 / 11.64 (2.56) | 66.33 / 66.33 (0.0) | 46.07 / 45.69 (0.37) | 9.12 / 9.12 (0.0) | 57.25 / 55.07 (2.17) | 20.16 / 20.16 (0.0) |
| qwen3-8b | 69.72 / 69.05 (0.67) | 84.14 / 82.78 (1.36) | 61.41 / 61.41 (0.0) | 70.44 / 68.72 (1.72) | 22.88 / 19.33 (3.55) | 71.6 / 70.99 (0.61) | 59.93 / 59.18 (0.75) | 57.73 / 57.36 (0.37) | 55.8 / 55.8 (0.0) | 33.13 / 33.13 (0.0) |
| trained-run5-seed1 | 67.72 / 67.05 (0.67) | 80.06 / 79.0 (1.06) | 86.09 / 85.71 (0.37) | 74.88 / 74.38 (0.49) | 20.91 / 17.95 (2.96) | 79.92 / 79.92 (0.0) | 67.04 / 67.04 (0.0) | 71.14 / 70.95 (0.19) | 71.01 / 71.01 (0.0) | 16.46 / 16.46 (0.0) |
| trained-run5-seed2 | 67.89 / 67.05 (0.83) | 78.85 / 77.79 (1.06) | 85.53 / 85.16 (0.37) | 74.14 / 74.14 (0.0) | 20.12 / 17.36 (2.76) | 82.15 / 82.15 (0.0) | 66.67 / 66.67 (0.0) | 73.74 / 73.56 (0.19) | 68.84 / 68.84 (0.0) | 13.17 / 13.17 (0.0) |
| trained-run5-seed3 | 67.39 / 66.56 (0.83) | 79.31 / 78.1 (1.21) | 84.23 / 84.04 (0.19) | 73.89 / 73.4 (0.49) | 19.53 / 16.96 (2.56) | 81.34 / 81.34 (0.0) | 65.17 / 65.17 (0.0) | 72.25 / 72.07 (0.19) | 71.74 / 71.74 (0.0) | 14.4 / 14.4 (0.0) |
| training-base | 60.23 / 59.4 (0.83) | 68.88 / 67.98 (0.91) | 77.74 / 77.37 (0.37) | 53.2 / 52.96 (0.25) | 15.38 / 12.82 (2.56) | 65.52 / 65.52 (0.0) | 43.82 / 43.82 (0.0) | 34.64 / 34.64 (0.0) | 59.42 / 59.42 (0.0) | 15.84 / 15.84 (0.0) |

## Mutation test (one mutant per gold group)

| family | n | original match | strict rejected | with timeout | other |
|---|---|---|---|---|---|
| all | 3498 | 877 | 121 | 2 | {'original_mismatch': 2619, 'original_timeout': 2} |
| chained_scenario | 448 | 24 | 9 | 0 | {'original_mismatch': 424} |
| data_change | 468 | 60 | 14 | 0 | {'original_mismatch': 408} |
| fixed_decision | 423 | 44 | 16 | 0 | {'original_mismatch': 379} |
| infeasible_request | 324 | 276 | 23 | 1 | {'original_mismatch': 48} |
| logical_rule | 381 | 163 | 26 | 0 | {'original_mismatch': 218} |
| new_limit | 375 | 17 | 6 | 0 | {'original_mismatch': 357, 'original_timeout': 1} |
| objective_change | 217 | 169 | 0 | 1 | {'original_mismatch': 48} |
| relative_rule | 427 | 99 | 14 | 0 | {'original_mismatch': 327, 'original_timeout': 1} |
| under_specified | 435 | 25 | 13 | 0 | {'original_mismatch': 410} |

## False-rejection floor: the gold re-solved against itself

| family | n | original match | strict rejected | with timeout | other |
|---|---|---|---|---|---|
| all | 3718 | 3718 | 1 | 6 |  |
| chained_scenario | 466 | 466 | 1 | 1 |  |
| data_change | 511 | 511 | 0 | 0 |  |
| fixed_decision | 423 | 423 | 0 | 0 |  |
| infeasible_request | 324 | 324 | 0 | 1 |  |
| logical_rule | 381 | 381 | 0 | 0 |  |
| new_limit | 375 | 375 | 0 | 3 |  |
| objective_change | 217 | 217 | 0 | 0 |  |
| relative_rule | 427 | 427 | 0 | 1 |  |
| relax_remove | 108 | 108 | 0 | 0 |  |
| under_specified | 486 | 486 | 0 | 0 |  |

## Equivalent rewrites of the gold

| family | n | original match | strict rejected | with timeout | other |
|---|---|---|---|---|---|
| all | 1128 | 1128 | 5 | 4 |  |
| chained_scenario | 128 | 128 | 1 | 1 |  |
| data_change | 190 | 190 | 0 | 0 |  |
| fixed_decision | 82 | 82 | 0 | 0 |  |
| infeasible_request | 58 | 58 | 0 | 0 |  |
| logical_rule | 381 | 381 | 4 | 0 |  |
| new_limit | 87 | 87 | 0 | 3 |  |
| relative_rule | 93 | 93 | 0 | 0 |  |
| under_specified | 109 | 109 | 0 | 0 |  |

Correct records without a stored scenario: none
