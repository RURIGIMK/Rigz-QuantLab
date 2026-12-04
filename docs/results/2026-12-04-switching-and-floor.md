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

## Update (same night): volatility-sized stops and a KSh 3,500 floor

research/atr_stop_sim.py. Owner's choices: next-best trade after a stop, vault never used, floor
KSh 3,500. Stop = 2 × the pair's 14-day ATR (best of 1/2/3×ATR under a floor on both 2010–17 and
2018–26), capped at half the room above the floor so a second trade can follow a stop (unless half
would sit inside 0.5×ATR of noise). 6-month results, mean total incl. vault: all-room 4,971 / 5,139;
half-room 4,757 / 5,152; floor reached within 6 months 82% vs 59–63%.
News: headline hawkish/dovish score per currency (Google News RSS); a NEW trade is skipped when the
pair's news bias is ≥ 0.5 against it or a shock story (intervention, emergency, war…) involves its
currencies. Not backtestable; every decision logs the scores so it can be judged on our own data.

## Probability of reaching the floor (live rules; research/floor_probability_run.py)

Only pairs whose stop can sit outside 0.5×ATR of noise are traded. Starts every month 2010–2026:

| Floor | stopped ≤1 week | ≤1 month | ≤3 months | ≤1 year | ended ahead (incl. vault) | avg total |
|---|---|---|---|---|---|---|
| KSh 4,500 | 57% | 84% | 92% | 93% | ~30% | ~KSh 5,050 |
| KSh 3,500 | 40% | 78% | 91% | 94% | ~37% | ~KSh 5,000 |

Both > 50%, so by the owner's rule: floors [4,500, 3,500] — pause at 4,500; 3,500 only after a
manual restart.
