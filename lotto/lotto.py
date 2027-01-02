#!/usr/bin/env python3
"""로또 6/45 분석 및 주간 15게임 생성기.

  python3 lotto.py            이번 회차 15게임 생성
  python3 lotto.py analyze    무작위성 검정 + 예측전략 백테스트 + 인기도 모델 검증

당첨번호 예측은 하지 않는다(analyze가 보여주듯 예측력이 없다). 대신
 1) 15게임끼리 번호가 최대 1개만 겹치게 해 '하나라도 당첨'될 확률을 높이고
 2) 사람들이 덜 고르는 조합을 골라 당첨 시 나눠 갖는 인원을 줄인다.
필요: numpy
"""
import json, secrets, sys, urllib.request
from math import comb
import numpy as np
import excel  # '35회뒤' 게임용

URL = "https://smok95.github.io/lotto/results/all.json"
TOTAL = comb(45, 6)
P5 = comb(6, 3) * comb(39, 3) / TOTAL  # 3개 일치 확률


def load():
    with urllib.request.urlopen(URL, timeout=60) as r:
        d = sorted(json.load(r), key=lambda x: x["draw_no"])
    assert [x["draw_no"] for x in d] == list(range(1, len(d) + 1)), "회차 누락"
    for n, day, nums, bonus in excel.load():  # 미러가 늦으면 공식 결과로 보충
        if n > d[-1]["draw_no"]:
            d.append(dict(draw_no=n, date=str(day), numbers=nums, bonus_no=bonus))
    for x in d:
        assert len(set(x["numbers"])) == 6 and all(1 <= n <= 45 for n in x["numbers"])
    return d


def onehot(games):
    m = np.zeros((len(games), 45))
    for i, g in enumerate(games):
        m[i, np.array(g) - 1] = 1
    return m


def features(games):
    """번호별 지시변수 + 31 이하 개수의 쏠림 + 연속수 쌍 + 번호 합."""
    g = np.sort(np.array(games), axis=1)
    low = (g <= 31).sum(1)
    extra = np.c_[low == 6, low <= 2, (np.diff(g, axis=1) == 1).sum(1)]
    return np.c_[onehot(g), extra].astype(float)


def popularity_data(d):
    """5등 당첨자 수 / 판매 게임 수 x 확률 = 그 번호들이 얼마나 많이 선택됐나."""
    rows = []
    for x in d:
        if x["draw_no"] < 88:  # 88회부터 게임당 1,000원
            continue
        dv, sales = x.get("divisions") or [], x.get("total_sales_amount") or 0
        if len(dv) == 5 and dv[4].get("winners") and sales:
            rows.append((x["numbers"], np.log(dv[4]["winners"] / (sales / 1000 * P5)), x))
    return rows


def fit(games, y, lam=5.0):
    X = features(games)
    mx, my = X.mean(0), y.mean()
    A = X - mx
    b = np.linalg.solve(A.T @ A + lam * np.eye(A.shape[1]), A.T @ (y - my))
    return lambda g: (features(g) - mx) @ b + my, b


def game35(d):
    return excel.pick35([(x["draw_no"], None, x["numbers"], x["bonus_no"]) for x in d], d[-1]["draw_no"] + 1)


def generate(d, n=15, pool=20000, fixed=None):
    """덜 인기 있는 하위 35% 후보에서 쌍별 공통번호 <=1, 번호당 1~3회로 n게임. fixed가 있으면 그 게임을 포함해 n게임."""
    F = onehot([fixed])[0] if fixed else np.zeros(45)
    rng = np.random.default_rng(secrets.randbits(128))
    rows = popularity_data(d)
    pred, _ = fit([r[0] for r in rows], np.array([r[1] for r in rows]))
    past = {tuple(sorted(x["numbers"])) for x in d}
    for _try in range(50):
        c = np.sort(rng.random((pool, 45)).argsort(1)[:, :6] + 1, axis=1)
        s = pred(c)
        keep = np.flatnonzero(s <= np.quantile(s, .35))
        M = onehot(c[keep])
        for _ in range(30):
            ok, used, out = M @ F <= 1, F.copy(), []
            while len(out) < n - bool(fixed) and ok.any():
                idx = np.flatnonzero(ok)
                # 아직 덜 쓴 번호가 많은 후보 우선(동점은 난수)
                i = idx[np.argmin(M[idx] @ used ** 2 + rng.random(len(idx)))]
                out.append(i); used += M[i]
                ok &= (M @ M[i] <= 1) & (M @ (used >= 3) == 0)
            games = [tuple(int(v) for v in c[keep[i]]) for i in out]
            if len(out) == n - bool(fixed) and used.min() >= 1 and not past & set(games):
                return games, s[keep[out]], s.mean()
    raise RuntimeError("조건을 만족하는 조합을 찾지 못했습니다")


def any_prize(games, sims=400000, seed=1):
    rng = np.random.default_rng(seed); hit = 0; M = onehot(games)
    for _ in range(sims // 20000):
        w = rng.random((20000, 45)).argsort(1)[:, :6]
        W = np.zeros((20000, 45)); np.put_along_axis(W, w, 1, 1)
        hit += ((W @ M.T).max(1) >= 3).sum()
    return hit / sims


def analyze(d):
    M = onehot([x["numbers"] for x in d]); T = len(M)
    rng = np.random.default_rng(0)

    def stats(M):
        f = M.sum(0); s = M @ np.arange(1, 46); z = s - s.mean()
        walk = np.cumsum(M - 6 / 45, axis=0)
        return np.array([((f - T * 6 / 45) ** 2).sum() / (T * 6 / 45),
                         (M[1:] * M[:-1]).sum(1).mean(),
                         (z[1:] * z[:-1]).sum() / (z ** 2).sum(),
                         np.abs(walk).max()])
    obs = stats(M)
    sim = []
    for _ in range(2000):
        W = np.zeros((T, 45)); np.put_along_axis(W, rng.random((T, 45)).argsort(1)[:, :6], 1, 1)
        sim.append(stats(W))
    sim = np.array(sim)
    print(f"[1] 무작위성 검정 ({T}회차, 완전무작위 시뮬레이션 2000회와 비교)")
    for i, nm in enumerate(["번호별 출현빈도 카이제곱", "직전 회차와 겹친 개수", "번호합 1차 자기상관", "랜덤워크 최대 이탈폭"]):
        a = ((sim[:, i] >= obs[i]).sum() + 1) / 2001; b = ((sim[:, i] <= obs[i]).sum() + 1) / 2001
        print(f"  {nm}: 관측 {obs[i]:.3f} / 무작위 평균 {sim[:, i].mean():.3f} / 양측 p={min(1, 2*min(a, b)):.3f}")

    print("[2] 예측전략 백테스트 (직전까지의 데이터로 상위 6개 선택, 기대 일치수 0.800)")
    C = np.vstack([np.zeros(45), np.cumsum(M, 0)]); res = {k: [] for k in
        ["전체 최다출현", "전체 최소출현", "최근 20회 최다", "장기 미출현", "마르코프 전이", "랜덤워크 모멘텀(EWMA)"]}
    last, tr, ew = np.zeros(45), np.zeros((45, 45)), np.zeros(45)
    for t in range(T):
        if t >= 200:
            for k, sc in zip(res, [C[t], -C[t], C[t] - C[t-20], t - last, M[t-1] @ (tr / (C[t-1][:, None] + 1)), ew]):
                top = np.argsort(-(sc + rng.random(45) * 1e-6))[:6]
                res[k].append(M[t, top].sum())
        last[M[t] == 1] = t
        if t: tr += np.outer(M[t-1], M[t])
        ew = .95 * ew + M[t]
    sd = np.sqrt(6 * (6/45) * (39/45) * (39/44))
    for k, v in res.items():
        print(f"  {k}: 평균 {np.mean(v):.3f}개, z={(np.mean(v)-.8)/(sd/np.sqrt(len(v))):+.2f}")

    rows = popularity_data(d); G = [r[0] for r in rows]; y = np.array([r[1] for r in rows])
    k = int(len(rows) * .7); pred, _ = fit(G[:k], y[:k]); p = pred(G[k:])
    first = np.array([r[2]["divisions"][0].get("winners", 0) / (r[2]["total_sales_amount"] / 1000 / TOTAL) for r in rows[k:]])
    lo, hi = p <= np.quantile(p, .35), p >= np.quantile(p, .65)
    print(f"[3] 인기도 모델 (앞 70% 학습, 뒤 {len(p)}회차 검증)")
    print(f"  5등 당첨자 비율 예측 상관계수 {np.corrcoef(p, y[k:])[0,1]:.3f}")
    print(f"  1등 당첨자 수(기대치 대비): 비인기 35% {first[lo].mean():.2f}배 / 인기 35% {first[hi].mean():.2f}배"
          f" (표준오차 {first[lo].std()/lo.sum()**.5:.2f}, {first[hi].std()/hi.sum()**.5:.2f})")
    ours = np.mean([any_prize(generate(d)[0], 100000, i) for i in range(10)])
    rnd = np.mean([any_prize(rng.random((15, 45)).argsort(1)[:, :6] + 1, 100000, i) for i in range(40)])
    print(f"[4] 15게임 중 하나라도 당첨될 확률: 이 방식 {ours:.2%} / 무작위 15게임 {rnd:.2%}")


if __name__ == "__main__":
    d = load(); L = d[-1]
    print(f"최신 데이터: {L['draw_no']}회 ({L['date'][:10]}) {L['numbers']} + {L['bonus_no']}")
    if sys.argv[1:] == ["analyze"]:
        analyze(d)
    else:
        games, s, avg = generate(d, fixed=game35(d))
        games.append(game35(d))
        print(f"\n제{L['draw_no']+1}회 15게임")
        for i, g in enumerate(games):
            print(f"{i//5+1}장-{'ABCDE'[i%5]}  " + "  ".join(f"{v:2d}" for v in g) + ("   [35회뒤]" if i == 14 else ""))
        print(f"\n하나라도 당첨될 확률 {any_prize(games):.1%} / 예상 인기도 평균 대비 {np.exp(s.mean()-avg)-1:+.1%}")
