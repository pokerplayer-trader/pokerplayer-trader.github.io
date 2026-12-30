#!/usr/bin/env python3
"""Market breadth 일봉 히스토리를 GitHub Actions에서 계산해 작은 JSON으로 저장한다.

브라우저(index)는 이 JSON만 읽는다. 전 종목 일봉 조회와 계산은 여기서만 한다.
- 종목 범위: NYSE·NASDAQ·AMEX 보통주 + ADR/DR + 리츠 (우선주·워런트·유닛 제외)
  기존 index 패널의 finvizUniverse와 같은 기준.
- 상승/하락: 종가 vs 전 거래일 종가.
- 신고가: 당일 고가가 전일까지의 52주(252거래일) 고가에 닿은 종목까지 포함.
- 신저가: 당일 저가가 전일까지의 52주 저가를 실제로 밑돈 종목만.
- 50/200일선: 종가 vs 당일 포함 이동평균. 같으면 어느 쪽에도 넣지 않는다.
- 이미 JSON에 있는 날짜는 다시 계산해 덮지 않고, 없는 날짜만 채운다.
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict, deque
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

SCANNER_URL = "https://scanner.tradingview.com/america/scan"
ALPACA_BARS_URL = "https://data.alpaca.markets/v2/stocks/bars"
BAD_SUFFIX = re.compile(r"/(P[A-Z]?|U|W|WS|R|RT)$|\.(U|W|WS|R|RT)$|\.P[A-Z]?$")


def http_json(url, payload=None, headers=None, timeout=60):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    req.add_header("User-Agent", "market-breadth-daily/1.0")
    req.add_header("Accept", "application/json")
    if data:
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def fetch_universe():
    payload = {
        "symbols": {"query": {"types": ["stock", "dr", "fund"],
                              "exchanges": ["NYSE", "NASDAQ", "AMEX"]}, "tickers": []},
        "markets": ["america"],
        "columns": ["name", "type", "typespecs"],
        "sort": {"sortBy": "market_cap_basic", "sortOrder": "desc"},
        "range": [0, 20000],
    }
    j = http_json(SCANNER_URL, payload)
    out = []
    for r in j.get("data") or []:
        d = r.get("d") or []
        if len(d) < 3:
            continue
        name, typ, specs = d[0], d[1], d[2] or []
        sym = str(r.get("s", "")).split(":").pop()
        if "preferred" in specs or BAD_SUFFIX.search(sym):
            continue
        if typ == "fund":
            if "reit" not in specs:
                continue
        elif typ not in ("stock", "dr"):
            continue
        # Alpaca 표기: 우선주 슬래시는 위에서 걸렀고, 클래스주는 점 표기를 쓴다.
        out.append(str(name or sym).replace("/", "."))
    # 중복 제거(순서 유지)
    seen, uniq = set(), []
    for s in out:
        if s not in seen:
            seen.add(s)
            uniq.append(s)
    if len(uniq) < 1000:
        raise RuntimeError(f"종목 범위가 비정상적으로 작습니다: {len(uniq)}개")
    return uniq


def alpaca_end_param(end, now=None):
    """무료 플랜 SIP 조회용 종료 시각(RFC3339).

    날짜만 보내면 Alpaca가 최근 구간으로 판정해 403
    ("subscription does not permit querying recent SIP data")이 난다.
    종목 차트에서 검증된 방식대로, end 날짜 장 마감 이후이면서
    현재보다 20분 이상 전인 시각을 타임스탬프로 보낸다.
    """
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    # end 날짜의 장 마감(16:00 ET) 이후인 그날 늦은 시각.
    desired = datetime(end.year, end.month, end.day, 23, 59, 59,
                       tzinfo=ZoneInfo("America/New_York"))
    cap = now.astimezone(timezone.utc) - timedelta(minutes=20)
    chosen = min(desired.astimezone(timezone.utc), cap)
    return chosen.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def fetch_bars(symbols, start, end, key, secret, chunk=50):
    """Alpaca 일봉. {symbol: [(date, high, low, close, volume), ...]}"""
    headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
    end_param = alpaca_end_param(end)
    print(f"Alpaca 조회 종료 시각 {end_param} (무료 데이터라 최근 20분은 빼고 조회)", flush=True)
    bars = defaultdict(list)
    total_chunks = (len(symbols) + chunk - 1) // chunk
    for i in range(0, len(symbols), chunk):
        part = symbols[i:i + chunk]
        token = None
        while True:
            q = {
                "symbols": ",".join(part), "timeframe": "1Day",
                "start": start.isoformat(), "end": end_param,
                "limit": "10000", "adjustment": "split", "feed": "sip", "sort": "asc",
            }
            if token:
                q["page_token"] = token
            url = ALPACA_BARS_URL + "?" + urllib.parse.urlencode(q)
            for attempt in range(4):
                try:
                    j = http_json(url, headers=headers)
                    break
                except urllib.error.HTTPError as e:
                    if e.code == 429 and attempt < 3:
                        wait = 15 * (attempt + 1)
                        print(f"Alpaca 요청 제한(429), {wait}초 쉬고 재시도", flush=True)
                        time.sleep(wait)
                        continue
                    raise RuntimeError(f"Alpaca 일봉 조회 실패 HTTP {e.code}: {e.read()[:300]!r}") from e
            for sym, rows in (j.get("bars") or {}).items():
                for b in rows or []:
                    try:
                        d = date.fromisoformat(str(b["t"])[:10])
                        bars[sym].append((d, float(b["h"]), float(b["l"]),
                                          float(b["c"]), float(b.get("v") or 0)))
                    except Exception:
                        continue
            token = j.get("next_page_token")
            if not token:
                break
        done = i // chunk + 1
        if done % 10 == 0 or done == total_chunks:
            print(f"일봉 받는 중 {done}/{total_chunks} 덩어리", flush=True)
        time.sleep(0.35)  # 무료 한도(분당 200회) 아래로 유지
    for sym in bars:
        bars[sym].sort(key=lambda x: x[0])
    return bars


def compute_days(bars, output_from):
    """날짜별 breadth. output_from 이전 날짜는 이동평균·52주 계산용으로만 쓴다."""
    per_day = {}

    def bucket(d):
        return per_day.setdefault(d, dict(date=d.isoformat(), adv=0, dec=0, flat=0,
                                          nh=0, nl=0, above50=0, below50=0,
                                          above200=0, below200=0, traded=0))
    for sym, rows in bars.items():
        closes50, closes200 = deque(), deque()
        sum50 = sum200 = 0.0
        highs, lows = deque(), deque()  # 전일까지의 252거래일 고가/저가
        prev_close = None
        for d, high, low, close, vol in rows:
            if vol > 0 and d >= output_from:
                b = bucket(d)
                b["traded"] += 1
                if prev_close is not None:
                    if close > prev_close:
                        b["adv"] += 1
                    elif close < prev_close:
                        b["dec"] += 1
                    else:
                        b["flat"] += 1
                if len(highs) >= 20:  # 상장 직후 종목의 가짜 신고가 방지(최소 20일)
                    if high >= max(highs):
                        b["nh"] += 1
                    if low < min(lows):
                        b["nl"] += 1
                if len(closes50) == 49:
                    sma50 = (sum50 + close) / 50
                    if close > sma50:
                        b["above50"] += 1
                    elif close < sma50:
                        b["below50"] += 1
                if len(closes200) == 199:
                    sma200 = (sum200 + close) / 200
                    if close > sma200:
                        b["above200"] += 1
                    elif close < sma200:
                        b["below200"] += 1
            # 오늘 봉을 다음 날 계산 재료로 넣는다.
            if vol > 0:
                prev_close = close
                closes50.append(close); sum50 += close
                if len(closes50) > 49:
                    sum50 -= closes50.popleft()
                closes200.append(close); sum200 += close
                if len(closes200) > 199:
                    sum200 -= closes200.popleft()
                highs.append(high); lows.append(low)
                if len(highs) > 252:
                    highs.popleft(); lows.popleft()
    return [per_day[d] for d in sorted(per_day)]


def latest_complete_day(now=None):
    """정규장 마감(16:00 ET) 전이면 오늘 봉은 미완성이라 어제까지만 확정한다."""
    now = now or datetime.now(ZoneInfo("America/New_York"))
    d = now.date()
    if now.hour * 60 + now.minute < 16 * 60 + 15:
        d -= timedelta(days=1)
    return d


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", default="data/market-breadth-daily.json")
    ap.add_argument("--history-days", type=int, default=504,
                    help="처음 만들 때 남길 거래일 수(기본 504, 약 2년)")
    ap.add_argument("--end-date", help="YYYY-MM-DD (기본: 최근 확정 거래일)")
    ap.add_argument("--sample-file", help="테스트용 일봉 JSON 파일(Alpaca 조회 생략)")
    args = ap.parse_args()

    end = date.fromisoformat(args.end_date) if args.end_date else latest_complete_day()

    existing = {"updated_at": None, "days": []}
    if os.path.exists(args.output):
        with open(args.output, encoding="utf-8") as f:
            existing = json.load(f)
    have = {d["date"]: d for d in existing.get("days") or []}

    if args.sample_file:
        with open(args.sample_file, encoding="utf-8") as f:
            raw = json.load(f)
        bars = {s: [(date.fromisoformat(r[0]), float(r[1]), float(r[2]),
                     float(r[3]), float(r[4])) for r in rows]
                for s, rows in raw.items()}
        symbols = list(bars)
        output_from = date.min
    else:
        key = os.environ.get("ALPACA_KEY_ID", "")
        secret = os.environ.get("ALPACA_SECRET_KEY", "")
        if not key or not secret:
            print("ALPACA_KEY_ID / ALPACA_SECRET_KEY 환경변수(Secrets)가 없습니다.", file=sys.stderr)
            return 2
        symbols = fetch_universe()
        print(f"종목 범위 {len(symbols)}개", flush=True)
        if have:
            # 없는 날짜만 채우되, 이동평균·52주 계산에 필요한 앞부분까지 받아온다.
            oldest_missing_hint = min(date.fromisoformat(d) for d in have)
            start = min(oldest_missing_hint, end - timedelta(days=30)) - timedelta(days=560)
            output_from = date.min  # 계산은 전부 하고, 병합 때 없는 날짜만 넣는다
        else:
            # 첫 실행: 남길 기간 + 200일선/52주 준비 기간(약 1년치 이상)까지 받는다.
            start = end - timedelta(days=int((args.history_days + 300) * 1.5))
            output_from = end - timedelta(days=int(args.history_days * 1.5))
        print(f"일봉 조회 구간 {start} ~ {end}", flush=True)
        bars = fetch_bars(symbols, start, end, key, secret)

    computed = compute_days(bars, output_from)
    computed = [d for d in computed if date.fromisoformat(d["date"]) <= end]
    if not have and not args.sample_file:
        computed = computed[-args.history_days:]

    added = 0
    for d in computed:
        if d["date"] not in have:
            have[d["date"]] = d
            added += 1
    days = [have[d] for d in sorted(have)]
    # 너무 오래된 날짜는 잘라 파일이 무한히 커지지 않게 한다.
    days = days[-max(args.history_days, 504):]

    out = {
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "universe": "NYSE/NASDAQ/AMEX common+ADR+REIT (preferred/warrant/unit excluded)",
        "note": "과거 날짜는 현재 상장 종목 기준이라 상장폐지 종목이 빠져 있습니다.",
        "days": days,
    }
    os.makedirs(os.path.dirname(args.output) or ".", exist_ok=True)
    with open(args.output, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
        f.write("\n")
    print(f"완료: 새 날짜 {added}개 추가, 전체 {len(days)}개"
          + (f", 마지막 날짜 {days[-1]['date']}" if days else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
