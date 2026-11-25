import csv, json, os, sys, time, datetime, urllib.request, pathlib

URL = "https://mcp.qoder.com/api/v1/mcp/servers/mcp_srv_d64477a3462e97223409dc1d8336bd21faac3c7771d41353c494f6297c221951"
TICKERS = ["SPY", "QQQ", "IWM", "XLK", "XLF", "XLV"]
START = datetime.date(2015, 1, 1)
END = datetime.date.today()
MIN_YEARS = 5
ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = pathlib.Path(os.environ.get("OUT_DIR", pathlib.Path(__file__).resolve().parent / "raw"))
SESSION = {"id": None}
RID = [0]


def load_pat():
    pat = os.environ.get("QODER_PAT")
    if pat:
        return pat
    env = ROOT / ".env"
    for line in env.read_text().splitlines():
        if line.startswith("QODER_PAT="):
            return line.split("=", 1)[1].strip()
    sys.exit("QODER_PAT not found in environment or .env")


PAT = load_pat()


def rpc(method, params=None, notify=False):
    RID[0] += 1
    body = {"jsonrpc": "2.0", "method": method}
    if not notify:
        body["id"] = RID[0]
    if params is not None:
        body["params"] = params
    headers = {
        "Authorization": f"Bearer {PAT}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if SESSION["id"]:
        headers["Mcp-Session-Id"] = SESSION["id"]
    req = urllib.request.Request(URL, data=json.dumps(body).encode(), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=60) as r:
        sid = r.headers.get("Mcp-Session-Id")
        if sid:
            SESSION["id"] = sid
        raw = r.read().decode()
        ctype = r.headers.get("Content-Type", "")
    if "text/event-stream" in ctype:
        msgs = [json.loads(l[5:].strip()) for l in raw.splitlines() if l.startswith("data:")]
        return msgs[-1] if msgs else None
    return json.loads(raw) if raw.strip() else None


def tool(name, args):
    resp = rpc("tools/call", {"name": name, "arguments": args})
    if resp is None:
        raise RuntimeError("empty response")
    if "error" in resp:
        raise RuntimeError(f"rpc error: {resp['error']}")
    res = resp.get("result", {})
    if res.get("isError"):
        raise RuntimeError(f"tool error: {res.get('content')}")
    text = "".join(c.get("text", "") for c in res.get("content", []) if c.get("type") == "text")
    return json.loads(text) if text.strip() else None


class QuotaError(RuntimeError):
    pass


def fetch_page(symbol, end):
    args = {"symbol": f"US.{symbol}", "end": end.isoformat(), "num": 370, "ktype": 2, "autype": 1}
    payload = tool("quote_history_kline", args)
    if payload is None:
        return []
    code = payload.get("ret_code", 0)
    msg = str(payload.get("ret_msg") or payload.get("s") or "")
    if code not in (0, "ok", None) or ("quota" in msg.lower()):
        if "quota" in msg.lower():
            raise QuotaError(msg)
        raise RuntimeError(f"ret_code={code} ret_msg={msg}")
    rows = (payload.get("data") or {}).get("kline_list") or []
    out = []
    for k in rows:
        d = str(k["date"])
        out.append((datetime.date(int(d[:4]), int(d[4:6]), int(d[6:8])),
                    k["open"], k["high"], k["low"], k["close"], int(k["volume"])))
    return out


def ticker_series(symbol):
    bars = {}
    end = END
    for _ in range(40):
        page = fetch_page(symbol, end)
        if not page:
            break
        added = 0
        for row in page:
            if row[0] not in bars:
                bars[row[0]] = row
                added += 1
        oldest = min(r[0] for r in page)
        print(f"  {symbol}: page end={end} got={len(page)} new={added} oldest={oldest}", flush=True)
        if oldest <= START or added == 0:
            break
        end = oldest - datetime.timedelta(days=1)
        time.sleep(0.4)
    return [bars[d] for d in sorted(bars) if START <= d <= END]


def main():
    rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                       "clientInfo": {"name": "qoder-downloader", "version": "1.0"}})
    rpc("notifications/initialized", notify=True)
    OUT.mkdir(parents=True, exist_ok=True)
    for t in TICKERS:
        try:
            series = ticker_series(t)
        except QuotaError as e:
            print(f"QUOTA_STOP {t}: {e}")
            sys.exit(3)
        if not series:
            print(f"EMPTY_STOP {t}")
            sys.exit(4)
        path = OUT / f"{t}.csv"
        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["date", "open", "high", "low", "close", "volume"])
            for d, o, h, l, c, v in series:
                w.writerow([d.isoformat(), o, h, l, c, v])
        first, last = series[0][0], series[-1][0]
        span_days = (last - first).days
        gaps = []
        for a, b in zip(series, series[1:]):
            g = (b[0] - a[0]).days
            if g > 5:
                gaps.append(f"{a[0].isoformat()}->{b[0].isoformat()} ({g}d)")
        print(f"RESULT {t} rows={len(series)} first={first} last={last} span_years={span_days/365.25:.2f} gaps={gaps}", flush=True)
        if span_days / 365.25 < MIN_YEARS:
            print(f"SHORTHIST_STOP {t} span_years={span_days/365.25:.2f}")
            sys.exit(5)


if __name__ == "__main__":
    main()
