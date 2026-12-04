"""Decision engine for the forex account: rank every trade, decide whether to hold, switch or
wait, watch the economic calendar and the news, and log every decision with its reasons.

What decides a trade (tested on 2010-2026 data, research/switch_and_budget_sim.py):
  * a pair is tradeable only in the direction of its 12-month trend;
  * pairs are ranked by the strength of their 3-month move in units of their own volatility (σ);
  * the current trade is kept unless a challenger is stronger by SWITCH_MARGIN σ (stops the system
    paying spreads to flip between near-equal pairs);
  * a pair stopped out recently is skipped (cooldown), so the next-best pair is taken.

What only guards or informs:
  * economic calendar: no NEW trade within EVENT_WINDOW of a high-impact release for either
    currency (rate decisions, CPI, jobs reports move prices through a tight stop in seconds);
  * news: headlines and the average tone for each currency are recorded with the decision. They do
    not move money until they have shown, on our own logged data, that they predict anything.
"""
from __future__ import annotations

import datetime as dt
import json
import urllib.error
import urllib.parse
import urllib.request

import numpy as np
import pandas as pd

SWITCH_MARGIN = 0.5                      # σ a challenger must beat the current trade by
EVENT_WINDOW = dt.timedelta(hours=2)     # no new trade this close before a high-impact event
EVENT_AFTER = dt.timedelta(minutes=30)   # ... or this soon after one
CALENDAR_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
GDELT_URL = "https://api.gdeltproject.org/api/v2/doc/doc"
NEWS_QUERIES = {
    "USD": '("Federal Reserve" OR "US dollar" OR "US inflation" OR "US jobs")',
    "EUR": '("European Central Bank" OR "euro zone" OR "eurozone economy")',
    "GBP": '("Bank of England" OR "sterling" OR "UK economy")',
    "JPY": '("Bank of Japan" OR "Japanese yen" OR "Japan economy")',
    "AUD": '("Reserve Bank of Australia" OR "Australian dollar")',
    "CAD": '("Bank of Canada" OR "Canadian dollar")',
    "CHF": '("Swiss National Bank" OR "Swiss franc")',
    "NZD": '("Reserve Bank of New Zealand" OR "New Zealand dollar")',
}


# ---------------------------------------------------------------- ranking
def rank(hist: pd.DataFrame, carry: dict[str, float] | None = None) -> pd.DataFrame:
    """Every pair, best first: direction (12-month trend), strength (3-month move / its volatility)."""
    last = hist.iloc[-1]
    trend12 = last / hist.iloc[-253] - 1
    move3 = last / hist.iloc[-64] - 1
    vol = hist.pct_change().iloc[-63:].std()
    strength = (move3 / vol).abs()
    df = pd.DataFrame({"direction": np.where(trend12 < 0, "SHORT", np.where(trend12 > 0, "LONG", "FLAT")),
                       "trend_12m": trend12, "move_3m": move3, "strength": strength})
    if carry:
        df["carry"] = pd.Series(carry)
    df = df[df.direction != "FLAT"].dropna(subset=["strength"])
    return df.sort_values("strength", ascending=False)


def choose(ranking: pd.DataFrame, current: tuple[str, str] | None, banned: list[str],
           margin: float = SWITCH_MARGIN) -> tuple[tuple[str, str] | None, str]:
    """Pick (symbol, direction) and say why."""
    r = ranking.drop(index=[b for b in banned if b in ranking.index])
    if r.empty:
        return None, "no pair has a clear 12-month trend"
    top, top_dir, top_s = r.index[0], r.iloc[0].direction, float(r.iloc[0].strength)
    if current:
        sym, d = current
        if sym in banned:
            return (top, top_dir), f"{sym} is cooling down after a stop; next best is {top} ({top_s:.1f}σ)"
        if sym not in r.index or r.loc[sym].direction != d:
            return (top, top_dir), f"{sym}'s 12-month trend turned; switching to the strongest, {top}"
        cur_s = float(r.loc[sym].strength)
        if top != sym and top_s > cur_s + margin:
            return (top, top_dir), (f"{top} is clearly stronger ({top_s:.1f}σ vs {cur_s:.1f}σ for {sym}, "
                                    f"margin {margin}σ): switching")
        if top != sym:
            return (sym, d), (f"holding {sym} ({cur_s:.1f}σ): {top} is ahead ({top_s:.1f}σ) but not by "
                              f"the {margin}σ needed to pay for a switch")
        return (sym, d), f"holding {sym}: still the strongest trend ({cur_s:.1f}σ)"
    return (top, top_dir), f"strongest trend of all pairs: {top_dir} {top} ({top_s:.1f}σ)"


# ---------------------------------------------------------------- calendar
def fetch_calendar(timeout: float = 15) -> list[dict] | None:
    """This week's and (when published) next week's calendar; None if this week's can't be read."""
    out = None
    for url in (CALENDAR_URL, CALENDAR_URL.replace("thisweek", "nextweek")):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "rigz-quantlab/1.0"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                out = (out or []) + json.loads(r.read())
        except Exception as e:  # noqa: BLE001 - the calendar is a guard, never a reason to crash
            print(f"[brain] calendar {url.rsplit('_', 1)[-1]} unavailable: {e}")
            if out is None:
                return None
    return out


def upcoming_events(calendar: list[dict] | None, currencies: set[str], now: dt.datetime,
                    hours: float = 48, impact: str = "High") -> list[dict]:
    out = []
    for ev in calendar or []:
        if ev.get("impact") != impact or ev.get("country") not in currencies:
            continue
        try:
            t = dt.datetime.fromisoformat(ev["date"])
        except (KeyError, ValueError):
            continue
        if now - EVENT_AFTER <= t <= now + dt.timedelta(hours=hours):
            out.append({"time_utc": t.astimezone(dt.timezone.utc).isoformat(timespec="minutes"),
                        "currency": ev["country"], "title": ev.get("title", ""),
                        "forecast": ev.get("forecast", ""), "previous": ev.get("previous", "")})
    return sorted(out, key=lambda e: e["time_utc"])


def event_block(symbol: str, events: list[dict], now: dt.datetime) -> dict | None:
    """The high-impact event that forbids opening `symbol` right now, if any."""
    ccys = {symbol[:3], symbol[3:]}
    for e in events:
        t = dt.datetime.fromisoformat(e["time_utc"])
        if e["currency"] in ccys and now - EVENT_AFTER <= t <= now + EVENT_WINDOW:
            return e
    return None


# ---------------------------------------------------------------- news
def _get(url: str, timeout: float) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (rigz-quantlab news watch)"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _google_news(query: str, timeout: float) -> list[dict]:
    """Latest headlines from Google News RSS (free, no key)."""
    import xml.etree.ElementTree as ET
    url = ("https://news.google.com/rss/search?" +
           urllib.parse.urlencode({"q": f"{query} when:1d", "hl": "en-US", "gl": "US", "ceid": "US:en"}))
    root = ET.fromstring(_get(url, timeout))
    out = []
    for it in root.iter("item"):
        src = it.find("source")
        out.append({"title": (it.findtext("title") or "")[:160], "url": it.findtext("link") or "",
                    "source": src.text if src is not None else "", "published": it.findtext("pubDate") or ""})
    return out[:3]


def fetch_news(currency: str, timeout: float = 20) -> dict | None:
    """Latest headlines for a currency (Google News) and, when GDELT answers, the average tone
    (-10..+10) of the last 24h of coverage. One attempt each: news never delays trading."""
    q = NEWS_QUERIES.get(currency)
    if not q:
        return None
    out = {"tone": None, "headlines": []}
    try:
        out["headlines"] = _google_news(q.replace('"', ""), timeout)
    except Exception as e:  # noqa: BLE001
        print(f"[brain] headlines for {currency} unavailable: {e}")
    try:
        url = GDELT_URL + "?" + urllib.parse.urlencode({"query": f"{q} sourcelang:english", "timespan": "24h",
                                                        "format": "json", "mode": "timelinetone"})
        tl = json.loads(_get(url, timeout) or b"{}").get("timeline", [])
        pts = [p["value"] for x in tl for p in x.get("data", []) if p.get("value") is not None]
        out["tone"] = round(float(np.mean(pts)), 2) if pts else None
    except Exception as e:  # noqa: BLE001
        print(f"[brain] tone for {currency} unavailable: {e}")
    return out if (out["headlines"] or out["tone"] is not None) else None


# ---------------------------------------------------------------- the decision
def decide(hist: pd.DataFrame, current: tuple[str, str] | None, banned: list[str], now: dt.datetime,
           calendar: list[dict] | None, carry: dict[str, float] | None = None,
           margin: float = SWITCH_MARGIN) -> dict:
    """One full decision: target trade (or none), whether it may be executed now, and why."""
    r = rank(hist, carry)
    pick, why = choose(r, current, banned, margin)
    top3 = list(r.drop(index=[b for b in banned if b in r.index]).index[:3])
    ccys = {c for s in set(top3) | ({current[0]} if current else set()) for c in (s[:3], s[3:])}
    events = upcoming_events(calendar, ccys, now)
    action, blocked = "hold", None
    if pick is None:
        action = "close" if current else "stay flat"
    elif current is None or pick != current:
        blocked = event_block(pick[0], events, now)
        action = ("wait" if blocked else ("switch" if current else "open"))
    reasons = [why]
    if blocked:
        reasons.append(f"waiting: {blocked['currency']} {blocked['title']} at {blocked['time_utc'][11:16]} UTC "
                       "(high-impact release; prices can jump through a stop)")
    if calendar is None:
        reasons.append("economic calendar unavailable this run: no event guard")
    ranking = [{"symbol": s, "direction": row.direction, "strength_sigma": round(float(row.strength), 2),
                "trend_12m": round(float(row.trend_12m), 4), "move_3m": round(float(row.move_3m), 4),
                **({"carry": round(float(row.carry), 4)} if "carry" in row and pd.notna(row.carry) else {}),
                "cooling_down": s in banned} for s, row in r.iterrows()]
    return {"time_utc": now.astimezone(dt.timezone.utc).isoformat(timespec="seconds"),
            "current": f"{current[1]} {current[0]}" if current else None,
            "target": f"{pick[1]} {pick[0]}" if pick else None, "target_pair": pick,
            "action": action, "reasons": reasons, "ranking": ranking, "events_48h": events,
            "currencies": sorted(ccys)}
