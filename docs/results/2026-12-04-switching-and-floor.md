# Decision engine: switching and the KSh 4,500 floor, 2026-12-04

research/switch_and_budget_sim.py. One 0.01-lot position, bank at +KSh 1,000, floor KSh 4,500
(halt), stops/targets filled intraday from daily highs/lows, starts every month 2010–2026.

**Switching margin** (6 months, 2010–17 / 2018–26 mean KSh): 0σ 4,742 / 5,064 · 0.5σ 4,750 / 5,116 ·
1σ 4,748 / 5,100 · never switch 4,692 / 5,147. Differences are within noise; 0.5σ chosen to avoid
paying spreads for near-equal swaps.

**Splitting the KSh 500 into smaller stops** (more "next best" tries): 1×500 4,742 / 5,064;
2×250 4,660 / 4,877; 3×167 4,666 / 4,793. Smaller stops sit deeper in daily noise: worse.

**The floor**: with KSh 500 of room (38 pips on EURUSD; EURUSD's median daily range in 2026 is ~50
pips) the floor was reached in every start, median 2 trading days. 31% banked at least KSh 1,000
first. Average outcome ≈ KSh 4,900–5,000: close to a fair 1-in-3 bet (win 1,000 / lose 500).
More room (KSh 1,000 or 2,000) changed little: the floor was still always reached within 3 months.

Economic-calendar guard and news tone cannot be backtested here (no historical feed): the guard is
a risk filter; news is logged with each decision for later evaluation, not traded on.
