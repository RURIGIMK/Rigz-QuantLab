"""Volatility-scaled stops: stop = k × ATR(14) of the pair at entry, enforced at the broker.
After a stop the next-best pair opens with whatever capital is left (vault never used).
One 0.01-lot position; bank at +KSh 1,000 (or at 2× the stop); real data 2010-2026.
Usage: QUANTLAB_LOCAL_DATA=data python research/atr_stop_sim.py"""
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
                         axis=1).reindex(px.index).ffill()
Odf, Hdf, Ldf = rd("open"), rd("high"), rd("low")
tr = pd.concat([(Hdf - Ldf), (Hdf - px.shift()).abs(), (Ldf - px.shift()).abs()]).groupby(level=0).max()
ATR = tr.rolling(14).mean().to_numpy()
O, H, L = Odf.to_numpy(), Hdf.to_numpy(), Ldf.to_numpy()
S = np.sign(px / px.shift(252) - 1).to_numpy()
MOM = np.abs(g["mom"].to_numpy())
CAP = 5000 / K
FILTER = True

def run(i0, horizon, k=None, fixed_ksh=None, tp_mode="fixed", hyst=0.5, cooldown=21, halt_ksh=750, bank_ksh=1000,
        room_frac=1.0, min_atr=0.0):
    pot, vault, pos, ban, trades, stops = CAP, 0.0, None, {}, 0, 0
    for i in range(i0, min(n - 1, i0 + horizon)):
        ok = [j for j in range(len(cols)) if S[i, j] != 0 and not np.isnan(MOM[i, j]) and ban.get(j, -1) < i
              and (not FILTER or (pot - halt_ksh / K) * K >= min_atr * ATR[i, j] * UNITS * QU[i, j] * K)]
        best = max(ok, key=lambda j: MOM[i, j]) if ok else None
        if pos:
            j0, sd0, e0, sl_d, tp_d = pos
            keep = S[i, j0] == sd0
            if keep and best is not None and best != j0 and MOM[i, best] <= MOM[i, j0] + hyst:
                best = j0
            if not keep or best != j0:
                pot += sd0 * UNITS * (P[i, j0] - e0) * QU[i, j0] - COST * UNITS * BU[i, j0]; pos = None
                if pot > CAP: vault += pot - CAP; pot = CAP
        if pot * K <= halt_ksh: return (pot + vault) * K, pot * K, trades, stops, True
        if pos is None and best is not None:
            q = QU[i, best]
            sl_d = k * ATR[i, best] if k else (fixed_ksh / K) / (UNITS * q)
            room_d = (pot - halt_ksh / K) / (UNITS * q)           # a stop may never break the hard floor
            if room_d * UNITS * q * K < 50: return (pot + vault) * K, pot * K, trades, stops, True
            sl_d = min(sl_d, room_d * room_frac if room_d * room_frac >= min_atr * ATR[i, best] else room_d)
            if sl_d < min_atr * ATR[i, best]: return (pot + vault) * K, pot * K, trades, stops, True
            tp_d = (bank_ksh / K) / (UNITS * q) if tp_mode == "fixed" else 2 * sl_d
            pos = (best, S[i, best], P[i, best], sl_d, tp_d); pot -= COST * UNITS * BU[i, best]; trades += 1
        if pos is None: continue
        j, sd, e, sl_d, tp_d = pos
        if not np.isnan(Cr[i, j]): pot += (sd * Cr[i, j] - MARKUP) * UNITS * BU[i, j] * DAYS[i] / 365
        q = QU[i + 1, j]; sl, tp = e - sd * sl_d, e + sd * tp_d
        o, hi, lo = O[i + 1, j], H[i + 1, j], L[i + 1, j]
        worst, bst = (lo, hi) if sd > 0 else (hi, lo)
        x = None
        if (worst - sl) * sd <= 0:
            x = o if (o - sl) * sd <= 0 else sl; ban[j] = i + 1 + cooldown; stops += 1
        elif (bst - tp) * sd >= 0:
            x = tp
        if x is not None:
            pot += sd * UNITS * (x - e) * q - COST * UNITS * BU[i + 1, j]; pos = None
            if pot > CAP: vault += pot - CAP; pot = CAP
    end = min(n - 1, i0 + horizon)
    unr = pos[1] * UNITS * (P[end, pos[0]] - pos[2]) * QU[end, pos[0]] if pos else 0
    return (pot + unr + vault) * K, (pot + unr) * K, trades, stops, False

starts = [i for i in range(300, n - 130, 21) if px.index[i] >= pd.Timestamp("2010-01-01")]

def table(rules, horizon=126):
    rows = []
    for name, kw in rules:
        for lo, hi in (("2010", "2017"), ("2018", "2026")):
            ss = [i for i in starts if lo <= str(px.index[i].year) <= hi]
            r = [run(i, horizon, **kw) for i in ss]
            tot, pot = np.array([x[0] for x in r]), np.array([x[1] for x in r])
            rows.append(dict(rule=name, period=f"{lo}-{hi}", mean_total=tot.mean(), median_total=np.median(tot),
                             own_below_4500=np.mean(pot < 4499), own_below_3000=np.mean(pot < 3000),
                             floor_hit=np.mean(pot <= kw.get("halt_ksh", 750) + 60),
                             trades=np.mean([x[2] for x in r]), stops=np.mean([x[3] for x in r])))
    return pd.DataFrame(rows)

if __name__ == "__main__":
    pd.set_option("display.width", 220)
    rules = [("fixed KSh 500", dict(fixed_ksh=500))]
    rules += [(f"{k}×ATR, TP +1,000", dict(k=k)) for k in (0.5, 1.0, 1.5, 2.0, 3.0)]
    rules += [(f"{k}×ATR, TP 2×stop", dict(k=k, tp_mode="2x")) for k in (1.0, 1.5, 2.0)]
    import sys
    if "--floors" in sys.argv:
        rules = [(f"floor {f:,}: {k}×ATR", dict(k=k, halt_ksh=f)) for f in (4500, 3500, 2500) for k in (1.0, 2.0, 3.0)]
    if "--final" in sys.argv:
        rules = [("3,500: 2×ATR, all room", dict(k=2.0, halt_ksh=3500, min_atr=0.5)),
                 ("3,500: 2×ATR, ≤ half the room", dict(k=2.0, halt_ksh=3500, room_frac=0.5, min_atr=0.5))]
    print(table(rules).round(2).to_string(index=False))
    eu = cols.index("EURUSD"); print("EURUSD ATR14 now (pips):", round(ATR[-1, eu] * 1e4, 1),
                                   "| KSh per pip at 0.01 lot:", round(0.0001 * UNITS * K, 1))
