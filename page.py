"""Writes the numbers for the live page. ui.html is the page itself; this fills live-data.js, which the page re-reads."""
import json
import os

import recall as r

PATH = os.path.join(r.HERE, "live.html")


def thin(v, n=1500):
    step = max(1, len(v) // n)
    return v[::step] + ([v[-1]] if v and (len(v) - 1) % step else [])


def put(path, text):
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(path + ".tmp", path)


def write(cfg, s, exam=None, error=""):
    core = s["accounts"]["core"]["curve"]
    curve = [[c[0], c[1], m[1], h] for c, m, h in zip(core, s["accounts"]["memory"]["curve"], s.get("hold_curve", []))]
    data = dict(checked=s["checked"], last_day=s["last_day"], start=s["start"], coins=cfg["coins"], live=s["live"], scores=s["scores"], notes=s["notes"], error=error, exam=exam,
                hold=s["hold"], memory_size=s["memory_size"], curve=thin(curve),
                need=dict(buy=r.DESK["buy_score"], confirm=r.DESK["min_confirmations"], mem_buy=cfg["memory_buy_above"], mem_sell=cfg["memory_sell_below"]),
                accounts={k: dict(book=a["book"], cards=a["cards"], trades=a["trades"][-60:], closed=sum(t["side"] == "SELL" for t in a["trades"]),
                                  wins=sum(t["side"] == "SELL" and t["pnl"] > 0 for t in a["trades"])) for k, a in s["accounts"].items()})
    # "<" is escaped so that nothing in a headline can end the script
    put(os.path.join(os.path.dirname(PATH), "live-data.js"), "window.RECALL=" + json.dumps(data).replace("<", "\\u003c") + ";window.onRecall&&window.onRecall();")
    with open(os.path.join(r.HERE, "ui.html"), encoding="utf-8") as f:
        ui = f.read()
    if not os.path.exists(PATH) or open(PATH, encoding="utf-8").read() != ui:
        put(PATH, ui)
