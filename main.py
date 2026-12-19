import os
import re
import time
from datetime import datetime, timedelta, timezone

import requests
from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import ApplicationBuilder, CommandHandler, ContextTypes, MessageHandler, filters

# PythonAnywhere मा यहीँ token टाँस्नुहोस्, वा BOT_TOKEN environment राख्नुहोस्।
TOKEN = os.getenv("BOT_TOKEN") or "TAPAIKO_BOT_TOKEN_YAHA_HALNUHOS"
BASE = "https://raw.githubusercontent.com/Shubhamnpk/yonepse/main/data/"

HELP = "\n".join(
    [
        "NEPSE Bot",
        "सिम्बोल पठाउनुहोस्, वा यी आदेश:",
        "/index — आजको सूचकांक",
        "/stock NABIL — एउटा कम्पनी",
        "/gainers — बढ्ने",
        "/losers — घट्ने",
        "/turnover — धेरै कारोबार",
        "/volume — धेरै शेयर",
        "/help — यो सूची",
    ]
)

_cache = {"live_at": 0, "live": None, "index": None, "hist_at": 0, "history": None, "eps": None, "paid": None}


def num(value):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return 0.0
    return n if n == n else 0.0


def price(n):
    return f"{num(n):,.2f}"


def count(n):
    sign = "-" if num(n) < 0 else ""
    digits = str(int(round(abs(num(n)))))
    if len(digits) <= 3:
        return sign + digits
    head, tail = digits[:-3], digits[-3:]
    parts = []
    while len(head) > 2:
        parts.append(head[-2:])
        head = head[:-2]
    if head:
        parts.append(head)
    return sign + ",".join(reversed(parts)) + "," + tail


def pct(n):
    x = num(n)
    sign = "+" if x > 0 else "-" if x < 0 else ""
    return f"{sign}{abs(x):.2f}%"


def money(n):
    abs_n = abs(num(n))
    if abs_n >= 1e11:
        return f"रु. {abs_n / 1e11:.2f} खर्ब"
    if abs_n >= 1e9:
        return f"रु. {abs_n / 1e9:.2f} अर्ब"
    if abs_n >= 1e7:
        return f"रु. {abs_n / 1e7:.2f} करोड"
    if abs_n >= 1e5:
        return f"रु. {abs_n / 1e5:.2f} लाख"
    return f"रु. {count(abs_n)}"


def num_or(value):
    return "—" if value is None else price(value)


def get_json(path, timeout=40):
    response = requests.get(f"{BASE}{path}", timeout=timeout, headers={"user-agent": "NEPSEBot/1.0"})
    response.raise_for_status()
    return response.json()


def try_json(path):
    try:
        return get_json(path)
    except Exception as exc:
        print(f"skip {path}: {exc}")
        return None


def mean(values):
    return sum(values) / len(values)


def ema_at(values, period):
    if len(values) < period:
        return None
    k = 2 / (period + 1)
    prev = mean(values[:period])
    for price_value in values[period:]:
        prev = price_value * k + prev * (1 - k)
    return prev


def ema_series(values, period):
    if len(values) < period:
        return []
    k = 2 / (period + 1)
    prev = mean(values[:period])
    out = [prev]
    for price_value in values[period:]:
        prev = price_value * k + prev * (1 - k)
        out.append(prev)
    return out


def rsi(values, period=14):
    if len(values) < period + 1:
        return None
    gains = losses = 0.0
    for i in range(1, period + 1):
        diff = values[i] - values[i - 1]
        if diff >= 0:
            gains += diff
        else:
            losses -= diff
    avg_gain = gains / period
    avg_loss = losses / period
    for i in range(period + 1, len(values)):
        diff = values[i] - values[i - 1]
        avg_gain = (avg_gain * (period - 1) + (diff if diff > 0 else 0)) / period
        avg_loss = (avg_loss * (period - 1) + (-diff if diff < 0 else 0)) / period
    if avg_loss == 0:
        return 50 if avg_gain == 0 else 100
    return 100 - 100 / (1 + avg_gain / avg_loss)


def macd(values):
    fast = ema_series(values, 12)
    slow = ema_series(values, 26)
    if not fast or not slow:
        return None, None
    offset = len(fast) - len(slow)
    line = [fast[i + offset] - slow[i] for i in range(len(slow))]
    if not line:
        return None, None
    return line[-1], ema_at(line, 9)


def atr_series(closes, period):
    if len(closes) < period + 1:
        return [None] * len(closes)
    trs = [abs(closes[i] - closes[i - 1]) for i in range(1, len(closes))]
    out = [None] * period
    value = mean(trs[:period])
    out.append(value)
    for tr in trs[period:]:
        value = (value * (period - 1) + tr) / period
        out.append(value)
    return out


def adx(closes, period=14):
    if len(closes) < period * 2 + 1:
        return None
    trs, plus, minus = [], [], []
    for i in range(1, len(closes)):
        up = closes[i] - closes[i - 1]
        down = -up
        plus.append(up if up > down and up > 0 else 0)
        minus.append(down if down > up and down > 0 else 0)
        trs.append(abs(up))

    def smooth(values):
        total = sum(values[:period])
        out = [total]
        for value in values[period:]:
            total = total - total / period + value
            out.append(total)
        return out

    tr_s, plus_s, minus_s = smooth(trs), smooth(plus), smooth(minus)
    dx = []
    for i, tr in enumerate(tr_s):
        pdi = 0 if tr == 0 else 100 * plus_s[i] / tr
        mdi = 0 if tr == 0 else 100 * minus_s[i] / tr
        den = pdi + mdi
        dx.append(0 if den == 0 else 100 * abs(pdi - mdi) / den)
    if len(dx) < period:
        return None
    value = mean(dx[:period])
    for item in dx[period:]:
        value = (value * (period - 1) + item) / period
    return value


def super_trend(closes, period=10, mult=3):
    atrs = atr_series(closes, period)
    final_upper = final_lower = 0.0
    up = True
    value = 0.0
    ready = False
    for i, close in enumerate(closes):
        band = atrs[i]
        if band is None:
            continue
        upper_basic = close + mult * band
        lower_basic = close - mult * band
        if not ready:
            final_upper, final_lower, value, ready = upper_basic, lower_basic, lower_basic, True
            continue
        prev = closes[i - 1]
        final_upper = upper_basic if upper_basic < final_upper or prev > final_upper else final_upper
        final_lower = lower_basic if lower_basic > final_lower or prev < final_lower else final_lower
        if up and close < final_lower:
            up = False
        elif not up and close > final_upper:
            up = True
        value = final_lower if up else final_upper
    return (value, up) if ready else (None, None)


def bollinger(values, period=20):
    if len(values) < period:
        return None
    slice_ = values[-period:]
    mid = mean(slice_)
    sd = (sum((value - mid) ** 2 for value in slice_) / period) ** 0.5
    return mid - 2 * sd, mid, mid + 2 * sd


def on_balance(bars):
    if len(bars) < 2:
        return None
    total = 0.0
    for i in range(1, len(bars)):
        close, prev, volume = bars[i]["close"], bars[i - 1]["close"], bars[i]["volume"]
        if close > prev:
            total += volume
        elif close < prev:
            total -= volume
    return total


def indicators(bars, spot):
    series = [bar for bar in bars if bar["close"] > 0]
    closes = [bar["close"] for bar in series]
    last = closes[-1] if closes else None
    ltp = spot["ltp"] if spot["ltp"] > 0 else (last or 0)
    if ltp > 0 and (last is None or abs(last - ltp) > 0.001):
        closes.append(ltp)
        series.append({"close": ltp, "volume": 0})
    high52 = low52 = down = up = None
    if len(closes) >= 15:
        high52 = max(closes)
        low52 = min(closes)
        if spot["high"] > 0:
            high52 = max(high52, spot["high"])
        if spot["low"] > 0:
            low52 = min(low52, spot["low"])
        if high52:
            down = (high52 - ltp) / high52 * 100
        if low52:
            up = (ltp - low52) / low52 * 100
    eps = spot["eps"]
    pe = ltp / eps if eps and eps > 0 and ltp > 0 else None
    macd_line, macd_signal = macd(closes)
    ema20 = ema_at(closes, 20)
    ema50 = ema_at(closes, 50)
    bands = bollinger(closes)
    adx_value = adx(closes)
    st_value, st_up = super_trend(closes)
    window = closes[-20:]
    support = resistance = None
    if len(window) >= 10:
        support = min(window + ([spot["low"]] if spot["low"] > 0 else []))
        resistance = max(window + ([spot["high"]] if spot["high"] > 0 else []))
    trend = None
    if ema20 is not None and ema50 is not None and ltp > 0:
        if adx_value is not None and adx_value < 20:
            trend = "Sideways"
        elif ltp > ema20 and ema20 > ema50:
            trend = "Up trend"
        elif ltp < ema20 and ema20 < ema50:
            trend = "Downtrend"
        else:
            trend = "Sideways"
    atr = atr_series(closes, 14)
    return {
        "high52": high52,
        "low52": low52,
        "down": down,
        "up": up,
        "eps": eps,
        "pe": pe,
        "rsi": rsi(closes),
        "macd": macd_line,
        "signal": macd_signal,
        "ema20": ema20,
        "ema50": ema50,
        "bb": bands,
        "adx": adx_value,
        "st": st_value,
        "st_up": st_up,
        "atr": atr[-1] if atr else None,
        "obv": on_balance(series),
        "support": support,
        "resistance": resistance,
        "trend": trend,
    }


def recent_months(amount=13):
    now = datetime.now(timezone.utc)
    out = []
    for i in range(amount - 1, -1, -1):
        year = now.year
        month = now.month - i
        while month <= 0:
            month += 12
            year -= 1
        out.append(f"{year}-{month:02d}")
    return out


def report_stamp(report):
    dates = sorted(doc.get("submitted_date") or "" for doc in report.get("documents") or [])
    return dates[-1] if dates and dates[-1] else f"{report.get('fy') or ''}-{report.get('quarter') or ''}"


def load_history():
    now = time.time()
    if _cache["history"] is not None and now - _cache["hist_at"] < 1800:
        return _cache["history"], _cache["eps"], _cache["paid"]
    cutoff = (datetime.now(timezone.utc) - timedelta(days=370)).date().isoformat()
    files = [try_json(f"ltp/monthly/{month}.json") for month in recent_months()]
    financials = try_json("company/financials.json") or []
    buckets = {}
    for file in files:
        if not file or not file.get("series"):
            continue
        dates = file.get("dates") or []
        for symbol, rows in file["series"].items():
            key = symbol.strip().upper()
            bucket = buckets.setdefault(key, [])
            for row in rows:
                idx = row[0] if row else -1
                date = dates[idx] if 0 <= idx < len(dates) else None
                close = num(row[1] if len(row) > 1 else 0)
                if not date or date < cutoff or close <= 0:
                    continue
                bucket.append({"date": date, "close": close, "volume": num(row[2] if len(row) > 2 else 0)})
    history = {}
    for symbol, bars in buckets.items():
        bars.sort(key=lambda bar: bar["date"])
        series = []
        prev = ""
        for bar in bars:
            if bar["date"] == prev:
                series[-1] = bar
            else:
                series.append(bar)
                prev = bar["date"]
        if series:
            history[symbol] = series
    eps, paid = {}, {}
    for row in financials:
        symbol = (row.get("symbol") or "").strip().upper()
        reports = row.get("reports") or []
        if not symbol or not reports:
            continue
        latest = max(reports, key=report_stamp)
        if isinstance(latest.get("eps"), (int, float)):
            eps[symbol] = float(latest["eps"])
        if num(latest.get("paid_up_capital")) > 0:
            paid[symbol] = num(latest["paid_up_capital"])
    _cache.update(history=history, eps=eps, paid=paid, hist_at=now)
    return history, eps, paid


def load_live():
    now = time.time()
    if _cache["live"] is not None and now - _cache["live_at"] < 60:
        return _cache["live"], _cache["index"]
    live = get_json("market/live.json")
    indices = try_json("market/indices.json") or []
    _cache.update(live=live, index=indices, live_at=now)
    return live, indices


def quote_for(row, history, eps_map, paid_map):
    symbol = (row.get("symbol") or "").strip().upper()
    ltp = num(row.get("ltp"))
    high = num(row.get("high"))
    low = num(row.get("low"))
    cap = num(row.get("market_cap")) * 1_000_000 if num(row.get("market_cap")) > 0 else None
    shares = cap / ltp if cap and ltp > 0 else None
    if shares is None and paid_map.get(symbol, 0) > 0:
        shares = paid_map[symbol] / 100
        if ltp > 0:
            cap = shares * ltp
    stored = history.get(symbol) or []
    bars = [{"close": bar["close"], "volume": bar["volume"]} for bar in stored]
    session = (row.get("last_updated") or "")[:10]
    last = stored[-1] if stored else None
    if ltp > 0 and last and session and last["date"] == session:
        bars[-1] = {"close": ltp, "volume": num(row.get("volume"))}
    elif ltp > 0 and (last is None or abs(last["close"] - ltp) > 0.001):
        bars.append({"close": ltp, "volume": num(row.get("volume"))})
    tech = indicators(
        bars,
        {"ltp": ltp, "high": high, "low": low, "eps": eps_map.get(symbol)},
    )
    return {
        "symbol": symbol,
        "name": (row.get("name") or symbol).strip(),
        "ltp": ltp,
        "prev": num(row.get("previous_close")),
        "pct": num(row.get("percent_change")),
        "high": high,
        "low": low,
        "volume": num(row.get("volume")),
        "turnover": num(row.get("turnover")),
        "trades": num(row.get("trades")),
        "shares": shares,
        "cap": cap,
        "tech": tech,
    }


def card(quote):
    tech = quote["tech"]
    bands = "—" if not tech["bb"] else f"{price(tech['bb'][0])} / {price(tech['bb'][1])} / {price(tech['bb'][2])}"
    if tech["macd"] is None:
        macd_text = "—"
    elif tech["signal"] is None:
        macd_text = price(tech["macd"])
    else:
        macd_text = f"{price(tech['macd'])} (signal {price(tech['signal'])})"
    super_text = "—" if tech["st"] is None else f"{price(tech['st'])} ({'Up' if tech['st_up'] else 'Down'})"
    obv = "—" if tech["obv"] is None else f"{'-' if tech['obv'] < 0 else ''}{count(abs(tech['obv']))}"
    down = "—" if tech["down"] is None else f"{abs(tech['down']):.2f}%"
    up = "—" if tech["up"] is None else f"{abs(tech['up']):.2f}%"
    return "\n".join(
        [
            f"Stock Data for {quote['symbol']}:",
            quote["name"],
            "",
            f"LTP: {price(quote['ltp'])}",
            f"Change Percent: {pct(quote['pct'])}",
            f"Previous Close: {price(quote['prev'])}",
            f"Day High: {price(quote['high'])}",
            f"Day Low: {price(quote['low'])}",
            f"52 Week High: {num_or(tech['high52'])}",
            f"52 Week Low: {num_or(tech['low52'])}",
            f"Down From High: {down}",
            f"Up From Low: {up}",
            f"Transaction: {count(quote['trades'])}",
            "",
            f"EPS: {num_or(tech['eps'])}",
            f"PE: {num_or(tech['pe'])}",
            f"Floated Shares: {'—' if quote['shares'] is None else count(quote['shares'])}",
            f"Market Cap: {'—' if quote['cap'] is None else money(quote['cap'])}",
            "",
            f"Volume: {count(quote['volume'])}",
            f"RSI: {num_or(tech['rsi'])}",
            f"MACD: {macd_text}",
            f"EMA20: {num_or(tech['ema20'])}",
            f"EMA50: {num_or(tech['ema50'])}",
            f"Bollinger Bands: {bands}",
            f"ADX: {num_or(tech['adx'])}",
            f"SuperTrend: {super_text}",
            f"ATR: {num_or(tech['atr'])}",
            f"OBV: {obv}",
            f"Support: {num_or(tech['support'])}",
            f"Resistance: {num_or(tech['resistance'])}",
            "",
            f"Trend: {tech['trend'] or '—'}",
            "",
            "Thank you for using my bot. Please share it with your friends and groups.",
        ]
    )


def list_block(title, rows):
    lines = [f"{i + 1}. {row['symbol']}  {price(row['ltp'])}  {pct(row['pct'])}" for i, row in enumerate(rows[:8])]
    return "\n".join([title, *lines]) if lines else f"{title}\nअहिले सूची खाली छ।"


def build():
    live, indices = load_live()
    history, eps_map, paid_map = load_history()
    quotes = []
    by_symbol = {}
    for row in live:
        quote = quote_for(row, history, eps_map, paid_map)
        if not quote["symbol"]:
            continue
        by_symbol[quote["symbol"]] = quote
        if quote["ltp"] > 0 and quote["volume"] > 0:
            quotes.append(quote)
    return by_symbol, quotes, indices


def index_text():
    _, _, indices = build()
    ix = next((row for row in indices if row.get("index") == "NEPSE Index"), None)
    if not ix:
        return "सूचकांक आएन।"
    return f"NEPSE  {price(ix.get('currentValue') or ix.get('close'))}\n{pct(ix.get('perChange'))}"


def stock_text(symbol):
    by_symbol, _, _ = build()
    quote = by_symbol.get(symbol.strip().upper())
    if not quote:
        return f"{symbol.upper()} भेटिएन। सिम्बोल जाँच गर्नुहोस्। उदाहरण: SHINE"
    return card(quote)


def movers(kind):
    _, quotes, _ = build()
    if kind == "gainers":
        rows = sorted(quotes, key=lambda row: row["pct"], reverse=True)
        return list_block("बढ्ने", rows)
    if kind == "losers":
        rows = sorted(quotes, key=lambda row: row["pct"])
        return list_block("घट्ने", rows)
    if kind == "turnover":
        rows = sorted(quotes, key=lambda row: row["turnover"], reverse=True)
        return list_block("धेरै कारोबार", rows)
    rows = sorted(quotes, key=lambda row: row["volume"], reverse=True)
    return list_block("धेरै शेयर", rows)


def answer(text):
    clean = re.sub(r"@\S+", "", text or "").strip()
    parts = clean.split()
    if not parts:
        return HELP
    head = parts[0].lower()
    arg = " ".join(parts[1:]).strip()
    if head in {"/start", "/help"}:
        return HELP
    if head == "/index":
        return index_text()
    if head == "/gainers":
        return movers("gainers")
    if head == "/losers":
        return movers("losers")
    if head == "/turnover":
        return movers("turnover")
    if head == "/volume":
        return movers("volume")
    query = arg if head == "/stock" else parts[0]
    query = query.strip().lstrip("/").upper()
    if not query:
        return HELP
    return stock_text(query)


async def reply(update: Update, text):
    if update.message:
        await update.message.reply_chat_action(ChatAction.TYPING)
        await update.message.reply_text(text)


async def on_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        await reply(update, answer(update.message.text or ""))
    except Exception as exc:
        print(f"command error: {exc}")
        await reply(update, "बजार डाटा आएन। केही मिनेटपछि फेरि लेख्नुहोस्।")


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (update.message.text or "").strip()
    if not text or len(text) > 24 or " " in text:
        return
    await on_command(update, context)


def main():
    if "TAPAIKO_BOT_TOKEN" in TOKEN:
        raise SystemExit("main.py मा TOKEN हाल्नुहोस्, वा BOT_TOKEN environment राख्नुहोस्।")
    print("Bot is starting...")
    app = ApplicationBuilder().token(TOKEN).build()
    for name in ("start", "help", "index", "stock", "gainers", "losers", "turnover", "volume"):
        app.add_handler(CommandHandler(name, on_command))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.run_polling()


if __name__ == "__main__":
    main()
