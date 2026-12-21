"""Build markets.json for the ZenQuant site from official end-of-day exchange data.

    python fetch_markets.py

Updates the site once a day, after both markets close (06:30-13:30 IST).
Sources (end of day, not real time):
  * NIFTY 50 index  - NSE archives, daily index close file (ind_close_all_DDMMYYYY.csv)
  * NIFTY 50 stocks - NSE archives, constituent list + daily bhavcopy (close vs previous close)
  * Nasdaq-100      - Yahoo Finance (index and member closes) + Wikipedia (member list)
  * India headlines - Google News RSS (optional; skipped if unavailable)
"""
import re
import csv
import io
import json
import os
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from datetime import date, datetime, timedelta, timezone

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/120 Safari/537.36", "Accept": "*/*"}
IST = timezone(timedelta(hours=5, minutes=30))
SESSIONS = 22  # ~1 month of trading days for the trend line
TOP_N = 5


def get(url, timeout=30, tries=4):
    """Fetch a URL, retrying temporary failures (exchanges sometimes refuse or time out)."""
    import time
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404 or attempt == tries - 1:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == tries - 1:
                raise
        time.sleep(5 * (attempt + 1))


def num(s):
    return float(str(s).replace(",", "").replace("$", "").replace("%", "").strip())


def pct(a, b):
    return round((a / b - 1) * 100, 2)


def summary(name, market, currency, rows):
    """rows: oldest -> newest list of dicts with date/open/close (at least 2)."""
    last, prev = rows[-1], rows[-2]
    change = last["close"] - prev["close"]
    return {
        "name": name, "market": market, "currency": currency, "date": last["date"], "status": "closed",
        "open": None if last["open"] is None else round(last["open"], 2), "close": round(last["close"], 2), "prevClose": round(prev["close"], 2),
        "change": round(change, 2), "changePct": pct(last["close"], prev["close"]),
        "history": [{"d": r["date"], "c": round(r["close"], 2)} for r in rows[-SESSIONS:]],
        "monthPct": pct(last["close"], rows[-SESSIONS]["close"]) if len(rows) >= SESSIONS else None,
    }


def movers(stocks):
    """stocks: list of {symbol,name,close,changePct}. Returns gainers, losers and breadth."""
    ranked = sorted(stocks, key=lambda s: s["changePct"], reverse=True)
    up = sum(1 for s in stocks if s["changePct"] > 0)
    down = sum(1 for s in stocks if s["changePct"] < 0)
    return {"gainers": ranked[:TOP_N], "losers": ranked[::-1][:TOP_N],
            "breadth": {"up": up, "down": down, "unchanged": len(stocks) - up - down, "total": len(stocks)}}


# ---------------------------------------------------------------- India (NSE)
def nse_index_day(d):
    url = f"https://nsearchives.nseindia.com/content/indices/ind_close_all_{d:%d%m%Y}.csv"
    try:
        text = get(url).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code == 404:  # no file for that day (weekend / holiday / not yet published)
            return None
        raise  # blocked or server error: let the caller keep yesterday's data
    for row in csv.DictReader(io.StringIO(text)):
        if row["Index Name"].strip().lower() == "nifty 50":
            return {"date": d.isoformat(), "open": num(row["Open Index Value"]), "close": num(row["Closing Index Value"])}
    return None


class MarketOpen(Exception):
    """The exchange is trading right now, so today's numbers are not final yet."""


def trading_now(region, now=None):
    """True while prices for that market can still move (Mon-Fri).
    India: NSE session 09:15-15:30 IST = 03:45-10:00 UTC.
    US: Nasdaq stock prices also move in pre-market (from 04:00 New York) and
    after-hours (to 20:00 New York), i.e. 08:00-01:00 UTC across summer and winter.
    Shifting the clock back 2 hours turns that into 06:00-23:00 on the trading day."""
    now = now or datetime.now(timezone.utc)
    if region == "US":
        now -= timedelta(hours=2)
        start, end = 6 * 60, 23 * 60
    else:
        start, end = 3 * 60 + 45, 10 * 60
    if now.weekday() >= 5:
        return False
    return start <= now.hour * 60 + now.minute < end


def skip_scheduled(last, now=None):
    """One automatic update a day. The workflow tries a few times because GitHub starts
    runs late; returns why this try should do nothing, or None to go ahead."""
    now = now or datetime.now(timezone.utc)
    if last.get("complete") == now.date().isoformat():
        return "today's update is already done"
    try:
        hours = (now - datetime.fromisoformat(last["updated"])).total_seconds() / 3600
    except (KeyError, ValueError):
        return None
    if trading_now("US", now) and hours < 20:
        return "US shares are still trading and the site was updated in the last 20 hours"
    return None


def nifty():
    rows, d = [], datetime.now(IST).date()
    if trading_now("India"):  # today is unfinished: use the last finished day (NSE files are end of day)
        d -= timedelta(days=1)
    for _ in range(50):  # walk back over weekends/holidays until we have ~1 month
        if d.weekday() < 5:
            r = nse_index_day(d)
            if r:
                rows.append(r)
                if len(rows) >= SESSIONS:
                    break
        d -= timedelta(days=1)
    rows.reverse()
    if len(rows) < 2:
        raise RuntimeError(f"NSE returned only {len(rows)} trading day(s)")
    idx = summary("NIFTY 50", "NSE · India", "INR", rows)

    members = {r["Symbol"].strip(): r["Company Name"].strip() for r in csv.DictReader(io.StringIO(
        get("https://nsearchives.nseindia.com/content/indices/ind_nifty50list.csv").decode("utf-8", "replace")))}
    day = date.fromisoformat(idx["date"])
    z = zipfile.ZipFile(io.BytesIO(get(
        f"https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{day:%Y%m%d}_F_0000.csv.zip")))
    stocks = []
    for row in csv.DictReader(io.StringIO(z.read(z.namelist()[0]).decode("utf-8", "replace"))):
        sym = row["TckrSymb"].strip()
        if sym in members and row["SctySrs"].strip() == "EQ":
            close, prev = num(row["ClsPric"]), num(row["PrvsClsgPric"])
            stocks.append({"symbol": sym, "name": members[sym].replace(" Ltd.", "").replace(" Limited", ""),
                           "close": round(close, 2), "changePct": pct(close, prev)})
    idx.update(movers(stocks))
    return idx


# ------------------------------------------------------------- US (Nasdaq-100)
# Nasdaq's own API started refusing automated requests in Dec 2026, so prices come from
# Yahoo Finance's chart API and the member list from Wikipedia's "List of NASDAQ-100 companies".
YAHOO = "https://query1.finance.yahoo.com"


def yahoo_bars(symbol, rng, interval="1d"):
    """[(date, open, close)] in exchange-local dates, skipping bars with no close."""
    r = json.loads(get(f"{YAHOO}/v8/finance/chart/{urllib.parse.quote(symbol)}?range={rng}&interval={interval}"))
    r = r["chart"]["result"][0]
    off, q = r["meta"].get("gmtoffset", 0), r["indicators"]["quote"][0]
    out = []
    for t, o, c in zip(r.get("timestamp") or [], q.get("open") or [], q.get("close") or []):
        if c is not None:
            out.append((datetime.fromtimestamp(t + off, timezone.utc).date().isoformat(), o, c))
    return out


def nasdaq100_members():
    import html as H
    u = ("https://en.wikipedia.org/w/api.php?action=parse&page=List_of_NASDAQ-100_companies"
         "&prop=text&format=json&formatversion=2")
    t = json.loads(urllib.request.urlopen(urllib.request.Request(
        u, headers={"User-Agent": "ZenQuantSiteBot/1.0 (https://www.zenquantllp.com)"}), timeout=30).read())["parse"]["text"]
    cell = lambda x: H.unescape(re.sub(r"<[^>]+>", "", x)).strip()
    for tab in re.findall(r"<table.*?</table>", t, re.S):
        rows = [[cell(c) for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", r, re.S)]
                for r in re.findall(r"<tr[^>]*>(.*?)</tr>", tab, re.S)]
        if rows and rows[0][:2] == ["Ticker", "Company"]:
            members = [(r[0], r[1]) for r in rows[1:] if len(r) > 1 and re.fullmatch(r"[A-Z.]{1,6}", r[0])]
            if 90 <= len(members) <= 110:
                return members
    raise RuntimeError("Nasdaq-100 member list not found on Wikipedia")


def nasdaq100():
    if trading_now("US"):
        raise MarketOpen("Nasdaq is trading; keeping the last close")
    bars = yahoo_bars("^NDX", "3mo")
    rows = [{"date": d, "open": round(o, 2) if o else None, "close": round(c, 2)} for d, o, c in bars]
    idx = summary("Nasdaq-100", "Nasdaq · US", "USD", rows)
    day = rows[-1]["date"]

    members = nasdaq100_members()
    names = dict(members)
    stocks = []
    syms = [s for s, _ in members]
    for i in range(0, len(syms), 20):
        batch = ",".join(s.replace(".", "-") for s in syms[i:i + 20])
        res = json.loads(get(f"{YAHOO}/v7/finance/spark?symbols={urllib.parse.quote(batch)}&range=1mo&interval=1d"))
        for item in res["spark"]["result"]:
            try:
                r = item["response"][0]
                off = r["meta"].get("gmtoffset", 0)
                pts = [(datetime.fromtimestamp(t + off, timezone.utc).date().isoformat(), c)
                       for t, c in zip(r["timestamp"], r["indicators"]["quote"][0]["close"]) if c is not None]
                k = [j for j, (d, _) in enumerate(pts) if d == day]
                if not k or k[0] == 0:
                    continue  # no bar for the index's day (halted, newly listed): leave it out
                close, prev = pts[k[0]][1], pts[k[0] - 1][1]
                sym = item["symbol"].replace("-", ".")
                stocks.append({"symbol": sym, "name": names.get(sym, sym), "close": round(close, 2),
                               "changePct": round(pct(close, prev), 2)})
            except (KeyError, IndexError, TypeError, ZeroDivisionError):
                continue
    if len(stocks) < 80:
        raise RuntimeError(f"only {len(stocks)} Nasdaq-100 members had a close for {day}")
    idx.update(movers(stocks))
    return idx


# ------------------------------------- month-end and year-end closes (hero bars)
def ends_needed(last_date, months=12, years=10):
    """Finished months before last_date's month, plus each December: 'YYYY-MM' keys."""
    d, keys = date.fromisoformat(last_date), set()
    y, m = d.year, d.month
    for _ in range(months):
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
        keys.add(f"{y}-{m:02d}")
    keys.update(f"{d.year - k}-12" for k in range(1, years + 1))
    return sorted(keys)


def month_last_day(key):
    y, m = map(int, key.split("-"))
    return date(y + m // 12, m % 12 + 1, 1) - timedelta(days=1)


def add_ends(m, old):
    """Attach {'YYYY-MM': last close of that month}. Finished months never change,
    so ones already saved are reused and only missing ones are fetched."""
    need = ends_needed(m["date"])
    ends = {k: old[k] for k in need if k in old}
    m["ends"] = ends
    missing = [k for k in need if k not in ends]
    if not missing:
        return
    if m["region"] == "India":
        for k in missing:
            d = month_last_day(k)
            for _ in range(8):  # walk back over weekends/holidays
                r = nse_index_day(d)
                if r:
                    ends[k] = round(r["close"], 2)
                    break
                d -= timedelta(days=1)
    else:
        best = {}
        for d, _, c in yahoo_bars("^NDX", "15y", "1mo"):
            if d[:7] < m["date"][:7] and d > best.get(d[:7], ("",))[0]:
                best[d[:7]] = (d, c)
        ends.update({k: round(best[k][1], 2) for k in missing if k in best})
    m["ends"] = dict(sorted(ends.items()))


# ------------------------------------------------------------------ headlines
# Routine company filings that crowd out market news
ROUTINE = re.compile(r"\b(fined|fines?|penalty|penalt(y|ies)|trading window|newspaper advertisement|"
                     r"regulation \d+|loss of share certificates?|stocks? to (buy|sell|watch)|target price|stop[- ]loss|prediction|compliance certificate)\b", re.I)
COMMON = {"the", "and", "for", "with", "from", "after", "nifty", "sensex", "nse", "bse", "stock", "stocks", "market", "markets", "india", "indian"}


def story_words(title):
    return {w for w in re.findall(r"[a-z0-9]{3,}", title.lower()) if w not in COMMON} or {title.lower()}


def india_news(limit=6):
    import xml.etree.ElementTree as ET
    from email.utils import parsedate_to_datetime
    q = urllib.parse.quote("(Sensex OR Nifty OR NSE) stock market when:2d")
    root = ET.fromstring(get(f"https://news.google.com/rss/search?q={q}&hl=en-IN&gl=IN&ceid=IN:en"))
    items, seen = [], set()
    for it in root.iter("item"):
        source = (it.findtext("source") or "").strip()
        title = (it.findtext("title") or "").strip()
        if source and title.endswith(" - " + source):
            title = title[: -len(" - " + source)]
        if not title or title.lower() in seen or ROUTINE.search(title):
            continue
        seen.add(title.lower())
        items.append({"title": title, "source": source, "url": it.findtext("link"),
                      "time": parsedate_to_datetime(it.findtext("pubDate")).astimezone(timezone.utc).isoformat(timespec="minutes")})
    items.sort(key=lambda x: x["time"], reverse=True)
    picked = []
    for it in items:  # newest first; skip a retelling of a story already picked
        w = story_words(it["title"])
        if all(len(w & p) < 0.5 * min(len(w), len(p)) for p in map(story_words, (x["title"] for x in picked))):
            picked.append(it)
        if len(picked) == limit:
            break
    return picked


# ------------------------------------------------------------- latest Short
YT_CHANNEL = "UCiiXsIFONz3DwzDcqgBjQdQ"  # youtube.com/@NeerajPriyadarshi


def youtube_latest_short():
    """Newest upload from the channel's public feed that is a Short (vertical video)."""
    import re
    import xml.etree.ElementTree as ET
    ns = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}
    root = ET.fromstring(get(f"https://www.youtube.com/feeds/videos.xml?channel_id={YT_CHANNEL}"))
    for e in root.findall("a:entry", ns):
        vid = e.findtext("yt:videoId", namespaces=ns)
        title = (e.findtext("a:title", namespaces=ns) or "").strip()
        # A Short's /shorts/ URL answers 200; a regular video redirects to /watch
        req = urllib.request.Request(f"https://www.youtube.com/shorts/{vid}", headers=UA, method="HEAD")
        opener = urllib.request.build_opener(type("NoRedirect", (urllib.request.HTTPRedirectHandler,),
                                                  {"redirect_request": lambda *a, **k: None}))
        try:
            if opener.open(req, timeout=20).status != 200:
                continue
        except urllib.error.HTTPError:
            continue
        return {"id": vid, "title": re.sub(r"\s*#shorts\b", "", title, flags=re.I).strip(),
                "published": (e.findtext("a:published", namespaces=ns) or "")[:10]}
    return None


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(errors="replace")  # a symbol the console lacks must not stop a step
    try:  # last good data, used for any market whose source fails today
        with open("markets.json", encoding="utf-8") as f:
            last = json.load(f)
    except (OSError, ValueError):
        last = {}
    if os.environ.get("GITHUB_EVENT_NAME") == "schedule":  # manual runs always refresh
        why = skip_scheduled(last)
        if why:
            print("Nothing to do:", why)
            sys.exit(0)
    previous = {m.get("region"): m for m in last.get("markets", [])}
    markets, failed, kept = [], [], []
    for region, fetch in (("India", nifty), ("US", nasdaq100)):
        try:
            markets.append(dict(fetch(), region=region))
        except MarketOpen as e:
            print(f"{region}: {e}")
            kept.append(region)
            if region in previous:
                markets.append(previous[region])
            continue
        except Exception as e:
            failed.append(region)
            print(f"::warning::{region} fetch failed ({type(e).__name__}: {e}); keeping last good data")
            if region in previous:
                markets.append(previous[region])
    if len(failed) == 2 or len(markets) < 2:
        sys.exit("Both markets failed today; the site keeps its last data" if len(failed) == 2
                 else "A market is unavailable and there is no previous data for it")
    for m in markets:
        try:
            add_ends(m, previous.get(m["region"], {}).get("ends", {}))
        except Exception as e:  # optional: the hero bars use whatever is saved
            print(f"month-end history incomplete for {m['name']}: {e}")
    data = {"updated": datetime.now(timezone.utc).isoformat(timespec="minutes"),
            "source": "NSE and Nasdaq official end-of-day data",
            "markets": markets}
    # Both markets fetched fresh: later scheduled tries today can stop early
    if not failed and not kept:
        data["complete"] = datetime.now(timezone.utc).date().isoformat()
    elif last.get("complete"):
        data["complete"] = last["complete"]
    try:
        data["news"] = {"source": "Google News", "items": india_news()}
    except Exception as e:  # headlines are optional
        print("news skipped:", e)
    try:  # newest YouTube Short for the "From our feed" section (optional)
        data["short"] = youtube_latest_short() or last.get("short")
        print("short:", data["short"])
    except Exception as e:
        print("short skipped:", e)
        if last.get("short"):
            data["short"] = last["short"]  # keep showing the last known Short
    with open("markets.json", "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    # Same data as a script, so the page also works when opened straight from disk (file://)
    with open("markets.js", "w", encoding="utf-8") as f:
        f.write("window.ZQ_MARKETS = " + json.dumps(data, ensure_ascii=False).replace("</", "<\\/") + ";\n")
    for m in data["markets"]:
        b = m["breadth"]
        print(f'{m["name"]:<11} {m["date"]} close {m["close"]:>10,.2f} {m["changePct"]:+.2f}%  '
              f'breadth {b["up"]}/{b["total"]} up  top {m["gainers"][0]["symbol"]} {m["gainers"][0]["changePct"]:+.2f}%  '
              f'bottom {m["losers"][0]["symbol"]} {m["losers"][0]["changePct"]:+.2f}%')
