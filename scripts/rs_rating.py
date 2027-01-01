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
  Trend : 가격·50일선·200일선의 위치와 두 이평선의 기울기(5거래일 전 이평선과 비교)로
          추세를 7단계로 구분합니다. 단계 이름만 입력됩니다.
          '강한 상승' / '상승' / '상승 조정' / '횡보' / '하락 반등' / '하락' / '강한 하락'
  * 200일선이 없으면 50일선 위치와 기울기만으로 판정하고 오른쪽에 (50)을 붙입니다.
    예: '상승 (50)' / '하락 (50)' / '횡보 (50)'. 50일선도 없으면 '-'로 표시됩니다.
  ADR(%) : 최근 20거래일 (고가/저가 - 1)의 평균 x 100 (쿨라매기식 하루 평균 변동폭)

[결과 파일]  (생성되는 파일 전부, 이 파일이 있는 폴더 아래 가격 기준 거래일 폴더에 저장됩니다.
              파일명 날짜와 폴더 날짜가 같은 기준입니다. 예: 금요일 마감 후 주말에 돌리면
              실행한 날이 아니라 금요일 폴더에 저장됩니다)
  예: 2026.12.12/RS_Rating_2026-12-12.csv   : 최종 결과
      2026.12.12/RS_excluded_2026-12-12.csv : 제외된 종목과 '제외 사유' 목록
      2026.12.12/RS_download_failed_2026-12-12.csv
                                            : 주가/업종/공매도/이름을 못 받은 종목 기록
                                              (기록용 파일이며 결과 파일은 그대로 둡니다)
      2026.12.12/industry_cache.json        : 업종 캐시
      2026.12.12/short_cache.json           : 공매도 비율 캐시
      2026.12.12/name_cache.json            : 종목명 캐시 (Yahoo Finance 이름)
  * 거래일 폴더가 없으면 자동으로 만들고, 같은 거래일 기준으로 다시 실행하면
    (주말·휴일에 다시 돌려도) 같은 폴더를 재사용합니다.
  * 거래일이 바뀌면 새 폴더에서 시작하므로, 업종/공매도 캐시도 그 거래일 기준으로
    새로 조회합니다. 가격 캐시는 이전 거래일 폴더 것을 이어받습니다.

[실행 방법]
  python rs_rating.py
"""

from __future__ import annotations

import contextlib
import importlib.metadata
import io
import json
import logging
import os
import random
import re
import subprocess
import sys
import time
import traceback
import warnings
from concurrent.futures import ThreadPoolExecutor, as_completed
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
EXCHANGES_FROM_OTHER = {"N", "A", "P", "Z", "V", "F", "M"}  # NYSE, NYSE American(AMEX), Arca, Cboe 등 전 거래소
BATCH_SIZE = 100                    # 한 번에 내려받을 종목 수 (진행 표시도 이 단위로. 에러가 잦으면 50으로)
MARKET_CAP_WORKERS = 2              # (예비용) Yahoo 시가총액 조회 동시 작업 수
INDUSTRY_WORKERS = 2                # Yahoo 업종/공매도 조회 동시 작업 수 (차단이 계속되면 1로)
CHECK_YFINANCE_UPDATE = os.environ.get("RS_AUTO") != "1"         # 실행할 때 yfinance 최신 버전 확인 (끄려면 False)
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
    r"\bWarrants?\b|\bRights?\b|\bUnits?\b|\bPreferred\b|"
    r"\bNotes?\b|\bDebentures?\b|\bETN\b|Subordinated|"
    # 채권형 증권: 회사채·구조화 증권·우선주 예탁증권 등 (보통주가 아님)
    # 주의: 'Bond Trust'(폐쇄형 펀드)나 'Participation Certificates'(멕시코 주식)는 제외하지 않음
    r"\bBonds\b|\bSTRATS\b|\bCorTS\b|Trust Securities|"
    r"(?<!Participation )Certificates|%|\bPfd\b|(?<!- Closed End )\bFund\b",  # Pfd = 우선주(Preferred) 약어
    re.IGNORECASE,
)

SCRIPT_DIR = Path(__file__).resolve().parent
try:
    from zoneinfo import ZoneInfo
    TODAY = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
except Exception:
    TODAY = datetime.today().strftime("%Y-%m-%d")
# 생성 파일(CSV, 캐시 json) 전부는 스크립트 폴더 아래 가격 기준 거래일
# 폴더(예: 2026.12.12)에 저장합니다. 파일명 날짜와 폴더 날짜를 같은
# 기준으로 맞추기 위해, 폴더는 실행한 날(TODAY)이 아니라 가격 기준
# 거래일(_probe_target_date: SPY 마지막 봉 날짜)로 정합니다.
# 그래서 주말·휴일에 돌려도 마지막 거래일 폴더에 저장되고, 같은 거래일
# 기준으로 다시 돌리면 같은 폴더의 캐시를 재사용합니다.
# RS_OUTPUT_DIR가 있으면(GitHub Actions 워크플로의 임시 폴더) 그 폴더를
# 그대로 씁니다. 워크플로가 결과 파일만 거래일 폴더로 옮겨 갑니다.
_RS_OUTPUT_DIR_ENV = os.environ.get("RS_OUTPUT_DIR")
OUTPUT_DIR = Path(_RS_OUTPUT_DIR_ENV) if _RS_OUTPUT_DIR_ENV else None
_OUTPUT_BASIS_DATE = None  # 폴더 기준 날짜 = 가격 기준 거래일 (YYYY-MM-DD)


def _basis_date_str() -> str:
    """폴더·캐시 날짜 기준인 가격 기준 거래일 (YYYY-MM-DD).
    아직 정해지지 않았으면 실행한 날(TODAY)을 예비값으로 씁니다."""
    if _OUTPUT_BASIS_DATE:
        return _OUTPUT_BASIS_DATE
    # _price_target_date는 아래에서 정의되지만, 이 함수는 모듈을 다 읽은
    # 뒤에만 불리므로 그때는 이미 있습니다.
    target = globals().get("_price_target_date")
    if target is not None:
        return target.strftime("%Y-%m-%d")
    return TODAY


def ensure_output_dir() -> Path:
    """가격 기준 거래일 폴더를 만들고(있으면 그대로 사용) 그 경로를 반환.
    폴더를 처음 정할 때 가격 기준 거래일을 한 번 확인합니다
    (_probe_target_date는 한 번만 조회하고 재사용합니다)."""
    global OUTPUT_DIR, _OUTPUT_BASIS_DATE
    if OUTPUT_DIR is None:
        # _probe_target_date 안에서 이 함수를 다시 부르지만, 그때는
        # _price_target_date가 이미 정해져 있어 바로 돌아옵니다.
        _OUTPUT_BASIS_DATE = _probe_target_date().strftime("%Y-%m-%d")
        OUTPUT_DIR = SCRIPT_DIR / _OUTPUT_BASIS_DATE.replace("-", ".")
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    return OUTPUT_DIR

# 제외 사유 기록용 (종목 -> 사유), 종목 이름표
BASIS_DATE = None  # 가격 기준 날짜(마지막 미국 거래일). save_csv에서 확정
EXCLUDED: dict[str, str] = {}
NAMES: dict[str, str] = {}
ALL_CANDIDATES: set[str] = set()  # 최종 대조용: 후보였는데 결과에도 제외 목록에도 없는 종목 찾기
# 못 받은 종목 기록용 (티커 -> {항목: 사유}). 결과·제외 파일은 바꾸지 않고
# RS_download_failed_날짜.csv 에 따로만 적습니다.
DOWNLOAD_FAILED: dict[str, dict[str, str]] = {}
_DOWNLOAD_FAILED_BASIS = None  # 기록 파일 날짜 (가격 기준 날짜를 못 정했을 때의 예비값)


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
    r"Preference Shares?|Beneficial Interest|Shares?|Stock|Common|Non-?Voting|Voting|"
    r"Unsponsored|Sponsored|New|Registered|REIT|Series [A-Z]|"
    r"Class [A-Z](?:-\d+)?(?: Sub\. Vot\.)?"
    r")\.?\s*$",
    re.IGNORECASE,
)
# "회사명 - Class A Subordinate Voting Shares"처럼 대시 뒤에 붙는 주식 설명
_NAME_DASH_TAIL = re.compile(r"\s+-\s+(.*)$")
_NAME_SHARE_WORD = re.compile(
    r"Shares?|Stock|ADS|ADR|Depositary|Depository", re.IGNORECASE)


def clean_name(name) -> str:
    """종목명 뒤의 주식 종류 표기·안내 문구·중복을 떼어내 회사 이름만 남깁니다.
    예: 'Apple Inc. Common Stock' -> 'Apple Inc.'
        'Alphabet Inc. - Class C Capital Stock' -> 'Alphabet Inc.'
        'Sunstone Hotel Investors, Inc. Sunstone Hotel Investors, Inc.'
            -> 'Sunstone Hotel Investors, Inc.'
    """
    s = re.sub(r"\s+", " ", str(name or "")).strip()
    # 'D/B/A Centerspace'처럼 이름 앞에 붙는 상호 안내 제거
    s = re.sub(r"^(?:D/B/A|DBA)\s+", "", s, flags=re.IGNORECASE).strip()
    # 'Trading under the Legal Name to begin...' 같은 거래 안내 문구 제거
    s = re.sub(r"\s+Trading under\b.*$", "", s,
               flags=re.IGNORECASE).strip()
    # 대시 뒤 주식 설명 제거 (Class 구분도 함께 제거)
    m = _NAME_DASH_TAIL.search(s)
    if m and _NAME_SHARE_WORD.search(m.group(1)):
        s = s[:m.start()].strip()
    elif m and m.group(1).strip().lower() in (
            "real estate investment trust", "business development company"):
        s = s[:m.start()].strip()
    # '... Shares of Beneficial Interest' 통째로 제거
    s = re.sub(r"\s+(?:Common )?Shares? of Beneficial (?:Interest|Ownership)\b.*$",
               "", s, flags=re.IGNORECASE).strip()
    # 'Cmn Shs of BI'(Common Shares of Beneficial Interest 약어) 제거
    s = re.sub(r"\s+Cmn Shs of BI\b.*$", "", s, flags=re.IGNORECASE).strip()
    # 'New York Registry Shares' / 'NY Registry Shares' 제거 (NY까지 함께)
    s = re.sub(r"\s+(?:New York|NY) Registry Shares?\b.*$",
               "", s, flags=re.IGNORECASE).strip()
    # 'American Depositary Shares each representing ...' 설명 제거
    # ('Global Depositary Shares'면 Global까지 함께 제거)
    s = re.sub(r"\s+(?:Unsponsored |Sponsored )?(?:American |Global )?"
               r"(?:Depositary|Depository) (?:Shares?|Receipts?)\b.*$",
               "", s, flags=re.IGNORECASE).strip()
    # '(Sponsored) ADR (representing ...)' / 'Sponsored ADR (국가)' 제거
    s = re.sub(r"\s+(?:Sponosred |Sponsored )?ADR\b.*$",
               "", s, flags=re.IGNORECASE).strip()
    s = re.sub(r"\s+ADS\b.*$", "", s, flags=re.IGNORECASE).strip()
    # 'Class A shares representing ...' / 'Class A Representing ...' 제거
    s = re.sub(r"\s+\bClass [A-Z](?: shares?)? representing\b.*$",
               "", s, flags=re.IGNORECASE).strip()
    # '(each representing ...)' 괄호 설명 제거
    s = re.sub(r"\s*\(each representing.*$", "", s,
               flags=re.IGNORECASE).strip()
    # 'Common Stock Class A' / 'Ordinary Shares Class A' 제거
    s = re.sub(r"\s+\b(?:Common Stock|Ordinary Shares?) Class [A-Z]\b.*$",
               "", s, flags=re.IGNORECASE).strip()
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
        # 'Corp. A' / 'plc A'처럼 법인 표기 뒤에 남은 클래스 문자 제거
        # (Corp. I / Corp. V 같은 로마 숫자 SPAC 이름은 그대로 둠)
        s = re.sub(r"((?:Corp\.|Inc\.|plc|Ltd\.|Company|Corporation))"
                   r"\s+[A-H]$", r"\1", s, flags=re.IGNORECASE).strip()
    # 대시 뒤 'Class A common'처럼 남은 클래스 표기 정리
    s = re.sub(r"\s+-\s+Class [A-Z]\b.*$", "", s,
               flags=re.IGNORECASE).strip()
    # 같은 이름이 두 번 이어진 경우 한 번만 남김
    words = s.split()
    norm_words = [re.sub(r"[^a-z0-9]", "", w.lower()) for w in words]
    if len(words) >= 6:
        for i in range(3, len(words) - 2):
            if norm_words[i:i + 3] == norm_words[0:3]:
                s = " ".join(words[:i]).rstrip(",").strip()
                break
        else:
            # 앞 두 단어가 뒤에서 다시 시작하는 경우도 한 번만 남김
            # (예: 'Eaton Vance Municipal Income Trust EATON VANCE ...')
            if len(words) >= 8 and norm_words[0] not in (
                    "the", "bank", "first", "american", "national", "united"):
                for i in range(4, len(words) - 1):
                    if norm_words[i:i + 2] == norm_words[0:2]:
                        s = " ".join(words[:i]).rstrip(",").strip()
                        break
    # 'International,Inc.' 띄어쓰기와 'Inc..' 중복 마침표 정리
    s = re.sub(r",(?=[A-Za-z])", ", ", s)
    s = re.sub(r"\.\.+$", ".", s)
    return s or str(name or "").strip()


def drop(ticker: str, reason: str):
    EXCLUDED.setdefault(ticker, reason)  # 가장 먼저 걸린 사유를 기록


def record_download_failure(ticker: str, item: str, reason: str):
    """못 받은 항목을 기록 파일용으로 모아 둠 (같은 항목은 먼저 적힌 사유 유지).
    예: 조회 실패로 먼저 적힌 업종을 나중에 '값 없음'으로 덮지 않습니다."""
    DOWNLOAD_FAILED.setdefault(ticker, {}).setdefault(item, reason)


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
    ok = (nas_raw["Test Issue"] == "N") & (nas_raw["ETF"] == "N")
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
    dup = df[df.duplicated("Ticker", keep=False)]
    if len(dup):
        print(f"      (같은 티커가 여러 거래소 목록에 있어 첫 번째만 남김: "
              f"{sorted(set(dup['Ticker']))[:10]})")
    df = df.drop_duplicates("Ticker").reset_index(drop=True)
    ALL_CANDIDATES.update(df["Ticker"])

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


# 주가 캐시: 같은 날 다시 실행하면 다운로드를 건너뜁니다.
# 날짜 폴더의 price_cache_noadj.pkl 에 {티커: (날짜, 종가, 거래량, 고가, 저가) 목록} 저장.
# 고가/저가는 ADR(%) 계산용입니다. 옛 캐시(3개)는 고가/저가가 없어 다시 받습니다.
# rs_rating.py와 industry_perf.py가 같은 파일을 공유합니다.
#
# [가격 기준 날짜]
# Yahoo 일봉은 장 마감 후에도 마지막 날 종가가 비어(null) 오는 경우가 있습니다.
# 그럴 때는 TradingView 스캐너 정규장 종가(close)를 일괄 조회 한 번으로 받아
# 마지막 가격을 교체/채웁니다 (장외 가격은 포함되지 않습니다).
# 재시도나 개별 조회는 하지 않고,
# 못 채운 종목은 이전 날짜 가격 + Price_Date 표시 + 경고로 남습니다.
_price_cache = None
_price_target_date = None      # 가격 기준 날짜 (미국 최근 거래일)
_price_last_bar = None         # SPY 시간봉 마지막 봉 시각 (뉴욕 시간)
_price_target_confirmed = False  # SPY로 기준 날짜를 실제 확인했는지
_price_cache_complete = False  # 캐시가 장 마감 후 일봉으로 저장된 상태인지
_latest_filled = set()         # 스캐너 종가로 교체/채운 종목 (요약 표시용)


def _ny_now():
    """뉴욕 현재 시각 (서머타임 자동 계산, 추가 패키지 불필요)"""
    from datetime import timezone
    utc = datetime.now(timezone.utc).replace(tzinfo=None)

    def nth_sunday(year, month, n):
        d = datetime(year, month, 1)
        # weekday(): 월=0 ... 일=6. 그 달 첫 일요일 날짜 계산
        first_sunday = 1 + (6 - d.weekday()) % 7
        return datetime(year, month, first_sunday + 7 * (n - 1))

    # 서머타임: 3월 둘째 일요일 07:00 UTC ~ 11월 첫째 일요일 06:00 UTC
    dst_start = nth_sunday(utc.year, 3, 2).replace(hour=7)
    dst_end = nth_sunday(utc.year, 11, 1).replace(hour=6)
    offset = -4 if dst_start <= utc < dst_end else -5
    return utc + timedelta(hours=offset)


def _expected_trading_day():
    """달력만으로 추정한 미국 최근 거래일 (휴장일은 모름, SPY 확인 실패 시 예비값)"""
    ny = _ny_now()
    d = ny.date()
    if not (ny.weekday() < 5 and (ny.hour, ny.minute) >= (16, 5)):
        d -= timedelta(days=1)
    while d.weekday() >= 5:  # 토/일이면 금요일로
        d -= timedelta(days=1)
    return pd.Timestamp(d)


def _norm_date(x):
    """날짜/시각 값을 뉴욕 날짜(자정)로 통일"""
    ts = pd.Timestamp(x)
    if ts.tzinfo is not None:
        ts = ts.tz_convert("America/New_York").tz_localize(None)
    return ts.normalize()


def _probe_target_date():
    """SPY 시간봉 마지막 봉 날짜 = 미국 최근 거래일. 한 번만 확인하고 재사용."""
    global _price_target_date, _price_last_bar, _price_cache_complete
    global _price_target_confirmed
    if _price_target_date is not None:
        return _price_target_date
    target = None
    try:
        start = (datetime.today() - timedelta(days=12)).strftime("%Y-%m-%d")
        end = (datetime.today() + timedelta(days=2)).strftime("%Y-%m-%d")
        with quiet():
            data = yf.download("SPY", start=start, end=end, interval="60m",
                               auto_adjust=True, prepost=False,
                               progress=False, threads=False)
        if data is not None and not data.empty:
            close = data["Close"]
            if isinstance(close, pd.DataFrame):
                close = close.iloc[:, 0]
            close = close.dropna()
            if len(close):
                last = pd.Timestamp(close.index[-1])
                if last.tzinfo is not None:
                    last = last.tz_convert("America/New_York").tz_localize(None)
                _price_last_bar = last
                target = last.normalize()
    except Exception:
        target = None
    _price_target_confirmed = target is not None
    if target is None:
        target = _expected_trading_day()
        print(f"      !! 가격 기준 날짜 확인 실패 -> 달력 기준 {target:%Y-%m-%d}로 진행합니다"
              " (날짜 어긋남 방지를 위해 스캐너 종가는 적용하지 않습니다)")
    _price_target_date = target
    # 캐시가 장 마감 후 일봉으로 저장됐는지 메타 파일로 확인
    # (장중에 저장된 캐시는 장 마감 후 다시 실행하면 일봉을 새로 받습니다.
    #  옛 채우기 방식 캐시는 확정으로 인정하지 않습니다)
    try:
        meta_path = ensure_output_dir() / "price_cache_noadj_meta.json"
        if not meta_path.exists():
            prev = _prev_price_cache_dir()
            if prev is not None:
                meta_path = prev / "price_cache_noadj_meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        _price_cache_complete = bool(
            meta.get("complete") and meta.get("official") == 6
            and meta.get("target_date") == target.strftime("%Y-%m-%d"))
    except Exception:
        _price_cache_complete = False
    print(f"      가격 기준 날짜: {target:%Y-%m-%d} (미국 최근 거래일)")
    return target


def _market_closed_for_target() -> bool:
    """기준 날짜 장이 끝났는지 (조기폐장 포함)"""
    target = _probe_target_date()
    ny = _ny_now()
    if target.date() < ny.date():
        return True
    if _price_last_bar is not None and _price_last_bar.normalize() == target:
        if (_price_last_bar.hour, _price_last_bar.minute) >= (16, 0):
            return True
        # 조기폐장: 마지막 봉 이후 65분 넘게 새 봉이 없으면 장이 끝난 것
        if ny >= _price_last_bar + timedelta(minutes=65):
            return True
    return (ny.hour, ny.minute) >= (16, 5)


def _save_price_meta(complete: bool) -> None:
    try:
        (ensure_output_dir() / "price_cache_noadj_meta.json").write_text(
            json.dumps({"target_date": _probe_target_date().strftime("%Y-%m-%d"),
                        "complete": bool(complete), "official": 6,
                        "saved_at": datetime.now().isoformat(timespec="seconds")},
                       ensure_ascii=False),
            encoding="utf-8")
    except Exception:
        pass


def _prev_price_cache_dir():
    """기준 거래일 폴더에 가격 캐시가 없으면 가장 최근 이전 거래일 폴더를 찾음.
    (거래일이 바뀌어 새 폴더에서 시작해도 이전에 받은 가격 캐시를 버리고
     전부 다시 받는 것 방지. 종목별 마지막 날짜 검사가 있어 오래된 값은
     어차피 다시 받음)"""
    if OUTPUT_DIR is None:
        ensure_output_dir()
    try:
        cands = [d for d in OUTPUT_DIR.parent.iterdir()
                 if d.is_dir() and d.name < OUTPUT_DIR.name
                 and len(d.name) == 10 and d.name[4] == "." and d.name[7] == "."
                 and (d / "price_cache_noadj.pkl").exists()]
        return max(cands, key=lambda d: d.name) if cands else None
    except Exception:
        return None


def _load_price_cache() -> dict:
    global _price_cache
    if _price_cache is None:
        import pickle
        path = ensure_output_dir() / "price_cache_noadj.pkl"
        if not path.exists():
            prev = _prev_price_cache_dir()
            if prev is not None:
                path = prev / "price_cache_noadj.pkl"
                print(f"      이전 날짜 폴더({prev.name}) 가격 캐시를 이어받습니다")
        try:
            with open(path, "rb") as f:
                _price_cache = pickle.load(f)
            if not isinstance(_price_cache, dict):
                _price_cache = {}
        except Exception:
            _price_cache = {}
    return _price_cache


def _save_price_cache() -> None:
    import pickle
    path = ensure_output_dir() / "price_cache_noadj.pkl"
    tmp = path.with_suffix(".tmp")
    with open(tmp, "wb") as f:
        pickle.dump(_price_cache, f)
    tmp.replace(path)


_scanner_prices = None         # TradingView 스캐너 {티커: (종가, 거래량, 고가, 저가)} (1회 조회)
_scanner_failed = False


def _fetch_scanner_prices():
    """TradingView 스캐너에서 전 종목 정규장 종가(close)를 한 번에 받음.

    close는 정규장 가격입니다 (장외 가격은 postmarket_close로 따로 옵니다).
    장중에는 15분 지연된 장중 가격, 장 마감 후에는 공식 종가입니다.
    실패하면 None (기존 값 유지).
    """
    global _scanner_prices, _scanner_failed
    if _scanner_prices is not None or _scanner_failed:
        return _scanner_prices
    try:
        resp = requests.post(
            "https://scanner.tradingview.com/america/scan",
            json={
                "symbols": {"query": {"types": ["stock", "dr"],
                                      "exchanges": ["NYSE", "NASDAQ", "AMEX", "CBOE"]},
                            "tickers": []},
                "markets": ["america"],
                "columns": ["name", "close", "volume", "high", "low",
                            "subtype", "type"],
                "sort": {"sortBy": "market_cap_basic", "sortOrder": "desc"},
                "range": [0, 9000],  # CBOE 거래소 포함이라 넉넉히
            },
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=60,
        )
        resp.raise_for_status()
        prices = {}
        for row in resp.json().get("data") or []:
            name, close, volume, high, low, subtype, typ = (
                row.get("d") or [None] * 7)[:7]
            # ADR은 type="dr", subtype=""이라 보통주와 함께 포함 (우선주는 제외)
            if not name or close is None or not (
                    typ == "dr" or subtype == "common"):
                continue
            # TradingView 표기(BRK.B)를 Yahoo 표기(BRK-B)로 맞춤
            prices[str(name).replace(".", "-")] = (
                float(close), float(volume or 0),
                float(high) if high else float("nan"),
                float(low) if low else float("nan"))
        if not prices:
            raise ValueError("스캐너 응답이 비어 있음")
        _scanner_prices = prices
    except Exception as e:
        _scanner_failed = True
        print(f"      !! 경고: TradingView 스캐너 종가 조회 실패 ({str(e)[:60]})"
              " -> 기존 가격을 그대로 씁니다")
    return _scanner_prices


def _apply_scanner_close(tickers, cache, target):
    """마지막 가격을 스캐너 정규장 종가로 교체/채움 (조회 1회, 재시도 없음).

    Yahoo 일봉 마지막 종가가 비어 하루 밀리거나, 시간봉 마지막 값이라
    종가 경매 전 가격인 문제를 막습니다.
    개장 직후 15분은 스캐너도 전일 값이라 아예 적용하지 않습니다
    (오늘 일봉이 이미 있어도 전일 가격으로 덮어쓰지 않기 위해서).
    SPY로 기준 날짜를 확인 못 했을 때도 적용하지 않습니다
    (휴장일이면 전 거래일 가격이 오늘 날짜로 찍힐 수 있어서).
    """
    ny = _ny_now()
    open_window = (target.date() == ny.date()
                   and (9, 30) <= (ny.hour, ny.minute) < (9, 45))
    if open_window or not _price_target_confirmed:
        return
    prices = _fetch_scanner_prices()
    if not prices:
        return
    changed = False
    for t in tickers:
        if t not in cache or t not in prices or not len(cache[t][0]):
            continue
        price, volume, high, low = prices[t]
        index, closes, volumes = cache[t][:3]
        extra = cache[t][3:]  # 고가/저가 목록 (ADR용, 있으면 유지)
        last = _norm_date(index[-1])
        if last == target:
            # 종가뿐 아니라 고가/저가도 스캐너 값으로 채움
            # (비어 있으면 ADR이 마지막 봉을 빼고 계산됨)
            new_extra = []
            hl_changed = False
            for i, e in enumerate(extra):
                v = high if i == 0 else low
                e = list(e)
                if v == v and e and e[-1] != v:  # NaN 아님 + 값 다름/비어 있음
                    e[-1] = v
                    hl_changed = True
                new_extra.append(e)
            if closes[-1] != price or hl_changed:
                closes = list(closes)
                closes[-1] = price
                volumes = list(volumes)
                if volume > 0:
                    volumes[-1] = volume
                cache[t] = (index, closes, volumes) + tuple(new_extra)
                _latest_filled.add(t)
                changed = True
        elif last < target:
            new_day = target
            if getattr(index, "tz", None) is not None:
                new_day = target.tz_localize(index.tz)
            # 새 날짜 고가/저가도 스캐너 값으로 채움 (ADR이 마지막 봉 포함)
            cache[t] = (index.append(pd.DatetimeIndex([new_day])),
                        list(closes) + [price],
                        list(volumes) + [volume]) + tuple(
                            list(e) + [high if i == 0 else low]
                            for i, e in enumerate(extra))
            _latest_filled.add(t)
            changed = True
    if changed:
        _save_price_cache()


def process_batch(tickers: list[str], start: str):
    """(결과 행 목록, 다운로드 실패 종목 목록) 반환"""
    rows, failed = [], []
    cache = _load_price_cache()
    target = _probe_target_date()

    def _cache_last_date(t):
        index = cache[t][0]
        return _norm_date(index[-1]) if len(index) else None

    missing = []
    for t in tickers:
        if t not in cache:
            missing.append(t)
            continue
        last = _cache_last_date(t)
        if len(cache[t]) < 5:
            missing.append(t)  # 옛 캐시에 고가/저가 없음 -> ADR용으로 다시 받음
        elif last is None or last < target:
            missing.append(t)  # 기준 날짜 종가가 캐시에 없음 -> 일봉 새로 받음
        elif last == target and _market_closed_for_target() \
                and not _price_cache_complete:
            missing.append(t)  # 장중 가격일 수 있음 -> 일봉 새로 받음
    data = None
    if missing:
        for attempt in range(3):
            try:
                with quiet():
                    data = yf.download(
                        missing, start=start, auto_adjust=False,  # 배당 미반영
                        progress=False, threads=True, group_by="column",
                    )
                if data is not None and not data.empty:
                    break
            except Exception as e:
                print(f"      (재시도 {attempt + 1}/3) 다운로드 오류: {str(e)[:80]}")
            if attempt < 2:  # 마지막 시도 뒤에는 쉬지 않음 (쉬는 시간 합계 10초)
                time.sleep(5)
        if data is not None and not data.empty:
            if not isinstance(data.columns, pd.MultiIndex):
                data.columns = pd.MultiIndex.from_product([data.columns, missing[:1]])
            dl_close, dl_volume = data["Close"], data["Volume"]
            dl_high, dl_low = data["High"], data["Low"]
            for t in missing:
                if t in dl_close.columns and dl_close[t].notna().any():
                    s = dl_close[t].dropna()
                    cache[t] = (s.index, s.tolist(),
                                dl_volume[t].reindex(s.index).tolist(),
                                dl_high[t].reindex(s.index).tolist(),
                                dl_low[t].reindex(s.index).tolist())
            _save_price_cache()
    _apply_scanner_close(tickers, cache, target)
    if not any(t in cache for t in tickers):
        return rows, list(tickers)

    close = pd.DataFrame({t: pd.Series(cache[t][1], index=cache[t][0])
                          for t in tickers if t in cache})
    volume = pd.DataFrame({t: pd.Series(cache[t][2], index=cache[t][0])
                           for t in tickers if t in cache})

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
        # 기울기: 지금 이평선이 5거래일 전 이평선보다 위에 있으면 위, 아래면 아래
        def _slope(ma, period):
            if not ma or len(s) < period + 5:
                return None
            prev = float(s.iloc[-(period + 5):-5].mean())
            return True if ma > prev else False if ma < prev else None
        ma50_up = _slope(ma50, MA_SHORT)
        ma200_up = _slope(ma200, MA_LONG)
        above50 = (price_now > ma50) if ma50 else None
        above200 = (price_now > ma200) if ma200 else None
        # ADR(%) = 최근 20거래일 (고가/저가 - 1) 평균 x 100
        adr_pct = None
        if len(cache[t]) >= 5:
            highs = pd.Series(cache[t][3], index=cache[t][0], dtype=float)
            lows = pd.Series(cache[t][4], index=cache[t][0], dtype=float)
            daily_range = (highs / lows - 1).replace(
                [float("inf"), float("-inf")], float("nan")).dropna()
            if len(daily_range) >= 20:
                adr_pct = round(float(daily_range.tail(20).mean()) * 100, 2)
        # 거래대금 = 종가 x 거래량 (일별), 그 최근 N일 평균
        avg_turnover = (close[t] * volume[t]).dropna().tail(AVG_TURNOVER_DAYS).mean()
        rows.append({
            "Ticker": t,
            "Price_Date": _norm_date(s.index[-1]).strftime("%Y-%m-%d"),
            "Price": round(float(s.iloc[-1]), 2),
            "Ret_0_1M": q1, "Ret_1_3M": q2, "Ret_3_6M": q3,
            "RS_Score": rs_score,
            "AvgTurnover_20d": 0.0 if pd.isna(avg_turnover) else avg_turnover,
            "ADR_Pct": adr_pct,
            "MA50": ma50, "MA200": ma200,
            "Above_MA50": above50, "Above_MA200": above200,
            "Dist_MA50": (price_now / ma50 - 1) if ma50 else None,
            "Dist_MA200": (price_now / ma200 - 1) if ma200 else None,
            "Trend": trend_label(price_now, ma50, ma200, ma50_up, ma200_up),
        })
    # 안전장치: 결과에도 실패에도 제외 사유에도 없는 종목이 있으면 실패로 넘겨
    # 재시도 후에도 안 되면 제외 목록에 사유가 남게 한다 (조용히 사라짐 방지)
    accounted = {r["Ticker"] for r in rows} | set(failed) | set(EXCLUDED)
    for t in tickers:
        if t not in accounted:
            failed.append(t)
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
        if done < len(tickers):
            time.sleep(1)  # Yahoo 차단 방지용 휴식 (마지막 묶음 뒤에는 쉬지 않음)
    return rows, failed


def calculate_returns(tickers: list[str]) -> pd.DataFrame:
    global _DOWNLOAD_FAILED_BASIS
    print("[3/5] 주가 다운로드 및 수익률 계산 중...")
    target = _probe_target_date()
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
        record_download_failure(
            t, "주가",
            "주가 다운로드 실패 (Yahoo 차단/응답 없음 또는 상장폐지)")

    df = pd.DataFrame(rows)
    # 기록 파일 날짜는 실행한 날이 아니라 가격 기준 날짜로 맞춥니다.
    _DOWNLOAD_FAILED_BASIS = (
        str(df["Price_Date"].max())
        if len(df) and "Price_Date" in df.columns
        else target.strftime("%Y-%m-%d"))
    print(f"      -> 6개월치 데이터가 있는 종목 {len(df):,}개 (다운로드 최종 실패 {len(failed):,}개)")
    # 가격 기준 날짜를 화면에 찍어, 밀린 데이터면 바로 보이게 함
    if len(df) and "Price_Date" in df.columns:
        basis = df["Price_Date"].max()
        print(f"      가격 기준 날짜: {basis} (미국 최근 거래일 {target:%Y-%m-%d})")
        if basis < target.strftime("%Y-%m-%d"):
            print("      !! 경고: 가격 기준 날짜가 최근 거래일보다 오래됐습니다. "
                  "Yahoo 데이터가 늦는 중일 수 있으니 잠시 후 다시 실행해 보세요.")
    if not _market_closed_for_target():
        print("      (미국 장중이라 기준 날짜 가격은 종가가 아닌 장중 가격입니다)")
    elif len(df) and "Price_Date" in df.columns:
        stale = df[df["Price_Date"] < target.strftime("%Y-%m-%d")]
        stale_n = len(stale)
        if stale_n:
            print(f"      !! 경고: {stale_n:,}종목은 {target:%Y-%m-%d} 최근 "
                  "정규장 가격을 받지 못해 이전 날짜 가격이 들어 있습니다. "
                  "결과 파일 Price_Date 열에서 확인 가능합니다.")
            # 결과 파일에는 이전 날짜 가격으로 들어가지만, 최근 가격을
            # 못 받은 사실은 기록 파일에 남깁니다 (거래가 없었을 수도 있음).
            for t, price_date in zip(stale["Ticker"], stale["Price_Date"]):
                record_download_failure(
                    t, "주가",
                    f"최근 거래일({target:%Y-%m-%d}) 가격을 받지 못해 "
                    f"{price_date} 가격이 들어감 (거래가 없었을 수도 있음)")
    if _latest_filled:
        print(f"      ({target:%Y-%m-%d} 마지막 가격을 TradingView 스캐너 "
              f"정규장 종가로 {len(_latest_filled):,}종목 맞췄습니다)")
    _save_price_meta(_market_closed_for_target())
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
    last_err = None
    for attempt in range(2):  # 일시적 차단/시간 초과면 한 번 더
        try:
            resp = requests.get(
                NASDAQ_SCREENER_URL,
                headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"},
                timeout=30,
            )
            resp.raise_for_status()
            break
        except Exception as e:
            last_err = e
            if attempt == 0:
                time.sleep(3)
    else:
        print(f"      (나스닥 스크리너 조회 실패: {last_err})")
        return {}
    try:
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


def get_tv_screener_data() -> dict:
    """TradingView 스캐너에서 전 종목 시가총액·현재가를 한 번에 가져옴.
    나스닥 스크리너가 막히거나 빈값일 때 사전 필터가 통째로 무력해지는 것을 막는 보완용.
    반환: {티커: {"cap": 시가총액, "price": 현재가}}"""
    cols = ["name", "close", "market_cap_basic"]
    payload = {
        "symbols": {"query": {"types": ["stock", "dr", "fund"],
                              "exchanges": ["NYSE", "NASDAQ", "AMEX", "CBOE"]},
                    "tickers": []},
        "markets": ["america"], "columns": cols,
        "sort": {"sortBy": "market_cap_basic", "sortOrder": "desc"},
        "range": [0, 20000],
    }
    last_err = None
    for attempt in range(3):  # 403 등 일시적 차단은 쉬었다가 재시도
        try:
            resp = requests.post(
                "https://scanner.tradingview.com/america/scan",
                json=payload,
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=60,
            )
            resp.raise_for_status()
            break
        except Exception as e:
            last_err = e
            if attempt < 2:
                time.sleep(5 * (attempt + 1))
    else:
        print(f"      (TradingView 스캐너 조회 실패: {last_err})")
        return {}
    try:
        result = {}
        for row in resp.json().get("data") or []:
            d = dict(zip(cols, row.get("d") or []))
            sym = norm(str(d.get("name", "")).replace("/", "-")).replace(" ", "")
            cap = _to_float(d.get("market_cap_basic"))
            if sym:
                result[sym] = {
                    "cap": cap if cap and cap > 0 else None,
                    "price": _to_float(d.get("close")),
                }
        print(f"      TradingView 스캐너에서 {len(result):,}개 종목 정보 확보")
        return result
    except Exception as e:
        print(f"      (TradingView 스캐너 조회 실패: {e})")
        return {}


def _fill_unknown_caps(scr: dict, tickers: list[str]) -> None:
    """전 종목 스크리너에서 시가총액을 못 받은 종목만 골라 다시 조회해 scr에 채움.

    1) TradingView에 티커를 직접 지정해 조회 (거래소 제한 없음.
       CBOE처럼 상장 거래소가 목록에 없어 빠지는 종목을 잡음)
    2) 그래도 없으면 Yahoo에서 한 종목씩 조회 (남은 수가 적을 때만)
    """
    unknown = [t for t in tickers if not scr.get(t, {}).get("cap")]
    if not unknown:
        return
    print(f"      시가총액을 못 받은 {len(unknown):,}개 종목만 골라 다시 조회합니다")
    cols = ["name", "close", "market_cap_basic"]
    # TradingView 표기는 BRK.B, 우리 표기는 BRK-B
    for i in range(0, len(unknown), 200):
        part = unknown[i:i + 200]
        payload = {
            "filter": [{"left": "name", "operation": "in_range",
                        "right": [t.replace("-", ".") for t in part]}],
            "markets": ["america"],
            "symbols": {"query": {"types": ["stock", "dr", "fund"]},
                        "tickers": []},
            "columns": cols, "range": [0, 1000],
        }
        for attempt in range(3):
            try:
                resp = requests.post(
                    "https://scanner.tradingview.com/america/scan",
                    json=payload, headers={"User-Agent": "Mozilla/5.0"},
                    timeout=60)
                resp.raise_for_status()
                for row in resp.json().get("data") or []:
                    d = dict(zip(cols, row.get("d") or []))
                    sym = norm(str(d.get("name", "")).replace("/", "-")).replace(" ", "")
                    cap = _to_float(d.get("market_cap_basic"))
                    if sym and cap and cap > 0:
                        cur = scr.setdefault(sym, {})
                        if not cur.get("cap"):
                            cur["cap"] = cap
                        if not cur.get("price"):
                            cur["price"] = _to_float(d.get("close"))
                break
            except Exception as e:
                if attempt == 2:
                    print(f"      (티커 지정 재조회 실패: {str(e)[:60]})")
                else:
                    time.sleep(5 * (attempt + 1))
    still = [t for t in unknown if not scr.get(t, {}).get("cap")]
    if still and len(still) <= 300:
        # 남은 수가 적을 때만 Yahoo 개별 조회 (많으면 차단 위험이 커서 생략)
        print(f"      그래도 못 받은 {len(still):,}개는 Yahoo에서 한 종목씩 조회합니다")
        with ThreadPoolExecutor(max_workers=MARKET_CAP_WORKERS) as ex:
            for t, cap in zip(still, ex.map(get_market_cap, still)):
                if cap:
                    scr.setdefault(t, {})["cap"] = float(cap)
    elif still:
        print(f"      그래도 못 받은 종목이 {len(still):,}개로 많아 "
              "Yahoo 개별 조회는 생략합니다 (차단 방지)")


def prefilter_and_confirm(df: pd.DataFrame):
    """주가 다운로드 전에 시가총액/주가로 먼저 거르고, 남은 종목 수를 보여준 뒤 진행 여부를 묻는다.
    진행하면 필터링된 DataFrame, 취소하면 None 반환"""
    print("[2/5] 사전 필터링 중 (시가총액 / 주가)...")
    scr = get_screener_data()
    # 나스닥 스크리너가 실패/빈값이면 사전 필터가 전부 통과돼 버리므로
    # TradingView 스캐너 값으로 빈 곳을 채운다.
    tv = get_tv_screener_data()
    for sym, v in tv.items():
        cur = scr.setdefault(sym, {})
        if not cur.get("cap"):
            cur["cap"] = v.get("cap")
        if not cur.get("price"):
            cur["price"] = v.get("price")
    _fill_unknown_caps(scr, df["Ticker"].tolist())
    df = df.copy()
    df["MarketCap"] = df["Ticker"].map(lambda t: scr.get(t, {}).get("cap"))
    cap_cache = _load_cap_cache()
    df["MarketCap"] = [cap if pd.notna(cap) else cap_cache.get(t)
                       for t, cap in zip(df["Ticker"], df["MarketCap"])]
    df["Industry"] = ""
    screen_price = df["Ticker"].map(lambda t: scr.get(t, {}).get("price"))

    total = len(df)
    known = int(df["MarketCap"].notna().sum())
    if total and known / total < 0.5:
        # 두 스크리너 다 실패한 상태. 이대로 받으면 5천 개 넘게 전부 받게 되므로 멈춘다.
        print(f"시가총액을 확인한 종목이 {known:,}/{total:,}개뿐입니다. "
              "스크리너 조회가 막힌 것으로 보여 다운로드를 시작하지 않습니다.")
        return None
    small = df["MarketCap"].notna() & (df["MarketCap"] < MIN_MARKET_CAP)
    penny = ~small & screen_price.notna() & (screen_price < MIN_PRICE)
    # 시가총액을 끝내 확인 못한 종목은 기준(10억 달러 이상)을충족한다고 볼 수 없어 제외.
    # 어차피 뒤 단계에서 시가총액 없으면 제외되던 종목이라 결과는 같고 다운로드만 준다.
    unknown_mask = ~small & ~penny & df["MarketCap"].isna()
    for t, cap in df.loc[small, ["Ticker", "MarketCap"]].itertuples(index=False):
        drop(t, f"시가총액 필터: ${cap:,.0f} < ${MIN_MARKET_CAP:,.0f}")
    for t, pr in zip(df.loc[penny, "Ticker"], screen_price[penny]):
        drop(t, f"주가 필터: 현재가 ${pr:,.2f} < ${MIN_PRICE:,.2f} (페니 스탁)")

    for t in df.loc[unknown_mask, "Ticker"]:
        drop(t, "시가총액 확인 불가로 제외 (사전 필터)")
    df = df[~small & ~penny & ~unknown_mask].reset_index(drop=True)
    unknown = int(unknown_mask.sum())

    if TEST_LIMIT:
        for t in df["Ticker"].iloc[TEST_LIMIT:]:
            drop(t, f"테스트 모드 제한 ({TEST_LIMIT}개까지만 사용)")
        df = df.head(TEST_LIMIT).reset_index(drop=True)

    print("\n" + "=" * 52)
    print(f"  전체 후보 종목          : {total:>6,}개")
    print(f"  시가총액 미달로 제외     : {int(small.sum()):>6,}개  (기준 ${MIN_MARKET_CAP:,.0f} 미만)")
    print(f"  페니 스탁으로 제외       : {int(penny.sum()):>6,}개  (기준 ${MIN_PRICE:,.2f} 미만)")
    print(f"  -> 주가 다운로드 대상     : {len(df):>6,}개")
    print(f"  시가총액 확인 불가로 제외 : {unknown:>6,}개")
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
    if os.environ.get("RS_AUTO") == "1":
        ans = "y"
    else:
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
            if attempt < 2:  # 마지막 시도 뒤에는 쉬지 않음
                time.sleep(2 * (attempt + 1))
    return None


def get_info_fields(ticker: str, tries: int = 2) -> tuple[str, float | None, str, float | None, bool]:
    """yfinance 정보에서 (Industry, 공매도 비율(%), 종목명, 시가총액, 성공여부)를 가져옴.
    종목명·시가총액은 업종/공매도와 같은 응답에서 가져오므로 추가 조회가 없습니다.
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
            # Yahoo 이름에도 'Berkshire Hathaway Inc. New'처럼 꼬리가 붙는 경우가 있어
            # 거래소 이름과 같은 정리(clean_name)를 한 번 거칩니다.
            name = clean_name(info.get("longName") or info.get("shortName") or "")
            cap = info.get("marketCap")
            cap = float(cap) if cap else None
            return industry, short_pct, name, cap, True
        except Exception:
            if attempt < tries - 1:  # 마지막 시도 뒤에는 쉬지 않음
                time.sleep(2)  # 실패하면 2초 쉬고 한 번만 재시도
    return "", None, "", None, False


def _load_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _load_cap_cache() -> dict:
    """날짜 폴더의 cap_cache.json {티커: 시가총액}"""
    try:
        data = json.loads((ensure_output_dir() / "cap_cache.json")
                          .read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_cap_cache(caps: dict) -> None:
    merged = {**_load_cap_cache(),
              **{t: c for t, c in caps.items() if c}}
    (ensure_output_dir() / "cap_cache.json").write_text(
        json.dumps(merged, ensure_ascii=False), encoding="utf-8")


def fill_industry(df: pd.DataFrame) -> pd.DataFrame:
    """최종 통과한 종목의 Industry, 공매도 비율, 종목명을 yfinance에서 조회해 채움.
    - Industry: 기준 거래일 폴더의 industry_cache.json 에 저장 (같은 거래일 기준으로 다시 실행하면 재사용)
    - 공매도 비율: 기준 거래일 폴더의 short_cache.json 에 '기준 거래일'로 저장 (같은 거래일 기준으로 다시 실행하면 이어서 진행)
    - 종목명: 같은 조회 응답의 Yahoo 이름(longName)을 name_cache.json 에 저장.
      Yahoo 이름이 없거나 조회에 실패하면 거래소 이름(꼬리 정리본)을 그대로 씀
    - Yahoo가 차단해서 실패한 종목은 쉬었다가 최대 3번 다시 조회
    - 그래도 업종을 못 받은 종목은 다른 분류가 섞이지 않도록 빈칸으로 둠"""
    cache_path = ensure_output_dir() / "industry_cache.json"
    short_path = ensure_output_dir() / "short_cache.json"
    name_path = ensure_output_dir() / "name_cache.json"
    cache = _load_json(cache_path)
    short_cache = _load_json(short_path)   # {티커: [날짜, 값]}
    name_cache = _load_json(name_path)     # {티커: Yahoo 종목명}

    # 공매도 캐시 날짜도 폴더와 같은 가격 기준 거래일로 맞춥니다.
    # 주말에 다시 돌려도 같은 거래일 폴더의 캐시를 그대로 이어 씁니다.
    basis_date = _basis_date_str()
    tickers = df["Ticker"].tolist()
    short_map: dict[str, float | None] = {}
    for t in tickers:
        v = short_cache.get(t)
        if v and v[0] == basis_date:
            short_map[t] = v[1]
    # 업종이 빈 문자열인 종목은 "조회는 성공했지만 Yahoo에 업종이 없는 종목"이라
    # 캐시에 빈 값으로 남겨 두고 다시 조회하지 않습니다 (industry_perf.py와 동일).
    todo = [t for t in tickers
            if t not in short_map or t not in cache or t not in name_cache]
    print(f"      업종/공매도/종목명: 전체 {len(tickers):,}개 중 이미 받아둔 {len(tickers) - len(todo):,}개는 건너뛰고 {len(todo):,}개 조회")

    def save_caches():
        cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
        short_path.write_text(json.dumps(short_cache, ensure_ascii=False), encoding="utf-8")
        name_path.write_text(json.dumps(name_cache, ensure_ascii=False), encoding="utf-8")

    cap_map: dict[str, float | None] = {}

    def run(batch: list[str], workers: int) -> list[str]:
        # ex.map은 순서대로 결과를 기다려서 앞 종목 하나가 느리면
        # 뒤가 다 끝나도 진행 표시가 멈춥니다. 끝나는 순서대로 받습니다.
        failed = []
        t0 = time.time()
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futures = {ex.submit(get_info_fields, t): t for t in batch}
            for i, fut in enumerate(as_completed(futures), 1):
                t = futures[fut]
                ind, sp, name, cap, ok = fut.result()
                if ok:
                    cache[t] = ind  # 빈 업종도 "확인 완료"로 저장해 재조회 방지
                    short_map[t] = sp
                    short_cache[t] = [basis_date, sp]
                    name_cache[t] = name
                    if cap:
                        cap_map[t] = cap
                else:
                    failed.append(t)
                if i % 100 == 0 or i == len(batch):
                    print(f"      업종/공매도/종목명 조회 {i:,}/{len(batch):,}  "
                          f"(실패 {len(failed):,}, {time.time() - t0:.0f}초 경과)")
                if i % 200 == 0:  # 중간에 멈춰도 지금까지 결과는 남도록 저장
                    save_caches()
        return failed

    try:
        failed = run(todo, INDUSTRY_WORKERS)
        for rnd in (1, 2):
            if not failed:
                break
            print(f"      Yahoo 응답 실패 {len(failed):,}개 -> 10초 쉬고 재시도 ({rnd}/2)")
            time.sleep(10)
            failed = run(failed, max(1, INDUSTRY_WORKERS // 2))
    finally:
        save_caches()

    failed_set = set(failed)

    # 스크리너에서 시가총액을 못 찾았던 종목은 같은 조회 응답의 값으로 채우고,
    # 여기서 시가총액 필터를 마저 적용합니다 (따로 조회하던 2분 대기가 없어짐).
    missing_cap = df["MarketCap"].isna()
    if missing_cap.any():
        df.loc[missing_cap, "MarketCap"] = df.loc[missing_cap, "Ticker"].map(cap_map)
    _save_cap_cache({t: float(c) for t, c in zip(df["Ticker"], df["MarketCap"])
                     if pd.notna(c)})
    no_cap = df["MarketCap"].isna()
    small = ~no_cap & (df["MarketCap"] < MIN_MARKET_CAP)
    for t in df.loc[no_cap, "Ticker"]:
        drop(t, "시가총액 정보를 얻지 못함 (스크리너와 Yahoo 모두 실패)")
    for _, r in df[small].iterrows():
        drop(r["Ticker"], f"시가총액 필터: ${r['MarketCap']:,.0f} < ${MIN_MARKET_CAP:,.0f}")
    # 시가총액 단계에서 빠지는 종목도, Yahoo 조회가 끝까지 실패해
    # 실제로 못 받은 항목은 기록에 남깁니다 (이미 받아둔 항목은 제외).
    for t in df.loc[no_cap | small, "Ticker"]:
        if t not in failed_set:
            continue
        if not cache.get(t):
            record_download_failure(
                t, "업종", "Yahoo 조회 실패 (차단/응답 없음)")
        if short_map.get(t) is None:
            record_download_failure(
                t, "공매도", "Yahoo 조회 실패 (차단/응답 없음)")
        if not name_cache.get(t):
            record_download_failure(
                t, "이름", "Yahoo 조회 실패 (차단/응답 없음)")
    if no_cap.any() or small.any():
        df = df[~no_cap & ~small].copy()
        tickers = df["Ticker"].tolist()
        print(f"      시가총액 필터 후: {len(df):,}개")

    df["Industry"] = df["Ticker"].map(lambda t: cache.get(t, ""))
    df["ShortPct_Float"] = df["Ticker"].map(short_map)
    # Yahoo 이름이 있으면 그걸 쓰고, 없으면 거래소 이름(꼬리 정리본) 유지
    df["Name"] = [name_cache.get(t) or n for t, n in zip(df["Ticker"], df["Name"])]
    # 최종 파일에 빈칸으로 남은 항목을 기록합니다. 조회 자체가 끝까지
    # 실패한 종목과, 조회는 됐지만 Yahoo에 값이 없는 종목을 구분합니다.
    # 이미 받아둔 값이 있어 빈칸이 아닌 항목은 기록하지 않습니다.
    for t, industry, short_pct in zip(
            df["Ticker"], df["Industry"], df["ShortPct_Float"]):
        lookup_failed = t in failed_set
        if industry == "":
            record_download_failure(
                t, "업종",
                "Yahoo 조회 실패 (차단/응답 없음)" if lookup_failed
                else "조회는 됐지만 Yahoo에 업종 값이 없어 빈칸으로 남음")
        if pd.isna(short_pct):
            record_download_failure(
                t, "공매도",
                "Yahoo 조회 실패 (차단/응답 없음)" if lookup_failed
                else "조회는 됐지만 Yahoo에 공매도 값이 없어 빈칸으로 남음")
        if not name_cache.get(t):
            record_download_failure(
                t, "이름",
                "Yahoo 조회 실패 (차단/응답 없음)" if lookup_failed
                else "Yahoo 종목명이 없어 거래소 이름을 사용함")
    missing = int((df["Industry"] == "").sum())
    no_short = int(df["ShortPct_Float"].isna().sum())
    print(f"      -> 업종 확보 {len(df) - missing:,}개 (확인 실패 {missing:,}개)")
    print(f"      -> 공매도 비율 확보 {len(df) - no_short:,}개 (데이터 없음 {no_short:,}개)")
    yahoo_names = sum(1 for t in tickers if name_cache.get(t))
    print(f"      -> Yahoo 종목명 확보 {yahoo_names:,}개 (나머지는 거래소 이름 유지)")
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

    # 시가총액을 아는 종목만 여기서 거르고, 모르는 종목은 업종 조회 때
    # 같은 응답에서 받아와 그때 거릅니다 (따로 조회하면 진행 표시 없이 오래 걸림).
    small = df["MarketCap"].notna() & (df["MarketCap"] < MIN_MARKET_CAP)
    for _, r in df[small].iterrows():
        drop(r["Ticker"], f"시가총액 필터: ${r['MarketCap']:,.0f} < ${MIN_MARKET_CAP:,.0f}")
    df = df[~small].copy()
    unknown = int(df["MarketCap"].isna().sum())
    print(f"      시가총액 필터 후: {len(df):,}개"
          + (f" (시가총액 미확인 {unknown:,}개는 업종 조회 때 확인)" if unknown else ""))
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
def trend_label(price, ma50, ma200, ma50_up, ma200_up) -> str:
    """가격·50일선·200일선 위치와 기울기로 추세를 7단계로 구분 (이름만 반환).

    200일선이 없으면 50일선 위치와 기울기만으로 판정하고 오른쪽에 (50)을 붙입니다.
    200일선 확인이 없으므로 '강한 상승'/'강한 하락'은 주지 않습니다.
    """
    if ma50 is None or pd.isna(ma50):
        return "-"
    if ma200 is None or pd.isna(ma200):
        if price > ma50 and ma50_up:
            return "상승 (50)"
        if price < ma50 and ma50_up is False:
            return "하락 (50)"
        return "횡보 (50)"
    if price > ma50 > ma200 and ma50_up and ma200_up:
        return "강한 상승"
    if price < ma50 < ma200 and ma50_up is False and ma200_up is False:
        return "강한 하락"
    if ma50 > ma200 and ma200 < price < ma50:
        return "상승 조정"
    if ma50 < ma200 and ma50 < price < ma200:
        return "하락 반등"
    if price > ma200 and ma50 > ma200:
        return "상승"
    if price < ma200 and ma50 < ma200:
        return "하락"
    return "횡보"


def yn(v) -> str:
    if pd.isna(v):
        return ""
    return "Above" if v else "Below"


def save_csv(df: pd.DataFrame, preliminary: bool = False) -> str:
    """CSV 저장. preliminary=True면 업종/공매도/종목명 조회 전 가격 단계 중간 저장이고,
    최종 저장 때 같은 파일을 덮어씁니다. 중간에 멈춰도 가격 CSV가 남습니다."""
    df = df.copy()
    if "Industry" not in df.columns:
        df["Industry"] = ""
    if "ShortPct_Float" not in df.columns:
        df["ShortPct_Float"] = None
    if "ADR_Pct" not in df.columns:
        df["ADR_Pct"] = None
    if "Trend" not in df.columns:
        df["Trend"] = "-"
    df["Trend"] = df["Trend"].fillna("-").replace("", "-")
    df["Above_MA50"] = df["Above_MA50"].map(yn)
    df["Above_MA200"] = df["Above_MA200"].map(yn)
    out = df[[
        "Ticker", "Name", "Exchange", "Industry", "RS_Rating", "RS_Score",
        "Ret_0_1M", "Ret_1_3M", "Ret_3_6M",
        "Price", "MarketCap", "AvgTurnover_20d", "ADR_Pct", "ShortPct_Float",
        "Above_MA50", "Above_MA200", "Dist_MA50", "Dist_MA200", "Trend",
        "Price_Date",
    ]].copy()
    for c in ["RS_Score", "Ret_0_1M", "Ret_1_3M", "Ret_3_6M", "Dist_MA50", "Dist_MA200"]:
        out[c] = (out[c] * 100).round(2)
    out = out.rename(columns={
        "RS_Score": "RS_Score(%)", "Ret_0_1M": "Ret_0_1M(%)",
        "Ret_1_3M": "Ret_1_3M(%)", "Ret_3_6M": "Ret_3_6M(%)",
        "ADR_Pct": "ADR(%)", "ShortPct_Float": "ShortPct_Float(%)",
        "Dist_MA50": "Dist_MA50(%)", "Dist_MA200": "Dist_MA200(%)",
        "Above_MA50": "MA50", "Above_MA200": "MA200",
    })
    out["MarketCap"] = out["MarketCap"].map(to_kmb)
    out["AvgTurnover_20d"] = out["AvgTurnover_20d"].map(to_kmb)

    # 파일 날짜는 실행한 날이 아니라 가격 기준 날짜(마지막 미국 거래일).
    # 주말·휴일에 돌려도 마지막 거래일 파일명으로 저장된다.
    global BASIS_DATE
    basis = str(out["Price_Date"].max()) if len(out) else ""
    BASIS_DATE = basis if re.fullmatch(r"\d{4}-\d{2}-\d{2}", basis) else _basis_date_str()
    path = ensure_output_dir() / f"RS_Rating_{BASIS_DATE}.csv"
    tmp = path.with_suffix(".csv.tmp")
    out.to_csv(tmp, index=False, encoding="utf-8-sig")  # 엑셀에서 안 깨지게
    tmp.replace(path)  # 쓰는 도중 멈춰도 기존 파일이 깨지지 않게
    if preliminary:
        print(f"[중간 저장] 가격 데이터 CSV 먼저 저장 -> {path}  (총 {len(out):,}종목, "
              f"가격 기준 날짜 {out['Price_Date'].max()})")
        print("      업종/공매도/종목명을 받아오면 같은 파일을 최종본으로 덮어씁니다.")
    else:
        print(f"[5/5] 최종 저장 완료 -> {path}  (총 {len(out):,}종목, "
              f"가격 기준 날짜 {out['Price_Date'].max()})")
    return str(path)


def save_excluded(final_tickers=None):
    if final_tickers is not None:
        # 최종 대조: 후보였는데 결과에도 제외 목록에도 없는 종목은
        # 사유를 남겨 제외 목록에 넣는다 (조용히 사라진 종목 방지)
        missing = ALL_CANDIDATES - set(final_tickers) - set(EXCLUDED)
        for t in sorted(missing):
            EXCLUDED[t] = "사유 미기록으로 누락됨 (점검 필요)"
        if missing:
            print(f"      !! 후보였는데 결과·제외 목록 어디에도 없던 종목 "
                  f"{len(missing):,}개를 제외 목록에 사유와 함께 넣었습니다: "
                  f"{sorted(missing)[:10]}")
    rows = [{"Ticker": t, "Name": NAMES.get(t, ""), "Reason": r} for t, r in sorted(EXCLUDED.items())]
    path = ensure_output_dir() / f"RS_excluded_{BASIS_DATE or _basis_date_str()}.csv"
    pd.DataFrame(rows).to_csv(path, index=False, encoding="utf-8-sig")
    print(f"      제외 종목과 사유 저장 -> {path}  ({len(rows):,}개)")


def save_download_failures(stage: str = ""):
    """주가/업종/공매도/이름을 못 받은 종목만 따로 기록합니다.
    기록용 파일이라 결과 파일과 제외 파일은 바꾸지 않습니다.
    못 받은 종목이 없으면 머리말만 있는 파일로 덮어써서, 이전 실행의
    기록이 남아 있는 것처럼 보이지 않게 합니다."""
    order = ["주가", "업종", "공매도", "이름"]
    rows = []
    for ticker in sorted(DOWNLOAD_FAILED):
        failed_items = DOWNLOAD_FAILED[ticker]
        items = [i for i in order if i in failed_items]
        items += [i for i in failed_items if i not in order]
        # 사유가 같은 항목은 한 번만 적습니다.
        # 예: 업종/공매도/이름: Yahoo 조회 실패 (차단/응답 없음)
        by_reason: dict[str, list[str]] = {}
        for item in items:
            by_reason.setdefault(failed_items[item], []).append(item)
        reason = "; ".join(
            f"{'/'.join(group)}: {text}" for text, group in by_reason.items())
        rows.append({
            "Ticker": ticker,
            "Name": NAMES.get(ticker, ""),
            "Failed": " / ".join(items),
            "Reason": reason,
        })
    date = BASIS_DATE or _DOWNLOAD_FAILED_BASIS or _basis_date_str()
    path = ensure_output_dir() / f"RS_download_failed_{date}.csv"
    tmp = path.with_suffix(".csv.tmp")
    pd.DataFrame(
        rows, columns=["Ticker", "Name", "Failed", "Reason"]
    ).to_csv(tmp, index=False, encoding="utf-8-sig")  # 엑셀에서 안 깨지게
    tmp.replace(path)  # 쓰는 도중 멈춰도 기존 파일이 깨지지 않게
    label = f" ({stage})" if stage else ""
    if rows:
        print(f"      못 받은 종목 기록 저장{label} -> {path}  ({len(rows):,}개 종목, "
              "기록용이라 결과 파일은 그대로입니다)")
    else:
        print(f"      못 받은 종목이 없어 빈 기록 파일 저장{label} -> {path}")
    return str(path)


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
        save_download_failures()
        save_excluded()
        sys.exit(1)

    df = returns_df.merge(tickers_df, on="Ticker", how="left")
    df = apply_filters(df)
    # 1단계: 가격 데이터만으로 CSV를 먼저 만들어 둡니다.
    # 업종/공매도 칸은 비어 있고 종목명은 거래소 이름이며,
    # 이후 조회가 실패하거나 중간에 멈춰도 이 파일이 남습니다.
    save_csv(assign_rating(df.copy()), preliminary=True)
    # 주가 단계에서 못 받은 종목 기록도 먼저 남겨 둡니다.
    # 업종/공매도/이름 조회가 끝나면 같은 파일을 최종 기록으로 덮어씁니다.
    save_download_failures(stage="주가 단계까지")
    # 2단계: 업종/공매도/종목명을 받아와 최종 CSV로 같은 파일을 덮어씁니다.
    # (시가총액 미확인 종목의 최종 필터도 이 단계에서 적용되므로
    #  RS Rating은 최종 종목 기준으로 다시 계산됩니다.)
    df = fill_industry(df)
    df = assign_rating(df)
    save_csv(df)
    save_download_failures(stage="최종")
    save_excluded(df["Ticker"].tolist())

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
        if os.environ.get("RS_AUTO") == "1":
            sys.exit(1)
    pass
