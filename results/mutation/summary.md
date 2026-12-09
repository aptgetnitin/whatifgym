# Mutation test: 500 feasible tasks ({'chained_scenario': 56, 'data_change': 56, 'fixed_decision': 56, 'logical_rule': 56, 'new_limit': 56, 'objective_change': 55, 'relative_rule': 55, 'relax_remove': 55, 'under_specified': 55} per family)

Unchanged base plan matches the reference of a task with an accepted mutant: 0 (of 136 such tasks).

## By mutant type

| type | mutants | valid | accepted | accepted % of valid | strict default rejects | strict strong rejects |
|---|---|---|---|---|---|---|
| all | 1465 | 1458 | 218 | 15.0 | 10 | 59 |
| direction | 375 | 375 | 39 | 10.4 | 1 | 4 |
| drop_part | 136 | 136 | 14 | 10.3 | 1 | 4 |
| entity | 330 | 323 | 51 | 15.8 | 3 | 20 |
| magnitude+10 | 312 | 312 | 57 | 18.3 | 2 | 16 |
| magnitude-10 | 312 | 312 | 57 | 18.3 | 3 | 15 |

## By family

| family | mutants | valid | accepted | accepted % of valid | strict default rejects | strict strong rejects |
|---|---|---|---|---|---|---|
| all | 1465 | 1458 | 218 | 15.0 | 10 | 59 |
| chained_scenario | 210 | 210 | 8 | 3.8 | 0 | 3 |
| data_change | 199 | 199 | 35 | 17.6 | 3 | 12 |
| fixed_decision | 130 | 124 | 6 | 4.8 | 0 | 3 |
| logical_rule | 177 | 176 | 57 | 32.4 | 5 | 17 |
| new_limit | 220 | 220 | 32 | 14.5 | 0 | 19 |
| objective_change | 132 | 132 | 34 | 25.8 | 1 | 1 |
| relative_rule | 224 | 224 | 36 | 16.1 | 1 | 2 |
| relax_remove | 2 | 2 | 0 | 0.0 |  |  |
| under_specified | 171 | 171 | 10 | 5.8 | 0 | 2 |

Gold against itself (default): 0 of 136 rejected, 0 with no copy compared.
Gold against itself (strong): 0 of 136 rejected, 0 with no copy compared.
