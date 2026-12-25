nabz_hemayat_server.py
# Nabz Hemayat - TSETMC support/resistance scanner
import json, urllib.request, urllib.parse, concurrent.futures, time
from http.server import BaseHTTPRequestHandler, HTTPServer
from datetime import datetime
from zoneinfo import ZoneInfo

BASE = "https://cdn.tsetmc.com/api/"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 10) AppleWebKit/537.36 Chrome/130 Mobile Safari/537.36",
    "Accept": "application/json,text/plain,*/*",
    "Referer": "https://www.tsetmc.com/",
}
FALLBACK_WATCHLIST = [
    "فملی","فولاد","فارس","وبملت","وتجارت","خودرو","خساپا","شستا","شپنا","شبندر",
    "شتران","شبریز","پارسان","تاپیکو","وغدیر","وامید","کگل","کچاد","ومعادن","نوری",
    "پارس","کاما","رمپنا","حکشتی","وبصادر","خگستر","ذوب","شپدیس","فخوز","بمپنا","آریا"
]
CACHE = {"at": 0, "data": None}
CACHE_SECONDS = 240

def get_json(url, timeout=18):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))

def find_instrument_list(obj):
    """Find a list of instrument dictionaries in a MarketWatch response."""
    if isinstance(obj, dict):
        for v in obj.values():
            found = find_instrument_list(v)
            if found:
                return found
    elif isinstance(obj, list):
        if obj and any(isinstance(x, dict) and x.get("insCode") for x in obj):
            return obj
        for v in obj:
            found = find_instrument_list(v)
            if found:
                return found
    return None

def discover_universe():
    # TSETMC market watch is the primary source for the live Bourse/Farabourse universe.
    # Endpoint variations are tried because TSETMC has changed response routes in the past.
    urls = [
        BASE + "MarketWatch/GetMarketWatch/0",
        BASE + "MarketWatch/GetMarketWatch/1",
    ]
    for url in urls:
        try:
            raw = get_json(url, timeout=22)
            rows = find_instrument_list(raw)
            if rows:
                out, seen = [], set()
                for r in rows:
                    code = str(r.get("insCode") or "")
                    sym = (r.get("lVal18AFC") or r.get("symbol") or "").strip()
                    name = (r.get("lVal30") or "").strip()
                    flow = r.get("flow")
                    if code and sym and code not in seen and (flow is None or str(flow) in ("1","2")):
                        seen.add(code)
                        out.append({"symbol": sym, "code": code, "name": name})
                if len(out) >= 50:
                    return out, "فهرست بازار از سرویس بازارخوان TSETMC"
        except Exception:
            pass
    # Fallback is deliberately identified; never claim it represents the whole market.
    out = []
    for sym in FALLBACK_WATCHLIST:
        try:
            data = get_json(BASE + "Instrument/GetInstrumentSearch/" + urllib.parse.quote(sym, safe=""))
            items = data.get("instrumentSearch", [])
            item = next((x for x in items if x.get("lVal18AFC", "").strip() == sym), None)
            if item:
                out.append({"symbol": sym, "code": str(item["insCode"]), "name": item.get("lVal30","")})
        except Exception:
            continue
    return out, "فهرست پشتیبان ۳۱ نماد منتخب؛ دریافت فهرست کامل بازار ناموفق بود"

def analyze_item(item):
    sym, code = item["symbol"], item["code"]
    hist = get_json(BASE + f"ClosingPrice/GetClosingPriceDailyList/{code}/40")
    rows = hist.get("closingPriceDaily", [])
    rows = [r for r in rows if r.get("dEven") and float(r.get("pClosing") or 0) > 0]
    rows.sort(key=lambda x: int(x["dEven"]))
    unique = {}
    for r in rows:
        unique[int(r["dEven"])] = r
    rows = list(unique.values())
    if len(rows) < 6:
        return None

    # Count the consecutive negative closing sessions, including the latest session.
    declines = 0
    for i in range(len(rows)-1, 0, -1):
        if float(rows[i]["pClosing"]) < float(rows[i-1]["pClosing"]):
            declines += 1
        else:
            break
    if declines < 1:
        return None

    last = rows[-1]
    price = float(last["pClosing"])
    lows, highs = [], []
    for i in range(1, len(rows)-1):
        lo = float(rows[i].get("priceMin") or 0)
        plo = float(rows[i-1].get("priceMin") or 0)
        nlo = float(rows[i+1].get("priceMin") or 0)
        hi = float(rows[i].get("priceMax") or 0)
        phi = float(rows[i-1].get("priceMax") or 0)
        nhi = float(rows[i+1].get("priceMax") or 0)
        if lo > 0 and lo <= plo and lo <= nlo and lo <= price:
            lows.append(lo)
        if hi > 0 and hi >= phi and hi >= nhi and hi >= price:
            highs.append(hi)

    supports = sorted(set(lows), reverse=True)
    resistances = sorted(set(highs))
    recent = rows[-20:]
    support = supports[0] if supports else min(float(r.get("priceMin") or r["pClosing"]) for r in recent)
    resistance = resistances[0] if resistances else max(float(r.get("priceMax") or r["pClosing"]) for r in recent)
    dist = ((price - support) / support * 100) if support else None
    next_supports = [x for x in supports if x < support]
    prev_price = float(rows[-2]["pClosing"])
    if price > prev_price:
        status = "نشانه اولیه برگشت؛ نیازمند تأیید"
    elif dist is not None and 0 <= dist <= 2:
        status = "نزدیک حمایت؛ برگشت هنوز تأیید نشده"
    else:
        status = "در حال افت؛ هنوز از حمایت فاصله دارد"
    # A broken support means the close is below the latest detected support.
    if supports and price < supports[0]:
        below = [x for x in supports if x < price]
        status = "حمایت قبلی شکسته؛ بررسی حمایت بعدی"
        next_support = round(below[0]) if below else None
    else:
        next_support = round(next_supports[0]) if next_supports else None

    return {
        "symbol": sym, "price": round(price), "date": str(last["dEven"]),
        "declines": declines, "support": round(support), "next_support": next_support,
        "resistance": round(resistance), "distance_pct": round(dist, 2) if dist is not None else None,
        "status": status, "history_days": len(rows)
    }

def scan():
    now = time.time()
    if CACHE["data"] is not None and now - CACHE["at"] < CACHE_SECONDS:
        return CACHE["data"]
    universe, source = discover_universe()
    results, errors = [], 0
    # Analyze the discovered universe concurrently. TSETMC may throttle or time out;
    # errors are counted and missing symbols are not fabricated.
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
        futures = [pool.submit(analyze_item, item) for item in universe]
        for f in concurrent.futures.as_completed(futures):
            try:
                item = f.result()
                if item:
                    results.append(item)
            except Exception:
                errors += 1
    # Prefer symbols closest to a valid support; then longer consecutive decline.
    results.sort(key=lambda x: (x["distance_pct"] if x["distance_pct"] is not None and x["distance_pct"] >= 0 else 999, -x["declines"]))
    payload = {
        "updated": datetime.now(ZoneInfo("Asia/Tehran")).strftime("%Y-%m-%d %H:%M"),
        "count": len(results), "checked": len(universe), "errors": errors,
        "universe_source": source, "stocks": results[:5],
        "note": source + ". شرط انتخاب: حداقل ۱ جلسه منفی. سطوح از تاریخچه روزانه محاسبه شده‌اند و تضمین برگشت یا توصیه قطعی خرید نیستند."
    }
    CACHE.update(at=now, data=payload)
    return payload

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/api/scan"):
            try:
                body = json.dumps(scan(), ensure_ascii=False).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except Exception as e:
                body = json.dumps({"error": str(e)}, ensure_ascii=False).encode()
                self.send_response(502)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            return
        try:
            with open("index.html", "rb") as f:
                body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception:
            self.send_error(404, "index.html not found")
    def log_message(self, fmt, *args):
        print(fmt % args)

if __name__ == "__main__":
    print("نبض حمایت اجرا شد: http://127.0.0.1:8000")
    HTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
