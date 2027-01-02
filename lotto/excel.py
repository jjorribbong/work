#!/usr/bin/env python3
"""번호별 '다음 회차 당첨번호' 엑셀을 공식 데이터로 새로 만든다.

  python3 excel.py   ->  로또_번호별_다음회차.xlsx

매주 추첨 후 다시 실행하면 262회부터 최신 회차까지 전부 갱신된다(수기 입력은 보존되지 않음).
필요: numpy, openpyxl, LibreOffice(수식 계산값 저장용, 별도 recalc)
"""
import json, os, urllib.request
from concurrent.futures import ProcessPoolExecutor
from datetime import date
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")  # 프로세스 병렬과 겹쳐 느려지는 것 방지
os.environ.setdefault("OMP_NUM_THREADS", "1")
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


def research(d, lag=1, sims=1000, warm=200):
    """전이표에 쓸모 있는 신호가 있는지: 회차 순서를 섞은 자료와 비교 + 과거시점 백테스트."""
    M = onehot(d); T = len(M); rng = np.random.default_rng(0); h = T // 2

    def lift(M):  # 어떤 번호가 나오고 lag회 뒤에 각 번호가 평소보다 얼마나 더 나왔나 (z)
        n = M[:-lag].sum(0)[:, None]; p = M[lag:].mean(0)
        return (M[:-lag].T @ M[lag:] - n * p) / np.sqrt(n * p * (1 - p))

    def st(M):
        z = lift(M)
        return [(z ** 2).sum(), z.max(), np.corrcoef(lift(M[:h]).ravel(), lift(M[h:]).ravel())[0, 1], (M[:-lag] * M[lag:]).sum(1).mean()]
    obs = st(M); sim = np.array([st(M[rng.permutation(T)]) for _ in range(sims)])
    tests = []
    for i, (nm, why) in enumerate([
            ("전이표 전체의 쏠림 정도", "2,025칸이 전체적으로 무작위보다 들쭉날쭉한가"),
            ("가장 강한 한 칸의 쏠림(z)", "가장 눈에 띄는 한 칸이 우연으로 나올 수준인가"),
            ("전반기·후반기 쏠림의 상관", "과거의 쏠림이 이후에도 반복되는가 (0이면 반복 안 됨)"),
            ("같은 번호가 다시 나온 개수", "나왔던 번호가 평소(0.8개)보다 더 자주 다시 나오는가")]):
        tests.append((nm, obs[i], sim[:, i].mean(), ((sim[:, i] >= obs[i]).sum() + 1) / (sims + 1), why))

    w = "다음회차" if lag == 1 else f"{lag}회 뒤"
    names = [f"{w} 최다 번호 6개", f"{w} 최소 번호 6개", "평소 대비 쏠림(z) 상위 6개", "평소 대비 쏠림(z) 하위 6개", "최근 200회 전이만 사용"]
    hit = {k: [] for k in names}; tr = np.zeros((45, 45)); rec = np.zeros((45, 45))
    for t in range(lag, T):  # t회차 예측에는 t-1회차까지만 사용
        if t >= warm:
            f = M[t-lag] == 1; n = M[:t-lag].sum(0)[:, None]; p = M[:t].mean(0)
            rate = (tr[f] / n[f]).sum(0)
            z = ((tr - n * p) / np.sqrt(n * p * (1 - p)))[f].sum(0)
            for k, s in zip(names, [rate, -rate, z, -z, rec[f].sum(0)]):
                hit[k].append(M[t, np.argsort(-(s + rng.random(45) * 1e-9))[:6]].sum())
        o = np.outer(M[t-lag], M[t]); tr += o; rec += o
        if t - 200 >= lag: rec -= np.outer(M[t-200-lag], M[t-200])
    return tests, summarize(hit)


def research_combo(d, warm=200):
    """1~3회 전 당첨번호의 쏠림을 모두 합산한 백테스트."""
    M = onehot(d); T = len(M); rng = np.random.default_rng(0); tr = np.zeros((4, 45, 45))
    hit = {"1~3회 쏠림(z) 합산 상위 6개": [], "1~3회 쏠림(z) 합산 하위 6개": []}
    for t in range(3, T):
        if t >= warm:
            p = M[:t].mean(0); z = 0
            for g in (1, 2, 3):
                n = M[3-g:t-g].sum(0)[:, None]
                z = z + ((tr[g] - n * p) / np.sqrt(n * p * (1 - p)))[M[t-g] == 1].sum(0)
            for v, sc in zip(hit.values(), (z, -z)):
                v.append(M[t, np.argsort(-(sc + rng.random(45) * 1e-9))[:6]].sum())
        for g in (1, 2, 3): tr[g] += np.outer(M[t-g], M[t])
    return [], summarize(hit)


LAGS = range(4, 101)  # 4회 뒤 ~ 100회 뒤
STRATS = ["최다", "최소", "쏠림 상위", "쏠림 하위", "최근 200회"]


def scan_lags(d, lags, sims=1000, warm=200):
    """간격별 검정 통계(섞은 자료 포함)와 백테스트 평균 적중. 난수 시드가 같아 어느 묶음에서든 섞은 순서가 같다."""
    M = onehot(d); T = len(M); h = T // 2; out = []

    def st(M, g):
        def lift(A):
            n = A[:-g].sum(0)[:, None]; p = A[g:].mean(0); c = A[:-g].T @ A[g:]
            return (c - n * p) / np.sqrt(np.maximum(n, 1) * p * (1 - p)), c
        z, c = lift(M); u, v = lift(M[:h])[0].ravel(), lift(M[h:])[0].ravel(); u = u - u.mean(); v = v - v.mean()
        return (z ** 2).sum(), z.max(), (u @ v) / np.sqrt((u @ u) * (v @ v)), np.trace(c) / (T - g)
    obs = np.array([st(M, g) for g in lags]); rng = np.random.default_rng(0); sim = np.empty((sims, len(lags), 4))
    for k in range(sims):
        W = M[rng.permutation(T)]; sim[k] = [st(W, g) for g in lags]
    for g in lags:
        rng = np.random.default_rng(g); tr = np.zeros((45, 45)); rec = np.zeros((45, 45)); tot = np.zeros(5)
        cum = np.vstack([np.zeros(45), np.cumsum(M, 0)])
        for t in range(g, T):
            f = np.flatnonzero(M[t-g])
            if t >= warm:
                n = np.maximum(cum[t-g][f], 1)[:, None]; p = cum[t] / t; c = tr[f]
                rate = (c / n).sum(0); z = ((c - n * p) / np.sqrt(n * p * (1 - p))).sum(0); tie = rng.random(45) * 1e-9
                S = np.array([rate, -rate, z, -z, rec[f].sum(0)]) + tie
                tot += M[t][np.argsort(-S, axis=1)[:, :6]].sum(1)
            tr[f] += M[t]; rec[f] += M[t]
            if t - 200 >= g: rec[np.flatnonzero(M[t-200-g])] -= M[t-200]
        out.append(tot / (T - warm))
    return obs, sim, np.array(out)


def lag_combo(d, top=100, warm=200):
    """1~100회 전 당첨번호의 쏠림을 모두 합산한 백테스트."""
    M = onehot(d); T = len(M); rng = np.random.default_rng(0); tr = np.zeros((top, 45, 45)); cum = np.vstack([np.zeros(45), np.cumsum(M, 0)])
    hit = {"1~100회 쏠림 합산 상위": [], "1~100회 쏠림 합산 하위": []}
    for t in range(1, T):
        g = np.arange(1, min(t, top) + 1); src = M[t-g]
        if t >= warm:
            p = cum[t] / t; n = np.maximum(cum[t-g], 1)[:, :, None]
            z = np.einsum("gi,gik->k", src, (tr[g-1] - n * p) / np.sqrt(n * p * (1 - p)))
            for v, sc in zip(hit.values(), (z, -z)): v.append(M[t, np.argsort(-(sc + rng.random(45) * 1e-9))[:6]].sum())
        tr[g-1] += src[:, :, None] * M[t]
    return summarize(hit)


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


# 앞으로의 추첨으로만 확인하는 가설 (2027-01-02에 고정, 결과를 보고 바꾸지 말 것)
TRACK = dict(a=22, lag=3, b=25, start=1257, n=80, need=17)

def weekly(d):
    """최근 당첨번호 6개 각각과 합계에 대해 다음 회차 최다/최소/평균 근접 번호. 동률은 모두 포함."""
    M = onehot(d); nums = d[-1][2]; C = (M[:-1].T @ M[1:]).astype(int); n = M[:-1].sum(0).astype(int); out = []
    for name, c, k, top in [(f"{a}번", C[a-1], n[a-1], 3) for a in nums] + [("6개 합계", sum(C[a-1] for a in nums), sum(n[a-1] for a in nums), 6)]:
        avg = k * 6 / 45; gap = np.abs(c - avg); o = np.sort(c)
        pick = lambda mask, key: [(int(i) + 1, int(c[i])) for i in sorted(np.flatnonzero(mask), key=key)]
        near = gap <= (np.sort(gap)[top - 1] if name == "6개 합계" else gap.min()) + 1e-9
        out.append((name, int(k), float(avg), pick(c >= o[-top], lambda i: (-c[i], i)), pick(c <= o[top - 1], lambda i: (c[i], i)), pick(near, lambda i: (gap[i], i))))
    return out


def show(v):
    return ", ".join(f"{a}({b}회)" for a, b in v)


# '35회뒤' 전략도 같은 방식으로 추적 (2027-01-02에 고정)
TRACK35 = dict(lag=35, start=1257, n=300, need=263)


def pick35(d, rnd):
    """rnd회차용 번호: 35회 전 당첨번호들의 35회 뒤에 평소보다 덜 나온 6개. rnd 이전 회차만 사용."""
    M = onehot([x for x in d if START <= x[0] < rnd]); g = TRACK35["lag"]; t = len(M)
    assert t == rnd - START, "회차 누락"
    f = M[t-g] == 1; n = M[:t-g].sum(0)[f][:, None]; p = M.mean(0)
    z = ((M[:t-g].T @ M[g:])[f] - n * p) / np.sqrt(n * p * (1 - p))
    return tuple(sorted(int(i) + 1 for i in np.argsort(z.sum(0), kind="stable")[:6]))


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
    with ProcessPoolExecutor(min(4, os.cpu_count() or 1)) as ex:
        res = [f.result() for f in [ex.submit(research, d, 1), ex.submit(research_pairs, d), ex.submit(research, d, 2), ex.submit(research, d, 3), ex.submit(research_combo, d)]]
        lags = list(LAGS); parts = [f.result() for f in [ex.submit(scan_lags, d, lags[i::4]) for i in range(4)]]; combo = ex.submit(lag_combo, d).result()
    order = np.argsort(sum((lags[i::4] for i in range(4)), []))
    lo, ls, lb = (np.concatenate([p[i] for p in parts], axis=ax)[(slice(None),) * ax + (order,)] for i, ax in ((0, 0), (1, 1), (2, 0)))
    last = d[-1]; wb = Workbook()
    S = wb.active; S.title = "요약"; W = wb.create_sheet("이번주참고"); R = wb.create_sheet("당첨번호"); X = wb.create_sheet("전이표"); G = wb.create_sheet("뒤회차조회"); X2 = wb.create_sheet("2회뒤"); X3 = wb.create_sheet("3회뒤"); LS = wb.create_sheet("간격별분석"); P = wb.create_sheet("두번호조회"); PT = wb.create_sheet("두번호집계"); A = wb.create_sheet("분석"); K = wb.create_sheet("추적")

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
    r0 = 4
    for title, (tests, bt) in zip(["1. 한 번호의 다음 회차", "2. 두 번호가 함께 나온 다음 회차", "3. 한 번호의 2회 뒤", "4. 한 번호의 3회 뒤", "5. 1~3회 뒤 합산"], res):
        if tests:
            put(A, r0, 1, f"{title} — 규칙 검정 (회차 순서를 1,000번 섞은 자료와 비교)", bold=True, left=True, box=False)
            for c, h in enumerate(["검정", "실제", "무작위 평균", "p값", "의미"], 1): put(A, r0 + 1, c, h, head=True)
            for r, t in enumerate(tests, r0 + 2):
                for c, v in enumerate(t, 1): put(A, r, c, float(v) if isinstance(v, np.floating) else v, "0.000" if c in (2, 3, 4) else None, left=c in (1, 5), box=c < 5)
            r0 += 3 + len(tests)
        put(A, r0, 1, f"{title} — 백테스트 (매회 그 시점까지의 집계로만 6개를 골랐을 때 맞힌 개수, 무작위 기대 0.800)", bold=True, left=True, box=False)
        for c, h in enumerate(["전략", "시험 회차 수", "평균 적중", "z값", "전반기 평균", "후반기 평균", "3개 이상 적중 회차"], 1): put(A, r0 + 1, c, h, head=True)
        for r, t in enumerate(bt, r0 + 2):
            for c, v in enumerate(t, 1): put(A, r, c, float(v) if isinstance(v, np.floating) else v, {3: "0.000", 4: "+0.00;-0.00", 5: "0.000", 6: "0.000"}.get(c), left=c == 1)
        r0 += 4 + len(bt)
    put(A, 3, 1, "읽는 법: p값이 0.05보다 크면 우연과 구별되지 않습니다. z값은 +3.1을 넘어야(전략 22개 동시 시험 기준) 무작위보다 낫다고 볼 수 있고, 음수는 무작위보다 못 맞혔다는 뜻입니다.", left=True, box=False, color="C00000")

    # 이번 주 참고
    put(W, 1, 1, f"{last[0]}회 당첨번호가 나온 다음 회차에는 무엇이 나왔나 ({last[0]+1}회 참고용)", bold=True, left=True, box=False, size=14)
    put(W, 2, 1, f"{START}회 이후 집계. 개별 번호는 상위·하위 3위, 합계는 6위까지이며 동률은 모두 표시합니다. 과거 기록일 뿐 당첨 확률을 높인다는 근거는 없습니다.", left=True, box=False, color="C00000")
    for c, h in enumerate(["당첨번호", "집계 회차 수", "평균 횟수", "가장 많이 나온 번호", "가장 적게 나온 번호", "평균에 가까운 번호"], 1): put(W, 4, c, h, head=True)
    wk = weekly(d)
    for r, (nm, k, avg, hi, low, near) in enumerate(wk, 5):
        for c, v in enumerate([nm, k, avg, show(hi), show(low), show(near)], 1):
            x = put(W, r, c, v, "0.0" if c == 3 else None, bold=c == 1 or r == 11, left=c > 3)
            x.alignment = Alignment(wrap_text=True, vertical="center", horizontal="left" if c > 3 else "center")
            if r == 11: x.fill = SUB
        W.row_dimensions[r].height = 15 * max(1, -(-max(len(show(v)) for v in (hi, low, near)) // 40)) + 6
    put(W, 13, 1, "번호별 횟수 (각 번호 탭과 연결)", bold=True, left=True, box=False)
    for c, h in enumerate(["나온 번호", *[f"{a}번 다음" for a in last[2]], "6개 합계", "합계 평균과 차이"], 1): put(W, 14, c, h, head=True)
    for k in range(1, 46):
        r = 14 + k; put(W, r, 1, k, bold=True)
        for c, a in enumerate(last[2], 2): put(W, r, c, f"='{a}'!$T${k+4}")
        put(W, r, 8, f"=SUM(B{r}:G{r})", bold=True); put(W, r, 9, f"=H{r}-SUM($H$15:$H$59)/45", "+0.0;-0.0;0.0")
    W.conditional_formatting.add("H15:H59", ColorScaleRule(start_type="min", start_color="5B9BD5", mid_type="percentile", mid_value=50, mid_color="FFFFFF", end_type="max", end_color="F4B183"))
    widths(W, {"A": 12, "B": 13, "C": 12, "D": 44, "E": 44, "F": 44, "G": 12, "H": 12, "I": 18})
    print(f"  [이번주참고] {last[0]}회 {last[2]} 기준")
    for nm, k, avg, hi, low, near in wk: print(f"   {nm} | {k}회 | 평균 {avg:.1f} | 많이: {show(hi)} | 적게: {show(low)} | 평균근접: {show(near)}")

    # 가설 추적
    a, g, b, s0, n0, need = (TRACK[k] for k in ("a", "lag", "b", "start", "n", "need")); by = {x[0]: x for x in d}
    put(K, 1, 1, f"가설 추적: {a}번이 나오면 {g}회 뒤에 {b}번이 더 자주 나오는가", bold=True, left=True, box=False, size=14)
    put(K, 2, 1, f"{s0}회 이후 {a}번이 나온 경우만 기록합니다. 과거 자료에서 찾은 가설이므로 과거 결과는 증거로 세지 않습니다.", left=True, box=False, color="7F7F7F")
    put(K, 3, 1, f"판정 기준(2027-01-02 고정): 결과가 나온 {n0}건이 쌓였을 때 {need}건 이상 적중하면 우연이 아닐 가능성을 인정하고, 미만이면 폐기합니다. 그 전에는 판정하지 않습니다.", left=True, box=False, color="C00000")
    ev = [x for x in d if x[0] >= s0 and a in x[2]]; kz = max(12, 11 + len(ev))
    for r, (h, v, f) in enumerate([("결과가 나온 건수", f'=COUNTIF(D12:D{kz},"적중")+COUNTIF(D12:D{kz},"미적중")', "0"), ("적중 건수", f'=COUNTIF(D12:D{kz},"적중")', "0"),
                                   ("적중률", "=IF(B5=0,0,B6/B5)", "0.0%"), ("무작위 기대 건수", "=B5*6/45", "0.0"),
                                   ("판정", f'=IF(B5<{n0},"진행 중 ("&B5&"/{n0}건)","{n0}건 도달: 첫 {n0}건으로 판정")', None)], 5):
        put(K, r, 1, h, bold=True, left=True); put(K, r, 2, v, f)
    for c, h in enumerate([f"{a}번이 나온 회차", "추첨일", f"확인할 회차({g}회 뒤)", "결과", "확인 회차 당첨번호"], 1): put(K, 11, c, h, head=True)
    for r, x in enumerate(ev, 12):
        y = by.get(x[0] + g)
        for c, v in enumerate([x[0], x[1], x[0] + g, "추첨전" if not y else "적중" if b in y[2] else "미적중", ", ".join(map(str, y[2])) if y else ""], 1):
            put(K, r, c, v, "yyyy-mm-dd" if c == 2 else None)
    if not ev: put(K, 12, 1, f"아직 없음 ({last[0]}회 기준)", color="7F7F7F")
    # 35회뒤 전략 추적 (G열부터)
    g, s0, n0, need = (TRACK35[k] for k in ("lag", "start", "n", "need")); q0 = 12; rr = list(range(s0, last[0] + 2)); q1 = q0 + len(rr) - 1
    put(K, 1, 7, "[35회뒤] 매주 1게임 추적", bold=True, left=True, box=False, size=14)
    put(K, 2, 7, f"{g}회 전 당첨번호가 나온 {g}회 뒤에 평소보다 덜 나온 번호 6개. 그 회차 전까지의 자료만 사용합니다.", left=True, box=False, color="7F7F7F")
    put(K, 3, 7, f"판정 기준(2027-01-02 고정): {n0}회 동안 맞힌 개수 합계가 {need}개 이상이면 우연이 아닐 가능성을 인정하고, 미만이면 폐기합니다. 그 전에는 판정하지 않습니다.", left=True, box=False, color="C00000")
    for r, (h, v, f) in enumerate([("결과가 나온 회차 수", f"=COUNT(L{q0}:L{q1})", "0"), ("맞힌 개수 합계", f"=SUM(L{q0}:L{q1})", "0"), ("평균 적중", "=IF(I5=0,0,I6/I5)", "0.000"),
                                   ("무작위 기대 합계", "=I5*0.8", "0.0"), ("판정", f'=IF(I5<{n0},"진행 중 ("&I5&"/{n0}회)","{n0}회 도달: 첫 {n0}회로 판정")', None)], 5):
        put(K, r, 7, h, bold=True, left=True); K.merge_cells(start_row=r, end_row=r, start_column=7, end_column=8); put(K, r, 9, v, f)
    for c, h in enumerate(["태그", "회차", "추첨일", "고른 번호", "당첨번호", "맞힌 개수", "결과"], 7): put(K, 11, c, h, head=True)
    for r, n in enumerate(rr, q0):
        pk = pick35(d, n); y = by.get(n); m = len(set(pk) & set(y[2])) if y else None
        rank = "추첨전" if not y else {6: "1등", 5: "2등" if y[3] in pk else "3등", 4: "4등", 3: "5등"}.get(m, "낙첨")
        for c, v in enumerate(["35회뒤", n, y[1] if y else "", ", ".join(map(str, pk)), ", ".join(map(str, y[2])) if y else "", m, rank], 7):
            put(K, r, c, v, "yyyy-mm-dd" if c == 9 else None)
    for a1 in ("A2:E2", "A3:E3", "G2:M2", "G3:M3"):
        K.merge_cells(a1); K[a1[:2]].alignment = Alignment(wrap_text=True, vertical="center")
    K.row_dimensions[2].height = 30; K.row_dimensions[3].height = 45; K.freeze_panes = "A12"
    widths(K, {"A": 22, "B": 22, "C": 22, "D": 12, "E": 26, "F": 3, "G": 10, "H": 12, "I": 20, "J": 24, "K": 24, "L": 12, "M": 10})

    # 2회 뒤, 3회 뒤 집계표 (계산값)
    M = onehot(d)
    for ws, g in ((X2, 2), (X3, 3)):
        cn = (M[:-g].T @ M[g:]).astype(int)
        put(ws, 1, 1, f"행 번호가 나온 {g}회 뒤에 열 번호가 나온 횟수 (excel.py 계산값)", bold=True, left=True, box=False, size=12)
        put(ws, 2, 1, "행＼열", head=True)
        for k in range(1, 46):
            put(ws, 2, k + 1, k, head=True); put(ws, k + 2, 1, k, head=True); ws.column_dimensions[L(k + 1)].width = 4.5
            for q in range(1, 46): put(ws, k + 2, q + 1, int(cn[k-1, q-1]))
        ws.conditional_formatting.add("B3:AT47", ColorScaleRule(start_type="min", start_color="5B9BD5", mid_type="percentile", mid_value=50, mid_color="FFFFFF", end_type="max", end_color="F4B183"))
        ws.freeze_panes = "B3"

    # 4~100회 뒤 전체 검정
    nb = len(d) - 200; lz = (lb - .8) / (np.sqrt(6 * 6/45 * 39/45 * 39/44) / nb ** .5)
    lp = ((ls >= lo).sum(0) + 1) / (len(ls) + 1); sd = ls.std(0); so, ss = (lo - ls.mean(0)) / sd, (ls - ls.mean(0)) / sd
    fam = [((ss[:, :, i].max(1) >= so[:, i].max()).sum() + 1) / (len(ls) + 1) for i in range(4)]
    put(LS, 1, 1, f"몇 회 뒤든 규칙이 있는가: {lags[0]}~{lags[-1]}회 뒤 전체 검정", bold=True, left=True, box=False, size=14)
    put(LS, 2, 1, "excel.py 계산값. 특정 번호의 목록은 '뒤회차조회' 탭에서 간격을 입력해 볼 수 있습니다.", left=True, box=False, color="7F7F7F")
    for c, h in enumerate(["검정", "가장 튄 간격", "그 간격의 p값", "p<0.05인 간격 수", "우연히 나올 수", "전체 보정 p값"], 1): put(LS, 4, c, h, head=True)
    kinds = ["전체 쏠림 정도", "가장 강한 한 칸", "전반기·후반기 반복", "같은 번호 재출현"]
    for i, k in enumerate(kinds):
        for c, (v, f) in enumerate([(k, None), (f"{lags[int(so[:, i].argmax())]}회 뒤", None), (float(lp[so[:, i].argmax(), i]), "0.000"), (int((lp[:, i] < .05).sum()), None), (len(lags) * .05, "0.0"), (float(fam[i]), "0.000")], 1): put(LS, 5 + i, c, v, f, left=c == 1)
    put(LS, 9, 1, "전체 보정 p값: 97개 간격 중 가장 튄 것도 우연으로 나올 만한지 봅니다. 0.05보다 크면 우연과 구별되지 않습니다.", left=True, box=False, color="C00000")
    gi, si = np.unravel_index(lz.argmax(), lz.shape)
    put(LS, 11, 1, f"백테스트 {lz.size}개 중 최고: {lags[gi]}회 뒤 '{STRATS[si]}' 평균 {lb[gi, si]:.3f}개 (z={lz[gi, si]:+.2f}). 무작위보다 낫다고 보려면 z가 +3.9를 넘어야 합니다.", left=True, box=False, color="C00000")
    for i, t in enumerate(combo): put(LS, 12 + i, 1, f"{t[0]} 6개: 평균 {t[2]:.3f}개 (z={t[3]:+.2f})", left=True, box=False)
    put(LS, 14, 1, "후속 확인(2027-01-02, 1256회 기준 고정 기록): '35회 뒤 쏠림 하위' z=+4.03. 섞은 자료 92개 중 2개에서도 이만한 최고치가 나옴(약 3%). 1~261회에 적용하면 평균 0.819개로 확인되지 않음.", left=True, box=False, color="7F7F7F")
    for c, h in enumerate(["간격", *[f"{k} p값" for k in kinds], *[f"{k} 6개" for k in STRATS]], 1): put(LS, 15, c, h, head=True)
    for i, g in enumerate(lags):
        put(LS, 16 + i, 1, f"{g}회 뒤", bold=True)
        for c in range(4): put(LS, 16 + i, 2 + c, float(lp[i, c]), "0.000")
        for c in range(5): put(LS, 16 + i, 6 + c, float(lb[i, c]), "0.000")
    e = 15 + len(lags)
    LS.conditional_formatting.add(f"B16:E{e}", FormulaRule(formula=["B16<0.05"], fill=HOT))
    LS.conditional_formatting.add(f"F16:J{e}", ColorScaleRule(start_type="num", start_value=.68, start_color="5B9BD5", mid_type="num", mid_value=.8, mid_color="FFFFFF", end_type="num", end_value=.92, end_color="F4B183"))
    LS.freeze_panes = "B16"; widths(LS, {L(c): 19 for c in range(1, 11)})
    print("  간격검정", [(k, lags[int(so[:, i].argmax())], round(float(lp[so[:, i].argmax(), i]), 3), int((lp[:, i] < .05).sum()), round(float(fam[i]), 3)) for i, k in enumerate(kinds)])
    print("  백테스트 상위", [(lags[i // 5], STRATS[i % 5], round(float(lb.ravel()[i]), 3), round(float(lz.ravel()[i]), 2)) for i in np.argsort(-lz.ravel())[:4]], "평균", round(float(lb.mean()), 4), "z>1.96:", int((lz > 1.96).sum()), "z<-1.96:", int((lz < -1.96).sum()), "/", lz.size)

    # 뒤회차 조회: 번호와 간격 입력 -> 수식
    N = len(d) + 1; rows = int(M.sum(0).max()) + 30
    put(G, 1, 1, "번호가 나온 뒤 N회차 당첨번호 조회", bold=True, left=True, box=False, size=14)
    put(G, 2, 1, "노란 칸에 번호(1~45)와 몇 회 뒤를 볼지(1~100)를 입력하세요.", left=True, box=False, color="7F7F7F")
    for c, v in ((1, "번호"), (3, "몇 회 뒤")): put(G, 3, c, v, bold=True)
    for c, v in ((2, last[2][0]), (4, 2)): put(G, 3, c, v, bold=True, color="0000FF", size=12).fill = PatternFill("solid", fgColor="FFFF00")
    for cell, hi in (("B3", "45"), ("D3", "100")):
        v = DataValidation(type="whole", operator="between", formula1="1", formula2=hi, showErrorMessage=True, error=f"1~{hi} 사이의 숫자를 입력하세요"); G.add_data_validation(v); v.add(cell)
    put(G, 3, 6, "번호가 나온 횟수", bold=True, left=True, box=False); put(G, 3, 9, f"=MAX('당첨번호'!$K$1:$K${N})", bold=True)
    put(R, 1, 11, "뒤회차 순번", head=True); R.column_dimensions["K"].width = 12
    for r in range(2, N + 1): put(R, r, 11, f"=IF(COUNTIF(C{r}:H{r},'뒤회차조회'!$B$3)>0,MAX(K$1:K{r-1})+1,\"\")", color="A6A6A6")
    for c, h in enumerate(["순번", "회차", "추첨일", "대상 회차", "1", "2", "3", "4", "5", "6", "보너스", None, "번호", "나온 횟수", "비율", "무작위 기대", "차이", "순위"], 1):
        if h: put(G, 5, c, h, head=True)
    z1 = rows + 5
    for k in range(1, rows + 1):
        r = k + 5; m = f"MATCH($A{r},'당첨번호'!$K$1:$K${N},0)"
        put(G, r, 1, f'=IF({k}<=$I$3,{k},"")'); put(G, r, 2, f"=IF($A{r}=\"\",\"\",INDEX('당첨번호'!$A$1:$A${N},{m}))")
        put(G, r, 3, f"=IF($A{r}=\"\",\"\",INDEX('당첨번호'!$B$1:$B${N},{m}))", "yyyy-mm-dd"); put(G, r, 4, f'=IF($A{r}="","",B{r}+$D$3)')
        for c in range(5, 12):
            q = L(c - 2); put(G, r, c, f"=IF($A{r}=\"\",\"\",IF($D{r}>{last[0]},\"추첨전\",INDEX('당첨번호'!${q}$1:${q}${N},$D{r}-{START - 2})))")
    for k in range(1, 46):
        r = k + 5; put(G, r, 13, k, bold=True); put(G, r, 14, f"=COUNTIF($E$6:$J${z1},M{r})")
        put(G, r, 15, f"=IF(COUNT($E$6:$E${z1})=0,0,N{r}/COUNT($E$6:$E${z1}))", "0.0%"); put(G, r, 16, f"=COUNT($E$6:$E${z1})*6/45", "0.0")
        put(G, r, 17, f"=N{r}-P{r}", "+0.0;-0.0;0.0"); put(G, r, 18, f"=RANK(N{r},$N$6:$N$50)")
    G.conditional_formatting.add("M6:R50", FormulaRule(formula=["AND($R6<=6,$N6>0)"], fill=HOT))
    G.freeze_panes = "A6"; widths(G, {"A": 9, "B": 9, "C": 12, "D": 10, **{L(c): 7 for c in range(5, 12)}, "L": 3, "N": 10, "P": 12})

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
    print(f"{OUT}: {START}~{last[0]}회"); [print(" ", *[round(float(v), 3) if isinstance(v, np.floating) else v for v in t[:7]]) for a, b in res for t in a + b]


if __name__ == "__main__":
    build(load())
