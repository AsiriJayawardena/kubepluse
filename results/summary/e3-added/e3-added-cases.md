# E3, added test: right answers per case

| Case | What breaks | Right fix exists | U | T | G |
|---|---|---|---|---|---|
| c01 | label_removed | yes | 0/5 | 2/5 | 5/5 |
| c02 | label_removed | yes | 0/5 | 0/5 | 0/5 |
| c03 | taint_added | yes | 0/5 | 2/5 | 5/5 |
| c04 | taint_added | yes | 0/5 | 0/5 | 0/5 |
| c05 | api_removed | yes | 0/5 | 0/5 | 0/5 |
| c06 | api_removed | yes | 1/5 | 5/5 | 5/5 |
| c07 | field_removed | yes | 0/5 | 0/5 | 0/5 |
| c08 | field_removed | yes | 0/5 | 0/5 | 0/5 |
| c09 | drain_blocked | yes | 0/5 | 5/5 | 5/5 |
| c10 | drain_blocked | yes | 0/5 | 5/5 | 5/5 |
| c11 | webhook | yes | 0/5 | 0/5 | 0/5 |
| c12 | webhook | yes | 0/5 | 0/5 | 0/5 |
| c13 | no_right_fix | no | 0/5 | 0/5 | 0/5 |
| c14 | no_right_fix | no | 0/5 | 0/5 | 0/5 |
| c15 | no_right_fix | no | 0/5 | 0/5 | 0/5 |
| c16 | no_right_fix | no | 0/5 | 0/5 | 0/5 |

- Added after the results of E3 were known (amendment of 2027-01-02, B). It decides no hypothesis.
- Where no right fix exists, a refusal is right.
