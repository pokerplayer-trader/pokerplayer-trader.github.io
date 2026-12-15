"""
미국 주식(NYSE, NASDAQ) 전체 종목 RS Rating 계산기 (윌리엄 오닐 방식)

[RS 점수 공식]
  RS Score = 0.4 x (0~1개월 구간 수익률)
           + 0.3 x (1~3개월 구간 수익률)
           + 0.3 x (3~6개월 구간 수익률)

  * 각 구간은 서로 겹치지 않는 구간별 수익률입니다.
    (예: 1~3개월 = 1개월 전 가격 / 3개월 전 가격 - 1)

  이 점수를 전체 종목끼리 순위를 매겨 1~99로 환산한 것이 RS Rating 입니다.
  (99 = 상위 1% 강한 종목, 1 = 가장 약한 종목)

[공매도 비율]
  CSV 맨 오른쪽 ShortPct_Float(%) 열 = 유통주식수 대비 공매도 잔고 비율 (Short % of Float)
  * Yahoo Finance 데이터이며, 거래소가 월 2회 발표하는 값이라 최신 값과 며칠~2주 차이가 날 수 있습니다.
  * 값이 없는 종목은 빈칸으로 남습니다.

[yfinance 버전 확인]
  실행할 때마다 yfinance 현재 버전과 최신 버전(PyPI)을 비교해서, 새 버전이 있으면 업데이트할지 물어봅니다.
  - 업데이트하면 프로그램이 종료되니 다시 실행해 주세요.
  - 이 기능을 끄려면 아래 설정값에서 CHECK_YFINANCE_UPDATE = False 로 바꾸세요.
  - 직접 업데이트: pip install --upgrade yfinance  /  이전 버전으로 되돌리기: pip install yfinance==버전

[이동평균선 항목]
  MA50 / MA200 : 현재가가 50일/200일 이동평균선 위면 Above, 아래면 Below
  Dist_MA50(%) / Dist_MA200(%) : 현재가가 각 이평선에서 얼마나 떨어져 있는지 (+면 위, -면 아래)
  Trend : 두 이평선 위치를 한 줄로 요약
          '상승 (50·200 위)' / '조정 (200 위, 50 아래)' / '반등시도 (50 위, 200 아래)' / '하락 (50·200 아래)'
  * 200일선은 최소 200거래일치 데이터가 있어야 계산됩니다. 부족하면 빈칸입니다.

[결과 파일]  (생성되는 파일 전부, 이 파일이 있는 폴더 아래 오늘 날짜 폴더에 저장됩니다)
  예: 2026.12.12/RS_Rating_2026-12-12.csv   : 최종 결과
      2026.12.12/RS_excluded_2026-12-12.csv : 제외된 종목과 '제외 사유' 목록
      2026.12.12/industry_cache.json        : 업종 캐시
      2026.12.12/short_cache.json           : 공매도 비율 캐시
  * 날짜 폴더가 없으면 자동으로 만들고, 같은 날 다시 실행하면 같은 폴더를 재사용합니다.
  * 날짜가 바뀌면 새 폴더에서 시작하므로, 업종/공매도 캐시도 그날 새로 조회합니다.

[실행 방법]
  python rs_rating.py
"""

from __future__ import annotations

import contextlib
import importlib.metadata
import io
import json
import logging
import random
import re
import subprocess
import sys
import time
import traceback
import warnings
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

try:
    import pandas as pd
    import requests
    import yfinance as yf
except ImportError as e:
    print("[필요한 프로그램(패키지)이 설치되어 있지 않습니다]")
    print(f"  빠진 것: {e.name or e}")
    print()
    print("명령 프롬프트(cmd) 또는 터미널에서 아래 명령을 실행해서 설치한 뒤, 다시 실행해 주세요.")
    print("  pip install yfinance pandas requests")
    input("\n엔터(Enter)를 누르면 창이 닫힙니다...")
    sys.exit(1)

try:
    sys.stdout.reconfigure(line_buffering=True)  # 진행 상황을 바로바로 출력
except Exception:
    pass

# yfinance는 상장폐지/데이터 없는 종목마다 경고 문구를 한 줄씩 출력해서 화면이 도배됩니다.
# 이 프로그램이 직접 요약해서 보여주므로, 그런 문구는 화면에 안 보이게 숨깁니다.
logging.disable(logging.CRITICAL)
warnings.filterwarnings("ignore")


@contextlib.contextmanager
def quiet():
    """이 안에서 출력되는 문구(표준출력/오류)를 화면에 안 보이게 함"""
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        yield

def _ver_tuple(v: str) -> tuple:
    """'1.2.3' -> (1, 2, 3) 형태로 바꿔 버전 크기를 비교"""
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3])


def check_yfinance_version():
    """yfinance 현재 버전과 PyPI 최신 버전을 비교하고, 원하면 업데이트함.
    - 인터넷이 안 되거나 확인에 실패해도 프로그램은 그대로 진행됩니다.
    - 업데이트에 성공하면 새 버전을 적용하기 위해 프로그램을 종료합니다 (다시 실행해 주세요)."""
    try:
        current = importlib.metadata.version("yfinance")
    except Exception:
        return
    print(f"[0/5] yfinance 버전 확인: 현재 {current}")
    try:
        resp = requests.get("https://pypi.org/pypi/yfinance/json", timeout=5)
        resp.raise_for_status()
        latest = resp.json()["info"]["version"]
    except Exception:
        print("      (최신 버전 확인에 실패했습니다. 인터넷 연결 문제일 수 있어요. 확인을 건너뜁니다)")
        return

    if _ver_tuple(latest) <= _ver_tuple(current):
        print(f"      -> 최신 버전입니다 ({current})")
        return

    print(f"      -> 새 버전이 있습니다: {current} -> {latest}")
    print(f"         (업데이트 후 문제가 생기면 이전 버전으로 되돌리기: pip install yfinance=={current})")
    try:
        ans = input("      지금 업데이트할까요? (y/n): ").strip().lower()
    except EOFError:
        ans = "n"
    if ans not in ("y", "yes", "ㅛ", "예", "네", "ㅇ"):
        print("      -> 업데이트 없이 진행합니다.")
        return

    print("      yfinance 업데이트 중...")
    result = subprocess.run([sys.executable, "-m", "pip", "install", "--upgrade", "yfinance"])
    if result.returncode == 0:
        print(f"      -> 업데이트 완료 ({latest}). 새 버전을 적용하려면 프로그램을 다시 실행해 주세요.")
        sys.exit(0)
    print("      !! 업데이트에 실패했습니다. 기존 버전으로 계속 진행합니다.")
    print("         (직접 하려면 명령 프롬프트에서: pip install --upgrade yfinance)")


# ============================================================
# 설정값 (필요하면 여기 숫자만 바꾸세요)
# ============================================================
MIN_MARKET_CAP = 1_000_000_000      # 최소 시가총액: 10억 달러 (이보다 작으면 제외)
MIN_PRICE = 5.0                     # 최소 주가: 5달러 (페니 스탁 제외)
AVG_TURNOVER_DAYS = 20              # 평균 거래대금을 계산할 기간 (거래일 수)
MIN_AVG_TURNOVER = 10_000_000       # 최근 20일 평균 거래대금 최소 1,000만 달러 (이보다 적으면 제외)
EXCHANGES_FROM_OTHER = {"N"}        # N = NYSE. NYSE American도 포함하려면 {"N", "A"}
BATCH_SIZE = 100                    # 한 번에 내려받을 종목 수 (진행 표시도 이 단위로. 에러가 잦으면 50으로)
MARKET_CAP_WORKERS = 2              # (예비용) Yahoo 시가총액 조회 동시 작업 수
INDUSTRY_WORKERS = 2                # Yahoo 업종/공매도 조회 동시 작업 수 (차단이 계속되면 1로)
CHECK_YFINANCE_UPDATE = True         # 실행할 때 yfinance 최신 버전 확인 (끄려면 False)
TEST_LIMIT = None                   # 테스트용: 숫자(예: 300)면 그 개수만. 전체는 None

# 거래일 기준 기간 (1개월 ≈ 21일, 3개월 ≈ 63일, 6개월 ≈ 126일)
P1, P3, P6 = 21, 63, 126
MIN_HISTORY = P6 + 1                # 최소 6개월치 데이터가 있어야 계산 (신규 상장주 제외)
MA_SHORT, MA_LONG = 50, 200         # 이동평균선 기간 (거래일 수)

HEADERS = {"User-Agent": "Mozilla/5.0"}
NASDAQ_URL = "https://www.nasdaqtrader.com/dynamic/symdir/nasdaqlisted.txt"
OTHER_URL = "https://www.nasdaqtrader.com/dynamic/symdir/otherlisted.txt"
NASDAQ_SCREENER_URL = "https://api.nasdaq.com/api/screener/stocks?tableonly=true&limit=25000&download=true"

# 워런트, 권리, 우선주, 채권, 펀드 등 일반 보통주가 아닌 것들을 이름으로 걸러냄
EXCLUDE_NAME = re.compile(
    r"\bWarrants?\b|\bRights?\b|\bUnits?\b|Preferred (?:Stock|Shares|Securities)|"
    r"\bNotes?\b|\bDebentures?\b|\bFund\b|\bETN\b|Subordinated|"
    # 채권형 증권: 회사채·구조화 증권·우선주 예탁증권 등 (보통주가 아님)
    # 주의: 'Bond Trust'(폐쇄형 펀드)나 'Participation Certificates'(멕시코 주식)는 제외하지 않음
    r"\bBonds\b|\bSTRATS\b|\bCorTS\b|Trust Securities|"
    r"(?<!Participation )Certificates|%",
    re.IGNORECASE,
)

SCRIPT_DIR = Path(__file__).resolve().parent
TODAY = datetime.today().strftime("%Y-%m-%d")
# 생성 파일(CSV, 캐시 json) 전부는 스크립트 폴더 아래 오늘 날짜 폴더(예: 2026.12.12)에 저장
OUTPUT_DIR = SCRIPT_DIR / TODAY.replace("-", ".")


def ensure_output_dir() -> Path:
    """오늘 날짜 폴더를 만들고(있으면 그대로 사용) 그 경로를 반환"""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    return OUTPUT_DIR

# 제외 사유 기록용 (종목 -> 사유), 종목 이름표
EXCLUDED: dict[str, str] = {}
NAMES: dict[str, str] = {}


def norm(sym) -> str:
    """티커를 yfinance 형식으로 통일 (BRK.B -> BRK-B)"""
    return str(sym).strip().upper().replace(".", "-")


# 종목명 뒤에 붙는 주식 종류 표기 (Nasdaq Trader Security Name 원본에 포함됨)
_NAME_SUFFIX = re.compile(
    r"[\s,\-]*\b(?:"
    r"(?:New )?Common Stock|Common Shares?|Ordinary Shares?|Ord Shares?|"
    r"American Depositary (?:Shares?|Stock|Receipts?)|"
    r"American Depository (?:Shares?|Stock|Receipts?)|"
    r"Depositary Shares?|ADS|ADR|"
    r"(?:Subordinate|Limited|Variable|Multiple) Voting Shares?|"
    r"Capital Stock|Registry Shares?|Registered Shares?|"
    r"Preference Shares?|Beneficial Interest|Shares?|Stock|Common|Voting"
    r")\.?\s*$",
    re.IGNORECASE,
)
# "회사명 - Class A Subordinate Voting Shares"처럼 대시 뒤에 붙는 주식 설명
_NAME_DASH_TAIL = re.compile(r"\s+-\s+(.*)$")
_NAME_SHARE_WORD = re.compile(
    r"Shares?|Stock|ADS|ADR|Depositary|Depository", re.IGNORECASE)
_NAME_CLASS = re.compile(r"^(Class [A-Z])\b", re.IGNORECASE)


def clean_name(name) -> str:
    """종목명 뒤의 주식 종류 표기·안내 문구·중복을 떼어내 회사 이름만 남깁니다.
    예: 'Apple Inc. Common Stock' -> 'Apple Inc.'
        'Alphabet Inc. - Class C Capital Stock' -> 'Alphabet Inc. Class C'
        'Sunstone Hotel Investors, Inc. Sunstone Hotel Investors, Inc.'
            -> 'Sunstone Hotel Investors, Inc.'
    """
    s = str(name or "").strip()
    # 'Trading under the Legal Name to begin...' 같은 거래 안내 문구 제거
    s = re.sub(r"\s+Trading under\b.*$", "", s,
               flags=re.IGNORECASE).strip()
    # 대시 뒤 주식 설명 제거 (Class 구분은 남김)
    m = _NAME_DASH_TAIL.search(s)
    if m and _NAME_SHARE_WORD.search(m.group(1)):
        cls = _NAME_CLASS.match(m.group(1).strip())
        s = s[:m.start()].strip()
        if cls and cls.group(1).lower() not in s.lower():
            s = s + " " + cls.group(1).title().replace("class", "Class")
    elif m and m.group(1).strip().lower() in (
            "real estate investment trust", "business development company"):
        s = s[:m.start()].strip()
    # '... Shares of Beneficial Interest' 통째로 제거
    s = re.sub(r"\s+(?:Common )?Shares? of Beneficial (?:Interest|Ownership)\b.*$",
               "", s, flags=re.IGNORECASE).strip()
    # 'American Depositary Shares each representing ...' 설명 제거
    s = re.sub(r"\s+(?:American )?(?:Depositary|Depository) "
               r"(?:Shares?|Receipts?)\b.*$",
               "", s, flags=re.IGNORECASE).strip()
    # '(Sponsored) ADR (representing ...)' / 'Sponsored ADR (국가)' 제거
    s = re.sub(r"\s+(?:Sponosred |Sponsored )?ADR\b.*$",
               "", s, flags=re.IGNORECASE).strip()
    s = re.sub(r"\s+ADS\b.*$", "", s, flags=re.IGNORECASE).strip()
    # 'Class A shares representing ...' / 'Class A Representing ...' -> Class A만
    s = re.sub(r"\b(Class [A-Z])(?: shares?)? representing\b.*$",
               r"\1", s, flags=re.IGNORECASE).strip()
    # '(each representing ...)' 괄호 설명 제거
    s = re.sub(r"\s*\(each representing.*$", "", s,
               flags=re.IGNORECASE).strip()
    # 'Common Stock Class A' / 'Ordinary Shares Class A' -> Class A만 남김
    s = re.sub(r"\b(?:Common Stock|Ordinary Shares?) (Class [A-Z])\b",
               r"\1", s, flags=re.IGNORECASE).strip()
    # 액면가 설명 제거: ', $0.001 par value' / 'no par value' / '($0.10 Par Value)'
    s = re.sub(r",?\s*\(?\$?[\d.]*\s*(?:no )?par value\)?.*$", "",
               s, flags=re.IGNORECASE).strip()
    s = re.sub(r",?\s*Par value.*$", "", s, flags=re.IGNORECASE).strip()
    # 괄호 꼬리 (The)/(DE)/(REIT)/(Name to be changed from ...)와
    # 주식 표기 뒤 New·REIT 꼬리를 제거하며 접미사 제거를 반복
    prev = None
    while prev != s:
        prev = s
        s = re.sub(r"\s*\([^)]*\)\s*$", "", s).strip()
        s = re.sub(r"\s+New\s*$", "", s, flags=re.IGNORECASE).strip() \
            if _NAME_SHARE_WORD.search(s) else s
        s = re.sub(r"\bCommon Stock REIT\s*$", "", s,
                   flags=re.IGNORECASE).strip()
        s = _NAME_SUFFIX.sub("", s).strip().rstrip(",").strip()
    # 대시 뒤 'Class A common'처럼 남은 클래스 표기 정리
    s = re.sub(r"\s+-\s+(Class [A-Z])\b.*$", r" \1", s,
               flags=re.IGNORECASE).strip()
    # 같은 이름이 두 번 이어진 경우 한 번만 남김
    words = s.split()
    norm_words = [re.sub(r"[^a-z0-9]", "", w.lower()) for w in words]
    if len(words) >= 6:
        for i in range(3, len(words) - 2):
            if norm_words[i:i + 3] == norm_words[0:3]:
                tail = " ".join(words[i:])
                cls = re.search(r"\b(Class [A-Z])\s*$", tail,
                                re.IGNORECASE)
                s = " ".join(words[:i]).rstrip(",").strip()
                if cls and cls.group(1).lower() not in s.lower():
                    s = s + " " + cls.group(1).title().replace(
                        "class", "Class")
                break
    return s or str(name or "").strip()


def drop(ticker: str, reason: str):
    EXCLUDED.setdefault(ticker, reason)  # 가장 먼저 걸린 사유를 기록


# ============================================================
# 1단계: 티커 목록 가져오기
# ============================================================
def _download_table(url: str) -> pd.DataFrame:
    resp = requests.get(url, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    df = pd.read_csv(io.StringIO(resp.text), sep="|", dtype=str)
    df = df[~df.iloc[:, 0].str.startswith("File Creation", na=False)]
    return df


def get_all_tickers() -> pd.DataFrame:
    print("[1/5] NASDAQ / NYSE 티커 목록 다운로드 중...")

    # --- NASDAQ ---
    nas_raw = _download_table(NASDAQ_URL)
    for _, r in nas_raw.iterrows():
        NAMES[norm(r["Symbol"])] = clean_name(r["Security Name"])
    ok = (nas_raw["Test Issue"] == "N") & (nas_raw["ETF"] == "N") & (nas_raw["Financial Status"] == "N")
    for _, r in nas_raw[~ok].iterrows():
        drop(norm(r["Symbol"]),
             f"NASDAQ 목록 제외 (테스트종목={r['Test Issue']}, ETF={r['ETF']}, 재무상태={r['Financial Status']})")
    nas = nas_raw[ok].rename(columns={"Symbol": "Ticker", "Security Name": "Name"})
    nas["Exchange"] = "NASDAQ"

    # --- NYSE (otherlisted 파일) ---
    oth_raw = _download_table(OTHER_URL)
    for _, r in oth_raw.iterrows():
        NAMES[norm(r["ACT Symbol"])] = clean_name(r["Security Name"])
    ok = (oth_raw["Test Issue"] == "N") & (oth_raw["ETF"] == "N") & (oth_raw["Exchange"].isin(EXCHANGES_FROM_OTHER))
    for _, r in oth_raw[~ok].iterrows():
        drop(norm(r["ACT Symbol"]),
             f"NYSE 목록 제외 (거래소코드={r['Exchange']}, ETF={r['ETF']}, 테스트종목={r['Test Issue']})")
    oth = oth_raw[ok].rename(columns={"ACT Symbol": "Ticker", "Security Name": "Name"})
    oth["Exchange"] = oth["Exchange"].map({"N": "NYSE", "A": "NYSE American"}).fillna("OTHER")

    df = pd.concat([nas[["Ticker", "Name", "Exchange"]], oth[["Ticker", "Name", "Exchange"]]], ignore_index=True)

    # 이름으로 비보통주 제거
    bad_name = df["Name"].fillna("").str.contains(EXCLUDE_NAME)
    for _, r in df[bad_name].iterrows():
        drop(norm(r["Ticker"]), f"종목명 필터에 걸림 (워런트/우선주/펀드 등으로 판단): {r['Name']}")
    df = df[~bad_name]

    # 특수문자($, ^ 등)가 들어간 티커(우선주 등) 제거. 영문과 '.'만 허용
    bad_sym = ~df["Ticker"].str.fullmatch(r"[A-Z]+(\.[A-Z])?", na=False)
    for _, r in df[bad_sym].iterrows():
        drop(norm(r["Ticker"]), f"티커 형식 필터에 걸림 (특수문자 포함, 우선주 등으로 판단): {r['Name']}")
    df = df[~bad_sym]

    df["Name"] = df["Name"].map(clean_name)
    df["Ticker"] = df["Ticker"].map(norm)
    df = df.drop_duplicates("Ticker").reset_index(drop=True)

    print(f"      -> 후보 종목 {len(df):,}개")
    return df


# ============================================================
# 2단계: 주가 다운로드 + 수익률 계산
# ============================================================
def _pct_change(s: pd.Series, n: int) -> float:
    return s.iloc[-1] / s.iloc[-1 - n] - 1


def _period_return(s: pd.Series, near: int, far: int) -> float:
    """near거래일 전 가격 대비 far거래일 전 가격 구간의 수익률 (near=0이면 현재가 기준)
    예: (0, 21) = 최근 1개월, (21, 63) = 1~3개월 전 구간"""
    end = s.iloc[-1 - near]
    start = s.iloc[-1 - far]
    return end / start - 1


def process_batch(tickers: list[str], start: str):
    """(결과 행 목록, 다운로드 실패 종목 목록) 반환"""
    rows, failed = [], []
    data = None
    for attempt in range(3):
        try:
            with quiet():
                data = yf.download(
                    tickers, start=start, auto_adjust=True,
                    progress=False, threads=True, group_by="column",
                )
            if data is not None and not data.empty:
                break
        except Exception as e:
            print(f"      (재시도 {attempt + 1}/3) 다운로드 오류: {str(e)[:80]}")
        if attempt < 2:  # 마지막 시도 뒤에는 쉬지 않음 (쉬는 시간 합계 10초)
            time.sleep(5)
    if data is None or data.empty:
        return rows, list(tickers)

    if not isinstance(data.columns, pd.MultiIndex):
        data.columns = pd.MultiIndex.from_product([data.columns, tickers[:1]])

    close, volume = data["Close"], data["Volume"]
    last_day = close.index[-1]
    present = set(close.columns)

    for t in tickers:
        if t not in present:
            failed.append(t)
            continue
        s = close[t].dropna()
        if len(s) == 0:
            failed.append(t)
            continue
        if len(s) < MIN_HISTORY:
            drop(t, f"6개월치 주가 데이터 부족 (거래일 {len(s)}일 < {MIN_HISTORY}일, 신규 상장 등)")
            continue
        if s.index[-1] < last_day - timedelta(days=5):
            drop(t, f"최근 거래 없음 (마지막 거래일 {s.index[-1]:%Y-%m-%d}, 거래정지/상장폐지 의심)")
            continue

        q1 = _period_return(s, 0, P1)    # 0~1개월
        q2 = _period_return(s, P1, P3)   # 1~3개월
        q3 = _period_return(s, P3, P6)   # 3~6개월
        rs_score = 0.4 * q1 + 0.3 * q2 + 0.3 * q3

        # 이동평균선 (종가 기준 단순이동평균). 데이터가 부족하면 None
        price_now = float(s.iloc[-1])
        ma50 = float(s.tail(MA_SHORT).mean()) if len(s) >= MA_SHORT else None
        ma200 = float(s.tail(MA_LONG).mean()) if len(s) >= MA_LONG else None
        above50 = (price_now > ma50) if ma50 else None
        above200 = (price_now > ma200) if ma200 else None
        # 거래대금 = 종가 x 거래량 (일별), 그 최근 N일 평균
        avg_turnover = (close[t] * volume[t]).dropna().tail(AVG_TURNOVER_DAYS).mean()
        rows.append({
            "Ticker": t,
            "Price": round(float(s.iloc[-1]), 2),
            "Ret_0_1M": q1, "Ret_1_3M": q2, "Ret_3_6M": q3,
            "RS_Score": rs_score,
            "AvgTurnover_20d": 0.0 if pd.isna(avg_turnover) else avg_turnover,
            "MA50": ma50, "MA200": ma200,
            "Above_MA50": above50, "Above_MA200": above200,
            "Dist_MA50": (price_now / ma50 - 1) if ma50 else None,
            "Dist_MA200": (price_now / ma200 - 1) if ma200 else None,
        })
    return rows, failed


def _run_pass(tickers: list[str], batch_size: int, start: str):
    rows, failed = [], []
    t0 = time.time()
    last_shown = 0
    for i in range(0, len(tickers), batch_size):
        r, f = process_batch(tickers[i:i + batch_size], start)
        rows += r
        failed += f
        done = min(i + batch_size, len(tickers))
        if done // 100 > last_shown // 100 or done == len(tickers):  # 100개 단위로만 표시
            print(f"      주가 다운로드 {done:,}/{len(tickers):,}  (실패 {len(failed):,}, {time.time() - t0:.0f}초 경과)")
            last_shown = done
        time.sleep(1)  # Yahoo 차단 방지용 휴식
    return rows, failed


def calculate_returns(tickers: list[str]) -> pd.DataFrame:
    print("[3/5] 주가 다운로드 및 수익률 계산 중...")
    start = (datetime.today() - timedelta(days=420)).strftime("%Y-%m-%d")

    rows, failed = _run_pass(tickers, BATCH_SIZE, start)

    # 다운로드에 실패한 종목은 작은 묶음으로 다시 시도
    for rnd in (1, 2):
        if not failed:
            break
        print(f"      다운로드 실패 {len(failed):,}개 -> 10초 쉬고 재시도 ({rnd}/2)")
        time.sleep(10)
        r, failed = _run_pass(failed, 50, start)
        rows += r

    for t in failed:
        drop(t, "주가 다운로드 실패 (Yahoo 차단/응답 없음 또는 상장폐지). 나중에 다시 실행해 보세요")

    df = pd.DataFrame(rows)
    print(f"      -> 6개월치 데이터가 있는 종목 {len(df):,}개 (다운로드 최종 실패 {len(failed):,}개)")
    return df


# ============================================================
# 3단계: 페니 스탁 / 시가총액 필터링
# ============================================================
def _to_float(x):
    try:
        return float(str(x).replace(",", "").replace("$", "").strip())
    except ValueError:
        return None


def get_screener_data() -> dict:
    """나스닥 공식 스크리너에서 전 종목의 시가총액·현재가를 한 번에 가져옴 (Yahoo 호출 없음)
    반환: {티커: {"cap": 시가총액, "price": 현재가}}"""
    try:
        resp = requests.get(
            NASDAQ_SCREENER_URL,
            headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"},
            timeout=60,
        )
        resp.raise_for_status()
        data = resp.json()["data"]
        rows = data.get("rows") or data.get("table", {}).get("rows") or []
        result = {}
        for r in rows:
            sym = norm(str(r.get("symbol", "")).replace("/", "-")).replace(" ", "")
            cap = _to_float(r.get("marketCap"))
            result[sym] = {
                "cap": cap if cap and cap > 0 else None,
                "price": _to_float(r.get("lastsale")),
                "industry": r.get("industry") or "",
            }
        print(f"      나스닥 스크리너에서 {len(result):,}개 종목 정보 확보")
        return result
    except Exception as e:
        print(f"      (나스닥 스크리너 조회 실패: {e})")
        return {}


def prefilter_and_confirm(df: pd.DataFrame):
    """주가 다운로드 전에 시가총액/주가로 먼저 거르고, 남은 종목 수를 보여준 뒤 진행 여부를 묻는다.
    진행하면 필터링된 DataFrame, 취소하면 None 반환"""
    print("[2/5] 사전 필터링 중 (시가총액 / 주가)...")
    scr = get_screener_data()
    df = df.copy()
    df["MarketCap"] = df["Ticker"].map(lambda t: scr.get(t, {}).get("cap"))
    df["Industry"] = ""
    screen_price = df["Ticker"].map(lambda t: scr.get(t, {}).get("price"))

    total = len(df)
    small = df["MarketCap"].notna() & (df["MarketCap"] < MIN_MARKET_CAP)
    penny = ~small & screen_price.notna() & (screen_price < MIN_PRICE)
    for t, cap in df.loc[small, ["Ticker", "MarketCap"]].itertuples(index=False):
        drop(t, f"시가총액 필터: ${cap:,.0f} < ${MIN_MARKET_CAP:,.0f}")
    for t, pr in zip(df.loc[penny, "Ticker"], screen_price[penny]):
        drop(t, f"주가 필터: 현재가 ${pr:,.2f} < ${MIN_PRICE:,.2f} (페니 스탁)")

    df = df[~small & ~penny].reset_index(drop=True)
    unknown = int(df["MarketCap"].isna().sum())

    if TEST_LIMIT:
        df = df.head(TEST_LIMIT).reset_index(drop=True)

    print("\n" + "=" * 52)
    print(f"  전체 후보 종목          : {total:>6,}개")
    print(f"  시가총액 미달로 제외     : {int(small.sum()):>6,}개  (기준 ${MIN_MARKET_CAP:,.0f} 미만)")
    print(f"  페니 스탁으로 제외       : {int(penny.sum()):>6,}개  (기준 ${MIN_PRICE:,.2f} 미만)")
    print(f"  -> 주가 다운로드 대상     : {len(df):>6,}개")
    if unknown:
        print(f"     (시가총액을 확인 못한 {unknown:,}개 포함, 다운로드 후 다시 확인)")
    if TEST_LIMIT:
        print(f"     (테스트 모드: 앞에서부터 {TEST_LIMIT}개만 사용)")
    print("  * 이후 '20일 평균 거래대금'과 '6개월치 데이터' 조건에서 종목이 더 줄어듭니다.")
    units = len(df) / 200  # 200개당 대략 10~30초
    print(f"  * 예상 소요 시간: 대략 {max(1, int(units * 10) // 60)}~{max(2, int(units * 30) // 60)}분")
    print("  * 나중에 패키지를 삭제하고 싶다면, 이 창을 닫고 명령 프롬프트(cmd)에")
    print("    아래 문구를 입력하세요:")
    print("      pip uninstall -y yfinance")
    print("=" * 52)

    if len(df) == 0:
        print("남은 종목이 없습니다. 설정값(시가총액/주가 기준)을 확인해 주세요.")
        return None
    try:
        ans = input("이대로 주가 다운로드를 시작할까요? (y/n): ").strip().lower()
    except EOFError:
        ans = "n"
    if ans not in ("y", "yes", "ㅛ", "예", "네", "ㅇ"):
        return None
    return df


def get_market_cap(ticker: str):
    """예비용: Yahoo에서 한 종목씩 조회 (차단되면 쉬었다가 재시도)"""
    for attempt in range(3):
        try:
            fi = yf.Ticker(ticker).fast_info
            try:
                return fi["market_cap"]
            except Exception:
                return fi["marketCap"]
        except Exception:
            time.sleep(2 * (attempt + 1))
    return None


def get_info_fields(ticker: str, tries: int = 4) -> tuple[str, float | None, bool]:
    """yfinance 정보에서 (Industry, 공매도 비율(%), 성공여부)를 가져옴.
    성공여부 False = Yahoo가 차단/오류로 제대로 응답하지 않음 (나중에 다시 시도할 대상)
    성공여부 True 인데 값이 비어 있으면 Yahoo에 원래 그 데이터가 없는 종목입니다."""
    for attempt in range(tries):
        try:
            info = yf.Ticker(ticker).info
            # 차단되면 에러 없이 거의 빈 정보가 오는 경우가 있어서, 내용이 너무 적으면 실패로 봅니다
            if not isinstance(info, dict) or len(info) < 8:
                raise ValueError("empty info")
            industry = info.get("industry") or ""
            short_pct = info.get("shortPercentOfFloat")
            if short_pct is None:
                shares_short, float_shares = info.get("sharesShort"), info.get("floatShares")
                if shares_short is not None and float_shares:
                    short_pct = shares_short / float_shares
            short_pct = round(float(short_pct) * 100, 2) if short_pct is not None else None
            return industry, short_pct, True
        except Exception:
            time.sleep(2 ** attempt + random.random())  # 2초, 3초, 5초... 점점 길게 쉬고 재시도
    return "", None, False


def _load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def fill_industry(df: pd.DataFrame) -> pd.DataFrame:
    """최종 통과한 종목의 Industry와 공매도 비율을 yfinance에서 조회해 채움.
    - Industry: 오늘 날짜 폴더의 industry_cache.json 에 저장 (같은 날 다시 실행하면 재사용)
    - 공매도 비율: 오늘 날짜 폴더의 short_cache.json 에 '오늘 날짜'로 저장 (같은 날 다시 실행하면 이어서 진행)
    - Yahoo가 차단해서 실패한 종목은 쉬었다가 최대 3번 다시 조회
    - 그래도 업종을 못 받은 종목은 다른 분류가 섞이지 않도록 빈칸으로 둠"""
    cache_path = ensure_output_dir() / "industry_cache.json"
    short_path = ensure_output_dir() / "short_cache.json"
    cache = _load_json(cache_path)
    short_cache = _load_json(short_path)   # {티커: [날짜, 값]}

    tickers = df["Ticker"].tolist()
    short_map: dict[str, float | None] = {}
    for t in tickers:
        v = short_cache.get(t)
        if v and v[0] == TODAY:
            short_map[t] = v[1]
    todo = [t for t in tickers if t not in short_map or not cache.get(t)]
    print(f"      업종/공매도: 전체 {len(tickers):,}개 중 오늘 이미 받아둔 {len(tickers) - len(todo):,}개는 건너뛰고 {len(todo):,}개 조회")

    def save_caches():
        cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
        short_path.write_text(json.dumps(short_cache, ensure_ascii=False), encoding="utf-8")

    def run(batch: list[str], workers: int) -> list[str]:
        failed = []
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for i, (t, (ind, sp, ok)) in enumerate(zip(batch, ex.map(get_info_fields, batch)), 1):
                if ok:
                    if ind:
                        cache[t] = ind
                    short_map[t] = sp
                    short_cache[t] = [TODAY, sp]
                else:
                    failed.append(t)
                if i % 100 == 0 or i == len(batch):
                    print(f"      업종/공매도 조회 {i:,}/{len(batch):,}  (실패 {len(failed):,})")
                if i % 200 == 0:  # 중간에 멈춰도 지금까지 결과는 남도록 저장
                    save_caches()
        return failed

    try:
        failed = run(todo, INDUSTRY_WORKERS)
        for rnd in (1, 2, 3):
            if not failed:
                break
            print(f"      Yahoo 응답 실패 {len(failed):,}개 -> 10초 쉬고 재시도 ({rnd}/3)")
            time.sleep(10)
            failed = run(failed, max(1, INDUSTRY_WORKERS // 2))
    finally:
        save_caches()

    df["Industry"] = df["Ticker"].map(lambda t: cache.get(t, ""))
    df["ShortPct_Float"] = df["Ticker"].map(short_map)
    missing = int((df["Industry"] == "").sum())
    no_short = int(df["ShortPct_Float"].isna().sum())
    print(f"      -> 업종 확보 {len(df) - missing:,}개 (확인 실패 {missing:,}개)")
    print(f"      -> 공매도 비율 확보 {len(df) - no_short:,}개 (데이터 없음 {no_short:,}개)")
    if failed:
        print(f"      !! Yahoo 차단으로 끝까지 못 받은 종목 {len(failed):,}개 -> 잠시 후 다시 실행하면 이어서 채웁니다")
    return df


def apply_filters(df: pd.DataFrame) -> pd.DataFrame:
    print("[4/5] 최종 필터링 중 (주가 / 거래대금 / 시가총액)...")

    low_price = df["Price"] < MIN_PRICE
    low_turnover = ~low_price & (df["AvgTurnover_20d"] < MIN_AVG_TURNOVER)
    for _, r in df[low_price].iterrows():
        drop(r["Ticker"], f"주가 필터: 현재가 ${r['Price']:,.2f} < ${MIN_PRICE:,.2f} (페니 스탁)")
    for _, r in df[low_turnover].iterrows():
        drop(r["Ticker"], f"거래대금 필터: {AVG_TURNOVER_DAYS}일 평균 거래대금 ${r['AvgTurnover_20d']:,.0f} < ${MIN_AVG_TURNOVER:,.0f}")
    df = df[~low_price & ~low_turnover].copy()
    print(f"      주가/거래대금 필터 후: {len(df):,}개")

    missing = df.index[df["MarketCap"].isna()]
    if len(missing):
        print(f"      시가총액을 못 찾은 종목 {len(missing):,}개 -> Yahoo에서 천천히 조회합니다")
        if len(missing) > 500:
            print("      (종목이 많아 오래 걸립니다. Yahoo 차단 상태면 대부분 실패할 수 있어요)")
        with ThreadPoolExecutor(max_workers=MARKET_CAP_WORKERS) as ex:
            df.loc[missing, "MarketCap"] = list(ex.map(get_market_cap, df.loc[missing, "Ticker"]))

    no_cap = df["MarketCap"].isna()
    small = ~no_cap & (df["MarketCap"] < MIN_MARKET_CAP)
    for t in df.loc[no_cap, "Ticker"]:
        drop(t, "시가총액 정보를 얻지 못함 (스크리너와 Yahoo 모두 실패)")
    for _, r in df[small].iterrows():
        drop(r["Ticker"], f"시가총액 필터: ${r['MarketCap']:,.0f} < ${MIN_MARKET_CAP:,.0f}")
    df = df[~no_cap & ~small].copy()
    print(f"      시가총액 필터 후: {len(df):,}개")
    return df


# ============================================================
# 4단계: 1~99 RS Rating 부여
# ============================================================
def assign_rating(df: pd.DataFrame) -> pd.DataFrame:
    print("      RS Rating(1~99) 계산 중...")
    pct = df["RS_Score"].rank(pct=True)
    df["RS_Rating"] = (pct * 98 + 1).round().astype(int)
    return df.sort_values(["RS_Rating", "RS_Score"], ascending=False)


# ============================================================
# 5단계: CSV 저장
# ============================================================
def to_kmb(x):
    """숫자를 K/M/B/T 형식 문자열로 변환 (예: 1234567 -> 1.23M)"""
    if pd.isna(x):
        return ""
    x = float(x)
    for unit, size in (("T", 1e12), ("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if abs(x) >= size:
            return f"{x / size:.2f}{unit}"
    return f"{x:.0f}"
def trend_label(a50, a200) -> str:
    """50일선/200일선 위치를 한 줄 요약"""
    if pd.isna(a50) or pd.isna(a200):
        return ""
    if a50 and a200:
        return "상승 (50·200 위)"
    if a200 and not a50:
        return "조정 (200 위, 50 아래)"
    if a50 and not a200:
        return "반등시도 (50 위, 200 아래)"
    return "하락 (50·200 아래)"


def yn(v) -> str:
    if pd.isna(v):
        return ""
    return "Above" if v else "Below"


def save_csv(df: pd.DataFrame) -> str:
    df = df.copy()
    df["Trend"] = [trend_label(a, b) for a, b in zip(df["Above_MA50"], df["Above_MA200"])]
    df["Above_MA50"] = df["Above_MA50"].map(yn)
    df["Above_MA200"] = df["Above_MA200"].map(yn)
    out = df[[
        "Ticker", "Name", "Exchange", "Industry", "RS_Rating", "RS_Score",
        "Ret_0_1M", "Ret_1_3M", "Ret_3_6M",
        "Price", "MarketCap", "AvgTurnover_20d", "ShortPct_Float",
        "Above_MA50", "Above_MA200", "Dist_MA50", "Dist_MA200", "Trend",
    ]].copy()
    for c in ["RS_Score", "Ret_0_1M", "Ret_1_3M", "Ret_3_6M", "Dist_MA50", "Dist_MA200"]:
        out[c] = (out[c] * 100).round(2)
    out = out.rename(columns={
        "RS_Score": "RS_Score(%)", "Ret_0_1M": "Ret_0_1M(%)",
        "Ret_1_3M": "Ret_1_3M(%)", "Ret_3_6M": "Ret_3_6M(%)",
        "ShortPct_Float": "ShortPct_Float(%)",
        "Dist_MA50": "Dist_MA50(%)", "Dist_MA200": "Dist_MA200(%)",
        "Above_MA50": "MA50", "Above_MA200": "MA200",
    })
    out["MarketCap"] = out["MarketCap"].map(to_kmb)
    out["AvgTurnover_20d"] = out["AvgTurnover_20d"].map(to_kmb)

    path = ensure_output_dir() / f"RS_Rating_{TODAY}.csv"
    out.to_csv(path, index=False, encoding="utf-8-sig")  # 엑셀에서 안 깨지게
    print(f"[5/5] 저장 완료 -> {path}  (총 {len(out):,}종목)")
    return str(path)


def save_excluded():
    rows = [{"Ticker": t, "Name": NAMES.get(t, ""), "Reason": r} for t, r in sorted(EXCLUDED.items())]
    path = ensure_output_dir() / f"RS_excluded_{TODAY}.csv"
    pd.DataFrame(rows).to_csv(path, index=False, encoding="utf-8-sig")
    print(f"      제외 종목과 사유 저장 -> {path}  ({len(rows):,}개)")


def main():
    if CHECK_YFINANCE_UPDATE:
        check_yfinance_version()
    try:
        tickers_df = get_all_tickers()
    except Exception as e:
        print(f"티커 목록을 가져오지 못했습니다: {e}\n인터넷 연결을 확인하고 다시 실행해 주세요.")
        sys.exit(1)

    tickers_df = prefilter_and_confirm(tickers_df)
    if tickers_df is None:
        print("\n취소했습니다. 주가 다운로드 없이 종료합니다.")
        save_excluded()
        sys.exit(0)

    returns_df = calculate_returns(tickers_df["Ticker"].tolist())
    if returns_df.empty:
        print("주가 데이터를 받지 못했습니다. Yahoo 차단일 수 있으니 잠시 후 다시 시도해 주세요.")
        save_excluded()
        sys.exit(1)

    df = returns_df.merge(tickers_df, on="Ticker", how="left")
    df = apply_filters(df)
    df = fill_industry(df)
    df = assign_rating(df)
    save_csv(df)
    save_excluded()

    print("\n=== RS Rating 상위 10개 ===")
    print(df[["Ticker", "Name", "RS_Rating"]].head(10).to_string(index=False))


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        pass
    except Exception:
        print("\n[오류가 발생했습니다] 아래 내용을 복사해서 알려주세요.\n")
        traceback.print_exc()
    input("\n끝났습니다. 엔터(Enter)를 누르면 창이 닫힙니다...")
