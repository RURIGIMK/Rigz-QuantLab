"""Restart trading after the capital floor stopped it (owner's decision only).

    python -m quantlab.resume fx_bold_5k

Starts a new round from the account's current trading money. With floors_ksh (e.g. [4500, 3500])
the floor moves to the next level; otherwise it is stop_out_fraction of the new capital.
"""
from __future__ import annotations

import datetime as dt
import json
import sys

from quantlab import notify, reports
from quantlab.daily import load_config
from quantlab.ledger import Ledger


def resume(name: str, send: bool = True) -> str:
    acct = load_config()["accounts"][name]
    led = Ledger(name, acct.get("initial_cash", 0.0))
    if not led.halted():
        msg = f"ℹ️ <b>{name}</b> is already trading; nothing to restart."
    else:
        navs = led.nav_history()
        pot = navs[-1]["nav"] if navs else float(acct["virtual_capital_usd"])
        today = dt.datetime.now(dt.timezone(dt.timedelta(hours=3))).date().isoformat()
        led.add_event(today, "round_capital", json.dumps({"usd": round(pot, 4)}))
        led.add_event(today, "resume", "restarted by owner")
        from quantlab.autotrade import floor_usd
        rate = acct.get("ksh_per_usd", 129.0)
        fl = floor_usd(led, acct, pot) or 0
        msg = (f"▶️ <b>{name}</b> restarted by you with {reports.ksh(pot, rate)}. "
               f"New capital floor: {reports.ksh(fl, rate)}.")
    if send:
        notify.send(msg)
    print(msg)
    return msg


if __name__ == "__main__":
    resume(sys.argv[1] if len(sys.argv) > 1 else "fx_bold_5k")
