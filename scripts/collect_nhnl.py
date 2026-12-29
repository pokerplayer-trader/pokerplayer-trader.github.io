#!/usr/bin/env python3
"""신고가/신저가 개수를 5분마다 기록하는 수집기.

대시보드 시장 강도 카드와 같은 기준으로 센다.
- 종목 범위: NYSE/NASDAQ/AMEX, 보통주·DR·REIT만 (우선주/워런트/유닛 제외)
- 신고가: 오늘 고가 >= 현재 52주 고가 / 신저가: 오늘 저가 <= 현재 52주 저가
- 당일 거래 데이터가 없는 종목은 제외
- 프리장(04:00~09:30 ET): 프리장 체결 종목의 현재가 기준
- Alpaca 키가 있으면 정규장 IEX 실시간 가격을 얹고, 없으면 스캐너(약 15분 지연)만 쓴다.

결과는 data/nhnl/YYYY-MM-DD.json 에 5분 구간별로 쌓인다.
기록이 없는 구간은 비워 둔다. 같은 값으로 메우지 않는다.
"""
import argparse
import json
import os
import re
import sys
import urllib.request
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
SCANNER_URL = "https://scanner.tradingview.com/america/scan"
ALPACA_DATA = "https://data.alpaca.markets"
ALPACA_API = "https://api.alpaca.markets"  # Paper 키는 https://paper-api.alpaca.markets
COLUMNS = [
    "change", "high", "low", "price_52_week_high", "price_52_week_low",
    "close", "volume", "premarket_close", "premarket_volume",
    "type", "typespecs", "time",
]
# d 인덱스: 0 change, 1 high, 2 low, 3 52주고가, 4 52주저가, 5 close,
#           6 volume, 7 premarket_close, 8 premarket_volume, 9 type, 10 typespecs,
#           11 time(마지막 일봉 시작 시각, epoch초)
EXCLUDE_SYM = re.compile(r"/(P[A-Z]?|U|W|WS|R|RT)$|\.(U|W|WS|R|RT)$|\.P[A-Z]?$")


def http_json(url, payload=None, headers=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    req.add_header("Content-Type", "text/plain")
    req.add_header("User-Agent", "Mozilla/5.0")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=60) as res:
        return json.loads(res.read().decode())


def fetch_universe():
    payload = {
        "symbols": {
            "query": {"types": ["stock", "dr", "fund"],
                      "exchanges": ["NYSE", "NASDAQ", "AMEX"]},
            "tickers": [],
        },
        "markets": ["america"],
        "columns": COLUMNS,
        "sort": {"sortBy": "market_cap_basic", "sortOrder": "desc"},
        "range": [0, 20000],
    }
    rows = http_json(SCANNER_URL, payload).get("data") or []
    out = []
    for r in rows:
        d = r["d"]
        sym = str(r["s"]).split(":")[-1]
        specs = d[10] or []
        if "preferred" in specs or EXCLUDE_SYM.search(sym):
            continue
        if d[9] == "fund":
            if "reit" not in specs:
                continue
        elif d[9] not in ("stock", "dr"):
            continue
        out.append({"sym": sym, "d": d, "ap_high": None, "ap_low": None,
                    "ap_price": None})
    return out


def alpaca_headers():
    key = os.environ.get("ALPACA_KEY_ID", "").strip()
    secret = os.environ.get("ALPACA_SECRET_KEY", "").strip()
    if not key or not secret:
        return None
    return {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}


def to_alpaca(sym):
    m = re.match(r"^(.+)/P([A-Z]?)$", sym)
    if m:
        return m.group(1) + ".PR" + m.group(2)
    return sym.replace("/", ".")


def is_trading_day(headers, date_key):
    """Alpaca 달력으로 휴장일인지 확인. 키가 없으면 평일이면 거래일로 본다."""
    if not headers:
        return True
    base = os.environ.get("ALPACA_API_BASE", ALPACA_API).rstrip("/")
    try:
        cal = http_json(
            f"{base}/v2/calendar?start={date_key}&end={date_key}",
            headers=headers)
        return len(cal) > 0
    except Exception as e:
        print(f"달력 확인 실패({e}) — 거래일로 보고 계속합니다.", file=sys.stderr)
        return True


def overlay_alpaca(rows, headers, session, today_key):
    """Alpaca 스냅샷으로 오늘 가격/고가/저가를 덮는다. 성공 종목 수 반환."""
    feed = "iex" if session == "regular" else "delayed_sip"
    applied = 0
    for i in range(0, len(rows), 500):
        chunk = rows[i:i + 500]
        syms = [to_alpaca(r["sym"]) for r in chunk]
        url = (f"{ALPACA_DATA}/v2/stocks/snapshots"
               f"?symbols={','.join(syms)}&feed={feed}")
        try:
            j = http_json(url, headers=headers)
        except Exception as e:
            print(f"Alpaca 조회 실패({e}) — 이 덩어리는 스캐너 값으로 셉니다.",
                  file=sys.stderr)
            continue
        snaps = (j or {}).get("snapshots") or j or {}
        for r, sym in zip(chunk, syms):
            sn = snaps.get(sym)
            if not sn:
                continue
            trade = sn.get("latestTrade") or {}
            daily = sn.get("dailyBar") or {}
            def et_date(iso):
                if not iso:
                    return None
                return datetime.fromisoformat(
                    iso.replace("Z", "+00:00")).astimezone(ET).date().isoformat()
            # 전날 체결/일봉이 오늘 값으로 섞이지 않게 날짜를 확인한다.
            if et_date(trade.get("t")) == today_key and trade.get("p"):
                r["ap_price"] = trade["p"]
                applied += 1
            if session == "regular" and et_date(daily.get("t")) == today_key:
                r["ap_high"] = daily.get("h")
                r["ap_low"] = daily.get("l")
    return applied


def count_nhnl(rows, session, phase, alpaca_applied, today_key):
    nh = nl = 0
    for r in rows:
        d = r["d"]
        if session == "pre":
            # 프리장: 체결 있는 종목만, 현재가가 52주 고가/저가에 닿았는지 본다.
            price = r["ap_price"] if alpaca_applied else None
            if price is None and d[7] is not None and (d[8] or 0) > 0:
                price = d[7]
            if price is None:
                continue
            if d[3] is not None and price >= d[3]:
                nh += 1
            if d[4] is not None and price <= d[4]:
                nl += 1
            continue
        # 정규장: 당일 거래 데이터가 없는 종목은 뺀다.
        # 스캐너 volume/high/low는 오늘 거래가 없으면 마지막 거래일 값이
        # 그대로 남으므로 volume>0만으로는 부족하다. 마지막 일봉 날짜
        # (time)가 오늘인 종목만 스캐너 값을 오늘 값으로 쓴다.
        bar_date = (datetime.fromtimestamp(d[11], ET).date().isoformat()
                    if d[11] else None)
        scanner_today = (d[6] or 0) > 0 and bar_date == today_key
        if r["ap_price"] is not None:
            # 09:45 ET 전 스캐너 고가/저가는 전일 값이라 Alpaca 오늘 값만 쓴다.
            use_scanner = phase == "late" and scanner_today
            hi = max([x for x in (d[1] if use_scanner else None,
                                  r["ap_high"], r["ap_price"])
                      if x is not None], default=None)
            lo = min([x for x in (d[2] if use_scanner else None,
                                  r["ap_low"], r["ap_price"])
                      if x is not None], default=None)
        elif phase == "early" and alpaca_applied:
            continue  # 개장 직후 체결 없는 종목은 전일 값이 섞이므로 제외
        elif scanner_today:
            hi, lo = d[1], d[2]
        else:
            continue
        if hi is not None and d[3] is not None and hi >= d[3]:
            nh += 1
        if lo is not None and d[4] is not None and lo <= d[4]:
            nl += 1
    return nh, nl


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true",
                    help="파일에 쓰지 않고 개수만 출력")
    ap.add_argument("--force", action="store_true",
                    help="장 시간이 아니어도 실행 (테스트용)")
    args = ap.parse_args()

    now_et = datetime.now(ET)
    minute = now_et.hour * 60 + now_et.minute
    if now_et.weekday() >= 5 and not args.force:
        print("주말이라 기록하지 않습니다.")
        return
    if 240 <= minute < 570:
        session = "pre"
    elif 570 <= minute < 965:  # 16:05 ET까지 마지막 구간 기록
        session = "regular"
    elif args.force:
        session = "regular"
    else:
        print(f"장 시간(04:00~16:05 ET)이 아니라 기록하지 않습니다. 지금 {now_et:%H:%M} ET")
        return
    phase = "late" if minute >= 585 else "early"  # 09:45 ET 기준
    today_key = now_et.date().isoformat()

    headers = alpaca_headers()
    if not args.force and not is_trading_day(headers, today_key):
        print("휴장일이라 기록하지 않습니다.")
        return

    rows = fetch_universe()
    applied = overlay_alpaca(rows, headers, session, today_key) if headers else 0
    nh, nl = count_nhnl(rows, session, phase, applied > 0, today_key)
    bucket = minute - (minute % 5)
    point = {
        "t": f"{bucket // 60:02d}:{bucket % 60:02d}",
        "nh": nh,
        "nl": nl,
        "net": nh - nl,
        "session": session,
        "source": "alpaca-iex" if applied and session == "regular"
                  else "alpaca-delayed-sip" if applied else "scanner-delayed",
        "recorded_at": datetime.now(timezone.utc).isoformat(),
    }
    print(f"{today_key} {point['t']} ET 신고가 {nh} 신저가 {nl} "
          f"순값 {nh - nl} ({point['source']}, 종목 {len(rows)}개)")
    if args.dry_run:
        return

    path = os.path.join("data", "nhnl", f"{today_key}.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    doc = {"date": today_key, "points": []}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    # 같은 5분 구간은 최신 기록으로 교체, 없는 구간은 비워 둔다.
    doc["points"] = [p for p in doc["points"] if p["t"] != point["t"]]
    doc["points"].append(point)
    doc["points"].sort(key=lambda p: p["t"])
    with open(path, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
    print(f"{path} 에 기록했습니다. (총 {len(doc['points'])}개 구간)")


if __name__ == "__main__":
    main()
