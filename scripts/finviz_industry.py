#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Finviz 산업 랭킹(Performance) 표를 가져와 CSV 파일로 저장합니다.

- 추가 설치가 필요 없습니다. 파이썬 기본 기능만 씁니다.
- Finviz 산업 표 한 페이지만 읽습니다.
- Perf Half가 큰 순서로 다시 정렬하고 No.를 1부터 다시 매깁니다.
- 표를 제대로 못 읽으면 기존 CSV를 덮어쓰지 않고 오류로 끝납니다.

사용법:
    python finviz_industry.py
    python finviz_industry.py --out-dir "C:\\Users\\Kim\\Desktop\\RS RATING"
    python finviz_industry.py --output industry.csv
"""

import argparse
import csv
import http.client
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


# v=140은 Finviz 그룹 화면의 Performance(성과) 표입니다.
# 정렬은 서버 정렬에 기대지 않고 아래에서 Perf Half 기준으로 직접 합니다.
URLS = [
    "https://finviz.com/groups.ashx?g=industry&v=140&o=name",
    "https://finviz.com/groups?g=industry&v=140&o=name",
]

OUTPUT_COLUMNS = [
    "No.",
    "Name",
    "Perf Week",
    "Perf Month",
    "Perf Quart",
    "Perf Half",
    "Perf Year",
    "Perf YTD",
    "Avg Volume",
    "Rel Volume",
    "Change %",
    "Volume",
]

# Finviz 머리글 표기가 조금 바뀌어도 찾을 수 있게 별칭을 둡니다.
HEADER_ALIASES = {
    "no.": "No.",
    "no": "No.",
    "name": "Name",
    "industry": "Name",
    "perf week": "Perf Week",
    "perf month": "Perf Month",
    "perf quart": "Perf Quart",
    "perf quarter": "Perf Quart",
    "perf half": "Perf Half",
    "perf year": "Perf Year",
    "perf ytd": "Perf YTD",
    "avg volume": "Avg Volume",
    "average volume": "Avg Volume",
    "rel volume": "Rel Volume",
    "relative volume": "Rel Volume",
    "change": "Change %",
    "change %": "Change %",
    "volume": "Volume",
}

REQUIRED_COLUMNS = [c for c in OUTPUT_COLUMNS if c != "No."]
MIN_ROWS = 100  # 산업은 보통 140개 안팎입니다. 이보다 적으면 잘못 읽은 것으로 봅니다.


class TableParser(HTMLParser):
    """HTML 안의 모든 표를 행/칸 글자 목록으로 뽑습니다.

    Finviz 페이지는 표 안에 표가 들어 있는 구조라, 표·행·칸을
    쌓아 두는(stack) 방식으로 읽어야 안쪽 표의 머리글 행이
    사라지지 않습니다. (예전 방식은 머리글을 잃어 0개로 읽혔습니다.)
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tables = []
        self._table_stack = []   # 지금 열려 있는 표들
        self._row_stack = []     # (표, 행) 쌍
        self._cell_stack = []    # 지금 열려 있는 칸들 (글자 조각 목록)

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._table_stack.append([])
        elif tag == "tr" and self._table_stack:
            self._row_stack.append((self._table_stack[-1], []))
        elif tag in ("td", "th") and self._row_stack:
            self._cell_stack.append([])
        elif tag == "br" and self._cell_stack:
            self._cell_stack[-1].append(" ")

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell_stack:
            text = " ".join("".join(self._cell_stack.pop()).split())
            if self._row_stack:
                self._row_stack[-1][1].append(text)
        elif tag == "tr" and self._row_stack:
            # 닫히지 않은 칸이 남아 있으면 먼저 정리합니다.
            while self._cell_stack:
                text = " ".join("".join(self._cell_stack.pop()).split())
                self._row_stack[-1][1].append(text)
            table, row = self._row_stack.pop()
            if any(cell for cell in row):
                table.append(row)
        elif tag == "table" and self._table_stack:
            table = self._table_stack.pop()
            if table:
                self.tables.append(table)

    def handle_data(self, data):
        if self._cell_stack:
            self._cell_stack[-1].append(data)

    def close(self):
        super().close()
        # 닫히지 않은 표가 남아 있어도 읽은 만큼은 살립니다.
        while self._table_stack:
            table = self._table_stack.pop()
            if table:
                self.tables.append(table)


def parse_percent(text):
    """'40.42%' 같은 글자를 숫자 40.42로 바꿉니다. 못 바꾸면 None."""
    if text is None:
        return None
    s = str(text).strip().replace(",", "").replace("%", "").strip()
    if s in ("", "-", "—", "–") or s.lower() == "n/a":
        return None
    try:
        return float(s)
    except ValueError:
        return None


def extract_rows(html):
    """HTML에서 산업 성과 표를 찾아 행 목록으로 돌려줍니다."""
    parser = TableParser()
    parser.feed(html)

    for table in parser.tables:
        for header_index, header in enumerate(table):
            column_at = {}
            for index, cell in enumerate(header):
                key = " ".join(str(cell).strip().lower().split())
                name = HEADER_ALIASES.get(key)
                if name and name not in column_at:
                    column_at[name] = index

            if not all(column in column_at for column in REQUIRED_COLUMNS):
                continue

            rows = []
            seen = set()
            # Finviz HTML은 머리글 행이 표 맨 뒤로 밀려 읽힐 수 있어
            # 머리글 앞뒤 행을 모두 자료 행으로 봅니다.
            data_rows = table[:header_index] + table[header_index + 1:]
            for raw in data_rows:
                if len(raw) <= max(column_at.values()):
                    continue
                row = {column: raw[column_at[column]].strip()
                       for column in REQUIRED_COLUMNS}
                name = row["Name"]
                if not name or name.lower() == "name":
                    continue
                if name in seen:
                    continue
                if parse_percent(row["Perf Half"]) is None:
                    continue
                seen.add(name)
                rows.append(row)

            if rows:
                return rows

    return []


def fetch_html(url, timeout):
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://finviz.com/groups.ashx?g=industry",
    }
    # Finviz 로그인 쿠키를 쓸 때만 환경변수로 넣습니다. 코드에 직접 적지 마세요.
    cookie = os.environ.get("FINVIZ_COOKIE", "").strip()
    if cookie:
        headers["Cookie"] = cookie

    request = Request(url, headers=headers)
    with urlopen(request, timeout=timeout) as response:
        charset = response.headers.get_content_charset() or "utf-8"
        try:
            body = response.read()
        except http.client.IncompleteRead as error:
            # 응답이 중간에 끊겨도 표가 다 들어 있으면 그대로 씁니다.
            # 표가 모자라면 호출한 쪽에서 다시 시도합니다.
            body = error.partial or b""
            if not body:
                raise
        return body.decode(charset, errors="replace")


def download_rows(timeout):
    """주소를 순서대로 시도합니다. 막힌 경우(403/429)는 반복해서 두드리지 않습니다."""
    last_error = None

    for url in URLS:
        for attempt in range(3):
            try:
                html = fetch_html(url, timeout)
            except HTTPError as error:
                if error.code in (403, 429):
                    raise RuntimeError(
                        f"Finviz가 접속을 막았습니다 (HTTP {error.code}). "
                        "잠시 뒤에 다시 실행하거나, 브라우저에서 Finviz가 열리는지 먼저 확인해 주세요."
                    ) from error
                last_error = error
                if error.code < 500:
                    break
            except (URLError, TimeoutError, OSError,
                    http.client.HTTPException) as error:
                # 응답이 중간에 끊기는 경우(IncompleteRead 등)도 재시도합니다.
                last_error = error
            else:
                rows = extract_rows(html)
                if len(rows) >= MIN_ROWS:
                    return rows
                last_error = RuntimeError(
                    f"산업 표를 찾았지만 {len(rows)}개만 읽혔습니다."
                )
                if rows:
                    break  # 표는 읽혔는데 개수가 모자란 경우만 다음 주소로 갑니다.
                # 0개면 응답이 끊겼을 수 있으니 같은 주소를 다시 시도합니다.

            if attempt < 2:
                time.sleep(5 * (attempt + 1))

    raise RuntimeError(
        "Finviz 산업 표를 읽지 못했습니다. "
        f"마지막 오류: {last_error}"
    )


def new_york_today():
    """뉴욕 날짜를 돌려줍니다. Windows에서 시간대 자료가 없어도 동작합니다."""
    now_utc = datetime.now(timezone.utc)

    def nth_sunday(year, month, nth):
        first = datetime(year, month, 1, tzinfo=timezone.utc)
        days_until_sunday = (6 - first.weekday()) % 7
        return first + timedelta(days=days_until_sunday + 7 * (nth - 1))

    # 미국 서머타임: 3월 둘째 일요일 07:00 UTC ~ 11월 첫째 일요일 06:00 UTC
    dst_start = nth_sunday(now_utc.year, 3, 2).replace(hour=7)
    dst_end = nth_sunday(now_utc.year, 11, 1).replace(hour=6)
    offset = -4 if dst_start <= now_utc < dst_end else -5
    return (now_utc + timedelta(hours=offset)).date()


def write_csv(rows, output_path):
    """Perf Half 내림차순으로 정렬해 CSV로 저장합니다."""
    rows = sorted(
        rows,
        key=lambda row: parse_percent(row["Perf Half"]),
        reverse=True,
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = output_path.with_suffix(output_path.suffix + ".tmp")
    try:
        # utf-8-sig라서 엑셀에서 열어도 글자가 깨지지 않습니다.
        with temp_path.open("w", newline="", encoding="utf-8-sig") as file:
            writer = csv.DictWriter(file, fieldnames=OUTPUT_COLUMNS)
            writer.writeheader()
            for number, row in enumerate(rows, start=1):
                writer.writerow({"No.": number, **row})
        temp_path.replace(output_path)
    finally:
        if temp_path.exists():
            temp_path.unlink()

    return rows


def maybe_pause(no_pause=False):
    """더블클릭으로 실행했을 때 창이 바로 꺼지지 않게 멈춥니다.

    자동 실행(GitHub Actions 등)이나 입력이 연결되지 않은 환경에서는
    기다리지 않습니다.
    """
    if no_pause:
        return
    if os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"):
        return
    try:
        if not sys.stdin.isatty():
            return
    except Exception:
        return
    try:
        input("\n엔터를 누르면 창이 닫힙니다...")
    except (EOFError, KeyboardInterrupt):
        pass


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Finviz 산업 랭킹 표를 CSV 파일로 저장합니다."
    )
    parser.add_argument(
        "--output",
        help="저장할 CSV 파일 경로 (기본: 스크립트 폴더의 Finviz_Industry_뉴욕날짜.csv)",
    )
    parser.add_argument(
        "--out-dir",
        help="CSV를 저장할 폴더 (파일 이름은 자동으로 정합니다)",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=30,
        help="Finviz 응답을 기다리는 시간(초), 기본 30",
    )
    parser.add_argument(
        "--no-pause",
        action="store_true",
        help="끝난 뒤 엔터 입력을 기다리지 않습니다 (자동 실행용)",
    )
    args = parser.parse_args(argv)

    if args.output:
        output_path = Path(args.output).expanduser()
    else:
        folder = Path(args.out_dir).expanduser() if args.out_dir else Path(__file__).resolve().parent
        output_path = folder / f"Finviz_Industry_{new_york_today().isoformat()}.csv"

    try:
        print("Finviz 산업 표를 가져오는 중입니다...")
        rows = download_rows(args.timeout)
        rows = write_csv(rows, output_path)
    except Exception as error:
        print(f"실패했습니다: {error}", file=sys.stderr)
        print("기존 CSV 파일은 건드리지 않았습니다.", file=sys.stderr)
        maybe_pause(args.no_pause)
        return 1

    print(f"완료했습니다: 산업 {len(rows)}개")
    print(f"저장 위치: {output_path}")
    print(f"1위: {rows[0]['Name']} (Perf Half {rows[0]['Perf Half']})")
    print(f"마지막: {rows[-1]['Name']} (Perf Half {rows[-1]['Perf Half']})")
    maybe_pause(args.no_pause)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
