"""Per-trade rules: bank at +KSh 1,000, stop at -KSh 500, cooldown, broker-side SL/TP.
Prices are the real committed FX snapshot; the broker is a recording fake (no network)."""
import json

import pytest

from quantlab import autotrade, store
from quantlab.brokers import planner
from quantlab.brokers.ctrader import BUY, SELL, Position, SymbolSpec
from quantlab.ledger import Ledger

RATE = 129.0
ACCT = {"bank_every_ksh": 1000, "stop_loss_ksh": 500, "stop_cooldown_days": 21}


@pytest.fixture(scope="module")
def px():
    if "EURUSD" not in store.available("fx"):
        pytest.skip("no FX snapshot")
    return store.load_prices("fx", "close").iloc[-1].to_dict()


class FakeClient:
    def __init__(self, deals=()):
        self.calls, self._deals = [], list(deals)

    def close_position(self, pid, vol):
        self.calls.append(("close", pid, vol))
        return {"deal": {"executionPrice": 1.0, "dealId": 9, "positionId": pid,
                         "closePositionDetail": {"grossProfit": 1234, "swap": 0, "commission": 0,
                                                 "moneyDigits": 2, "entryPrice": 1.1}}}

    def amend_sltp(self, pid, sl, tp):
        self.calls.append(("amend", pid, sl, tp))
        return {}

    def deals(self, a, b):
        return self._deals


SPECS = {"EURUSD": SymbolSpec(1, "EURUSD", 5, 10_000_000, 100_000, 100_000, 10**12),
         "USDJPY": SymbolSpec(4, "USDJPY", 3, 10_000_000, 100_000, 100_000, 10**12)}
ID2SYM = {1: "EURUSD", 4: "USDJPY"}


def test_distances_match_shillings(px):
    # 1,000 EURUSD units: KSh 500 = $3.88 = 0.00388 in price
    d = planner.protective_distance("EURUSD", 1000, 500 / RATE, px, 5)
    assert d == pytest.approx(500 / RATE / 1000, abs=1e-5)
    # USDJPY P&L is in yen: the same shillings need a distance in yen
    dj = planner.protective_distance("USDJPY", 1000, 500 / RATE, px, 3)
    assert dj * 1000 / px["USDJPY"] * RATE == pytest.approx(500, rel=0.01)
    sl, tp = autotrade.sltp_points(ACCT, "EURUSD", 1000, px, 5, RATE)
    assert tp == pytest.approx(2 * sl, rel=0.01) and sl == planner.relative_points(d)
    assert autotrade.sltp_points(ACCT, "USDJPY", 1000, px, 3, RATE)[0] % 100 == 0   # whole 0.001 yen steps


def _pos(px, sym, side, ksh_move):
    """A 1,000-unit position whose unrealised P&L is ksh_move shillings."""
    q = planner.quote_usd(sym, px)
    sgn = 1 if side == BUY else -1
    entry = px[sym] - sgn * (ksh_move / RATE) / (1000 * q)
    return Position(77, 1 if sym == "EURUSD" else 4, side, 100_000, entry)


def test_profit_above_1000_is_closed_for_banking(px, tmp_path):
    led, c, msgs = Ledger("t", 0, tmp_path), FakeClient(), []
    closed = autotrade.protect_positions(c, led, "t", ACCT, [_pos(px, "EURUSD", SELL, 1480)], SPECS, ID2SYM,
                                         px, 1.0, RATE, "2026-12-04", msgs, False)
    assert closed and c.calls[0][0] == "close"
    assert autotrade.cooling_down(led, "2026-12-05") == []          # a win doesn't block re-entry
    assert "banking" in msgs[0]


def test_loss_beyond_500_stops_and_cools_down(px, tmp_path):
    led, c, msgs = Ledger("t", 0, tmp_path), FakeClient(), []
    closed = autotrade.protect_positions(c, led, "t", ACCT, [_pos(px, "USDJPY", BUY, -620)], SPECS, ID2SYM,
                                         px, 1.0, RATE, "2026-12-04", msgs, False)
    assert closed and c.calls[0][0] == "close"
    assert autotrade.cooling_down(led, "2026-12-07") == ["USDJPY"]
    assert autotrade.cooling_down(led, "2027-02-01") == []          # 21 trading days later it's eligible
    assert "stop-loss" in msgs[0]


def test_unprotected_position_gets_broker_sl_tp(px, tmp_path):
    led, c, msgs = Ledger("t", 0, tmp_path), FakeClient(), []
    p = _pos(px, "EURUSD", SELL, 200)
    assert not autotrade.protect_positions(c, led, "t", ACCT, [p], SPECS, ID2SYM, px, 1.0, RATE,
                                           "2026-12-04", msgs, False)
    _, pid, sl, tp = c.calls[0]
    assert sl > p.price > tp                                         # short: stop above, target below
    assert (sl - p.price) * 1000 * RATE == pytest.approx(500, abs=2)
    assert (p.price - tp) * 1000 * RATE == pytest.approx(1000, abs=2)
    # already protected -> nothing to do
    c2 = FakeClient()
    p2 = Position(78, 1, SELL, 100_000, p.price, 0, sl, tp)
    autotrade.protect_positions(c2, led, "t", ACCT, [p2], SPECS, ID2SYM, px, 1.0, RATE, "2026-12-04", [], False)
    assert c2.calls == []


def test_broker_side_stop_is_recorded_once(px, tmp_path):
    led = Ledger("t", 0, tmp_path)
    led._append("executions", {"date": "2026-12-01", "kind": "open", "symbol": "EURUSD", "side": "SELL",
                               "volume": 100_000, "position_id": 55, "price": 1.08})
    loss = {"positionId": 55, "executionPrice": 1.0839, "dealId": 3,
            "closePositionDetail": {"grossProfit": -388, "swap": -2, "commission": 0, "moneyDigits": 2,
                                    "entryPrice": 1.08}}
    msgs = []
    assert autotrade.record_broker_closes(FakeClient([loss]), led, "t", ACCT, [], "2026-12-04", 1.0, RATE,
                                          msgs, False)
    assert "stop-loss hit" in msgs[0] and autotrade.cooling_down(led, "2026-12-05") == ["EURUSD"]
    # second run: already recorded, nothing new
    assert not autotrade.record_broker_closes(FakeClient([loss]), led, "t", ACCT, [], "2026-12-04", 1.0,
                                              RATE, [], False)
    closes = [e for e in led._read("executions") if e["kind"] == "close"]
    assert len(closes) == 1 and closes[0]["pnl_usd"] == pytest.approx(-3.90)


def test_rules_off_means_no_action(px, tmp_path):
    c = FakeClient()
    assert not autotrade.protect_positions(c, Ledger("t", 0, tmp_path), "t", {}, [_pos(px, "EURUSD", SELL, 5000)],
                                           SPECS, ID2SYM, px, 1.0, RATE, "2026-12-04", [], False)
    assert c.calls == []


def test_live_config_has_the_rules():
    from quantlab.daily import load_config
    a = load_config()["accounts"]["fx_bold_5k"]
    assert a["bank_every_ksh"] == 1000 and a["stop_loss_ksh"] == 500 and a["take_profit_multiple"] is None
    json.dumps(a)


def test_stop_never_deeper_than_room_above_floor(px, tmp_path):
    assert autotrade.stop_ksh_for(ACCT, 500) == 500
    assert autotrade.stop_ksh_for(ACCT, 180) == 180          # after a small loss, the stop tightens
    assert autotrade.stop_ksh_for(ACCT, None) == 500
    # an existing broker stop below the floor gets tightened
    led, c = Ledger("t", 0, tmp_path), FakeClient()
    p = _pos(px, "EURUSD", SELL, 0)
    loose = p.price + 0.0060                                  # -KSh 774: past a KSh 300 room
    p = Position(80, 1, SELL, 100_000, p.price, 0, loose, p.price - 0.0077)
    autotrade.protect_positions(c, led, "t", ACCT, [p], SPECS, ID2SYM, px, 1.0, RATE, "2026-12-04", [], False,
                                room_ksh=300)
    _, _, sl, _ = c.calls[0]
    assert (sl - p.price) * 1000 * RATE == pytest.approx(300, abs=2)


def test_floor_and_restart(tmp_path, monkeypatch):
    from quantlab import resume as res
    led = Ledger("fx_bold_5k", 0, tmp_path)
    acct = {"virtual_capital_usd": 38.76, "stop_out_fraction": 0.9}
    assert autotrade.round_capital(led, acct) == 38.76        # floor = KSh 4,500
    led.add_event("2026-12-10", "halt", "floor")
    led.add_nav("2026-12-10", 34.80, 34.80, {})
    monkeypatch.setattr(res, "Ledger", lambda n, c: Ledger(n, c, tmp_path))
    msg = res.resume("fx_bold_5k", send=False)
    assert not led.halted() and "restarted" in msg
    assert autotrade.round_capital(led, acct) == pytest.approx(34.80)   # new floor = 90% of KSh 4,489


def test_two_floors_4500_then_3500(tmp_path):
    from quantlab.daily import load_config
    a = load_config()["accounts"]["fx_bold_5k"]
    assert a["floors_ksh"] == [4500, 3500]
    led = Ledger("t", 0, tmp_path)
    assert autotrade.floor_usd(led, a, 38.76) * a["ksh_per_usd"] == pytest.approx(4500)
    led.add_event("2026-12-10", "halt", "floor"); led.add_event("2026-12-11", "resume", "owner")
    assert autotrade.floor_usd(led, a, 38.76) * a["ksh_per_usd"] == pytest.approx(3500)
    led.add_event("2026-12-20", "halt", "floor"); led.add_event("2026-12-21", "resume", "owner")
    assert autotrade.floor_usd(led, a, 38.76) * a["ksh_per_usd"] == pytest.approx(3500)   # never lower


def test_half_room_leaves_space_for_a_next_trade(px):
    from quantlab import brain
    atr = brain.atr(*(store.load_prices("fx", f) for f in ("high", "low", "close")))
    acct = {**ACCT, "stop_atr": 2.0, "max_room_per_trade": 0.5}
    full = autotrade.stop_ksh_for(acct, None, "EURUSD", 1000, px, atr, RATE)
    assert autotrade.stop_ksh_for(acct, 1500, "EURUSD", 1000, px, atr, RATE) == pytest.approx(min(full, 750))
    tiny = 0.6 * brain.MIN_STOP_ATR * atr["EURUSD"] * 1000 * RATE      # half would be inside noise -> use all
    assert autotrade.stop_ksh_for(acct, 2 * tiny / 0.6 * 0.6, "EURUSD", 1000, px, atr, RATE) == pytest.approx(2 * tiny)


def test_volatility_stop_differs_by_pair_and_respects_floor(px):
    from quantlab import brain
    hi, lo, cl = (store.load_prices("fx", f) for f in ("high", "low", "close"))
    atr = brain.atr(hi, lo, cl)
    acct = {**ACCT, "stop_atr": 2.0}
    eu = autotrade.stop_ksh_for(acct, None, "EURUSD", 1000, px, atr, RATE)
    gb = autotrade.stop_ksh_for(acct, None, "GBPJPY", 1000, px, atr, RATE)
    assert eu == pytest.approx(2 * atr["EURUSD"] * 1000 * RATE, rel=1e-6)
    assert gb != pytest.approx(eu, rel=0.05)                       # each pair gets its own stop
    assert autotrade.stop_ksh_for(acct, 300, "EURUSD", 1000, px, atr, RATE) == 300   # floor caps it
    assert autotrade.stop_too_tight(acct, 50, "EURUSD", 1000, px, atr, RATE)
    assert not autotrade.stop_too_tight(acct, eu, "EURUSD", 1000, px, atr, RATE)
