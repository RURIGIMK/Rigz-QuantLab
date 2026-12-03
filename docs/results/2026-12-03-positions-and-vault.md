# Number of positions, and the profit vault — 2026-12-03

12-month trend strategy, KSh 5,000, min lot per position, swap included; starts every month 2007–2026.

| Positions | Doubled 2007–16 | Doubled 2017–26 | Wiped (all) | Median days to double | Median days to wipe |
|---|---|---|---|---|---|
| 1 (~28x) | 0.46 | **0.49** | **0.52** | 40 | 26 |
| 2 (~56x) | 0.47 | 0.42 | 0.56 | 14 | 12 |
| 3 (~84x) | 0.44 | 0.46 | 0.55 | 9 | 8 |

More positions = same or worse odds, more wipe-outs, ~3-4x faster resolution. Fails the
pick/check rule; keep 1 position.

Profit vault (enabled): trading capital fixed at KSh 5,000. Realised profit above it is swept to
the vault each run; at the 2x target all positions close, the profit is banked and a new round
starts with KSh 5,000. Losses are never refilled from the vault.
