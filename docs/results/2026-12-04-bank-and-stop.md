# Per-trade banking (+KSh 1,000) and stop-loss (−KSh 500), 2026-12-04

Requested by the account owner: bank every KSh 1,000 of profit, and close any trade that loses
KSh 500, then take the next-best trade. Tested before switching (research/bank_and_stop_sim.py).

Setup: one fresh KSh 5,000 stake started every month 2010–2025 (198 starts), held for one year,
12-month trend, one 0.01-lot position, swap and costs included. Take-profit and stop-loss fill
intraday using daily highs/lows (stop checked first when both are touched). Pre-2010 data
excluded: Yahoo's 2008 series has date-swap glitches (bad ticks on the 8th of several months).

| Rule (1 year) | Median | Mean | Ended < KSh 5,000 |
|---|---|---|---|
| Old: bank at KSh 10,000, no stop | 4,128 | 6,672 | 55% |
| Bank every KSh 1,000, no stop | 5,184 | 6,866 | 48% |
| Bank 1,000 + stop 500, re-enter same pair | 2,165 | 3,205 | 74% |
| Bank 1,000 + stop 500, skip pair 21 days | 2,324 | 3,873 | 72% |

Halves (bank 1,000 + stop 500, skip 21d): 2010–17 median 2,604 (71% below 5k); 2018–26 median
2,132 (73%). Without the stop: 5,152 / 6,739 (48% / 48%).

Close-only marking (no intraday fills) gives lower numbers for every rule but the same ordering:
the stop-loss makes a losing year more likely, because a 500-shilling stop sits inside normal daily
noise (~40 pips on EURUSD) and gets hit ~14 times a year.

Decision: switched to bank 1,000 + stop 500 + 21-day skip at the owner's explicit request, with
the evidence above shared. Rules live in config/accounts.yaml and can be turned off by setting
stop_loss_ksh to null.
