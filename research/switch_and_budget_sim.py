"""How should the system (a) switch to a better trade and (b) spend the KSh 500 above the floor?
Real data 2010-2026; one 0.01-lot position; bank at +KSh 1,000; floor KSh 4,500 halts trading.
Usage: QUANTLAB_LOCAL_DATA=data python research/switch_and_budget_sim.py"""
import nbformat, matplotlib, numpy as np, pandas as pd
matplotlib.use("Agg")
nb = nbformat.read("notebooks/Rigz_QuantLab_Research.ipynb", 4)
g = {}
cs = [c.source for c in nb.cells if c.cell_type == "code"]
for src in [cs[0], cs[1], cs[2].split('print(f"📌')[0], cs[3]]:
    exec("\n".join(l for l in src.splitlines() if not l.startswith("!")), g)
px = g["px"]; P, n, BU, QU, Cr, DAYS = g["P"], g["n"], g["BU"], g["QU"], g["Cr"], g["DAYS"]
COST, UNITS, MARKUP, K = g["COST"], g["UNITS"], g["MARKUP"], g["KSH_PER_USD"]
cols = list(px.columns)
rd = lambda f: pd.concat({p: pd.read_csv(f"data/fx/{p}.csv", index_col="date", parse_dates=True)[f] for p in cols},
                         axis=1).reindex(px.index).ffill().to_numpy()
O, H, L = rd("open"), rd("high"), rd("low")
S = np.sign(px / px.shift(252) - 1).to_numpy()
MOM = np.abs(g["mom"].to_numpy())
CAP = 5000 / K

def run(i0, horizon, stop_ksh, hyst, cooldown=21, floor_ksh=4500, bank_ksh=1000):
    pot, vault, pos, ban = CAP, 0.0, None, {}
    floor, bank, stop_cap = floor_ksh / K, bank_ksh / K, stop_ksh / K
    trades = 0
    for i in range(i0, min(n - 1, i0 + horizon)):
        ok = [j for j in range(len(cols)) if S[i, j] != 0 and not np.isnan(MOM[i, j]) and ban.get(j, -1) < i]
        best = max(ok, key=lambda j: MOM[i, j]) if ok else None
        if pos:
            j0, sd0, e0, sl_usd = pos
            keep = S[i, j0] == sd0 and ban.get(j0, -1) < i
            if keep and best is not None and best != j0 and MOM[i, best] <= MOM[i, j0] + hyst:
                best = j0
            if not keep or best != j0:
                pot += sd0 * UNITS * (P[i, j0] - e0) * QU[i, j0] - COST * UNITS * BU[i, j0]; pos = None
                if pot > CAP: vault += pot - CAP; pot = CAP
                if pot <= floor + 1e-9: return (pot + vault) * K, True, trades
        if pos is None and best is not None:
            room = pot - floor
            sl_usd = min(stop_cap, room)
            if sl_usd * K < 50: return (pot + vault) * K, True, trades      # no workable room left
            pos = (best, S[i, best], P[i, best], sl_usd); pot -= COST * UNITS * BU[i, best]; trades += 1
        if pos is None: continue
        j, sd, e, sl_usd = pos
        if not np.isnan(Cr[i, j]): pot += (sd * Cr[i, j] - MARKUP) * UNITS * BU[i, j] * DAYS[i] / 365
        q = QU[i + 1, j]
        tp = e + sd * bank / (UNITS * q); sl = e - sd * sl_usd / (UNITS * q)
        o, hi, lo = O[i + 1, j], H[i + 1, j], L[i + 1, j]
        worst, best_px = (lo, hi) if sd > 0 else (hi, lo)
        x = None
        if (worst - sl) * sd <= 0:
            x = o if (o - sl) * sd <= 0 else sl; ban[j] = i + 1 + cooldown
        elif (best_px - tp) * sd >= 0:
            x = tp
        if x is not None:
            pot += sd * UNITS * (x - e) * q - COST * UNITS * BU[i + 1, j]; pos = None
            if pot > CAP: vault += pot - CAP; pot = CAP
            if pot <= floor + 1e-9: return (pot + vault) * K, True, trades
    end = min(n - 1, i0 + horizon)
    unr = pos[1] * UNITS * (P[end, pos[0]] - pos[2]) * QU[end, pos[0]] if pos else 0
    return (pot + unr + vault) * K, False, trades

starts = [i for i in range(300, n - 60, 21) if i + 126 < n and px.index[i] >= pd.Timestamp("2010-01-01")]
def table(rules, horizon):
    rows = []
    for name, kw in rules:
        for lo, hi in (("2010", "2017"), ("2018", "2026")):
            ss = [i for i in starts if lo <= str(px.index[i].year) <= hi]
            r = [run(i, horizon, **kw) for i in ss]; w = np.array([x[0] for x in r])
            rows.append(dict(rule=name, period=f"{lo}-{hi}", mean=w.mean(), median=np.median(w),
                             p_gain=np.mean(w > 5000), floor_hit=np.mean([x[1] for x in r]),
                             trades=np.mean([x[2] for x in r])))
    return pd.DataFrame(rows)

if __name__ == "__main__":
    pd.set_option("display.width", 220)
    budget = [(f"stop {s} ({500 // s} tries)", dict(stop_ksh=s, hyst=0.0)) for s in (500, 250, 167)]
    print("== Risk budget, 6 months ==\n", table(budget, 126).round(2).to_string(index=False))
    sw = [(f"switch margin {h}σ", dict(stop_ksh=500, hyst=h)) for h in (0.0, 0.25, 0.5, 1.0, 99.0)]
    print("\n== Switching, 6 months ==\n", table(sw, 126).round(2).to_string(index=False))
