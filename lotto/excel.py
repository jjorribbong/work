#!/usr/bin/env python3
"""번호별 '다음 회차 당첨번호' 엑셀을 공식 데이터로 새로 만든다.

  python3 excel.py   ->  로또_번호별_다음회차.xlsx

매주 추첨 후 다시 실행하면 262회부터 최신 회차까지 전부 갱신된다(수기 입력은 보존되지 않음).
필요: numpy, openpyxl, LibreOffice(수식 계산값 저장용, 별도 recalc)
"""
import json, os, urllib.request
from datetime import date
import numpy as np
from openpyxl import Workbook
from openpyxl.formatting.rule import ColorScaleRule, FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter as L

START = 262  # 비너스 추첨기 첫 회차(추정)
API = "https://www.dhlottery.co.kr/lt645/selectPstLt645Info.do?srchStrLtEpsd={}&srchEndLtEpsd=9999"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "로또_번호별_다음회차.xlsx")


def load():
    with urllib.request.urlopen(API.format(START), timeout=60) as r:
        rows = json.load(r)["data"]["list"]
    d = sorted((x["ltEpsd"], date(int(x["ltRflYmd"][:4]), int(x["ltRflYmd"][4:6]), int(x["ltRflYmd"][6:])),
                sorted(x[f"tm{i}WnNo"] for i in range(1, 7)), x["bnsWnNo"]) for x in rows)
    assert d and [x[0] for x in d] == list(range(START, START + len(d))), "회차 누락"
    assert all(len(set(x[2])) == 6 and 1 <= x[2][0] and x[2][5] <= 45 for x in d)
    return d


def onehot(d):
    M = np.zeros((len(d), 45))
    for i, x in enumerate(d):
        M[i, np.array(x[2]) - 1] = 1
    return M


def research(d, sims=1000, warm=200):
    """전이표에 쓸모 있는 신호가 있는지: 회차 순서를 섞은 자료와 비교 + 과거시점 백테스트."""
    M = onehot(d); T = len(M); rng = np.random.default_rng(0); h = T // 2

    def lift(M):  # 1이 나온 다음 회차에 각 번호가 평소보다 얼마나 더 나왔나 (z)
        n = M[:-1].sum(0)[:, None]; p = M[1:].mean(0)
        return (M[:-1].T @ M[1:] - n * p) / np.sqrt(n * p * (1 - p))

    def st(M):
        z = lift(M)
        return [(z ** 2).sum(), z.max(), np.corrcoef(lift(M[:h]).ravel(), lift(M[h:]).ravel())[0, 1]]
    obs = st(M); sim = np.array([st(M[rng.permutation(T)]) for _ in range(sims)])
    tests = []
    for i, (nm, why) in enumerate([
            ("전이표 전체의 쏠림 정도", "2,025칸이 전체적으로 무작위보다 들쭉날쭉한가"),
            ("가장 강한 '다음 번호' 쏠림(z)", "가장 눈에 띄는 한 칸이 우연으로 나올 수준인가"),
            ("전반기·후반기 쏠림의 상관", "과거의 쏠림이 이후에도 반복되는가 (0이면 반복 안 됨)")]):
        tests.append((nm, obs[i], sim[:, i].mean(), ((sim[:, i] >= obs[i]).sum() + 1) / (sims + 1), why))

    names = ["다음회차 최다 번호 6개", "다음회차 최소 번호 6개", "평소 대비 쏠림(z) 상위 6개", "평소 대비 쏠림(z) 하위 6개", "최근 200회 전이만 사용"]
    hit = {k: [] for k in names}; tr = np.zeros((45, 45)); rec = np.zeros((45, 45))
    for t in range(1, T):  # t회차 예측에는 t-1회차까지만 사용
        if t >= warm:
            f = M[t-1] == 1; n = M[:t-1].sum(0)[:, None]; p = M[:t].mean(0)
            rate = (tr[f] / n[f]).sum(0)
            z = ((tr - n * p) / np.sqrt(n * p * (1 - p)))[f].sum(0)
            for k, s in zip(names, [rate, -rate, z, -z, rec[f].sum(0)]):
                hit[k].append(M[t, np.argsort(-(s + rng.random(45) * 1e-9))[:6]].sum())
        o = np.outer(M[t-1], M[t]); tr += o; rec += o
        if t > 200: rec -= np.outer(M[t-201], M[t-200])
    sd = np.sqrt(6 * 6/45 * 39/45 * 39/44); bt = []
    for k in names:
        v = np.array(hit[k]); m = len(v) // 2
        bt.append((k, len(v), v.mean(), (v.mean() - .8) / (sd / len(v) ** .5), v[:m].mean(), v[m:].mean(), int((v >= 3).sum())))
    return tests, bt


F = "Arial"
HEAD = PatternFill("solid", fgColor="1F3864"); SUB = PatternFill("solid", fgColor="D9E2F3"); HOT = PatternFill("solid", bgColor="FFD966")
thin = Side(style="thin", color="D9D9D9"); BOX = Border(left=thin, right=thin, top=thin, bottom=thin); MID = Alignment(horizontal="center", vertical="center")


def put(ws, r, c, v, fmt=None, head=False, bold=False, left=False, box=True, color=None, size=10):
    x = ws.cell(r, c, v)
    x.font = Font(name=F, size=size, bold=bold or head, color="FFFFFF" if head else color or "000000")
    x.alignment = Alignment(horizontal="left", vertical="center") if left else MID
    if head: x.fill = HEAD
    if box: x.border = BOX
    if fmt: x.number_format = fmt
    return x


def widths(ws, spec):
    for k, w in spec.items():
        ws.column_dimensions[k].width = w


def build(d):
    tests, bt = research(d); last = d[-1]; wb = Workbook()
    S = wb.active; S.title = "요약"; R = wb.create_sheet("당첨번호"); X = wb.create_sheet("전이표"); A = wb.create_sheet("분석")

    for c, h in enumerate(["회차", "추첨일", *[f"번호{i}" for i in range(1, 7)], "보너스"], 1): put(R, 1, c, h, head=True)
    for r, x in enumerate(d, 2):
        for c, v in enumerate([x[0], x[1], *x[2], x[3]], 1): put(R, r, c, v, "yyyy-mm-dd" if c == 2 else None)
    R.freeze_panes = "A2"; R.auto_filter.ref = f"A1:I{len(d)+1}"; widths(R, {"B": 12})

    for n in range(1, 46):
        ws = wb.create_sheet(str(n)); ws.sheet_properties.tabColor = ["FBC400", "69C8F2", "FF7272", "AAAAAA", "B0D840"][(n - 1) // 10]
        idx = [i for i, x in enumerate(d) if n in x[2]]; end = 4 + len(idx)
        put(ws, 1, 1, f"{n}번이 나온 회차 → 다음 회차 당첨번호", bold=True, left=True, box=False, size=14)
        put(ws, 2, 1, "노란색 = 집계 상위 6위 이내(동률 포함). 보너스 번호는 집계에서 제외", left=True, box=False, color="7F7F7F")
        link = put(ws, 1, 19, "← 요약", box=False, color="0563C1"); link.hyperlink = "#'요약'!A1"
        for c, h in enumerate(["회차", "추첨일", "1", "2", "3", "4", "5", "6", None, "다음회차", "1", "2", "3", "4", "5", "6", "보너스", None,
                               "번호", "나온 횟수", "비율", "무작위 기대", "차이", "순위"], 1):
            if h: put(ws, 4, c, h, head=True)
        for r, i in enumerate(idx, 5):
            x = d[i]
            for c, v in enumerate([x[0], x[1], *x[2]], 1): put(ws, r, c, v, "yyyy-mm-dd" if c == 2 else None)
            if i + 1 < len(d):
                y = d[i+1]
                for c, v in enumerate([y[0], *y[2], y[3]], 10): put(ws, r, c, v)
            else:
                put(ws, r, 10, x[0] + 1)
                for c in range(11, 18): put(ws, r, c, "추첨전", color="A6A6A6")
        for k in range(1, 46):
            r = 4 + k
            put(ws, r, 19, k, bold=True); put(ws, r, 20, f"=COUNTIF($K$5:$P${end},S{r})")
            put(ws, r, 21, f"=T{r}/COUNT($K$5:$K${end})", "0.0%"); put(ws, r, 22, f"=COUNT($K$5:$K${end})*6/45", "0.0")
            put(ws, r, 23, f"=T{r}-V{r}", "+0.0;-0.0;0.0"); put(ws, r, 24, f"=RANK(T{r},$T$5:$T$49)")
        ws.conditional_formatting.add("S5:X49", FormulaRule(formula=["$X5<=6"], fill=HOT))
        ws.freeze_panes = "A5"; widths(ws, {**{L(c): 6 for c in range(3, 17)}, "B": 12, "I": 3, "J": 10, "R": 3, "S": 8, "T": 10, "V": 12})

    put(X, 1, 1, "행 번호가 나온 다음 회차에 열 번호가 나온 횟수 (각 번호 탭과 연결)", bold=True, left=True, box=False, size=12)
    put(X, 2, 1, "행＼열", head=True)
    for k in range(1, 46):
        put(X, 2, k + 1, k, head=True); put(X, k + 2, 1, k, head=True).hyperlink = f"#'{k}'!A1"
        X.cell(k + 2, 1).font = Font(name=F, size=10, bold=True, color="FFFFFF"); X.column_dimensions[L(k + 1)].width = 4.5
        for j in range(1, 46): put(X, k + 2, j + 1, f"='{k}'!$T${j+4}")
    X.conditional_formatting.add("B3:AT47", ColorScaleRule(start_type="min", start_color="5B9BD5", mid_type="percentile", mid_value=50, mid_color="FFFFFF", end_type="max", end_color="F4B183"))
    X.freeze_panes = "B3"

    put(S, 1, 1, "로또 6/45 번호별 다음 회차 집계", bold=True, left=True, box=False, size=16)
    put(S, 2, 1, f"대상: {START}회 ~ {last[0]}회 ({last[1]}) · 출처: 동행복권 공식 당첨 결과", left=True, box=False, color="7F7F7F")
    put(S, 4, 1, "최근 당첨번호", bold=True, left=True, box=False)
    for c, v in enumerate(last[2], 3): put(S, 4, c, v, bold=True).fill = SUB
    put(S, 6, 1, "번호를 누르면 해당 탭으로 이동합니다. '다음 회차 최다'는 동률이면 작은 번호를 표시합니다.", left=True, box=False, color="7F7F7F")
    for c, h in enumerate(["번호", "출현 횟수", "다음회차 집계 수", "다음 회차 최다", "그 횟수", "무작위 기대", "다음 회차 최소", "그 횟수"], 1): put(S, 7, c, h, head=True)
    for n in range(1, 46):
        r, q = n + 7, f"'{n}'!"
        put(S, r, 1, n, color="0563C1", bold=True).hyperlink = f"#'{n}'!A1"
        S.cell(r, 1).font = Font(name=F, size=10, bold=True, underline="single", color="0563C1")
        put(S, r, 2, f"=COUNTIF('당첨번호'!$C$2:$H${len(d)+1},A{r})"); put(S, r, 3, f"=COUNT({q}$K$5:$K$2000)")
        put(S, r, 5, f"=MAX({q}$T$5:$T$49)"); put(S, r, 4, f"=INDEX({q}$S$5:$S$49,MATCH(E{r},{q}$T$5:$T$49,0))")
        put(S, r, 6, f"={q}$V$5", "0.0")
        put(S, r, 8, f"=MIN({q}$T$5:$T$49)"); put(S, r, 7, f"=INDEX({q}$S$5:$S$49,MATCH(H{r},{q}$T$5:$T$49,0))")
    S.freeze_panes = "A8"; widths(S, {L(c): 15 for c in range(1, 9)})

    put(A, 1, 1, "이 집계로 당첨 확률을 높일 수 있는가", bold=True, left=True, box=False, size=14)
    put(A, 2, 1, "이 시트의 값은 excel.py 시뮬레이션 결과(고정값)이며 파일을 갱신할 때 다시 계산됩니다.", left=True, box=False, color="7F7F7F")
    put(A, 4, 1, "1. 전이 규칙 검정 — 회차 순서를 1,000번 섞은 자료와 비교", bold=True, left=True, box=False)
    for c, h in enumerate(["검정", "실제", "무작위 평균", "p값", "의미"], 1): put(A, 5, c, h, head=True)
    for r, t in enumerate(tests, 6):
        for c, v in enumerate(t, 1): put(A, r, c, float(v) if isinstance(v, np.floating) else v, "0.000" if c in (2, 3, 4) else None, left=c in (1, 5))
    put(A, 9, 1, "p값이 0.05보다 크면 우연과 구별되지 않는다는 뜻입니다.", left=True, box=False, color="7F7F7F")
    put(A, 11, 1, "2. 백테스트 — 매회 그 시점까지의 집계로만 6개를 골랐을 때 맞힌 개수 (무작위 기대 0.800)", bold=True, left=True, box=False)
    for c, h in enumerate(["전략", "시험 회차 수", "평균 적중", "z값", "전반기 평균", "후반기 평균", "3개 이상 적중 회차"], 1): put(A, 12, c, h, head=True)
    for r, t in enumerate(bt, 13):
        for c, v in enumerate(t, 1): put(A, r, c, float(v) if isinstance(v, np.floating) else v, {3: "0.000", 4: "+0.00;-0.00", 5: "0.000", 6: "0.000"}.get(c), left=c == 1)
    put(A, 18, 1, "z값이 +2.6을 넘어야(전략 5개 동시 시험 기준) 무작위보다 낫다고 볼 수 있습니다. 음수는 무작위보다 못 맞혔다는 뜻입니다.", left=True, box=False, color="7F7F7F")
    widths(A, {"A": 34, "B": 14, "C": 14, "D": 10, "E": 16, "F": 14, "G": 20})
    wb.save(OUT)
    print(f"{OUT}: {START}~{last[0]}회"); [print(" ", *[round(float(v), 3) if isinstance(v, np.floating) else v for v in t[:7]]) for t in tests + bt]


if __name__ == "__main__":
    build(load())
