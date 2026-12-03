import time

import pytest

from quantlab import store
from quantlab.autotrade import resolve_symbols
from quantlab.brokers import planner, tokens
from quantlab.brokers.ctrader import BUY, SELL, Position, SymbolSpec

# Broker-style contract specs: FX min 0.01 lot (1,000 units), share CFDs whole shares.
FX = dict(digits=5, lot_size=10_000_000, min_volume=100_000, step_volume=100_000, max_volume=10**12)
SH = dict(digits=2, lot_size=100, min_volume=100, step_volume=100, max_volume=10**9)


@pytest.fixture(scope="module")
def px():
    if not store.available("fx") or not store.available("us_etf"):
        pytest.skip("no market data snapshot yet")
    out = store.load_prices("us_etf", "close").iloc[-1].to_dict()
    out.update(store.load_prices("fx", "close").iloc[-1].to_dict())
    return out


def specs():
    return {"SPY": SymbolSpec(1, "SPY", **SH), "QQQ": SymbolSpec(2, "QQQ", **SH),
            "EURUSD": SymbolSpec(10, "EURUSD", **FX), "USDJPY": SymbolSpec(11, "USDJPY", **FX),
            "GBPJPY": SymbolSpec(12, "GBPJPY", **FX)}


def test_open_from_flat_sizes_by_usd_value(px):
    acts = planner.plan({"SPY": 0.5, "EURUSD": -0.5}, 100_000, px, [], specs(), max_gross=2, max_pos=1)
    by = {a.symbol: a for a in acts}
    assert by["SPY"].side == BUY and by["SPY"].volume == int(50_000 / px["SPY"]) * 100
    eur_units = 50_000 / px["EURUSD"]
    assert by["EURUSD"].side == SELL
    assert by["EURUSD"].volume == int(eur_units * 100) // 100_000 * 100_000


def test_cross_pair_converts_base_currency(px):
    acts = planner.plan({"GBPJPY": 0.3}, 100_000, px, [], specs(), max_gross=2, max_pos=1)
    gbp_units = 30_000 / px["GBPUSD"]
    assert acts[0].volume == int(gbp_units * 100) // 100_000 * 100_000


def test_leverage_caps_are_enforced(px):
    acts = planner.plan({"SPY": 5.0, "QQQ": 5.0}, 10_000, px, [], specs(), max_gross=1.0, max_pos=0.6)
    notional = sum(a.volume / 100 * px[a.symbol] for a in acts)
    assert notional <= 10_000 * 1.0 + 1e-6


def test_flip_closes_wrong_side_then_opens(px):
    pos = [Position(7, 10, BUY, 300_000, 1.1)]
    acts = planner.plan({"EURUSD": -0.5}, 100_000, px, pos, specs(), max_gross=2, max_pos=1)
    assert acts[0].kind == "close" and acts[0].position_id == 7 and acts[0].volume == 300_000
    assert acts[1].kind == "open" and acts[1].side == SELL


def test_reduce_uses_partial_close_and_no_new_order(px):
    target_units = 0.2 * 100_000 / px["SPY"]
    held = int(target_units * 100) // 100 * 100 + 1000                 # 10 shares too many
    acts = planner.plan({"SPY": 0.2}, 100_000, px, [Position(3, 1, BUY, held, 500)], specs(),
                        max_gross=1, max_pos=1)
    assert [a.kind for a in acts] == ["close"] and acts[0].volume == 1000


def test_flatten_closes_everything_and_ignores_unmanaged(px):
    pos = [Position(1, 1, BUY, 500, 1), Position(2, 10, SELL, 100_000, 1), Position(9, 999, BUY, 100, 1)]
    acts = planner.plan({}, 50_000, px, pos, specs(), max_gross=0, max_pos=0)
    assert {a.position_id for a in acts} == {1, 2}


def test_below_minimum_is_skipped(px):
    assert planner.plan({"EURUSD": 0.001}, 1_000, px, [], specs(), max_gross=1, max_pos=1) == []


def test_tokens_roundtrip_and_wrong_key_fails(tmp_path):
    p = tmp_path / "t.enc"
    tok = {"access_token": "a", "refresh_token": "r", "expires_at": int(time.time()) + 30 * 86400}
    tokens.save(tok, "secret-1", p)
    assert tokens.load("secret-1", p) == tok
    assert b"refresh" not in p.read_bytes()
    with pytest.raises(Exception):
        tokens.load("secret-2", p)
    assert tokens.valid_access_token("cid", "secret-1", p) == "a"     # far from expiry: no refresh


def test_symbol_resolution():
    avail = {"SPY.US": 1, "EURUSD": 2, "QQQ.US": 3, "GLD.US": 4}
    got = resolve_symbols(["SPY", "EURUSD", "QQQ", "XYZ", "GLD"], avail, {"GLD": "GLD.US"})
    assert got == {"SPY": 1, "EURUSD": 2, "QQQ": 3, "GLD": 4}


def test_fx_bold_picks_one_direction_and_min_lot_sizing(px):
    from quantlab import strategies
    fx = store.load_prices("fx", "close")
    fx = fx[fx.index.dayofweek < 5]
    for cut in (0.4, 0.7, 1.0):
        tgt = strategies.fx_bold()(fx.iloc[: int(len(fx) * cut)])
        assert len(tgt) == 1 and abs(tgt.iloc[0]) == 1
    sym = tgt.index[0]
    nav = 5000 / 129
    w = {sym: tgt.iloc[0] * 1000 * planner.base_usd_price(sym, px) * 1.001 / nav}
    acts = planner.plan(w, nav, px, [], specs() | {sym: SymbolSpec(99, sym, **FX)}, max_gross=60, max_pos=60)
    assert len(acts) == 1 and acts[0].volume == 100_000          # exactly 0.01 lot


def test_unrealized_pnl_in_usd(px):
    # long 1,000 EUR bought 1% below the latest close -> profit ~1% of notional, in USD
    p = Position(1, 1, BUY, 100_000, px["EURUSD"] * 0.99)
    assert planner.unrealized_usd("EURUSD", p, px) == pytest.approx(1000 * px["EURUSD"] * 0.01, rel=1e-6)
    # short 1,000 USD vs JPY entered 1% above close -> profit in JPY converted to USD
    s = Position(2, 4, SELL, 100_000, px["USDJPY"] * 1.01)
    assert planner.unrealized_usd("USDJPY", s, px) == pytest.approx(1000 * 0.01, rel=1e-2)


def test_health_line_alarms_when_stale_or_login_expiring(tmp_path):
    import datetime as dt, json
    from quantlab.autotrade import health_line
    from quantlab.ledger import Ledger
    led = Ledger("hb", 0, tmp_path)
    fresh = dt.datetime.now(dt.timezone.utc).isoformat()
    (led.dir / "trade_heartbeat.json").write_text(json.dumps({"last_check_utc": fresh}))
    tok_path = tmp_path / "t.enc"
    tokens.save({"access_token": "a", "refresh_token": "r", "expires_at": time.time() + 20 * 86400}, "s", tok_path)
    orig = tokens.TOKEN_FILE
    tokens.TOKEN_FILE = tok_path
    try:
        import quantlab.brokers.tokens as T
        T.load.__defaults__ = (tok_path,)
        assert health_line(led, "s").startswith("🩺 System health: OK")
        old = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=40)).isoformat()
        (led.dir / "trade_heartbeat.json").write_text(json.dumps({"last_check_utc": old}))
        assert "ATTENTION" in health_line(led, "s")
    finally:
        tokens.TOKEN_FILE = orig
        T.load.__defaults__ = (orig,)


def test_watchdog_flags_stale_heartbeat_halt_and_errors(tmp_path, monkeypatch):
    import datetime as dt, json
    from quantlab import watchdog
    from quantlab import ledger as L
    monkeypatch.setattr(L, "ROOT", tmp_path)
    monkeypatch.setattr(watchdog, "recent_failures", lambda hours=26: [])
    monkeypatch.setattr(watchdog, "Ledger", lambda n, c: L.Ledger(n, c, tmp_path))
    now = dt.datetime(2026, 11, 26, 9, 0, tzinfo=dt.timezone.utc)          # a Thursday
    led = L.Ledger("fx_bold_5k", 0, tmp_path)
    (led.dir / "trade_heartbeat.json").write_text(json.dumps(
        {"last_check_utc": (now - dt.timedelta(hours=40)).isoformat()}))
    led.add_event("2026-11-26", "halt", "stop-out")
    led._append("executions", {"date": "2026-11-26", "symbol": "EURUSD", "error": "MARKET_CLOSED"})
    got = " | ".join(watchdog.check(now))
    assert "no strategy check for 40h" in got and "HALTED" in got and "MARKET_CLOSED" in got
    (led.dir / "trade_heartbeat.json").write_text(json.dumps({"last_check_utc": now.isoformat()}))
    assert not any("strategy check" in p for p in watchdog.check(now))


def test_report_due_catches_up_missed_days(tmp_path):
    import datetime as dt
    from quantlab.autotrade import report_due, mark_reported, NAIROBI
    st = tmp_path / "r.json"
    mon_2100 = dt.datetime(2026, 11, 30, 21, 0, tzinfo=NAIROBI)
    mon_1000 = dt.datetime(2026, 11, 30, 10, 0, tzinfo=NAIROBI)
    assert report_due(mon_2100, st)                       # never sent
    mark_reported(mon_2100, st)
    assert not report_due(mon_2100, st)                   # sent today
    assert not report_due(dt.datetime(2026, 12, 1, 9, 0, tzinfo=NAIROBI), st)   # Tue morning: Mon done
    assert report_due(dt.datetime(2026, 12, 2, 9, 0, tzinfo=NAIROBI), st)       # Wed morning: Tue missed
    mark_reported(dt.datetime(2026, 11, 27, 22, 0, tzinfo=NAIROBI), st)         # last sent Friday
    assert not report_due(dt.datetime(2026, 11, 29, 15, 0, tzinfo=NAIROBI), st) # Sunday: nothing due
    assert report_due(mon_2100, st) and not report_due(mon_1000, st)


def test_vault_sweeps_only_realised_profit_above_capital(tmp_path):
    from quantlab.autotrade import sweep_to_vault
    from quantlab.ledger import Ledger
    led = Ledger("v", 0, tmp_path)
    assert sweep_to_vault(led, "2026-12-03", 36.0, 38.76) == 0          # below capital: nothing, no top-up
    assert sweep_to_vault(led, "2026-12-03", 45.0, 38.76) == pytest.approx(6.24)
    assert led.vault_total() == pytest.approx(6.24)
    assert sweep_to_vault(led, "2026-12-04", 45.0 - 6.24, 38.76) == 0   # already swept
    sweep_to_vault(led, "2026-12-05", 77.52, 38.76)                       # a target round
    assert led.vault_total() == pytest.approx(6.24 + 38.76)
