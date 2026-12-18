"""The desk: the experts, the risk rules and the price feeds used by recall.py. Same rules as DESK18, on nine coins."""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import ssl
import subprocess
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field

HERE = os.path.dirname(os.path.abspath(__file__))

DEFAULTS = {
    "coins": ["BTC", "ETH", "SOL", "XRP"],
    "start_cash": 10000.0,
    # costs, charged on every buy and every sell
    "fee_pct": 0.60,
    "slippage_pct": 0.10,
    # supervisor
    "weights": {"trend": 0.30, "momentum": 0.25, "breakout": 0.20,
                "volume": 0.10, "whale": 0.10, "scalper": 0.05},
    "buy_score": 0.40,
    "sell_score": -0.15,
    "min_confirmations": 3,
    # indicators
    "sma_fast": 50, "sma_slow": 200, "breakout_days": 20, "breakdown_days": 10,
    "mom_short": 30, "mom_long": 90,
    # risk
    "risk_per_trade_pct": 1.0,
    "stop_moves": 4.0,
    "min_stop_pct": 3.0, "max_stop_pct": 25.0,
    "max_position_pct": 30.0,
    "max_total_exposure_pct": 80.0,
    "max_open_risk_pct": 4.0,
    "drawdown_half_size_pct": 8.0,
    "drawdown_halt_pct": 15.0,
    "halt_days": 30,
    "greed_veto": 90,
    "min_order_usd": 10.0,
}


# ---------------------------------------------------------------- indicators
def mean(x):
    return sum(x) / len(x)


def sma(x, n):
    return mean(x[-n:])


def avg_move(closes, n=20):
    """Average absolute daily move as a fraction of price (a close-only ATR)."""
    w = closes[-(n + 1):]
    return mean([abs(b / a - 1) for a, b in zip(w, w[1:])])


def rsi(closes, n):
    w = closes[-(n + 1):]
    ch = [b - a for a, b in zip(w, w[1:])]
    up, dn = sum(c for c in ch if c > 0), -sum(c for c in ch if c < 0)
    return 50.0 if up + dn == 0 else 100 * up / (up + dn)


# ---------------------------------------------------------------- data shapes
@dataclass
class View:
    """What agents may see for one coin at decision time. Nothing later exists."""
    coin: str
    date: str
    closes: list
    volumes: list
    netflow: list = field(default_factory=list)  # exchange net inflow, USD, 1 day late
    news_flags: list = field(default_factory=list)
    greed: float | None = None


@dataclass
class Vote:
    score: float | None  # -1 bearish .. +1 bullish, None = abstain
    why: str


@dataclass
class Position:
    coin: str
    qty: float
    entry: float
    stop: float
    high: float
    cost: float  # cash paid, fees included
    opened: str


@dataclass
class Book:
    cash: float
    peak: float
    positions: dict = field(default_factory=dict)
    halted_until: str = ""

    def equity(self, prices):
        return self.cash + sum(p.qty * prices[c] for c, p in self.positions.items())


@dataclass
class Order:
    side: str
    coin: str
    why: str
    usd: float = 0.0
    stop_pct: float = 0.0


# ================================================================ THE 18 AGENTS
# --- Market intelligence ---------------------------------------------------
def a01_scout(v, cfg):
    """News. Veto only."""
    return f"headline risk: {v.news_flags[0]}" if v.news_flags else None


def a02_whale(v, cfg):
    """Coins moving onto exchanges (possible selling) vs off them."""
    f = v.netflow
    if len(f) < 187 or any(x is None for x in f[-187:]):
        return Vote(None, "no exchange-flow data")
    weekly = [sum(f[i - 7:i]) for i in range(len(f) - 180, len(f) + 1)]
    m = mean(weekly)
    sd = math.sqrt(mean([(x - m) ** 2 for x in weekly])) or 1.0
    z = (weekly[-1] - m) / sd
    word = "onto" if weekly[-1] > 0 else "off"
    return Vote(-math.tanh(z / 2), f"${abs(weekly[-1]) / 1e6:,.0f}M net {word} exchanges this week (z {z:+.1f})")


def a03_sentiment(v, cfg):
    """Fear & Greed index. Veto only, at euphoric extremes."""
    if v.greed is not None and v.greed >= cfg["greed_veto"]:
        return f"Fear & Greed at {v.greed:.0f}, euphoric"
    return None


# --- Signal analysis -------------------------------------------------------
def a04_trend(v, cfg):
    c, f, s = v.closes[-1], sma(v.closes, cfg["sma_fast"]), sma(v.closes, cfg["sma_slow"])
    score = (0.4 if c > s else -0.4) + (0.3 if f > s else -0.3) + (0.3 if c > f else -0.3)
    return Vote(score, f"price {c / s - 1:+.0%} vs {cfg['sma_slow']}-day average, {c / f - 1:+.0%} vs {cfg['sma_fast']}-day")


def a05_volume(v, cfg):
    ratio = mean(v.volumes[-7:]) / (mean(v.volumes[-30:]) or 1)
    up = v.closes[-1] > v.closes[-8]
    if ratio <= 1:
        return Vote(0.0, f"volume quiet ({ratio:.0%} of its 30-day norm)")
    return Vote((1 if up else -1) * min(1.0, (ratio - 1) * 2), f"volume {ratio:.0%} of norm on a {'rising' if up else 'falling'} week")


def a06_momentum(v, cfg):
    mv, parts = avg_move(v.closes, 60) or 1e-9, []
    for n in (cfg["mom_short"], cfg["mom_long"]):
        parts.append(math.tanh((v.closes[-1] / v.closes[-1 - n] - 1) / (mv * math.sqrt(n))))
    s, l = cfg["mom_short"], cfg["mom_long"]
    return Vote(mean(parts), f"{v.closes[-1] / v.closes[-1 - s] - 1:+.0%} over {s} days, {v.closes[-1] / v.closes[-1 - l] - 1:+.0%} over {l}")


# --- Strategy & portfolio --------------------------------------------------
def a07_scalper(v, cfg):
    """Short-term timing: likes a sharp dip inside an uptrend."""
    r = rsi(v.closes, 3)
    if v.closes[-1] > sma(v.closes, cfg["sma_slow"]) and r < 15:
        return Vote(1.0, f"sharp dip inside an uptrend (RSI3 {r:.0f})")
    if r > 95:
        return Vote(-0.5, f"short-term stretched (RSI3 {r:.0f})")
    return Vote(None, "no short-term setup")


def a08_breakout(v, cfg):
    c, up, dn = v.closes[-1], cfg["breakout_days"], cfg["breakdown_days"]
    hi, lo = max(v.closes[-1 - up:-1]), min(v.closes[-1 - dn:-1])
    if c >= hi:
        return Vote(1.0, f"new {up}-day high")
    if c <= lo:
        return Vote(-1.0, f"new {dn}-day low")
    return Vote((c - lo) / (hi - lo) - 0.5, f"inside its range ({c / hi - 1:+.1%} from the {up}-day high)")


def a09_portfolio(cands):
    """Strongest signals get first call on the risk budget."""
    return sorted(cands, key=lambda x: (-x[1], x[0]))


# --- Risk management (each can veto) --------------------------------------
def a10_sizer(v, equity, throttle, cfg):
    """Size so that hitting the stop costs a fixed slice of the account."""
    stop_pct = cfg["stop_moves"] * avg_move(v.closes) * 100
    stop_pct = max(stop_pct, cfg["min_stop_pct"])
    usd = equity * cfg["risk_per_trade_pct"] * throttle / stop_pct
    return min(usd, equity * cfg["max_position_pct"] / 100), stop_pct


def a11_guard(stop_pct, cfg):
    """No trade without a sane stop."""
    if stop_pct > cfg["max_stop_pct"]:
        return f"too volatile: stop would be {stop_pct:.0f}% away"
    return None


def a12_shield_state(book, equity, date, cfg):
    """Account-level drawdown control. Returns (size multiplier, veto reason)."""
    if book.halted_until:
        if date < book.halted_until:
            return 0.0, f"drawdown halt until {book.halted_until}"
        book.halted_until, book.peak = "", equity  # cool-off over, start a new high-water mark
    book.peak = max(book.peak, equity)
    dd = (1 - equity / book.peak) * 100
    if dd >= cfg["drawdown_halt_pct"]:
        until = dt.date.fromisoformat(date) + dt.timedelta(days=cfg["halt_days"])
        book.halted_until = until.isoformat()
        return 0.0, f"account down {dd:.0f}% from peak, no new trades until {until}"
    return (0.5, None) if dd >= cfg["drawdown_half_size_pct"] else (1.0, None)


def a12_shield_exposure(usd, stop_pct, invested, open_risk, equity, cfg):
    if open_risk + usd * stop_pct / 100 > equity * cfg["max_open_risk_pct"] / 100 + 1e-9:
        return "total open-risk limit reached"
    if invested + usd > equity * cfg["max_total_exposure_pct"] / 100 + 1e-9:
        return "total exposure limit reached"
    return None


# --- Execution -------------------------------------------------------------
def a13_entry(book, o, price, date, cfg):
    """Pretend-buy, paying slippage and fees. Spends o.usd in total."""
    fill = price * (1 + cfg["slippage_pct"] / 100)
    usd = min(o.usd, book.cash)
    qty = usd / (fill * (1 + cfg["fee_pct"] / 100))
    book.cash -= usd
    book.positions[o.coin] = Position(o.coin, qty, fill, price * (1 - o.stop_pct / 100), price, usd, date)
    return dict(date=date, side="BUY", coin=o.coin, price=fill, qty=qty, usd=usd, pnl="", why=o.why)


def a14_exit_fill(book, o, price, date, cfg):
    p = book.positions.pop(o.coin)
    fill = price * (1 - cfg["slippage_pct"] / 100)
    usd = p.qty * fill * (1 - cfg["fee_pct"] / 100)
    book.cash += usd
    return dict(date=date, side="SELL", coin=o.coin, price=fill, qty=p.qty, usd=usd, pnl=usd - p.cost, why=o.why)


def a14_exit_rule(p, v, score, cfg):
    """Trailing stop that only ever rises, plus exit when the desk turns bearish."""
    c = v.closes[-1]
    if c <= p.stop:
        return f"stop hit at {p.stop:,.4g}"
    p.high = max(p.high, c)
    dist = max(cfg["stop_moves"] * avg_move(v.closes), cfg["min_stop_pct"] / 100)
    p.stop = max(p.stop, p.high * (1 - dist))
    if c <= p.stop:
        return f"trailing stop hit at {p.stop:,.4g}"
    if score <= cfg["sell_score"]:
        return f"desk turned bearish (score {score:+.2f})"
    return None


def a15_orders(orders, book, cfg):
    """Sells first; no duplicate or dust orders; never buy what is already held."""
    out, seen = [], set()
    for o in sorted(orders, key=lambda o: o.side != "SELL"):
        if o.coin in seen or (o.side == "SELL") != (o.coin in book.positions):
            continue
        if o.side == "BUY" and o.usd < cfg["min_order_usd"]:
            continue
        seen.add(o.coin)
        out.append(o)
    return out


# --- Performance & monitoring ---------------------------------------------
VOTERS = {"trend": a04_trend, "momentum": a06_momentum, "breakout": a08_breakout,
          "volume": a05_volume, "whale": a02_whale, "scalper": a07_scalper}


def a16_supervisor(v, cfg):
    """The 'brain': a fixed weighted vote that anyone can audit."""
    votes = {k: fn(v, cfg) for k, fn in VOTERS.items() if cfg["weights"].get(k, 0) > 0}
    live = {k: x for k, x in votes.items() if x.score is not None}
    tot = sum(cfg["weights"][k] for k in live)
    score = sum(cfg["weights"][k] * x.score for k, x in live.items()) / tot if tot else 0.0
    return score, sum(x.score > 0.1 for x in live.values()), votes


def a17_analyst(dates, equity, trades):
    """Track record, net of costs."""
    rets = [b / a - 1 for a, b in zip(equity, equity[1:])]
    peak, mdd = equity[0], 0.0
    for e in equity:
        peak = max(peak, e)
        mdd = max(mdd, 1 - e / peak)
    yrs = max(len(rets), 1) / 365.0
    sd = math.sqrt(mean([(r - mean(rets)) ** 2 for r in rets])) if len(rets) > 1 else 0
    pnls = [t["pnl"] for t in trades if t["side"] == "SELL"]
    won, lost = sum(p for p in pnls if p > 0), -sum(p for p in pnls if p < 0)
    return dict(total=equity[-1] / equity[0] - 1, cagr=(equity[-1] / equity[0]) ** (1 / yrs) - 1,
                max_dd=mdd, sharpe=mean(rets) / sd * math.sqrt(365) if sd else 0.0, trades=len(pnls),
                win_rate=sum(p > 0 for p in pnls) / len(pnls) if pnls else None,
                profit_factor=won / lost if lost else None)


def a18_monitor(v, today, live_price, second_price):
    """Refuse to act on bad data."""
    age = (today - dt.date.fromisoformat(v.date)).days
    if age > 1:
        return f"data is {age} days old"
    if min(v.closes) <= 0:
        return "bad price in history"
    if live_price and abs(live_price / v.closes[-1] - 1) > 0.35:
        return "live price is >35% from last close, check the feed"
    if live_price and second_price and abs(live_price / second_price - 1) > 0.02:
        return "two exchanges disagree by more than 2%"
    return None


# ================================================================ THE DESK
class Desk:
    def __init__(self, cfg):
        self.cfg = cfg
        self.need = max(cfg["sma_slow"], cfg["mom_long"] + 1, 61, cfg["breakout_days"] + 1)

    def decide(self, views, book, marks, bad=None):
        """views: coin -> View. marks: coin -> price used to value the account."""
        cfg, bad, cards, orders, cands = self.cfg, bad or {}, {}, [], []
        date = max(v.date for v in views.values())
        equity = book.equity(marks)
        throttle, halt = a12_shield_state(book, equity, date, cfg)
        for coin, v in views.items():
            if coin in bad:
                cards[coin] = dict(action="NO DATA", score=0.0, votes={}, note=bad[coin])
                continue
            if len(v.closes) < self.need:
                cards[coin] = dict(action="NO DATA", score=0.0, votes={}, note="not enough history")
                continue
            score, conf, votes = a16_supervisor(v, cfg)
            card = cards[coin] = dict(action="WAIT", score=score, votes=votes, note="")
            if coin in book.positions:
                why = a14_exit_rule(book.positions[coin], v, score, cfg)
                card["action"], card["note"] = ("SELL", why) if why else ("HOLD", f"stop {book.positions[coin].stop:,.4g}")
                if why:
                    orders.append(Order("SELL", coin, why))
            elif score < cfg["buy_score"]:
                card["note"] = f"score {score:+.2f} is below the {cfg['buy_score']:+.2f} needed to buy"
            elif conf < cfg["min_confirmations"]:
                card["note"] = f"only {conf} agents confirm"
            else:
                cands.append((coin, score))

        selling = {o.coin for o in orders}
        held = {c: p for c, p in book.positions.items() if c not in selling}
        invested = sum(p.qty * marks[c] for c, p in held.items())
        risk = sum(max(0.0, p.qty * (marks[c] - p.stop)) for c, p in held.items())
        # money from today's sells is not assumed to be available today
        cash = book.cash
        for coin, score in a09_portfolio(cands):
            v, card = views[coin], cards[coin]
            usd, stop_pct = a10_sizer(v, equity, throttle, cfg)
            usd = min(usd, cash)
            veto = (halt or a01_scout(v, cfg) or a03_sentiment(v, cfg) or a11_guard(stop_pct, cfg)
                    or a12_shield_exposure(usd, stop_pct, invested, risk, equity, cfg))
            if veto or usd < cfg["min_order_usd"]:
                card["action"], card["note"] = "VETOED", veto or "order would be too small"
                continue
            invested, risk, cash = invested + usd, risk + usd * stop_pct / 100, cash - usd
            card["action"] = "BUY"
            card["note"] = f"${usd:,.0f} ({usd / equity:.0%} of account), stop {stop_pct:.1f}% below entry"
            orders.append(Order("BUY", coin, f"score {score:+.2f}", usd, stop_pct))
        return cards, a15_orders(orders, book, cfg)

    def fill(self, book, orders, prices, date):
        return [(a14_exit_fill if o.side == "SELL" else a13_entry)(book, o, prices[o.coin], date, self.cfg) for o in orders]


# ================================================================ LIVE FEEDS
def http(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "desk18-paper/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")
    except urllib.error.URLError as e:
        if not isinstance(getattr(e, "reason", None), ssl.SSLError):
            raise
        # Some Mac Python installs ship without certificates; the system curl has them.
        return subprocess.run(["curl", "-fsSL", "-m", str(timeout), url], check=True,
                              capture_output=True, text=True).stdout


def parse_coinbase(pages, today):
    """Rows are [time, low, high, open, close, volume]. Drops today's unfinished candle."""
    rows = {}
    for page in pages:
        for t, _lo, _hi, _op, cl, vol in page:
            d = dt.datetime.fromtimestamp(t, dt.timezone.utc).date()
            if d < today:
                rows[d.isoformat()] = (float(cl), float(vol) * float(cl))
    days = sorted(rows)
    # keep only the unbroken run of days that ends with the latest one
    k = len(days) - 1
    while k > 0 and (dt.date.fromisoformat(days[k]) - dt.date.fromisoformat(days[k - 1])).days == 1:
        k -= 1
    days = days[k:]
    return days, [rows[d][0] for d in days], [rows[d][1] for d in days]


def fetch_coinbase(coin, today):
    base = f"https://api.exchange.coinbase.com/products/{coin}-USD"
    pages = []
    for back in (0, 290):
        e = today - dt.timedelta(days=back)
        s = e - dt.timedelta(days=290)
        pages.append(json.loads(http(f"{base}/candles?granularity=86400&start={s}T00:00:00Z&end={e}T00:00:00Z")))
        time.sleep(0.2)
    return parse_coinbase(pages, today), float(json.loads(http(base + "/ticker"))["price"])


def fetch_kraken_price(coin):
    r = json.loads(http(f"https://api.kraken.com/0/public/Ticker?pair={ {'BTC': 'XBT', 'DOGE': 'XDG'}.get(coin, coin)}USD"))
    return float(next(iter(r["result"].values()))["c"][0])


def fetch_flows(coin, days):
    """Exchange flows aligned to `days`, ending one day earlier, as in the backtest."""
    url = ("https://community-api.coinmetrics.io/v4/timeseries/asset-metrics?assets=" + coin.lower() +
           f"&metrics=FlowInExUSD,FlowOutExUSD&frequency=1d&page_size=1000&start_time={days[0]}")
    got = {r["time"][:10]: float(r["FlowInExUSD"]) - float(r["FlowOutExUSD"])
           for r in json.loads(http(url))["data"] if r.get("FlowInExUSD") and r.get("FlowOutExUSD")}
    return [got.get(d) for d in days[:-1]]


NAMES = {"BTC": r"bitcoin|btc", "ETH": r"ethereum|ether|eth", "XRP": r"xrp|ripple", "LTC": r"litecoin|ltc", "BCH": r"bitcoin cash|bch",
         "DOGE": r"dogecoin|doge", "ADA": r"cardano|ada", "LINK": r"chainlink", "XLM": r"stellar|xlm"}
DANGER = re.compile(r"\b(hack(ed|ers?)?|exploit(ed)?|drained|insolven\w+|bankrupt\w*|depeg\w*|"
                    r"(halts?|pauses?|suspends?|freezes?) (withdrawals|trading)|(network|chain) (halt|outage))\b", re.I)
SYSTEMIC = re.compile(r"\b(tether|usdt|usdc|circle|binance|coinbase|kraken)\b", re.I)


def flag_news(titles, coin):
    name = re.compile(rf"\b({NAMES.get(coin, re.escape(coin))})\b", re.I)
    return [t for t in titles if DANGER.search(t) and (name.search(t) or SYSTEMIC.search(t))]


def fetch_titles(now):
    titles, ok = [], 0
    for url in ("https://www.coindesk.com/arc/outboundfeeds/rss/", "https://cointelegraph.com/rss"):
        try:
            for it in ET.fromstring(http(url)).iter("item"):
                try:
                    when = dt.datetime.strptime((it.findtext("pubDate") or "")[:25].strip(), "%a, %d %b %Y %H:%M:%S")
                    if now.replace(tzinfo=None) - when > dt.timedelta(hours=36):
                        continue
                except ValueError:
                    pass
                titles.append((it.findtext("title") or "").strip())
            ok += 1
        except Exception:
            continue
    return titles, ok
