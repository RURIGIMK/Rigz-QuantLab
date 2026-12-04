"""Fully autonomous execution for broker-connected (API) accounts.

Runs inside the daily workflow after market data updates. For each enabled
account with mode "api":
  1. Connect to cTrader, authorise the configured account (demo or live).
  2. Record NAV (account balance) and broker positions; check the kill switch.
     If tripped: flatten every managed position and stop trading.
  3. If a month-end decision hasn't been executed: compute target weights,
     plan orders under hard leverage limits, execute, and record every fill.
  4. Report on Telegram.

Exits quietly (status 0) when the broker isn't configured yet, so the rest of
the daily job keeps working.
"""
from __future__ import annotations

import datetime as dt
import html
import os
import sys
from pathlib import Path

import pandas as pd

from quantlab import brain, notify, reports, store, strategies
from quantlab.brokers import planner, tokens
from quantlab.brokers.ctrader import BUY, SELL, CTraderClient
from quantlab.daily import build_strategy, latest_decision_date, load_config
from quantlab.ledger import Ledger

SIDE = {BUY: "BUY", SELL: "SELL"}


def resolve_symbols(wanted: list[str], available: dict[str, int], overrides: dict[str, str]) -> dict[str, int]:
    """Map our tickers (SPY, EURUSD) to the broker's symbol names (e.g. 'SPY.US')."""
    out = {}
    for sym in wanted:
        cands = [overrides[sym]] if sym in overrides else [sym, f"{sym}.US", f"{sym}.us", f"{sym}US"]
        hit = next((c for c in cands if c in available), None)
        if hit:
            out[sym] = available[hit]
    return out


def run_account(name: str, acct: dict, cfg: dict, messages: list[str], dry_run: bool = False,
                monitor: bool = False, summary: bool = False) -> None:
    cid, secret = tokens.env_credentials()
    access = tokens.valid_access_token(cid, secret)
    led = Ledger(name, acct.get("initial_cash", 0.0))

    market = acct.get("market", "us_etf")
    signal_px = store.load_prices(market, "adj_close", acct.get("universe"))
    signal_px = signal_px[signal_px.index.dayofweek < 5]
    usd_px = store.load_prices("us_etf", "close").iloc[-1].to_dict()
    if store.available("fx"):
        usd_px.update(store.load_prices("fx", "close").iloc[-1].to_dict())
    today = signal_px.index[-1].date().isoformat()

    with CTraderClient(acct.get("env", "demo"), cid, secret, access) as c:
        accounts = c.accounts()
        match = [a for a in accounts if str(a.get("traderLogin")) == str(acct["account_login"])]
        if not match:
            raise RuntimeError(f"account {acct['account_login']} not available to this token")
        if bool(match[0].get("isLive")) != (acct.get("env") == "live"):
            raise RuntimeError("refusing to trade: account live/demo flag does not match config env")
        c.authorize(int(match[0]["ctidTraderAccountId"]))

        fx_rate = usd_px.get("EURUSD", 1.0) if acct.get("currency") == "EUR" else 1.0
        rate = acct.get("ksh_per_usd", 129.0)
        ids = resolve_symbols(list(signal_px.columns), c.symbols(), acct.get("symbol_map", {}))
        specs = c.symbol_specs(ids)
        positions = c.positions()
        id_to_sym = {s.symbol_id: n for n, s in specs.items()}
        atr = {}
        if acct.get("stop_atr") and store.available("fx"):
            atr = brain.atr(store.load_prices("fx", "high"), store.load_prices("fx", "low"),
                            store.load_prices("fx", "close"))
        # room above the capital floor: no single trade may lose more than this
        room_ksh = None
        if acct.get("virtual_capital_usd") and (acct.get("stop_out_fraction") or acct.get("floors_ksh")):
            bal0 = c.trader()["balance_money"]
            base0 = next((e for e in reversed(led.events()) if e["kind"] == "virtual_baseline_ccy"), None)
            pot0 = (acct["virtual_capital_usd"] + (bal0 - (float(base0["detail"]) if base0 else bal0)) * fx_rate
                    - led.vault_total())
            room_ksh = (pot0 - floor_usd(led, acct, acct["virtual_capital_usd"])) * rate
        # per-trade rules: record broker-side stop/take-profit closes, then bank / stop / protect
        changed = record_broker_closes(c, led, name, acct, positions, today, fx_rate, rate, messages,
                                       dry_run)
        changed |= protect_positions(c, led, name, acct, positions, specs, id_to_sym, usd_px, fx_rate,
                                     rate, today, messages, dry_run, room_ksh=room_ksh, atr=atr)
        if changed:
            positions = c.positions()
        trader = c.trader()
        balance = trader["balance_money"]
        broker_nav = balance * fx_rate
        unrealized = sum(planner.unrealized_usd(id_to_sym.get(p.symbol_id), p, usd_px) for p in positions
                         if id_to_sym.get(p.symbol_id))
        nav_usd = broker_nav + unrealized
        if acct.get("virtual_capital_usd"):
            # Trade the big demo as if it held only `virtual_capital_usd`: NAV = virtual capital
            # + everything the strategy has made or lost since the baseline was recorded.
            # The baseline is kept in the ACCOUNT currency: converting the whole demo balance to
            # USD each day would turn EUR/USD moves into fake profit or loss.
            base = next((e for e in reversed(led.events()) if e["kind"] == "virtual_baseline_ccy"), None)
            if base is None and not dry_run:
                led.add_event(today, "virtual_baseline_ccy", f"{balance:.2f}")
            baseline = float(base["detail"]) if base else balance
            nav_usd = (acct["virtual_capital_usd"] + (balance - baseline) * fx_rate + unrealized
                       - led.vault_total())
        capital = acct.get("virtual_capital_usd") or nav_usd
        if acct.get("profit_vault") and not dry_run:
            banked = sweep_to_vault(led, today, nav_usd - unrealized, capital)
            if banked:
                nav_usd -= banked
                messages.append(f"🏦 <b>{name}</b>: banked {reports.ksh(banked, rate)} of realised profit. "
                                f"Vault now {reports.ksh(led.vault_total(), rate)}; trading capital back to "
                                f"{reports.ksh(capital, rate)}.")
        holdings = {}
        for p in positions:
            n = id_to_sym.get(p.symbol_id, str(p.symbol_id))
            holdings[n] = holdings.get(n, 0.0) + (p.volume if p.side == BUY else -p.volume) / 100
        print(f"[autotrade] {name}: broker balance {balance:.2f} {acct.get('currency', 'USD')}; "
              f"strategy NAV ${nav_usd:,.2f} (unrealized ${unrealized:,.2f}); "
              f"resolved {sorted(specs)}; positions {holdings}")
        if not dry_run:
            import json as _json
            (led.dir / "heartbeat.json").write_text(_json.dumps({
                "last_check_utc": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                "mode": "monitor" if monitor else "trade", "nav_usd": round(nav_usd, 4)}) + "\n")
            if not monitor:
                (led.dir / "trade_heartbeat.json").write_text((led.dir / "heartbeat.json").read_text())
        prior = [n for n in led.nav_history() if n["date"] < today]
        prev_nav = prior[-1]["nav"] if prior else None
        if not dry_run:
            led.add_nav(today, nav_usd, nav_usd, holdings)
        open_lines = []
        for p in positions:
            sym = id_to_sym.get(p.symbol_id)
            if sym:
                u = planner.unrealized_usd(sym, p, usd_px)
                open_lines.append(f"{'SHORT' if p.side == SELL else 'LONG'} {sym} {p.volume / 100:,.0f} from "
                                  f"{p.price}, now {usd_px.get(sym)}: {reports.signed_ksh(u, rate)}")
        if summary and acct.get("daily_summary") and not dry_run:
            first = capital
            since = prior[-1]["date"] if prior else today
            todays = [e for e in led._read("executions") if e.get("date", "") > since or e.get("date") == today]
            msg = reports.daily_summary(name, nav_usd, prev_nav, first, rate, open_lines,
                                        acct.get("take_profit_multiple"),
                                        acct.get("stop_out_fraction"), todays)
            vault_line = (f"\n🏦 Vault (banked profit): <b>{reports.ksh(led.vault_total(), rate)}</b>"
                          if acct.get("profit_vault") else "")
            if trade_rules(acct):
                vault_line += f"\n📏 Rules: {trade_rules(acct)}"
            decs = [d for d in led._read("decisions") if d.get("date") == today]
            if decs:
                acts = {}
                for d in decs:
                    acts[d["action"]] = acts.get(d["action"], 0) + 1
                vault_line += (f"\n🧠 Decisions today: {len(decs)} checks ("
                               + ", ".join(f"{k} {v}" for k, v in acts.items())
                               + f"). Latest: {html.escape(decs[-1]['reasons'][0])}")
                evs = decs[-1].get("events_48h") or []
                if evs:
                    vault_line += "\n📅 Next high-impact: " + "; ".join(
                        f"{e['currency']} {html.escape(e['title'])} {e['time_utc'][5:16].replace('T', ' ')} UTC"
                        for e in evs[:3])
            messages.append(msg + vault_line + "\n\n" + health_line(led, secret))

        # kill switch / profit target: flatten and stop
        hist_navs = [n["nav"] for n in led.nav_history()] or [nav_usd]
        peak, start_nav = max(hist_navs + [nav_usd]), (capital if acct.get("virtual_capital_usd")
                                                       else hist_navs[0])
        dd = nav_usd / peak - 1
        kill = acct.get("kill_drawdown", cfg["risk"]["kill_drawdown"])
        target_mult = acct.get("take_profit_multiple")
        hit_target = bool(target_mult) and nav_usd >= start_nav * target_mult
        floor_level = floor_usd(led, acct, start_nav)
        hit_floor = floor_level is not None and nav_usd <= floor_level
        if hit_target and acct.get("profit_vault") and not led.halted():
            if dry_run:
                print(f"[autotrade] {name}: target hit; would close, bank profit and restart")
                return
            flat = planner.plan({}, nav_usd, usd_px, positions, specs, max_gross=0, max_pos=0)
            opened = {p.position_id: p.open_ts for p in positions}
            for a in flat:
                ev = c.close_position(a.position_id, a.volume)
                deal = ev.get("deal", {})
                led._append("executions", {"date": today, "kind": "close", "symbol": a.symbol,
                                           "position_id": a.position_id,
                                           "side": SIDE[a.side], "volume": a.volume, "reason": "target reached",
                                           "price": deal.get("executionPrice"), "deal_id": deal.get("dealId"),
                                           "pnl_usd": round(reports.realised_usd(deal, fx_rate), 4),
                                           "entry": deal.get("closePositionDetail", {}).get("entryPrice")})
                messages.append(reports.trade_closed(name, a.symbol, SIDE[a.side], a.volume / 100,
                                                     deal.get("executionPrice"), deal, fx_rate, rate,
                                                     opened.get(a.position_id), "target reached"))
            new_balance = c.trader()["balance_money"]
            realised = (acct["virtual_capital_usd"] + (new_balance - baseline) * fx_rate - led.vault_total())
            banked = sweep_to_vault(led, today, realised, capital)
            led.add_event(today, "round_complete", f"banked {banked:.4f}")
            messages.append(f"🎯 <b>{name}</b>: TARGET HIT. Banked {reports.ksh(banked, rate)}; vault now "
                            f"{reports.ksh(led.vault_total(), rate)}. New round starts with "
                            f"{reports.ksh(capital, rate)} on the next check.")
            return
        if led.halted() or (kill is not None and dd <= -kill) or hit_target or hit_floor:
            was_halted = led.halted()
            if not was_halted and not dry_run:
                led.add_event(today, "halt", f"target reached: NAV {nav_usd:.2f} >= {target_mult}x start"
                              if hit_target else f"stop-out: NAV {nav_usd:.2f}" if hit_floor
                              else f"drawdown {dd:.1%}")
            if dry_run:
                print(f"[autotrade] {name}: would halt (dd {dd:.1%}, target_hit {hit_target})")
                return
            flat = planner.plan({}, nav_usd, usd_px, positions, specs, max_gross=0, max_pos=0)
            opened = {p.position_id: p.open_ts for p in positions}
            why_halt = ("target reached" if hit_target else "stop-out level reached" if hit_floor
                        else "kill switch")
            for a in flat:
                ev = c.close_position(a.position_id, a.volume)
                deal = ev.get("deal", {})
                led._append("executions", {"date": today, "kind": "close", "symbol": a.symbol,
                                           "position_id": a.position_id,
                                           "side": SIDE[a.side], "volume": a.volume, "reason": why_halt,
                                           "price": deal.get("executionPrice"), "deal_id": deal.get("dealId"),
                                           "pnl_usd": round(reports.realised_usd(deal, fx_rate), 4),
                                           "entry": deal.get("closePositionDetail", {}).get("entryPrice")})
                messages.append(reports.trade_closed(name, a.symbol, SIDE[a.side], a.volume / 100,
                                                     deal.get("executionPrice"), deal, fx_rate, rate,
                                                     opened.get(a.position_id), why_halt))
            if was_halted and not flat:
                return                       # already stopped and flat: stay quiet
            messages.append((f"🎯 <b>{name}</b>: TARGET HIT. {reports.ksh(nav_usd, rate)} "
                             f"({nav_usd / start_nav:.2f}x start). "
                             if hit_target else
                             f"🛡 <b>{name}</b>: CAPITAL FLOOR reached at {reports.ksh(nav_usd, rate)} "
                             f"(floor {reports.ksh(floor_level, rate)}). Your capital is protected: "
                             "nothing more will trade until you restart it (GitHub → Actions → resume-trading). "
                             if hit_floor else f"🛑 <b>{name}</b>: kill switch, drawdown {dd:.1%}. ")
                            + f"Closed {len(flat)} positions; trading halted.")
            return

        decision = (signal_px.index[-1] if acct.get("rebalance") == "daily"
                    else latest_decision_date(signal_px.index))
        daily = acct.get("rebalance") == "daily"   # re-checked every run: reopens after a bank/stop
        if monitor or decision is None or (not daily and led.rebalanced_for(decision.date().isoformat())):
            return   # monitor mode (night run): NAV + kill switch only; trading happens in market hours
        banned = cooling_down(led, today)
        pickable = signal_px.drop(columns=[b for b in banned if b in signal_px.columns])
        if banned:
            print(f"[autotrade] {name}: cooling down after a stop-loss: {banned}")
        brain_rec = None
        if acct.get("selector") == "brain":
            # decision engine: rank all pairs, hold/switch with a margin, guard high-impact events
            cur = None
            if len(holdings) == 1:
                (hs, hq), = holdings.items()
                cur = (hs, "LONG" if hq > 0 else "SHORT")
            now = dt.datetime.now(dt.timezone.utc)
            news = {}
            if acct.get("news", True):
                cands = brain.candidates(signal_px.loc[:decision], banned) + ([cur[0]] if cur else [])
                news = {c: brain.fetch_news(c) for c in sorted({x for s_ in cands for x in (s_[:3], s_[3:])})}
            # only pairs whose normal daily noise fits inside the room above the floor can be protected
            unprotectable = []
            if atr and room_ksh is not None:
                for sym_ in signal_px.columns:
                    if sym_ in specs and sym_ in atr and (cur is None or sym_ != cur[0]):
                        need = brain.MIN_STOP_ATR * atr[sym_] * specs[sym_].min_volume / 100 \
                            * planner.quote_usd(sym_, usd_px) * rate
                        if (nav_usd - floor_level) * rate < need:
                            unprotectable.append(sym_)
            brain_rec = brain.decide(signal_px.loc[:decision], cur, banned + unprotectable, now,
                                     brain.fetch_calendar(), margin=acct.get("switch_margin", brain.SWITCH_MARGIN),
                                     news=news)
            if unprotectable:
                brain_rec["reasons"].append("too volatile for the room above the floor: " + ", ".join(unprotectable))
            brain_rec["news"] = news
            tp = brain_rec.pop("target_pair")
            if brain_rec["action"] == "wait":
                keep = cur and any(r["symbol"] == cur[0] and r["direction"] == cur[1] and not r["cooling_down"]
                                   for r in brain_rec["ranking"])
                tp = cur if keep else None
            target = pd.Series({tp[0]: 1.0 if tp[1] == "LONG" else -1.0}) if tp else pd.Series(dtype=float)
            print(f"[autotrade] {name}: brain → {brain_rec['action']} {brain_rec['target']}: "
                  f"{' | '.join(brain_rec['reasons'])}")
        else:
            strat = (getattr(strategies, acct["strategy"])() if acct.get("strategy") else build_strategy(cfg))
            target = strat(pickable.loc[:decision])
        cash_sym = cfg["strategy"]["cash_symbol"]
        trade_target = {k: v for k, v in target.items() if k != cash_sym}   # cash proxy = stay flat
        if acct.get("sizing") == "min_lot":
            # direction-only target -> exactly the broker's minimum volume per position
            trade_target = {k: (1 if v > 0 else -1) * specs[k].min_volume / 100
                            * planner.base_usd_price(k, usd_px) * 1.001 / nav_usd
                            for k, v in trade_target.items() if k in specs and v}
        unmapped = sorted(set(trade_target) - set(specs))
        actions = planner.plan(trade_target, nav_usd, usd_px, positions, specs,
                               max_gross=acct.get("max_gross", 1.0), max_pos=acct.get("max_pos", 0.6))
        print(f"[autotrade] {name}: decision {decision.date()} target {dict(target)}; unmapped {unmapped}")
        for a in actions:
            print(f"[autotrade]   plan {a.kind} {SIDE[a.side]} {a.volume / 100:g} {a.symbol}"
                  f" (~${a.volume / 100 * usd_px.get(a.symbol, 0):,.0f})")
        if dry_run:
            return
        if unmapped:
            messages.append(f"⚠️ <b>{name}</b>: target includes {', '.join(unmapped)}, which the broker "
                            "doesn't offer. Not trading; fix the account universe or symbol_map.")
            return
        lbs = {"fx_bold": (21, 63, 126, 252), "fx_bold_slow": (252,)}.get(acct.get("strategy", ""))
        why = strategies.fx_bold_explain(pickable.loc[:decision], lookbacks=lbs) if lbs else None
        opened = {p.position_id: p.open_ts for p in positions}
        new_pick = (brain_rec["reasons"][0] if brain_rec else
                    f"signal moved to {why['direction']} {why['symbol']}" if why else "rebalance")
        trade_msgs = []
        done, failed = [], []
        for a in actions:
            try:
                room_now = (nav_usd - floor_level) * rate if floor_level is not None else None
                if a.kind == "open":
                    stop_now = stop_ksh_for(acct, room_now, a.symbol, a.volume / 100, usd_px, atr, rate)
                    if stop_too_tight(acct, stop_now, a.symbol, a.volume / 100, usd_px, atr, rate):
                        led.add_event(today, "halt", f"floor: only KSh {room_now:,.0f} of room left")
                        messages.append(f"🛡 <b>{name}</b>: CAPITAL FLOOR. Only KSh {room_now:,.0f} is left above "
                                        f"the floor, too little for a sensible stop on {a.symbol}. Nothing "
                                        "more will trade until you restart it (GitHub → Actions → resume-trading).")
                        continue
                    if brain_rec is not None:
                        brain_rec.setdefault("stops", {})[a.symbol] = {
                            "stop_ksh": round(stop_now), "stop_pips": round(
                                stop_now / rate / (a.volume / 100 * planner.quote_usd(a.symbol, usd_px))
                                / (0.01 if a.symbol.endswith("JPY") else 0.0001), 1),
                            "atr_pips": round(atr.get(a.symbol, 0) / (0.01 if a.symbol.endswith("JPY") else 0.0001), 1)}
                rel = (sltp_points(acct, a.symbol, a.volume / 100, usd_px, specs[a.symbol].digits, rate,
                                   room_ksh=room_now, atr=atr) if a.kind == "open" else (None, None))
                ev = (c.close_position(a.position_id, a.volume) if a.kind == "close"
                      else c.market_order(specs[a.symbol].symbol_id, a.side, a.volume,
                                          f"rigz {decision.date()}", *rel))
                deal = ev.get("deal", {})
                led._append("executions", {
                    "date": today, "decision_date": decision.date().isoformat(), "kind": a.kind,
                    "symbol": a.symbol, "side": SIDE[a.side], "volume": a.volume,
                    "price": deal.get("executionPrice"), "deal_id": deal.get("dealId"),
                    "position_id": deal.get("positionId", a.position_id),
                    **({"pnl_usd": round(reports.realised_usd(deal, fx_rate), 4),
                        "entry": deal.get("closePositionDetail", {}).get("entryPrice"),
                        "reason": new_pick} if a.kind == "close" else {"reason": new_pick})})
                done.append(a)
                px_exec = deal.get("executionPrice")
                if a.kind == "open":
                    units = a.volume / 100
                    trade_msgs.append(reports.trade_opened(
                        name, a.symbol, SIDE[a.side], units, px_exec,
                        units * planner.base_usd_price(a.symbol, usd_px), nav_usd, rate,
                        why if why and why["symbol"] == a.symbol else None,
                        acct.get("take_profit_multiple"), acct.get("stop_out_fraction"), start_nav,
                        rules=trade_rules(acct)))
                else:
                    trade_msgs.append(reports.trade_closed(name, a.symbol, SIDE[a.side], a.volume / 100,
                                                           px_exec, deal, fx_rate, rate,
                                                           opened.get(a.position_id), new_pick))
            except Exception as e:  # noqa: BLE001 - record and continue with the rest
                led._append("executions", {"date": today, "kind": a.kind, "symbol": a.symbol,
                                           "volume": a.volume, "error": str(e)})
                failed.append(f"{a.symbol}: {e}")

    messages.extend(trade_msgs)
    if brain_rec is not None:
        brain_rec.update({"date": today, "nav_ksh": round(nav_usd * rate),
                          "floor_ksh": round(floor_level * rate) if floor_level is not None else None,
                          "executed": [f"{a.kind} {SIDE[a.side]} {a.symbol}" for a in done],
                          "failed": failed})
        led._append("decisions", brain_rec)
    lines = []
    if failed:
        lines.append("⚠️ Failed: " + html.escape("; ".join(failed)) + " (will retry next run)")
    elif not led.rebalanced_for(decision.date().isoformat()):
        led.add_event(today, "rebalance", decision.date().isoformat())   # only mark done when complete
    if lines:
        messages.append("\n".join(lines))


def trade_rules(acct: dict) -> str:
    parts = []
    if acct.get("bank_every_ksh"):
        parts.append(f"bank at +KSh {acct['bank_every_ksh']:,.0f} per trade")
    if acct.get("stop_atr"):
        parts.append(f"stop-loss sized to each pair's volatility ({acct['stop_atr']:g}× its daily range), "
                     "held at the broker")
    elif acct.get("stop_loss_ksh"):
        parts.append(f"stop-loss at −KSh {acct['stop_loss_ksh']:,.0f} per trade")
    if acct.get("floors_ksh"):
        f = acct["floors_ksh"]
        parts.append(f"capital floor KSh {f[0]:,.0f}: trading pauses there"
                     + (f"; if you restart it, the last floor is KSh {f[-1]:,.0f}" if len(f) > 1 else ""))
    elif acct.get("virtual_capital_usd") and acct.get("stop_out_fraction"):
        parts.append(f"capital floor KSh {acct['virtual_capital_usd'] * acct['stop_out_fraction'] * acct.get('ksh_per_usd', 129.0):,.0f}: "
                     "trading stops there")
    return " · ".join(parts)


def floor_usd(led: Ledger, acct: dict, start_nav: float) -> float | None:
    """Where trading stops. `floors_ksh: [4500, 3500]` = pause at KSh 4,500; each restart by the owner
    moves to the next floor (the last one repeats). Otherwise stop_out_fraction × round capital."""
    floors = acct.get("floors_ksh")
    if floors:
        restarts = sum(1 for e in led.events() if e["kind"] == "resume")
        return floors[min(restarts, len(floors) - 1)] / acct.get("ksh_per_usd", 129.0)
    frac = acct.get("stop_out_fraction")
    if not frac:
        return None
    return (round_capital(led, acct) if acct.get("virtual_capital_usd") else start_nav) * frac


def round_capital(led: Ledger, acct: dict) -> float:
    """Capital the floor is measured from: the starting capital, or what the owner restarted with."""
    import json as _json
    r = [e for e in led.events() if e["kind"] == "round_capital"]
    return float(_json.loads(r[-1]["detail"])["usd"]) if r else float(acct.get("virtual_capital_usd") or 0)


def stop_ksh_for(acct: dict, room_ksh: float | None, symbol: str | None = None, units: float = 0,
                 usd_px: dict | None = None, atr: dict | None = None, rate: float = 129.0) -> float | None:
    """Per-trade stop in KSh. With `stop_atr`: the pair's volatility (stop_atr × 14-day ATR), so quiet
    pairs get tight stops and wild pairs wide ones; otherwise the fixed stop_loss_ksh. Never deeper
    than the room left above the floor."""
    stop = acct.get("stop_loss_ksh")
    min_ok = 0.0
    if acct.get("stop_atr") and symbol and atr and symbol in atr and usd_px:
        per_price = units * planner.quote_usd(symbol, usd_px) * rate
        stop = acct["stop_atr"] * atr[symbol] * per_price
        min_ok = brain.MIN_STOP_ATR * atr[symbol] * per_price
    if room_ksh is None:
        return stop
    room = max(room_ksh, 1.0)
    # leave room for a next-best trade: risk at most this share of the room, unless that would put
    # the stop inside normal noise
    share = room * acct.get("max_room_per_trade", 1.0)
    cap = share if share >= min_ok else room
    return min(stop, cap) if stop else cap


def stop_too_tight(acct: dict, stop_ksh: float | None, symbol: str, units: float, usd_px: dict,
                   atr: dict, rate: float) -> bool:
    """True when the room left above the floor only allows a stop inside normal noise."""
    if not (acct.get("stop_atr") and stop_ksh and symbol in atr):
        return False
    full = brain.MIN_STOP_ATR * atr[symbol] * units * planner.quote_usd(symbol, usd_px) * rate
    return stop_ksh < full


def sltp_points(acct: dict, symbol: str, units: float, usd_px: dict, digits: int,
                rate: float, room_ksh: float | None = None, atr: dict | None = None) -> tuple[int | None, int | None]:
    """Relative (1/100000-price-unit) stop-loss and take-profit for a new position."""
    sl = tp = None
    stop = stop_ksh_for(acct, room_ksh, symbol, units, usd_px, atr, rate)
    if stop:
        sl = planner.relative_points(planner.protective_distance(
            symbol, units, stop / rate, usd_px, digits))
    if acct.get("bank_every_ksh"):
        tp = planner.relative_points(planner.protective_distance(
            symbol, units, acct["bank_every_ksh"] / rate, usd_px, digits))
    return sl, tp


def cooling_down(led: Ledger, today: str) -> list[str]:
    """Pairs skipped after a stop-loss (so the next-best trade is taken instead of re-entering)."""
    import json as _json
    out = set()
    for e in led.events():
        if e["kind"] == "cooldown":
            d = _json.loads(e["detail"])
            if d["until"] > today:
                out.add(d["symbol"])
    return sorted(out)


def _start_cooldown(led: Ledger, acct: dict, symbol: str, today: str) -> None:
    import json as _json
    days = acct.get("stop_cooldown_days", 21)                         # trading days
    until = (pd.Timestamp(today) + pd.offsets.BDay(days)).date().isoformat()
    led.add_event(today, "cooldown", _json.dumps({"symbol": symbol, "until": until}))


def _close_record(led, today, symbol, side, volume, position_id, deal, fx_rate, reason) -> float:
    pnl = round(reports.realised_usd(deal, fx_rate), 4)
    led._append("executions", {"date": today, "kind": "close", "symbol": symbol, "side": side,
                               "volume": volume, "position_id": position_id, "reason": reason,
                               "price": deal.get("executionPrice"), "deal_id": deal.get("dealId"),
                               "pnl_usd": pnl,
                               "entry": deal.get("closePositionDetail", {}).get("entryPrice")})
    return pnl


def protect_positions(c, led: Ledger, name: str, acct: dict, positions, specs, id_to_sym, usd_px,
                      fx_rate: float, rate: float, today: str, messages: list[str], dry_run: bool,
                      room_ksh: float | None = None, atr: dict | None = None) -> bool:
    """Per-trade rules, checked every run on top of the broker-side orders:
      * profit >= bank_every_ksh  -> close (the sweep banks it; the same trade reopens)
      * loss  >= stop_loss_ksh    -> close, skip that pair for a while, next-best trade opens
      * otherwise make sure the broker holds a stop-loss / take-profit for the position.
    Returns True if anything was closed."""
    bank_ksh = acct.get("bank_every_ksh")
    if not (bank_ksh or acct.get("stop_loss_ksh") or acct.get("stop_atr")):
        return False
    closed = False
    for p in positions:
        sym = id_to_sym.get(p.symbol_id)
        if not sym:
            continue
        u_usd = planner.unrealized_usd(sym, p, usd_px)
        side = SIDE[p.side]
        units = p.volume / 100
        sgn = 1 if p.side == BUY else -1
        digits = specs[sym].digits
        q_usd = planner.quote_usd(sym, usd_px)
        # this position's stop: the one held at the broker, else its volatility stop; never past the floor
        stop_ksh = stop_ksh_for(acct, room_ksh, sym, units, usd_px, atr, rate)
        if p.stop_loss is not None:
            broker_ksh = (p.price - p.stop_loss) * sgn * units * q_usd * rate
            stop_ksh = min(broker_ksh, room_ksh) if room_ksh is not None else broker_ksh
        reason = None
        if bank_ksh and u_usd * rate >= bank_ksh:
            reason = f"profit reached {reports.signed_ksh(u_usd, rate)}: banking it"
        elif stop_ksh and u_usd * rate <= -stop_ksh:
            reason = f"stop-loss: loss reached {reports.signed_ksh(u_usd, rate)}"
        if reason:
            if dry_run:
                print(f"[autotrade] {name}: would close {side} {sym} ({reason})")
                continue
            ev = c.close_position(p.position_id, p.volume)
            deal = ev.get("deal", {})
            _close_record(led, today, sym, side, p.volume, p.position_id, deal, fx_rate, reason)
            if reason.startswith("stop-loss"):
                _start_cooldown(led, acct, sym, today)
                reason += f"; skipping {sym} for {acct.get('stop_cooldown_days', 21)} trading days, next-best trade opens instead"
            messages.append(reports.trade_closed(name, sym, side, p.volume / 100, deal.get("executionPrice"),
                                                 deal, fx_rate, rate, p.open_ts, reason))
            closed = True
            continue
        sl = (round(p.price - sgn * planner.protective_distance(sym, units, stop_ksh / rate, usd_px, digits),
                    digits) if stop_ksh else None)
        tp = (round(p.price + sgn * planner.protective_distance(sym, units, bank_ksh / rate, usd_px, digits),
                    digits) if bank_ksh else None)
        too_loose = (sl is not None and p.stop_loss is not None
                     and (p.stop_loss - sl) * sgn < -2 * 10 ** -digits)     # broker stop below the floor
        if p.stop_loss is None or p.take_profit is None or too_loose:
            if dry_run:
                print(f"[autotrade] {name}: would attach stop-loss {sl} / take-profit {tp} to {side} {sym}")
                continue
            try:
                c.amend_sltp(p.position_id, sl, tp)
                led.add_event(today, "sltp_set", f"{sym} position {p.position_id}: SL {sl} TP {tp}")
                messages.append(f"🛡 <b>{name}</b>: {side} {sym} now protected at the broker: stop-loss "
                                f"<b>{sl}</b> (−KSh {stop_ksh:,.0f}) · take-profit <b>{tp}</b> "
                                f"(+KSh {bank_ksh:,.0f}).")
            except Exception as e:  # noqa: BLE001 - the per-run checks above still apply
                led.add_event(today, "sltp_error", f"{sym}: {e}")
                messages.append(f"⚠️ <b>{name}</b>: couldn't attach stop-loss/take-profit to {sym} "
                                f"({html.escape(str(e))}). The 2-hourly checks still apply.")
    return closed


def record_broker_closes(c, led: Ledger, name: str, acct: dict, positions, today: str, fx_rate: float, rate: float,
                         messages: list[str], dry_run: bool) -> bool:
    """Positions we opened that the broker closed on its own (stop-loss / take-profit hit between
    runs): record the result, report it, and start a cooldown after a stop. Returns True if any."""
    ex = led._read("executions")
    opened = {e["position_id"]: e for e in ex if e.get("kind") == "open" and e.get("position_id")}
    done = {e["position_id"] for e in ex if e.get("kind") == "close" and e.get("position_id")}
    live = {p.position_id for p in positions}
    missing = [pid for pid in opened if pid not in done and pid not in live]
    if not missing:
        return False
    now_ms = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)
    deals = c.deals(now_ms - 6 * 86_400_000, now_ms)
    for pid in missing:
        o = opened[pid]
        closing = [d for d in deals if d.get("positionId") == pid and d.get("closePositionDetail")]
        if dry_run:
            print(f"[autotrade] {name}: position {pid} ({o['symbol']}) was closed by the broker")
            continue
        if not closing:
            led._append("executions", {"date": today, "kind": "close", "symbol": o["symbol"],
                                       "side": o.get("side"), "volume": o.get("volume"), "position_id": pid,
                                       "reason": "closed outside the system (no deal found)"})
            messages.append(f"ℹ️ <b>{name}</b>: {o['symbol']} position {pid} was closed outside the system.")
            continue
        deal = closing[-1]
        pnl = reports.realised_usd(deal, fx_rate)
        reason = ("take-profit hit at the broker: profit banked" if pnl >= 0
                  else "stop-loss hit at the broker")
        _close_record(led, today, o["symbol"], o.get("side"), o.get("volume"), pid, deal, fx_rate, reason)
        if pnl < 0:
            _start_cooldown(led, acct, o["symbol"], today)
            reason += f"; skipping {o['symbol']} for a while, next-best trade opens instead"
        messages.append(reports.trade_closed(name, o["symbol"], o.get("side", "BUY"),
                                             (o.get("volume") or 0) / 100, deal.get("executionPrice"), deal,
                                             fx_rate, rate, None, reason))
    return True


def sweep_to_vault(led: Ledger, today: str, realised_trading_usd: float, capital_usd: float) -> float:
    """Move realised trading balance above capital into the vault. Returns USD banked (0 if none).
    Losses are never refilled from the vault."""
    excess = realised_trading_usd - capital_usd
    if excess <= 0.01:
        return 0.0
    led.add_event(today, "vault_sweep", f"{excess:.4f}")
    return excess


def health_line(led: Ledger, secret: str) -> str:
    """Last *trading* check (from the trade workflow) and login expiry, with an alarm if stale."""
    import json as _json
    trade_hb = led.dir / "trade_heartbeat.json"
    parts, alarm = [], False
    if trade_hb.exists():
        last = dt.datetime.fromisoformat(_json.loads(trade_hb.read_text())["last_check_utc"])
        hours = (dt.datetime.now(dt.timezone.utc) - last).total_seconds() / 3600
        alarm = hours > 30
        parts.append(f"last strategy check {hours:.0f}h ago")
    else:
        parts.append("no strategy check recorded yet")
    tok = tokens.load(secret)
    if tok:
        days = (tok["expires_at"] - dt.datetime.now(dt.timezone.utc).timestamp()) / 86400
        alarm = alarm or days < 3
        parts.append(f"broker login valid {days:.0f} more days (auto-renews)")
    return ("🚨 <b>System health: ATTENTION</b> · " if alarm else "🩺 System health: OK · ") + "; ".join(parts)


NAIROBI = dt.timezone(dt.timedelta(hours=3))
REPORT_STATE = Path(__file__).resolve().parent.parent / "ledger" / "report_state.json"


def report_due(now: dt.datetime | None = None, state_path: Path = REPORT_STATE) -> bool:
    """True if today's end-of-day report hasn't been sent and it's past 20:45 Nairobi on a weekday,
    or if a previous weekday's report was missed. Lets ANY run send it, so a dropped GitHub
    schedule can't cost the report."""
    import json as _json
    now = (now or dt.datetime.now(dt.timezone.utc)).astimezone(NAIROBI)
    last = _json.loads(state_path.read_text())["last_report_date"] if state_path.exists() else ""
    # most recent weekday whose 20:45 has passed
    day = now.date() if now.time() >= dt.time(20, 45) else now.date() - dt.timedelta(days=1)
    while day.weekday() >= 5:
        day -= dt.timedelta(days=1)
    return last < day.isoformat()


def mark_reported(now: dt.datetime | None = None, state_path: Path = REPORT_STATE) -> None:
    import json as _json
    now = (now or dt.datetime.now(dt.timezone.utc)).astimezone(NAIROBI)
    state_path.write_text(_json.dumps({"last_report_date": now.date().isoformat(),
                                       "sent_at": now.isoformat(timespec="seconds")}) + "\n")


def main(dry_run: bool = False, monitor: bool = False, summary: bool = False) -> int:
    cfg = load_config()
    if not dry_run and not summary and report_due():
        summary = True
        print("[autotrade] end-of-day report is due: sending it from this run")
    api_accounts = {n: a for n, a in cfg["accounts"].items() if a.get("enabled") and a.get("mode") == "api"}
    if not api_accounts:
        print("[autotrade] no enabled API accounts")
        return 0
    try:
        _, secret = tokens.env_credentials()
    except RuntimeError as e:
        print(f"[autotrade] skipped: {e}")
        return 0
    if tokens.load(secret) is None and not os.environ.get("CTRADER_REFRESH_TOKEN"):
        # credentials exist but the one-time ctrader-connect step hasn't run yet:
        # that's "not connected", not a failure; stay quiet instead of alerting nightly
        print("[autotrade] skipped: broker not connected yet (run ctrader-connect)")
        return 0
    messages: list[str] = []
    status = 0
    for name, acct in api_accounts.items():
        try:
            run_account(name, acct, cfg, messages, dry_run, monitor, summary)
        except Exception as e:  # noqa: BLE001 - one account failing must be reported, not hidden
            status = 1
            messages.append(f"❌ <b>{name}</b> autotrade error: {html.escape(str(e))}")
            print(f"[autotrade] {name}: {e}", file=sys.stderr)
    if messages and not dry_run:
        notify.send("\n\n".join(messages))
    if summary and not dry_run and status == 0:
        mark_reported()
    for m in messages:
        print(m)
    return status


if __name__ == "__main__":
    sys.exit(main(dry_run="--dry-run" in sys.argv, monitor="--monitor" in sys.argv,
                  summary="--summary" in sys.argv))
