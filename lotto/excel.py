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
from openpyxl.worksheet.datavalidation import DataValidation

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
    return tests, summarize(hit)


PAIRS = [(a, b) for a in range(1, 46) for b in range(a + 1, 46)]


def pair_hits(M):
    i, j = np.array(PAIRS).T - 1
    return M[:, i] * M[:, j]


def research_pairs(d, sims=1000, warm=200):
    """두 번호가 함께 나온 다음 회차에 대한 같은 검정과 백테스트."""
    M = onehot(d); Q = pair_hits(M); T = len(M); h = T // 2; rng = np.random.default_rng(0)

    def lift(M, Q):
        n = Q[:-1].sum(0)[:, None]; p = M[1:].mean(0)
        return (Q[:-1].T @ M[1:] - n * p) / np.sqrt(np.maximum(n, 1) * p * (1 - p)), n[:, 0]

    def st(M, Q):
        z, n = lift(M, Q)
        return [(z ** 2).sum(), z[n >= 10].max(), np.corrcoef(lift(M[:h], Q[:h])[0].ravel(), lift(M[h:], Q[h:])[0].ravel())[0, 1]]
    obs = st(M, Q); sim = []
    for _ in range(sims):
        o = rng.permutation(T); sim.append(st(M[o], Q[o]))
    sim = np.array(sim)
    tests = [(nm, obs[i], sim[:, i].mean(), ((sim[:, i] >= obs[i]).sum() + 1) / (sims + 1), why) for i, (nm, why) in enumerate([
        ("쌍 전이 전체의 쏠림 정도", "990쌍×45번호가 전체적으로 무작위보다 들쭉날쭉한가"),
        ("가장 강한 쌍의 쏠림(z, 10회 이상)", "가장 눈에 띄는 쌍이 우연으로 나올 수준인가"),
        ("전반기·후반기 쏠림의 상관", "과거의 쏠림이 이후에도 반복되는가 (0이면 반복 안 됨)")])]
    names = ["15쌍 합산 최다 번호 6개", "15쌍 합산 최소 번호 6개", "15쌍 쏠림(z) 상위 6개", "15쌍 쏠림(z) 하위 6개", "가장 강한 한 쌍씩만 반영(최대 z)"]
    hit = {k: [] for k in names}; tr = np.zeros((990, 45)); n = np.zeros(990)
    for t in range(1, T):
        f = Q[t-1] == 1
        if t >= warm:
            p = M[:t].mean(0); k = n[f][:, None]
            z = (tr[f] - k * p) / np.sqrt(np.maximum(k, 1) * p * (1 - p)); c = tr[f].sum(0)
            for nm, sc in zip(names, [c, -c, z.sum(0), -z.sum(0), z.max(0)]):
                hit[nm].append(M[t, np.argsort(-(sc + rng.random(45) * 1e-9))[:6]].sum())
        tr[f] += M[t]; n[f] += 1
    return tests, summarize(hit)


def summarize(hit):
    sd = np.sqrt(6 * 6/45 * 39/45 * 39/44); bt = []
    for k, v in hit.items():
        v = np.array(v); m = len(v) // 2
        bt.append((k, len(v), v.mean(), (v.mean() - .8) / (sd / len(v) ** .5), v[:m].mean(), v[m:].mean(), int((v >= 3).sum())))
    return bt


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
    (tests, bt), (pt, pb) = research(d), research_pairs(d); last = d[-1]; wb = Workbook()
    S = wb.active; S.title = "요약"; R = wb.create_sheet("당첨번호"); X = wb.create_sheet("전이표"); P = wb.create_sheet("두번호조회"); PT = wb.create_sheet("두번호집계"); A = wb.create_sheet("분석")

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
    def block(r0, title, tests, bt):
        put(A, r0, 1, f"{title} — 규칙 검정 (회차 순서를 1,000번 섞은 자료와 비교)", bold=True, left=True, box=False)
        for c, h in enumerate(["검정", "실제", "무작위 평균", "p값", "의미"], 1): put(A, r0 + 1, c, h, head=True)
        for r, t in enumerate(tests, r0 + 2):
            for c, v in enumerate(t, 1): put(A, r, c, float(v) if isinstance(v, np.floating) else v, "0.000" if c in (2, 3, 4) else None, left=c in (1, 5), box=c < 5)
        put(A, r0 + 5, 1, "p값이 0.05보다 크면 우연과 구별되지 않는다는 뜻입니다.", left=True, box=False, color="7F7F7F")
        put(A, r0 + 7, 1, f"{title} — 백테스트 (매회 그 시점까지의 집계로만 6개를 골랐을 때 맞힌 개수, 무작위 기대 0.800)", bold=True, left=True, box=False)
        for c, h in enumerate(["전략", "시험 회차 수", "평균 적중", "z값", "전반기 평균", "후반기 평균", "3개 이상 적중 회차"], 1): put(A, r0 + 8, c, h, head=True)
        for r, t in enumerate(bt, r0 + 9):
            for c, v in enumerate(t, 1): put(A, r, c, float(v) if isinstance(v, np.floating) else v, {3: "0.000", 4: "+0.00;-0.00", 5: "0.000", 6: "0.000"}.get(c), left=c == 1)
    block(4, "1. 한 번호의 다음 회차", tests, bt)
    block(20, "2. 두 번호가 함께 나온 다음 회차", pt, pb)
    put(A, 35, 1, "z값이 +2.8을 넘어야(전략 10개 동시 시험 기준) 무작위보다 낫다고 볼 수 있습니다. 음수는 무작위보다 못 맞혔다는 뜻입니다.", left=True, box=False, color="7F7F7F")

    # 두 번호 집계: 990쌍 x 45 (계산값)
    M = onehot(d); Q = pair_hits(M); cnt = (Q[:-1].T @ M[1:]).astype(int); both = Q.sum(0).astype(int); nx = Q[:-1].sum(0).astype(int)
    put(PT, 1, 1, "두 번호가 함께 나온 다음 회차에 각 번호가 나온 횟수 (excel.py 계산값)", bold=True, left=True, box=False, size=12)
    for c, h in enumerate(["키", "번호A", "번호B", "함께 나온 횟수", "다음회차 집계 수", "다음 회차 최다", "그 횟수", "무작위 기대", *range(1, 46)], 1): put(PT, 2, c, h, head=True)
    e = 992
    for k, (a, b) in enumerate(PAIRS):
        r = k + 3; top = [str(i + 1) for i in np.flatnonzero(cnt[k] == cnt[k].max())] if nx[k] else []
        for c, v in enumerate([a * 100 + b, a, b, int(both[k]), int(nx[k]), ", ".join(top), f"=MAX(I{r}:BA{r})", f"=E{r}*6/45", *map(int, cnt[k])], 1):
            put(PT, r, c, v, "0.0" if c == 8 else None)
    PT.conditional_formatting.add(f"I3:BA{e}", ColorScaleRule(start_type="num", start_value=0, start_color="FFFFFF", end_type="max", end_color="F4B183"))
    PT.freeze_panes = "D3"; PT.auto_filter.ref = f"A2:BA{e}"; PT.column_dimensions["A"].hidden = True
    widths(PT, {"D": 15, "E": 16, "F": 20, "G": 9, "H": 12, **{L(c): 4.5 for c in range(9, 54)}})

    # 두 번호 조회: 노란 칸 입력 -> 수식
    N = len(d) + 1; a0, b0 = PAIRS[int(both.argmax())]
    put(P, 1, 1, "두 번호가 함께 나온 다음 회차 조회", bold=True, left=True, box=False, size=14)
    put(P, 2, 1, "노란 칸에 서로 다른 번호 2개(1~45)를 입력하세요. 처음 값은 가장 자주 함께 나온 쌍입니다.", left=True, box=False, color="7F7F7F")
    for c, v in ((1, "번호 A"), (3, "번호 B")): put(P, 3, c, v, bold=True)
    for c, v in ((2, a0), (4, b0)): put(P, 3, c, v, bold=True, color="0000FF", size=12).fill = PatternFill("solid", fgColor="FFFF00")
    dv = DataValidation(type="whole", operator="between", formula1="1", formula2="45", showErrorMessage=True, error="1~45 사이의 번호를 입력하세요"); P.add_data_validation(dv); dv.add("B3"); dv.add("D3")
    put(P, 3, 6, "함께 나온 횟수", bold=True, left=True, box=False); put(P, 3, 9, f"=IF(B3=D3,0,MAX('당첨번호'!$J$1:$J${N}))", bold=True)
    put(R, 1, 10, "조회용 순번", head=True); R.column_dimensions["J"].width = 12
    for r in range(2, N + 1):
        put(R, r, 10, f"=IF(AND(COUNTIF(C{r}:H{r},'두번호조회'!$B$3)>0,COUNTIF(C{r}:H{r},'두번호조회'!$D$3)>0),MAX(J$1:J{r-1})+1,\"\")", color="A6A6A6")
    for c, h in enumerate(["순번", "회차", "추첨일", "다음회차", "1", "2", "3", "4", "5", "6", "보너스", None, "번호", "나온 횟수", "비율", "무작위 기대", "차이", "순위"], 1):
        if h: put(P, 5, c, h, head=True)
    for k in range(1, 61):
        r = k + 5; m = f"MATCH($A{r},'당첨번호'!$J$1:$J${N},0)"
        put(P, r, 1, f'=IF({k}<=$I$3,{k},"")'); put(P, r, 2, f"=IF($A{r}=\"\",\"\",INDEX('당첨번호'!$A$1:$A${N},{m}))")
        put(P, r, 3, f"=IF($A{r}=\"\",\"\",INDEX('당첨번호'!$B$1:$B${N},{m}))", "yyyy-mm-dd"); put(P, r, 4, f'=IF($A{r}="","",B{r}+1)')
        for c in range(5, 12):
            q = L(c - 2); put(P, r, c, f"=IF($A{r}=\"\",\"\",IF($B{r}={last[0]},\"추첨전\",INDEX('당첨번호'!${q}$1:${q}${N},{m}+1)))")
    for k in range(1, 46):
        r = k + 5; put(P, r, 13, k, bold=True); put(P, r, 14, f"=COUNTIF($E$6:$J$65,M{r})")
        put(P, r, 15, f"=IF(COUNT($E$6:$E$65)=0,0,N{r}/COUNT($E$6:$E$65))", "0.0%"); put(P, r, 16, "=COUNT($E$6:$E$65)*6/45", "0.0")
        put(P, r, 17, f"=N{r}-P{r}", "+0.0;-0.0;0.0"); put(P, r, 18, f"=RANK(N{r},$N$6:$N$50)")
    P.conditional_formatting.add("M6:R50", FormulaRule(formula=["AND($R6<=6,$N6>0)"], fill=HOT))
    P.freeze_panes = "A6"; widths(P, {"A": 9, "B": 9, "C": 12, "D": 10, **{L(c): 7 for c in range(5, 12)}, "L": 3, "N": 10, "P": 12})
    assert both.max() <= 60
    widths(A, {"A": 34, "B": 14, "C": 14, "D": 10, "E": 16, "F": 14, "G": 20})
    wb.save(OUT)
    print(f"{OUT}: {START}~{last[0]}회"); [print(" ", *[round(float(v), 3) if isinstance(v, np.floating) else v for v in t[:7]]) for t in tests + bt + pt + pb]


if __name__ == "__main__":
    build(load())
