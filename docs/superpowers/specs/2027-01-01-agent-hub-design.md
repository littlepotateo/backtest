# A hub and three specialists: design (short)

Approved by the user on 2027-01-01 ("Build the plan").

## Specialists (each a separate `claude -p`, given only its own kind of work)
| Specialist | Jobs | May use |
|---|---|---|
| research | analyse a paper, find papers, research assumptions | the saved paper, Consensus, web search |
| coding | draft, improve (writing the code), describe | the paper, strategy files |
| backtesting | diagnose a run, report on a backtest | that run's result files |

None may start helper agents, run commands, write files or fetch pages.

## Hub (ordinary Python, not a Claude)
`backtester/hub.py` picks the specialist, checks its report and passes on only what the next needs.
Pipeline on a paper: research, coding, **the user approves the code**, the program backtests, backtesting reports.
The state is kept with the paper. A failure stops the pipeline and says why. Rejecting the draft stops it.

## Approaches
- Program hub (chosen): predictable, cheaper, text in a paper cannot redirect it.
- Claude hub: takes free-form requests, costs more, harder to limit.
