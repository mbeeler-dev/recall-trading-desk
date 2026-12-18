"""python3 test_recall.py   (no internet needed)"""
import copy
import datetime as dt
import json
import math
import os
import random
import re
import tempfile
import unittest

import desk
import page
import recall as r

REAL_MEMORY = r.Memory
NOW = dt.datetime(2026, 12, 8, 1, 5, tzinfo=dt.timezone.utc)


def series(seed, up=0.0, n=700, noise=.03):
    g, p, out = random.Random(seed), 100.0, []
    for _ in range(n):
        p *= math.exp(g.gauss(up, noise))
        out.append(p)
    return out


def small_memory(after=1.0, n=800):
    m, g = REAL_MEMORY(), random.Random(3)
    for i in range(n):
        m.add("btc", 100 + i * 3, [g.gauss(0, 1) for _ in r.FEATURES], [after] * 3)
    return m


class MemoryTests(unittest.TestCase):
    def test_finds_an_exact_match_first(self):
        m = small_memory()
        feats = [c[500] for c in m.cols]
        res = m.recall(feats, 5000, r.CFG)
        self.assertEqual(res["closest"][0][1], r.day_str(m.day[500]))
        self.assertEqual((res["n"], res["rose"]), (40, 40))
        self.assertAlmostEqual(res["edge"], 1.0, places=5)

    def test_never_uses_an_outcome_from_the_future(self):
        m = small_memory()
        today = 1200
        for i, d in enumerate(m.day):
            for a, h in zip(m.after, r.CFG["horizons"]):
                if d + h > today:
                    a[i] = -999.0          # poison everything not yet known
        self.assertAlmostEqual(m.recall([0.0] * 14, today, r.CFG)["edge"], 1.0, places=5)

    def test_one_wild_week_cannot_fill_the_list(self):
        m = small_memory()
        for _ in range(200):
            m.add("eth", 1001, [0.0] * 14, [-3.0] * 3)
        self.assertGreater(m.recall([0.0] * 14, 5000, r.CFG)["edge"], 0.0)   # two bad days count, not 200

    def test_shipped_memory_loads(self):
        m = r.Memory(os.path.join(r.HERE, "memory.bin"))
        self.assertGreater(len(m), 200000)
        self.assertEqual(r.day_str(max(m.day)), "2026-05-18")

    def test_fingerprint_needs_200_days(self):
        self.assertIsNone(r.fingerprint([1.0] * 199, [1] * 199))
        self.assertEqual(len(r.fingerprint(series(1), [1e6] * 700)[0]), 12)


class Accounts(unittest.TestCase):
    """decide() on a strong uptrend, with the memory for or against."""
    def setUp(self):
        c = [100 * 1.004 ** i * (1 + .01 * math.sin(i)) for i in range(250)]
        c[-1] = max(c) * 1.01
        self.v = {"BTC": desk.View("BTC", "2026-01-01", c, [1e9] * 243 + [2e9] * 7)}
        self.px, self.engine = {"BTC": c[-1]}, desk.Desk(r.DESK)

    def go(self, which, smooth, book=None, bad=None):
        return r.decide(which, self.engine, self.v, book or desk.Book(200, 200), self.px, bad or {}, {"BTC": {"smooth": smooth}} if smooth is not None else {}, r.CFG)

    def test_core_ignores_memory(self):
        self.assertEqual(self.go("core", -1.0)[0]["BTC"]["action"], "BUY")

    def test_memory_must_agree(self):
        self.assertEqual(self.go("memory", 0.3)[0]["BTC"]["action"], "BUY")
        for s in (-0.01, None):
            cards, orders = self.go("memory", s)
            self.assertEqual((cards["BTC"]["action"], orders), ("VETOED", []))

    def test_memory_can_order_a_sale_but_core_holds(self):
        for which, want in (("memory", ["SELL"]), ("core", [])):
            b = desk.Book(100, 200, {"BTC": desk.Position("BTC", .1, 200, self.px["BTC"] * .8, self.px["BTC"], 20, "x")})
            self.assertEqual([o.side for o in self.go(which, -0.2, b)[1]], want)

    def test_planned_loss_is_one_percent(self):
        o = self.go("core", 0)[1][0]
        self.assertLessEqual(o.usd * o.stop_pct / 100, 2.0001)


class Live(unittest.TestCase):
    """Whole runs against a fake internet."""
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        d = self.dir.name
        self.keep = r.STATE, r.LEARNED, r.EXAM, page.PATH, desk.http, r.Memory, r.time.sleep
        r.STATE, r.LEARNED, r.EXAM, page.PATH = (os.path.join(d, x) for x in ("a.json", "l.json", "e.json", "p.html"))
        r.Memory = lambda path=None: small_memory()
        r.time.sleep = lambda s: None
        self.mult, self.down, self.title, self.asked = 1.0, False, "Bitcoin climbs", []
        self.paths = {c: [100 * 1.004 ** i * (1 + .01 * math.sin(i + k)) for i in range(900)] for k, c in enumerate(r.CFG["coins"])}
        desk.http = self.http

    def tearDown(self):
        r.STATE, r.LEARNED, r.EXAM, page.PATH, desk.http, r.Memory, r.time.sleep = self.keep
        self.dir.cleanup()

    def http(self, u, timeout=20):
        self.asked.append(u)
        if self.down:
            raise OSError("offline <b>")
        px = lambda c, d: self.paths[c][(d - dt.date(2024, 8, 1)).days]
        if "/candles" in u:
            c = u.split("/products/")[1].split("-")[0]
            s, e = (dt.date.fromisoformat(x) for x in re.findall(r"(\d{4}-\d\d-\d\d)T", u))
            assert (e - s).days < 300
            return json.dumps([[int(dt.datetime(x.year, x.month, x.day, tzinfo=dt.timezone.utc).timestamp()), 1, 1, 1, px(c, x), 1e6] for x in (e - dt.timedelta(days=i) for i in range((e - s).days + 1))])
        if "/ticker" in u:
            return json.dumps({"price": str(px(u.split("/products/")[1].split("-")[0], NOW.date()) * self.mult)})
        if "kraken" in u or "coinmetrics" in u:
            raise OSError("not in this test")
        if "fng" in u:
            return json.dumps({"data": [{"value": "50"}]})
        return f"<rss><channel><item><title>{self.title}</title><pubDate>{NOW:%a, %d %b %Y %H:%M:%S} +0000</pubDate></item></channel></rss>"

    def data(self):
        self.raw = open(os.path.join(self.dir.name, "live-data.js")).read()
        return json.loads(self.raw[len("window.RECALL="):self.raw.index(";window.onRecall")])

    def check(self, s, hours=0):
        return r.check(r.CFG, s, NOW + dt.timedelta(hours=hours))

    def test_buys_once_then_only_checks_stops(self):
        s = r.new_state(r.CFG)
        first = self.check(s)
        self.assertTrue(any(w == "core" for w, _ in first) and any(w == "memory" for w, _ in first))
        self.asked.clear()
        self.assertEqual(self.check(s, 1), [])
        self.assertFalse([u for u in self.asked if "candles" in u])
        self.mult = 0.5
        sold = self.check(s, 2)
        self.assertEqual({f["side"] for _, f in sold}, {"SELL"})
        self.assertFalse(s["accounts"]["core"]["book"]["positions"] or s["accounts"]["memory"]["book"]["positions"])
        for a in s["accounts"].values():
            cash = 200 + sum(t["usd"] if t["side"] == "SELL" else -t["usd"] for t in a["trades"])
            self.assertAlmostEqual(cash, a["book"]["cash"], places=6)

    def test_state_survives_saving(self):
        s = r.new_state(r.CFG)
        self.check(s)
        self.assertEqual(json.loads(json.dumps(s)), s)

    def test_hack_headline_blocks_that_coin(self):
        self.title = "Ripple wallet hacked"
        s = r.new_state(r.CFG)
        self.check(s)
        self.assertEqual(s["accounts"]["core"]["cards"]["XRP"]["action"], "VETOED")

    def test_offline_trades_nothing_and_says_so(self):
        self.down = True
        with self.assertRaises(SystemExit):
            r.run(r.CFG)
        data = self.data()
        self.assertIn("offline", data["error"])
        self.assertNotIn("<", self.raw)          # nothing from outside can break out of the script
        self.assertFalse(os.path.exists(r.STATE))

    def test_page_shows_everything(self):
        s = r.new_state(r.CFG)
        self.check(s)
        self.check(s, 1)
        res = dict(total=.1, max_dd=.05, trades=3)
        page.write(r.CFG, s, dict(start="a", end="b", results=dict(core=res, memory=res, hold=res)))
        data = self.data()
        m = data["scores"]["BTC"]
        self.assertEqual((len(m["matches"]), len(m["at"]), len(m["matches"][0][4]), len(m["matches"][0][3])), (40, 3, 3, 3))
        self.assertEqual((len(data["curve"]), len(data["curve"][0]), data["exam"]["start"]), (2, 4, "a"))
        self.assertIn("Memory cloud", open(page.PATH).read())


class Replay(unittest.TestCase):
    def test_changing_the_future_does_not_change_the_past(self):
        n = 420
        days = [r.day_str(4800 + i) for i in range(n)]
        a = {c: (days, series(i, .002, n), [1e9] * n) for i, c in enumerate(r.CFG["coins"])}
        b = copy.deepcopy(a)
        for c in b:
            for i in range(331, n):
                b[c][1][i] *= random.Random(i).uniform(.3, 3)
        sc = {d: {c: {"smooth": .2} for c in a} for d in days}
        for which in ("core", "memory"):
            x, y = (r.simulate(which, h, {}, sc, r.CFG, days[210]) for h in (a, b))
            k = 331 - 210
            self.assertEqual(x[1][:k], y[1][:k])
            self.assertNotEqual(x[1], y[1])
            self.assertTrue(x[2])


if __name__ == "__main__":
    unittest.main()
