#!/usr/bin/env python3
"""
RECALL - a 12-expert trading desk with a pattern memory. PAPER MONEY ONLY.

  python3 recall.py run       one check: decides once a day, checks stops every time, updates the page
  python3 recall.py status    both pretend accounts
  python3 recall.py why BTC   the past days that look most like the latest one
  python3 recall.py exam      test both accounts on prices from after the research ended

Two accounts race on the same nine coins:
  Core    trend, momentum, breakout, volume, whale and dip experts vote; risk experts can veto
  Memory  the same desk, but the pattern memory must agree before a buy and can order a sale

The memory holds about 200,000 past days from 74 coins since 2013. For each coin it finds the 40
that looked most like the latest day and asks what happened next.

Needs Python 3.9+ and nothing else. No keys. No code here can place a real order.
"""
from __future__ import annotations

import array
import datetime as dt
import heapq
import json
import math
import os
import struct
import sys
import time

import desk

HERE = os.path.dirname(os.path.abspath(__file__))
DAY0 = dt.date(2013, 1, 1)

CFG = {
    "coins": ["BTC", "ETH", "XRP", "LTC", "BCH", "DOGE", "ADA", "LINK", "XLM"],
    "start_cash": 200.0,
    "matches": 40, "per_block": 2, "block_days": 10, "shortlist": 600, "horizons": [5, 10, 20], "smooth_days": 5,
    "memory_buy_above": 0.0,       # Memory account: a buy needs a five-day average score above this
    "memory_sell_below": -0.10,    # and a held coin is sold below this
}
DESK = {**json.loads(json.dumps(desk.DEFAULTS)), "coins": CFG["coins"], "start_cash": CFG["start_cash"], "min_order_usd": 1.0}
RESEARCH_ENDED = "2026-05-23"
FEATURES = ["1 day", "3 day", "7 day", "14 day", "30 day", "60 day", "90 day", "vs 50-day average", "vs 200-day average",
            "below its 180-day high", "calm or wild", "volume", "Bitcoin 30 day", "Bitcoin vs 200-day average"]
WEIGHT = [.5, .7, 1, 1, 1, 1, 1, 1, 1, 1, .7, .5, 1, 1]


def day_no(d):
    return (dt.date.fromisoformat(d) - DAY0).days


def day_str(n):
    return (DAY0 + dt.timedelta(days=n)).isoformat()


# ---------------------------------------------------------------- what today looks like
def stdev(x):                      # sample standard deviation
    m = sum(x) / len(x)
    return math.sqrt(sum((v - m) ** 2 for v in x) / (len(x) - 1))


def fingerprint(closes, volumes):
    """The chart ending at the last close, as 12 numbers measured in units of the coin's own volatility.
    Returns (numbers, daily volatility), or None without 200 days of prices."""
    if len(closes) < 200 or min(closes[-200:]) <= 0:
        return None
    lp = [math.log(c) for c in closes[-200:]]
    rets = [b - a for a, b in zip(lp, lp[1:])]
    vol = stdev(rets[-60:])
    if vol <= 0:
        return None
    f = [(lp[-1] - lp[-1 - n]) / (vol * math.sqrt(n)) for n in (1, 3, 7, 14, 30, 60, 90)]
    f += [math.log(closes[-1] / (sum(closes[-n:]) / n)) / (vol * math.sqrt(n)) for n in (50, 200)]
    f.append(math.log(closes[-1] / max(closes[-180:])) / (vol * math.sqrt(180)))
    f.append(math.log(max(stdev(rets[-10:]), 1e-9) / vol))
    long = sum(volumes[-60:]) / 60
    f.append(math.log(max(sum(volumes[-7:]) / 7, 1e-9) / long) if long > 0 else 0.0)
    return [max(-5.0, min(5.0, x)) for x in f], vol


_MAP = {}


def place(feats):
    """Where a day sits in the 3D memory cloud on the page. Only for the picture, never for decisions."""
    if not _MAP:
        with open(os.path.join(HERE, "map.json")) as f:
            _MAP.update(json.load(f))
    return [round(sum(a * b for a, b in zip(row, feats)) - o, 2) for row, o in zip(_MAP["proj"], _MAP["off"])]


# ---------------------------------------------------------------- the memory
class Memory:
    """Past days: where each coin's chart stood, and what the next 5, 10 and 20 days did (in volatility units)."""

    def __init__(self, path=None):
        self.names, self.day, self.coin = [], array.array("h"), array.array("B")
        self.cols = [array.array("f") for _ in FEATURES]
        self.after = [array.array("f") for _ in range(3)]
        self._scaled = None
        if path:
            self._load(path)

    def _load(self, path):
        with open(path, "rb") as f:
            magic, n, k = struct.unpack("<4sII", f.read(12))
            if magic != b"RCL1":
                raise ValueError("memory.bin is damaged. Copy it over again.")
            self.names = json.loads(f.read(k))

            def col(code, size):
                a = array.array(code)
                a.frombytes(f.read(n * size))
                if sys.byteorder == "big":
                    a.byteswap()
                if len(a) != n:
                    raise ValueError("memory.bin is incomplete. Copy it over again.")
                return a
            self.day, self.coin = col("h", 2), col("B", 1)
            self.cols = [array.array("f", (x / 1000 for x in col("h", 2))) for _ in FEATURES]
            self.after = [array.array("f", (x / 1000 if x != -32768 else math.nan for x in col("h", 2))) for _ in range(3)]

    def __len__(self):
        return len(self.day)

    def add(self, name, day, feats, after):
        if name not in self.names:
            self.names.append(name)
        self.day.append(day)
        self.coin.append(self.names.index(name))
        for c, v in zip(self.cols, feats):
            c.append(v)
        for c, v in zip(self.after, after):
            c.append(math.nan if v is None else v)
        self._scaled = None

    def _prepare(self):
        if self._scaled is None:
            self._scale = []
            for c, w in zip(self.cols, WEIGHT):
                m = math.fsum(c) / len(c)
                self._scale.append(w / math.sqrt(math.fsum((x - m) ** 2 for x in c) / len(c)))
            self._scaled = [[x * s for x in c] for c, s in zip(self.cols, self._scale)]

    def recall(self, feats, today, cfg):
        """The closest past days, using only outcomes already known by `today`."""
        self._prepare()
        q0, q1, q2, q3, q4, q5, q6, q7, q8, q9, qa, qb, qc, qd = (x * s for x, s in zip(feats, self._scale))
        dist = [(a - q0) ** 2 + (b - q1) ** 2 + (c - q2) ** 2 + (d - q3) ** 2 + (e - q4) ** 2 + (f - q5) ** 2 + (g - q6) ** 2 + (h - q7) ** 2
                + (i - q8) ** 2 + (j - q9) ** 2 + (k - qa) ** 2 + (l - qb) ** 2 + (m - qc) ** 2 + (n - qd) ** 2
                for a, b, c, d, e, f, g, h, i, j, k, l, m, n in zip(*self._scaled)]
        edges, shown = [], None
        for hi, horizon in enumerate(cfg["horizons"]):
            known, after = today - horizon, self.after[hi]
            near = heapq.nsmallest(cfg["shortlist"], (i for i in range(len(dist)) if self.day[i] <= known and after[i] == after[i]), key=dist.__getitem__)
            picked, used = [], {}
            for i in near:
                b = self.day[i] // cfg["block_days"]      # at most two from the same ten days, so one wild week cannot fill the list
                if used.get(b, 0) < cfg["per_block"]:
                    picked.append(i)
                    used[b] = used.get(b, 0) + 1
                    if len(picked) == cfg["matches"]:
                        break
            if not picked:
                return None
            d = [math.sqrt(dist[i]) for i in picked]
            mean = sum(d) / len(d) + 1e-9
            w = [math.exp(-(x / mean) ** 2) for x in d]
            v = [max(-3.0, min(3.0, after[i])) for i in picked]
            edges.append(sum(a * b for a, b in zip(w, v)) / sum(w))
            if hi == 1:
                num = lambda x: None if x != x else round(x, 2)
                shown = dict(rose=sum(x > 0 for x in v), n=len(v), distance=mean, at=place(feats),
                             matches=[[self.names[self.coin[i]].upper(), day_str(self.day[i]), round(x, 2), [num(a[i]) for a in self.after], place([c[i] for c in self.cols])]
                                      for i, x in zip(picked, d)],
                             closest=[[self.names[self.coin[i]].upper(), day_str(self.day[i]), round(after[i], 2)] for i in picked[:5]])
        return dict(edge=sum(edges) / len(edges), parts=edges, **shown)


# ---------------------------------------------------------------- learning and looking
def learn(mem, hist, cfg, learned):
    """Add each finished day of the traded coins to the memory once its next 20 days are known."""
    done, last = {(c, d) for c, d, *_ in learned}, max(mem.day)
    btc_days = {d: i for i, d in enumerate(hist["BTC"][0])}
    new = []
    for coin, (days, cl, vo) in hist.items():
        for i in range(199, len(days) - 20):
            n = day_no(days[i])
            if n <= last or (coin, n) in done or days[i] not in btc_days:
                continue
            f, b = fingerprint(cl[:i + 1], vo[:i + 1]), btc_days[days[i]]
            bf = fingerprint(hist["BTC"][1][:b + 1], hist["BTC"][2][:b + 1])
            if f and bf:
                new.append([coin, n, [round(x, 4) for x in f[0] + [bf[0][4], bf[0][8]]],
                            [round(math.log(cl[i + h] / cl[i]) / (f[1] * math.sqrt(h)), 4) for h in cfg["horizons"]]])
    return learned + new


def look(mem, hist, coin, day, cfg):
    """Ask the memory about one coin on one finished day."""
    (days, cl, vo), (bd, bc, bv) = hist[coin], hist["BTC"]
    if day not in days or day not in bd:
        return None
    i, b = days.index(day) + 1, bd.index(day) + 1
    f, bf = fingerprint(cl[:i], vo[:i]), fingerprint(bc[:b], bv[:b])
    if not f or not bf:
        return None
    r = mem.recall(f[0] + [bf[0][4], bf[0][8]], day_no(day), cfg)
    return r and {**r, "vol": f[1]}


def memory_scores(mem, hist, cfg, cache, days):
    """Five-day average of what the memory says, per coin, for the latest day. Fills `cache` with new days."""
    out = {}
    for coin in hist:
        e = cache.setdefault(coin, {})
        res = None
        for d in days:
            if d not in e or d == days[-1]:
                res = look(mem, hist, coin, d, cfg)
                e[d] = res["edge"] if res else None
        got = [e[d] for d in days if e.get(d) is not None]
        out[coin] = {**res, "smooth": sum(got) / len(got)} if res and len(got) >= 2 else None
        cache[coin] = {d: e[d] for d in sorted(e)[-15:]}
    return out


def decide(which, engine, views, book, live, bad, scores, cfg):
    """One account's daily decision. `views` are what the desk experts may see."""
    if which == "memory":
        vs = {}
        for c, v in views.items():
            m = scores.get(c)
            no = [] if m and m["smooth"] > cfg["memory_buy_above"] else ["the memory does not agree" if m else "the memory has no reading"]
            vs[c] = desk.View(v.coin, v.date, v.closes, v.volumes, v.netflow, v.news_flags + no, v.greed)
        views = vs
    cards, orders = engine.decide(views, book, live, bad)
    for c, k in cards.items():
        k["note"] = k["note"].replace("headline risk: the memory", "the memory")
    if which == "memory":
        for c in book.positions:
            m = scores.get(c)
            if c not in bad and m and m["smooth"] < cfg["memory_sell_below"] and not any(o.coin == c for o in orders):
                orders.insert(0, desk.Order("SELL", c, f"the memory turned against it ({m['smooth']:+.2f})"))
                cards[c].update(action="SELL", note=orders[0].why)
    return cards, orders


# ---------------------------------------------------------------- files
STATE, LEARNED, EXAM = (os.path.join(HERE, n) for n in ("accounts.json", "learned.json", "exam.json"))


def load(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path) as f:
        return json.load(f)


def save(path, data):
    with open(path + ".tmp", "w") as f:
        json.dump(data, f)
    os.replace(path + ".tmp", path)


def new_state(cfg):
    acc = lambda: dict(book=desk.asdict(desk.Book(cfg["start_cash"], cfg["start_cash"])), trades=[], curve=[], cards={})
    return dict(start=cfg["start_cash"], accounts=dict(core=acc(), memory=acc()), last_day="", edges={}, scores={}, live={}, notes=[], checked="", hold=None, memory_size=0)


def to_book(b):
    return desk.Book(b["cash"], b["peak"], {c: desk.Position(**p) for c, p in b["positions"].items()}, b["halted_until"])


# ---------------------------------------------------------------- live run
def read_history(cfg, today):
    hist, notes = {}, []
    for c in cfg["coins"]:
        try:
            h, price = desk.fetch_coinbase(c, today)
            if h[0]:
                hist[c] = h
        except Exception as e:
            notes.append(f"{c}: no price history ({type(e).__name__})")
    return hist, notes


def build_memory(hist, cfg):
    mem = Memory(os.path.join(HERE, "memory.bin"))
    learned = learn(mem, hist, cfg, load(LEARNED, []))
    for row in learned:
        mem.add(row[0].lower(), *row[1:])
    return mem, learned


def check(cfg, s, now):
    """One pass over both accounts. Changes s and returns the trades made."""
    today, stamp, yesterday = now.date(), now.strftime("%Y-%m-%d %H:%M"), (now.date() - dt.timedelta(days=1)).isoformat()
    live = {}
    for c in cfg["coins"]:
        try:
            live[c] = float(json.loads(desk.http(f"https://api.exchange.coinbase.com/products/{c}-USD/ticker"))["price"])
        except Exception:
            time.sleep(1)
            live[c] = float(json.loads(desk.http(f"https://api.exchange.coinbase.com/products/{c}-USD/ticker"))["price"])
    fills, new_day = [], s["last_day"] < yesterday
    if new_day:
        print("New day: reading price history and searching the memory. This takes a minute or two.", flush=True)
        hist, notes = read_history(cfg, today)
        if "BTC" not in hist or hist["BTC"][0][-1] != yesterday:
            raise RuntimeError("yesterday's Bitcoin candle is not ready yet")
        titles, ok = desk.fetch_titles(now)
        if not ok:
            notes.append("News feeds unreachable, so no news check today")
        try:
            greed = float(json.loads(desk.http("https://api.alternative.me/fng/?limit=1"))["data"][0]["value"])
        except Exception:
            greed = None
            notes.append("Fear & Greed unreachable, so no euphoria check today")
        views, bad = {}, {}
        for c, (days, cl, vo) in hist.items():
            nf = []
            if c in ("BTC", "ETH"):
                try:
                    nf = desk.fetch_flows(c, days)
                except Exception:
                    notes.append(f"Whale expert: no exchange-flow data for {c}")
            try:
                second = desk.fetch_kraken_price(c)
            except Exception:
                second = None
            views[c] = desk.View(c, days[-1], cl, vo, nf, desk.flag_news(titles, c), greed)
            problem = desk.a18_monitor(views[c], today, live[c], second)
            if problem:
                bad[c] = problem
        mem, learned = build_memory(hist, cfg)
        days = [day_str(day_no(yesterday) - k) for k in range(cfg["smooth_days"] - 1, -1, -1)]
        scores = memory_scores(mem, {c: h for c, h in hist.items() if c not in bad}, cfg, s["edges"], days)
        save(LEARNED, learned)
        s["scores"], s["memory_size"], s["notes"] = scores, len(mem), notes + [f"{c}: {w}" for c, w in bad.items()]
        engine = desk.Desk(DESK)
    for which, acc in s["accounts"].items():
        book, orders = to_book(acc["book"]), []
        if new_day:
            for c in book.positions:
                if c not in views:
                    raise RuntimeError(f"no price history for {c}, which an account holds")
            cards, orders = decide(which, engine, views, book, live, bad, scores, cfg)
            acc["cards"] = {c: dict(action=k["action"], score=k["score"], note=k["note"], votes={n: [v.score, v.why] for n, v in k["votes"].items()}) for c, k in cards.items()}
        for c, p in book.positions.items():          # stops, on every check
            if live[c] <= p.stop and not any(o.coin == c for o in orders):
                orders.insert(0, desk.Order("SELL", c, f"stop hit at {p.stop:,.4g}"))
        done = desk.Desk(DESK).fill(book, orders, live, stamp)
        acc["trades"] += done
        acc["book"] = desk.asdict(book)
        fills += [(which, f) for f in done]
        acc["curve"].append([stamp, round(book.equity(live), 4)])
    if new_day:
        s["last_day"] = yesterday
    if not s["hold"]:
        s["hold"] = {c: s["start"] / len(cfg["coins"]) * 0.999 * 0.994 / live[c] for c in cfg["coins"]}
        s["hold_curve"] = []
    s["hold_curve"].append(round(sum(q * live[c] for c, q in s["hold"].items()), 4))
    s["live"], s["checked"] = live, stamp
    return fills


def run(cfg):
    import page
    s = load(STATE)
    if s and s["start"] != cfg["start_cash"]:
        os.replace(STATE, f"{STATE[:-5]}_old_{int(time.time())}.json")
        s = None
    s = s or new_state(cfg)
    try:
        fills = check(cfg, s, dt.datetime.now(dt.timezone.utc))
        save(STATE, s)
    except Exception as e:
        page.write(cfg, load(STATE) or new_state(cfg), load(EXAM), f"{type(e).__name__}: {e}")
        raise SystemExit(f"This check failed and nothing was traded: {type(e).__name__}: {e}")
    page.write(cfg, s, load(EXAM))
    for c in cfg["coins"]:
        k, m = s["accounts"]["core"]["cards"].get(c), s["scores"].get(c)
        if k:
            print(f"{c:5}${s['live'][c]:<12,.4f}desk {k['score']:+.2f}   memory {m['smooth']:+.2f}" if m else f"{c:5}${s['live'][c]:<12,.4f}desk {k['score']:+.2f}   memory: none")
    for w, f in fills:
        print(f"PAPER [{w.title()}] {f['side']} {f['coin']} ${f['usd']:.2f}  ({f['why']})")
    status(s)


def status(s):
    for w, a in s["accounts"].items():
        sells = [t for t in a["trades"] if t["side"] == "SELL"]
        print(f"{w.title():7}${a['curve'][-1][1]:,.2f}   {len(a['book']['positions'])} open, {len(sells)} closed, {sum(t['pnl'] > 0 for t in sells)} winners")
    print(f"Just holding the nine coins: ${s['hold_curve'][-1]:,.2f}")


# ---------------------------------------------------------------- exam on prices the research never saw
def simulate(which, hist, flows, scores_by_day, cfg, start, delay=1):
    """Daily replay: decide on one close, trade at the next. The same decide() as the live run."""
    engine, book, pending, trades, eq = desk.Desk(DESK), desk.Book(cfg["start_cash"], cfg["start_cash"]), [], [], []
    index = {c: {d: i for i, d in enumerate(h[0])} for c, h in hist.items()}
    days = [d for d in hist["BTC"][0] if d >= start]
    last = {}
    for d in days:
        views = {}
        for c, (_, cl, vo) in hist.items():
            i = index[c].get(d)
            if i is None:
                continue
            last[c] = cl[i]
            lo = max(0, i - 202)
            f = flows.get(c) or []
            views[c] = desk.View(c, d, cl[lo:i + 1], vo[lo:i + 1], f[lo:i] if f else [])
        trades += engine.fill(book, [o for o in pending if o.coin in last], last, d)
        _, pending = decide(which, engine, views, book, last, {}, scores_by_day.get(d, {}), cfg)
        eq.append(book.equity(last))
    return days, eq, trades


def exam(cfg):
    import page
    hist, _ = read_history(cfg, dt.datetime.now(dt.timezone.utc).date())
    if len(hist) < len(cfg["coins"]):
        raise SystemExit("Some price histories could not be read. Try again later.")
    flows = {}
    for c in ("BTC", "ETH"):
        try:
            flows[c] = desk.fetch_flows(c, hist[c][0]) + [None]
        except Exception:
            pass
    mem, _ = build_memory(hist, cfg)
    start = day_str(day_no(RESEARCH_ENDED) + 1)
    all_days = [d for d in hist["BTC"][0] if d >= day_str(day_no(start) - cfg["smooth_days"])]
    cache, by_day = {}, {}
    print(f"Exam: replaying {len(all_days)} days that the research never saw. About ten minutes. You can keep using the Mac.", flush=True)
    for n, d in enumerate(all_days):
        days = [day_str(day_no(d) - k) for k in range(cfg["smooth_days"] - 1, -1, -1) if day_str(day_no(d) - k) >= all_days[0]]
        by_day[d] = memory_scores(mem, hist, cfg, cache, days)
        if n % 20 == 19:
            print(f"  {n + 1} of {len(all_days)} days", flush=True)
    out = dict(start=start, end=all_days[-1], results={})
    for which in ("core", "memory"):
        days, eq, tr = simulate(which, hist, flows, by_day, cfg, start)
        out["results"][which] = desk.a17_analyst(days, eq, tr)
    i = {c: h[0].index(start) for c, h in hist.items()}
    hold = [sum(h[1][i[c] + k] / h[1][i[c]] for c, h in hist.items()) / len(hist) * cfg["start_cash"] for k in range(len(days)) if all(i[c] + k < len(h[1]) for c, h in hist.items())]
    out["results"]["hold"] = desk.a17_analyst(days, hold, [])
    save(EXAM, out)
    for k, r in out["results"].items():
        print(f"{k.title():7}{r['total']:+.1%}, worst drop {r['max_dd']:.1%}, {r['trades']} trades")
    if load(STATE):
        page.write(cfg, load(STATE), out)


def main(argv):
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "run":
        run(CFG)
    elif cmd == "exam":
        exam(CFG)
    elif cmd in ("status", "why"):
        s = load(STATE)
        if not s or not s["checked"]:
            raise SystemExit("No checks yet. Start with: python3 recall.py run")
        if cmd == "status":
            return status(s)
        k = s["scores"].get((argv[2] if len(argv) > 2 else "BTC").upper())
        if not k:
            raise SystemExit("No memory reading for that coin.")
        print(f"After the {k['n']} closest matches, price was higher 10 days later {k['rose']} times. Closest days:")
        for c, d, r in k["closest"]:
            print(f"  {c:6}{d}  next 10 days: {'up' if r > 0 else 'down'} ({r:+.1f} volatility units)")
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv)
