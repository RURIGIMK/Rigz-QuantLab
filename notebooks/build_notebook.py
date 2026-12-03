"""Builds notebooks/Rigz_QuantLab_Research.ipynb (run: python notebooks/build_notebook.py)."""
import nbformat as nbf

nb = nbf.v4.new_notebook()
md, code = nbf.v4.new_markdown_cell, nbf.v4.new_code_cell
C = []

C.append(md("""# 📈 Rigz QuantLab: Research Notebook

**What this is:** the research behind the autonomous forex strategy trading the Pepperstone demo account.
Run it top to bottom (*Runtime → Run all*). It downloads its own data, so it needs no setup.

| Section | What you get |
|---|---|
| 1. Data | 10 currency pairs (daily, 2005→today) + short-term interest rates |
| 2. Today's signal | Which pair the strategy holds today, and why |
| 3. The strategy | 12-month trend, one minimum-size position, swap included |
| 4. The odds | KSh 5,000 started every month since 2007: how often it doubles vs. gets wiped out |
| 5. Variants | Every alternative we tested, judged on data it was never tuned on |
| 6. Honest verdict | What backs it, what doesn't |

> ⚠️ This is a high-leverage experiment (~28× at KSh 5,000), roughly a coin flip per round. Demo first; only ever trade money you can lose."""))

C.append(code("""#@title Setup
!pip -q install yfinance > /dev/null
import os, io, warnings, urllib.request
import numpy as np, pandas as pd, matplotlib.pyplot as plt
warnings.filterwarnings("ignore")
plt.rcParams.update({"figure.figsize": (11, 4.2), "axes.spines.top": False, "axes.spines.right": False,
                     "axes.grid": True, "grid.alpha": .25, "font.size": 11})
KSH_PER_USD, START_KSH = 129.0, 5000
START = START_KSH / KSH_PER_USD          # KSh 5,000 in USD
UNITS, COST, MARKUP = 1000, 0.00012, 0.01   # 0.01 lot; ~1.2 bps per side; 1%/yr swap markup
PAIRS = ["EURUSD","GBPUSD","USDJPY","AUDUSD","USDCAD","USDCHF","NZDUSD","EURJPY","EURGBP","GBPJPY"]
RATES = {"USD":"IR3TIB01USM156N","EUR":"IR3TIB01EZM156N","GBP":"IR3TIB01GBM156N","JPY":"IR3TIB01JPM156N",
         "AUD":"IR3TIB01AUM156N","CAD":"IR3TIB01CAM156N","CHF":"IR3TIB01CHM156N","NZD":"IR3TIB01NZM156N"}
print("ready")"""))

C.append(md("## 1. Data\nDaily closes from Yahoo Finance; monthly 3-month interest rates from the St. Louis Fed (FRED). Rates are lagged 2 months so the strategy only ever uses figures that were already published."))
C.append(code("""#@title Download prices and interest rates
LOCAL = os.environ.get("QUANTLAB_LOCAL_DATA")      # offline testing only
def load_pair(p):
    if LOCAL:
        return pd.read_csv(f"{LOCAL}/fx/{p}.csv", index_col="date", parse_dates=True)["close"]
    import yfinance as yf
    s = yf.Ticker(p + "=X").history(start="2005-01-01")["Close"]
    s.index = pd.to_datetime(s.index).tz_localize(None).normalize()
    return s
px = pd.concat({p: load_pair(p) for p in PAIRS}, axis=1).dropna()
px = px[px.index.dayofweek < 5]
px = px[~px.index.duplicated(keep="last")]

def load_rate(ccy, series):
    if LOCAL:
        df = pd.read_csv(f"{LOCAL}/rates/{ccy}.csv", parse_dates=["date"])
    else:
        raw = urllib.request.urlopen(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series}", timeout=30).read()
        df = pd.read_csv(io.BytesIO(raw)); df.columns = ["date", "rate"]; df["date"] = pd.to_datetime(df["date"])
    s = pd.to_numeric(df.set_index("date")["rate"], errors="coerce").dropna() / 100
    s.index = s.index + pd.DateOffset(months=2)          # publication lag
    return s
r = pd.DataFrame({c: load_rate(c, s) for c, s in RATES.items()})
rates = r.reindex(r.index.union(px.index)).ffill().reindex(px.index)
carry = pd.DataFrame({p: rates[p[:3]] - rates[p[3:]] for p in PAIRS}, index=px.index)
print(f"{len(px):,} trading days, {px.index[0].date()} → {px.index[-1].date()}")
(px / px.iloc[0]).plot(title="Currency pairs, growth of 1 since 2005", lw=1, legend=False); plt.show()"""))

C.append(md("## 2. Today's signal\nThe strategy holds **one** position: the pair with the strongest 12-month trend, in the trend's direction. Ties are broken by 3-month risk-adjusted momentum."))
C.append(code("""#@title What the strategy holds today, and why
ret12 = px / px.shift(252) - 1
mom = (px / px.shift(63) - 1) / px.pct_change().rolling(63).std()
sig = np.sign(ret12)
score = (sig.abs() + 0.001 * mom.abs())
today = score.iloc[-1].sort_values(ascending=False)
pick = today.index[0]; side = "SHORT" if sig[pick].iloc[-1] < 0 else "LONG"
tbl = pd.DataFrame({"12-month return": ret12.iloc[-1], "3m risk-adj. move (σ)": mom.iloc[-1],
                    "swap per year (carry)": carry.iloc[-1]}).loc[today.index]
print(f"📌 Today: {side} {pick}  (12-month move {ret12[pick].iloc[-1]:+.1%})")
display(tbl.style.format({"12-month return": "{:+.1%}", "3m risk-adj. move (σ)": "{:+.1f}",
                          "swap per year (carry)": "{:+.2%}"}).background_gradient(subset=["12-month return"], cmap="RdYlGn"))
ax = px[pick].iloc[-300:].plot(title=f"{pick}: last 300 trading days", color="#2c7fb8")
ax.axvline(px.index[-253], ls="--", c="grey"); ax.text(px.index[-253], ax.get_ylim()[1], " 12 months ago", va="top")
plt.show()"""))

C.append(md("## 3. The strategy, simulated\nOne 0.01-lot position (1,000 units of the base currency, ~US$1,100). P&L is converted to USD each day; costs per switch; **swap accrues daily** (interest differential minus a 1% broker markup). A round ends at **KSh 10,000** (target) or **KSh 750** (margin stop-out)."))
C.append(code("""#@title Simulation engine
P = px.to_numpy(); n, cols = len(px), list(px.columns); Cr = carry.to_numpy()
def usd_per_unit(i, kind):
    row = dict(zip(cols, P[i])); out = []
    for s in cols:
        c = s[:3] if kind == "base" else s[3:]
        out.append(1.0 if c == "USD" else row[c + "USD"] if c + "USD" in row else 1 / row["USD" + c])
    return out
BU = np.array([usd_per_unit(i, "base") for i in range(n)]); QU = np.array([usd_per_unit(i, "quote") for i in range(n)])
DAYS = np.r_[px.index.to_series().diff().dt.days.fillna(1).to_numpy()[1:], 1]

def trend_picks(lookbacks):
    s = sum(np.sign(px / px.shift(lb) - 1) for lb in lookbacks) / len(lookbacks)
    sc = np.nan_to_num((s.abs() + 0.001 * mom.abs()).to_numpy(), nan=-1e9)
    return sc, s.to_numpy()

def simulate(sc, s, i0, npos=1, stop_frac=None, record=False):
    eq, held, entry, wait, path = START, {}, None, 0, []
    order = np.argsort(-sc, axis=1)
    for i in range(i0, n - 1):
        tgt = {}
        if wait > 0: wait -= 1
        else:
            for j in order[i, :npos]:
                if sc[i, j] > -1e8 and np.sign(s[i, j]) != 0: tgt[j] = np.sign(s[i, j])
        for j in set(held) | set(tgt):
            if held.get(j) != tgt.get(j):
                eq -= COST * UNITS * BU[i, j] * ((j in held) + (j in tgt))
        if tgt and tgt != held: entry = eq
        held = tgt
        for j, sd in held.items():
            eq += sd * UNITS * (P[i + 1, j] - P[i, j]) * QU[i + 1, j]
            if not np.isnan(Cr[i, j]): eq += (sd * Cr[i, j] - MARKUP) * UNITS * BU[i, j] * DAYS[i] / 365
        if stop_frac and held and eq <= entry - stop_frac * START: held, wait = {}, 5
        if record: path.append(eq)
        if eq >= 2 * START: return ("doubled", i - i0 + 1, path)
        if eq <= .15 * START: return ("wiped", i - i0 + 1, path)
    return ("open", n - 1 - i0, path)

SC12, S12 = trend_picks((252,))
print("engine ready")"""))

C.append(md("## 4. The odds\nA fresh KSh 5,000 account started at the beginning of every month since 2007."))
C.append(code("""#@title Run every start
starts = list(range(300, n - 60, 21))
res = pd.DataFrame([(px.index[i].date(), *simulate(SC12, S12, i)[:2]) for i in starts], columns=["start", "outcome", "days"])
d, w = (res.outcome == "doubled").mean(), (res.outcome == "wiped").mean()
print(f"Doubled to KSh 10,000: {d:.0%}   |   Wiped out (KSh 750): {w:.0%}   |   still open: {1-d-w:.0%}")
print(f"Median trading days: to double {res[res.outcome=='doubled'].days.median():.0f}, to wipe out {res[res.outcome=='wiped'].days.median():.0f}")
ev = d * 2 * START_KSH + w * .15 * START_KSH + (1 - d - w) * START_KSH
print(f"Expected value of one KSh 5,000 round ≈ KSh {ev:,.0f}")

fig, ax = plt.subplots(1, 2, figsize=(12, 4))
colors = res.outcome.map({"doubled": "#1a9850", "wiped": "#d73027", "open": "#999"})
ax[0].scatter(pd.to_datetime(res.start), res.days, c=colors, s=18)
ax[0].set_title("Each start: green = doubled, red = wiped (y = trading days)")
for o, c in (("doubled", "#1a9850"), ("wiped", "#d73027")):
    ax[1].hist(res[res.outcome == o].days, bins=30, alpha=.6, color=c, label=o)
ax[1].legend(); ax[1].set_title("How long a round lasts"); plt.tight_layout(); plt.show()

# a few example paths
plt.figure(figsize=(11, 4))
for i in starts[::12][:12]:
    o, _, path = simulate(SC12, S12, i, record=True)
    plt.plot(np.array(path) * KSH_PER_USD, color={"doubled": "#1a9850", "wiped": "#d73027"}.get(o, "#999"), lw=1, alpha=.8)
plt.axhline(10000, ls="--", c="#1a9850"); plt.axhline(750, ls="--", c="#d73027"); plt.axhline(5000, c="grey", lw=.8)
plt.title("Example rounds: account in KSh"); plt.xlabel("trading days"); plt.show()"""))

C.append(md("## 5. Variants, judged honestly\nRule fixed in advance: a variant must win on **2007–2016** *and* hold up on **2017–2026**, a period it was never chosen on."))
C.append(code("""#@title Compare every variant
variants = {
    "12-month trend · 1 position (LIVE)": dict(lbs=(252,)),
    "1/3/6/12-month trend":               dict(lbs=(21, 63, 126, 252)),
    "1-month trend":                      dict(lbs=(21,)),
    "12-month · 2 positions (~56x)":      dict(lbs=(252,), npos=2),
    "12-month · stop at −KSh 1,000":      dict(lbs=(252,), stop=.2),
}
rows = []
for name, v in variants.items():
    sc, s = trend_picks(v["lbs"])
    for i in starts:
        o, days, _ = simulate(sc, s, i, npos=v.get("npos", 1), stop_frac=v.get("stop"))
        rows.append((name, px.index[i].year, o, days))
R = pd.DataFrame(rows, columns=["variant", "year", "outcome", "days"])
R["half"] = np.where(R.year <= 2016, "doubled 2007–16", "doubled 2017–26")
T = R.assign(dbl=R.outcome == "doubled").groupby(["variant", "half"]).dbl.mean().unstack()
T["wiped (all)"] = R.assign(x=R.outcome == "wiped").groupby("variant").x.mean()
T["median days to double"] = R[R.outcome == "doubled"].groupby("variant").days.median()
T = T.sort_values("doubled 2017–26", ascending=False)
display(T.style.format({c: "{:.0%}" for c in T.columns if "doubled" in c or "wiped" in c} | {"median days to double": "{:.0f}"})
         .background_gradient(subset=["doubled 2017–26"], cmap="Greens"))
T[["doubled 2007–16", "doubled 2017–26"]].plot.barh(title="Share of KSh 5,000 starts that doubled"); plt.show()"""))

C.append(md("""## 6. Honest verdict

**What backs it:** *time-series momentum*, the tendency of prices that have trended for months to keep trending a little longer, documented across asset classes over a century. In G10 currencies the effect has been **weak since ~2010**; on its own it earns roughly nothing after costs.

**What drives the results you see:** *leverage + bold play*. With a near-zero edge, betting big maximises the chance of reaching a target before going broke. That turns a tiny edge into a fast, roughly **coin-flip** outcome per round.

**Profit vault:** the live system trades a fixed KSh 5,000; realised profit above it is banked, and each time the 2× target is hit the round restarts with KSh 5,000.

**Not financial advice.** Treat any real-money round as money you are fully prepared to lose."""))

nb.cells = C
nb.metadata = {"colab": {"name": "Rigz_QuantLab_Research.ipynb", "provenance": []},
               "kernelspec": {"name": "python3", "display_name": "Python 3"}, "language_info": {"name": "python"}}
nbf.write(nb, "notebooks/Rigz_QuantLab_Research.ipynb")
print("written")
