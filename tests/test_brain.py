"""Decision engine on the real FX snapshot."""
import datetime as dt

import pytest

from quantlab import brain, store

NOW = dt.datetime(2026, 12, 7, 12, 0, tzinfo=dt.timezone.utc)


@pytest.fixture(scope="module")
def hist():
    if "EURUSD" not in store.available("fx"):
        pytest.skip("no FX snapshot")
    return store.load_prices("fx", "adj_close")


def test_ranking_follows_the_trend(hist):
    r = brain.rank(hist)
    assert list(r.strength) == sorted(r.strength, reverse=True)
    for s, row in r.iterrows():
        assert (row.direction == "SHORT") == (row.trend_12m < 0)


def test_hold_unless_clearly_better(hist):
    r = brain.rank(hist)
    top, second = r.index[0], r.index[1]
    gap = r.iloc[0].strength - r.iloc[1].strength
    pick, why = brain.choose(r, (second, r.iloc[1].direction), [], margin=gap + 0.01)
    assert pick == (second, r.iloc[1].direction) and "holding" in why
    pick, why = brain.choose(r, (second, r.iloc[1].direction), [], margin=max(gap - 0.01, 0))
    assert pick == (top, r.iloc[0].direction) and "switching" in why


def test_banned_pair_gives_next_best(hist):
    r = brain.rank(hist)
    top = r.index[0]
    pick, why = brain.choose(r, (top, r.iloc[0].direction), [top])
    assert pick[0] == r.index[1] and "cooling down" in why


def test_trend_flip_forces_switch(hist):
    r = brain.rank(hist)
    s = r.index[0]
    wrong = "LONG" if r.iloc[0].direction == "SHORT" else "SHORT"
    pick, why = brain.choose(r, (s, wrong), [])
    assert pick == (s, r.iloc[0].direction) and "turned" in why


# calendar entries in the feed's own format (fields: title, country, date, impact, forecast, previous)
CAL = [{"title": "Non-Farm Employment Change", "country": "USD", "date": "2026-12-07T08:30:00-05:00",
        "impact": "High", "forecast": "150K", "previous": "120K"},
       {"title": "German Ifo", "country": "EUR", "date": "2026-12-08T04:00:00-05:00", "impact": "Medium"},
       {"title": "BoJ Rate", "country": "JPY", "date": "2026-12-09T03:00:00-05:00", "impact": "High"}]


def test_event_guard_blocks_new_trades_near_releases(hist):
    ev = brain.upcoming_events(CAL, {"USD", "EUR", "JPY"}, NOW)
    assert [e["title"] for e in ev] == ["Non-Farm Employment Change", "BoJ Rate"]   # high impact only
    assert brain.event_block("EURUSD", ev, NOW)["currency"] == "USD"            # NFP at 13:30 UTC, 1.5h away
    assert brain.event_block("EURGBP", ev, NOW) is None
    assert brain.event_block("EURUSD", ev, NOW - dt.timedelta(hours=3)) is None


def test_decide_waits_instead_of_opening_into_an_event(hist):
    r = brain.rank(hist)
    usd_pair = next(s for s in r.index if "USD" in s)
    others = [s for s in r.index if s != usd_pair and "USD" not in s]
    d = brain.decide(hist[[usd_pair] + others[:0]], None, [], NOW, CAL)
    assert d["action"] == "wait" and any("Non-Farm" in x for x in d["reasons"])
    d2 = brain.decide(hist[[usd_pair]], None, [], NOW + dt.timedelta(hours=6), CAL)
    assert d2["action"] == "open"
    d3 = brain.decide(hist, None, [], NOW, None)
    assert any("calendar unavailable" in x for x in d3["reasons"])


H = lambda *ts: [{"title": t} for t in ts]


def test_headline_scoring():
    s = brain.score_headlines(H("Fed rate hike seen next week", "US job growth stalls in November",
                                "Surprise fall in US jobs", "Dollar steady"))
    assert s["hawkish"] == 1 and s["dovish"] == 2 and s["score"] == pytest.approx(-1 / 3, abs=0.01)
    assert brain.score_headlines(H("Japan warns of intervention as yen slides"))["shock"]
    assert brain.score_headlines([])["score"] == 0


def test_news_vetoes_a_new_trade_against_it(hist):
    r = brain.rank(hist)
    top, d = r.index[0], r.iloc[0].direction
    base, quote = top[:3], top[3:]
    strong = {"signal": {"score": 1.0, "shock": []}}
    weak = {"signal": {"score": -1.0, "shock": []}}
    against = {base: strong if d == "SHORT" else weak, quote: weak if d == "SHORT" else strong}
    dec = brain.decide(hist, None, [], NOW + dt.timedelta(hours=6), [], news=against)
    assert dec["target"] != f"{d} {top}" and any("skipped" in x for x in dec["reasons"])
    # the same news does not throw out a trade already open (the broker stop protects it)
    dec2 = brain.decide(hist, (top, d), [], NOW + dt.timedelta(hours=6), [], news=against)
    assert dec2["action"] == "hold"
    shock = {base: {"signal": {"score": 0, "shock": ["Emergency rate meeting called"]}}}
    dec3 = brain.decide(hist, None, [], NOW + dt.timedelta(hours=6), [], news=shock)
    assert dec3["target"] != f"{d} {top}"
