"""팀장 근태관리부 (Excel 누적 관리)

시트 구성
- 근태기록: 팀장/팀장직대가 신청한 결재 건을 한 줄씩 누적 (문서번호 기준 중복 방지)
- 누적현황: 사람별 x 근태종류별 건수·일수 합계 (매 실행 때 다시 계산)
- 월별현황: 월 x 사람별 건수·일수
"""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

RECORD_SHEET = "근태기록"
SUMMARY_SHEET = "누적현황"
MONTHLY_SHEET = "월별현황"

COLUMNS = [
    "기록키", "승인일시", "처리구분", "문서번호", "기안자", "직급", "부서",
    "근태종류", "기간", "시작일", "종료일", "일수", "제목", "기안일",
]
WIDTHS = [12, 17, 9, 16, 9, 10, 14, 10, 26, 11, 11, 6, 44, 11]

HEADER_FILL = PatternFill("solid", fgColor="DDEBF7")
BOLD = Font(bold=True)

DATE_RE = re.compile(r"(20\d{2})\s*[.\-/년]\s*(\d{1,2})\s*[.\-/월]\s*(\d{1,2})")
DAYS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*일")


def norm(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def is_team_leader(position: str, cfg: dict) -> bool:
    p = norm(position)
    if not p:
        return False
    if any(norm(x) in p for x in cfg.get("exclude_keywords", [])):
        return False
    return any(norm(k) in p for k in cfg.get("position_keywords", []))


def classify(text: str, types: dict) -> str:
    t = norm(text)
    for name, keywords in types.items():
        if any(norm(k) in t for k in keywords):
            return name
    return "기타"


def parse_dates(text: str) -> list[str]:
    out = []
    for y, m, d in DATE_RE.findall(text or ""):
        try:
            out.append(datetime(int(y), int(m), int(d)).strftime("%Y-%m-%d"))
        except ValueError:
            pass
    return out


def parse_days(days_text: str, start: str, end: str, att_type: str) -> float | None:
    m = DAYS_RE.search(days_text or "")
    if m:
        return float(m.group(1))
    if days_text and re.fullmatch(r"\d+(\.\d+)?", days_text.strip()):
        return float(days_text.strip())
    if att_type == "반일연가":
        return 0.5
    if start and end:
        delta = (datetime.fromisoformat(end) - datetime.fromisoformat(start)).days + 1
        if 0 < delta < 60:
            return float(delta)
    return None


def record_key(doc: dict) -> str:
    if doc.get("doc_no"):
        return doc["doc_no"]
    raw = "|".join([doc.get("drafter", ""), doc.get("title", ""), doc.get("draft_date", "")])
    return "H" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]


def build_row(doc: dict, mode: str, types: dict) -> dict:
    att_type = classify(doc.get("title", "") + " " + doc.get("form_name", ""), types)
    period = doc.get("period", "")
    dates = parse_dates(period) or parse_dates(doc.get("title", ""))
    start = dates[0] if dates else ""
    end = dates[-1] if dates else ""
    return {
        "기록키": record_key(doc),
        "승인일시": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "처리구분": mode,   # 승인 / 시범(미승인)
        "문서번호": doc.get("doc_no", ""),
        "기안자": doc.get("drafter", ""),
        "직급": doc.get("position", ""),
        "부서": doc.get("dept", ""),
        "근태종류": att_type,
        "기간": period,
        "시작일": start,
        "종료일": end,
        "일수": parse_days(doc.get("days", ""), start, end, att_type),
        "제목": doc.get("title", ""),
        "기안일": doc.get("draft_date", ""),
    }


class Ledger:
    def __init__(self, path: Path):
        self.path = Path(path)
        if self.path.exists():
            self.wb = load_workbook(self.path)
        else:
            self.wb = Workbook()
            self.wb.active.title = RECORD_SHEET
        if RECORD_SHEET not in self.wb.sheetnames:
            self.wb.create_sheet(RECORD_SHEET, 0)
        ws = self.wb[RECORD_SHEET]
        if ws.max_row == 1 and ws.cell(1, 1).value is None:
            self._write_header(ws, COLUMNS, WIDTHS)
        self.keys = {str(r[0]) for r in ws.iter_rows(min_row=2, max_col=1, values_only=True) if r[0]}

    @staticmethod
    def _write_header(ws, cols, widths=None):
        for i, c in enumerate(cols, 1):
            cell = ws.cell(1, i, c)
            cell.font = BOLD
            cell.fill = HEADER_FILL
            cell.alignment = Alignment(horizontal="center")
            if widths:
                ws.column_dimensions[get_column_letter(i)].width = widths[i - 1]
        ws.freeze_panes = "A2"

    def add(self, row: dict) -> bool:
        """새 건이면 추가하고 True. 이미 있으면 (시범→승인 전환만 갱신) False."""
        ws = self.wb[RECORD_SHEET]
        key = row["기록키"]
        if key in self.keys:
            if row["처리구분"] == "승인":
                for r in ws.iter_rows(min_row=2):
                    if str(r[0].value) == key and r[2].value != "승인":
                        r[1].value, r[2].value = row["승인일시"], "승인"
            return False
        ws.append([row[c] for c in COLUMNS])
        self.keys.add(key)
        return True

    def _records(self) -> list[dict]:
        ws = self.wb[RECORD_SHEET]
        return [dict(zip(COLUMNS, r)) for r in ws.iter_rows(min_row=2, values_only=True) if r[0]]

    def rebuild_summaries(self):
        recs = [r for r in self._records() if r["처리구분"] == "승인"]
        types = sorted({r["근태종류"] for r in recs})

        # 누적현황: 사람별 x 종류별
        if SUMMARY_SHEET in self.wb.sheetnames:
            del self.wb[SUMMARY_SHEET]
        ws = self.wb.create_sheet(SUMMARY_SHEET)
        cnt = defaultdict(lambda: defaultdict(int))
        days = defaultdict(lambda: defaultdict(float))
        info = {}
        for r in recs:
            who = r["기안자"]
            info[who] = (r["직급"], r["부서"])
            cnt[who][r["근태종류"]] += 1
            days[who][r["근태종류"]] += float(r["일수"] or 0)
        header = ["기안자", "직급", "부서"] + [f"{t}(건/일)" for t in types] + ["합계 건수", "합계 일수", "최근 승인"]
        self._write_header(ws, header, [10, 10, 14] + [12] * len(types) + [10, 10, 17])
        for who in sorted(cnt):
            last = max(r["승인일시"] for r in recs if r["기안자"] == who)
            row = [who, *info[who]]
            for t in types:
                c, d = cnt[who][t], days[who][t]
                row.append(f"{c}/{d:g}" if c else "")
            row += [sum(cnt[who].values()), round(sum(days[who].values()), 1), last]
            ws.append(row)
        ws.append([])
        ws.append([f"기준: {datetime.now():%Y-%m-%d %H:%M} / 승인 완료 건만 집계 / 일수는 문서에서 읽거나 기간으로 계산(확인 필요 시 근태기록 시트 수정)"])

        # 월별현황
        if MONTHLY_SHEET in self.wb.sheetnames:
            del self.wb[MONTHLY_SHEET]
        ws = self.wb.create_sheet(MONTHLY_SHEET)
        self._write_header(ws, ["월", "기안자", "근태종류", "건수", "일수"], [9, 10, 10, 7, 7])
        agg = defaultdict(lambda: [0, 0.0])
        for r in recs:
            month = (r["시작일"] or r["승인일시"] or "")[:7]
            a = agg[(month, r["기안자"], r["근태종류"])]
            a[0] += 1
            a[1] += float(r["일수"] or 0)
        for (m, who, t), (c, d) in sorted(agg.items()):
            ws.append([m, who, t, c, round(d, 1)])

    def save(self):
        self.rebuild_summaries()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp.xlsx")
        self.wb.save(tmp)
        tmp.replace(self.path)
