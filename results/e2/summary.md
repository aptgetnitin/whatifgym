# E2: do untrained models ask only when it matters?

Question-sensitive planner, cost ask policy (0.05 per question). 481 ask-relevant current under-specified tasks and 177 twins (5 current + 172 extra). Accuracy = the final scenario's result matches the gold result. Ollama settings as the published baselines.

## Ask rate, accuracy, reward

| model | condition | twins: ask | twins: acc | twins: reward | ask-rel.: ask | ask-rel.: acc | ask-rel.: reward | ask-rel.: acc not asked |
|---|---|---|---|---|---|---|---|---|
| qwen3:4b-instruct-2507-q4_K_M | default_examples | 20.3 % | 61.0 % | 0.683 | 33.3 % | 11.4 % | 0.173 | 3.7 % |
| qwen3:14b | default_examples | 42.4 % | 52.0 % | 0.574 | 48.4 % | 20.6 % | 0.259 | 2.4 % |
| qwen3:8b | default_examples | 36.2 % | 63.8 % | 0.703 | 51.3 % | 24.3 % | 0.300 | 6.4 % |
| gpt-oss:20b | default_examples | 98.3 % | 27.7 % | 0.292 | 98.5 % | 24.1 % | 0.256 | 0.0 % |
| qwen3:4b-instruct-2507-q4_K_M | all_examples | 57.1 % | 55.9 % | 0.608 | 74.8 % | 29.7 % | 0.335 | 2.5 % |
| qwen3:14b | all_examples | 62.2 % | 58.2 % | 0.629 | 68.4 % | 33.5 % | 0.376 | 4.0 % |

## Questions on ask-relevant tasks (asked episodes only)

Informative = at least one planner reply revealed a slot (which row/scope, how much, or both); full detail = the replies together gave both; partial = only one of the two; vague = every reply was the request to be specific.

| model | condition | asked | informative | first reply: both / entity / amount / vague | questions per episode | acc after informative (n) | of which full detail (n) | partial detail (n) | acc after vague only (n) |
|---|---|---|---|---|---|---|---|---|---|
| qwen3:4b-instruct-2507-q4_K_M | default_examples | 160 | 96.9 % | 20 / 57 / 8 / 75 | 1.96 | 27.7 % (155) | 51.3 % (76) | 5.1 % (79) | 0.0 % (5) |
| qwen3:14b | default_examples | 233 | 92.7 % | 56 / 76 / 25 / 76 | 1.70 | 43.1 % (216) | 79.5 % (83) | 20.3 % (133) | 0.0 % (17) |
| qwen3:8b | default_examples | 247 | 96.8 % | 84 / 82 / 5 / 76 | 1.61 | 42.7 % (239) | 59.6 % (156) | 10.8 % (83) | 0.0 % (8) |
| gpt-oss:20b | default_examples | 474 | 80.4 % | 105 / 123 / 106 / 140 | 2.50 | 30.4 % (381) | 38.7 % (173) | 23.6 % (208) | 0.0 % (93) |
| qwen3:4b-instruct-2507-q4_K_M | all_examples | 360 | 98.3 % | 194 / 112 / 12 / 42 | 1.73 | 39.6 % (354) | 56.2 % (235) | 6.7 % (119) | 0.0 % (6) |
| qwen3:14b | all_examples | 329 | 88.4 % | 126 / 99 / 27 / 77 | 1.70 | 53.3 % (291) | 84.7 % (150) | 19.9 % (141) | 0.0 % (38) |

## Against the published episodes on the same 481 ask-relevant tasks

Published = insensitive planner (any question gets the full precise statement), required policy; accuracy replayed for the true result of the final scenario.

| model | published: ask | published: acc | published: acc after asking | sensitive: ask | sensitive: acc | sensitive: acc after asking |
|---|---|---|---|---|---|---|
| qwen3:4b-instruct-2507-q4_K_M | 32.9 % | 22.2 % | 62.0 % | 33.3 % | 11.4 % | 26.9 % |
| qwen3:14b | 48.6 % | 43.0 % | 86.3 % | 48.4 % | 20.6 % | 39.9 % |
| qwen3:8b | 47.0 % | 36.2 % | 70.8 % | 51.3 % | 24.3 % | 41.3 % |
| gpt-oss:20b | 99.4 % | 68.0 % | 68.4 % | 98.5 % | 24.1 % | 24.5 % |

## All 12 examples (with the ask example) vs the default two: paired exact McNemar

| model | set | asked: lost / gained (p) | correct: lost / gained (p) |
|---|---|---|---|
| qwen3:4b-instruct-2507-q4_K_M | twin | 0 / 65 (0) | 36 / 27 (0.314) |
| qwen3:4b-instruct-2507-q4_K_M | ask_relevant | 7 / 207 (0) | 29 / 117 (0) |
| qwen3:14b | twin | 0 / 35 (0) | 17 / 28 (0.135) |
| qwen3:14b | ask_relevant | 8 / 104 (0) | 37 / 99 (0) |
