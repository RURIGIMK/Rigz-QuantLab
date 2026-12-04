import os, nbformat, matplotlib, numpy as np, pandas as pd
matplotlib.use("Agg")
nb = nbformat.read("notebooks/Rigz_QuantLab_Research.ipynb", 4)
g = {}
cs = [c.source for c in nb.cells if c.cell_type == "code"]
for src in [cs[0], cs[1], cs[2].split('print(f"📌')[0], cs[3]]:
    exec("\n".join(l for l in src.splitlines() if not l.startswith("!")), g)
px = g["px"]; P, n, BU, QU, Cr, DAYS = g["P"], g["n"], g["BU"], g["QU"], g["Cr"], g["DAYS"]
COST, UNITS, MARKUP, START, K = g["COST"], g["UNITS"], g["MARKUP"], g["START"], g["KSH_PER_USD"]
cols = list(px.columns)
H = pd.concat({p: pd.read_csv(f"data/fx/{p}.csv", index_col="date", parse_dates=True)["high"] for p in cols}, axis=1).reindex(px.index).ffill().to_numpy()
L = pd.concat({p: pd.read_csv(f"data/fx/{p}.csv", index_col="date", parse_dates=True)["low"] for p in cols}, axis=1).reindex(px.index).ffill().to_numpy()
S = (np.sign(px / px.shift(252) - 1)).to_numpy()
mom = g["mom"].to_numpy()
score = np.nan_to_num(np.abs(S) + 0.001 * np.abs(mom), nan=-1e9)

O = pd.concat({p: pd.read_csv(f"data/fx/{p}.csv", index_col="date", parse_dates=True)["open"] for p in cols}, axis=1).reindex(px.index).ffill().to_numpy()

def run(i0, horizon, bank_ksh, stop_ksh, cooldown, intraday=True):
    pot, vault, pos, ban = START, 0.0, None, {}
    bank, stop = (bank_ksh or 1e9) / K, (stop_ksh or 1e9) / K
    trades = stops = 0
    end = min(n - 1, i0 + horizon)
    for i in range(i0, end):
        cand = [j for j in np.argsort(-score[i]) if score[i, j] > -1e8 and S[i, j] != 0 and ban.get(j, -1) < i]
        tgt = (cand[0], S[i, cand[0]]) if cand else None
        if pos and (tgt is None or (pos[0], pos[1]) != tgt):
            pot += pos[1] * UNITS * (P[i, pos[0]] - pos[2]) * QU[i, pos[0]] - COST * UNITS * BU[i, pos[0]]
            pos = None
        if pos is None and tgt:
            pos = (tgt[0], tgt[1], P[i, tgt[0]]); pot -= COST * UNITS * BU[i, tgt[0]]; trades += 1
        if pos is not None:
            j, sd, e = pos
            if not np.isnan(Cr[i, j]): pot += (sd * Cr[i, j] - MARKUP) * UNITS * BU[i, j] * DAYS[i] / 365
            q = QU[i + 1, j]
            tp = e + sd * bank / (UNITS * q); sl = e - sd * stop / (UNITS * q)
            if intraday:
                o, hi, lo = O[i + 1, j], H[i + 1, j], L[i + 1, j]
            else:
                o = hi = lo = P[i + 1, j]
            worst = lo if sd > 0 else hi; best = hi if sd > 0 else lo
            exit_px = None
            if (worst - sl) * sd <= 0:                        # stop touched (checked first: pessimistic)
                exit_px = o if (o - sl) * sd <= 0 else sl      # gap through stop fills at the open
                stops += 1; ban[j] = i + 1 + cooldown
            elif (best - tp) * sd >= 0:
                exit_px = tp
            if exit_px is not None:
                pot += sd * UNITS * (exit_px - e) * q - COST * UNITS * BU[i + 1, j]; pos = None
                if pot > START: vault += pot - START; pot = START
        unr = pos[1] * UNITS * (P[i + 1, pos[0]] - pos[2]) * QU[i + 1, pos[0]] if pos else 0
        if pot + unr <= .15 * START:
            return (max(pot + unr, 0) + vault) * K, True, trades, stops
    return (pot + unr + vault) * K, False, trades, stops

starts = [i for i in range(300, n - 60, 21) if i + 252 < n and px.index[i] >= pd.Timestamp("2010-01-01")]
rows = []
for name, b, s, cd, intra in [("Current: bank at 10k, no stop", 5000, None, 0, True),
                       ("Bank 1,000, no stop", 1000, None, 0, True),
                       ("Bank 1,000, no stop (close-only)", 1000, None, 0, False),
                       ("Bank 1,000 + stop 500, retry same", 1000, 500, 0, True),
                       ("Bank 1,000 + stop 500, skip pair 5d", 1000, 500, 5, True),
                       ("Bank 1,000 + stop 500, skip pair 21d", 1000, 500, 21, True),
                       ("Bank 1,000 + stop 500, skip 21d (close-only)", 1000, 500, 21, False)]:
    r = [run(i, 252, b, s, cd, intra) for i in starts]
    w = np.array([x[0] for x in r])
    rows.append(dict(rule=name, median=np.median(w), mean=w.mean(), p10=np.percentile(w, 10),
                     below5k=np.mean(w < 5000), above6k=np.mean(w >= 6000), floor=np.mean([x[1] for x in r]),
                     trades=np.mean([x[2] for x in r]), stops=np.mean([x[3] for x in r])))
pd.set_option("display.width", 200)
print(pd.DataFrame(rows).round(2).to_string(index=False))
# split halves for the chosen

# out-of-sample halves for each rule
for name, b, s, cd, intra in [("Bank 1,000, no stop", 1000, None, 0, True), ("Bank 1,000 + stop 500, skip 21d", 1000, 500, 21, True)]:
    for lo, hi in (("2010", "2017"), ("2018", "2026")):
        ss = [i for i in starts if pd.Timestamp(lo) <= px.index[i] < pd.Timestamp(str(int(hi) + 1))]
        w = np.array([run(i, 252, b, s, cd, intra)[0] for i in ss])
        print(f"{name:34} {lo}-{hi}: median {np.median(w):6,.0f} mean {w.mean():6,.0f} below5k {np.mean(w<5000):.0%} n={len(ss)}")
