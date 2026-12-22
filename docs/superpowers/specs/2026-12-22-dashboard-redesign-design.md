# Dashboard redesign: trading desk with inspection checks

Approved by the account holder on 2026-12-22 from static mockups.

## Intent
The dashboard looked too plain, and the most serious warning could sit far below a blue "beat buy and hold" box.
Make it more presentable and easier to use, with whether a result can be trusted stated first.

## Goals
- Results page: a verdict band (stamp and tally), then tabs; the Overview shows statistics, charts, trust checks and latest trades together.
- One look on every page: same navigation, tables and colours. Dark is the default; the light/dark button stays.
- Narrow screens: columns stack.

## Non-goals
- No change to any calculation, test, flag or saved file.
- No JavaScript build, no new dependency, no web fonts.
- No restructure of the New backtest, Strategies, Research or Data pages (restyle only).

## Verdict rules (display only)
| Verdict | When |
|---|---|
| Failed | any serious (high) finding |
| Caution | no serious finding, but a moderate one or a test that did not run |
| Passed | every test ran with no serious or moderate finding |
| Not checked | the run was never validated |

A finding is a flag of kind "finding". Data notes are about the price data and do not count, as for the existing
evidence rating, which stays and is shown beside the verdict. The optional synthetic test does not count as "not run".

## Approaches
1. Restyle only: quick, but warnings stay buried.
2. Restructure the results page and restyle the rest on the current stack. **Chosen.**
3. Rebuild in React: breaks the no-build rule.
Four looks were mocked up (Apple style, trading desk, research report, inspection sheet); the holder chose the
trading desk combined with the inspection sheet.
