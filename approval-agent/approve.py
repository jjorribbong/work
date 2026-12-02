"""청주대 포털 승인결재 자동화

사용법
  python approve.py              # config.yaml 설정대로 1회 실행 (스케줄러가 호출)
  python approve.py --inspect    # 화면을 띄워 메뉴/표 구조를 확인 (설정 맞출 때)
  python approve.py --headed     # 화면을 보면서 1회 실행

흐름: 로그인 → 종합정보시스템 → 승인결재 → 결재대기 → 문서마다 열기·캡처·[결재 승인]
      → 팀장/팀장직대 건은 팀장 근태관리부(Excel)에 누적 → 결과를 approval_latest.txt 로 저장
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path

import yaml
from playwright.sync_api import Error as PWError
from playwright.sync_api import sync_playwright

from ledger import Ledger, build_row, is_team_leader, norm

BASE = Path(__file__).resolve().parent
KEYRING_SERVICE = "cju-portal-approval"
LATEST_NAME = "approval_latest.txt"  # Google Drive 커넥터가 읽을 수 있게 .txt (내용은 JSON)


# ---------------------------------------------------------------- 공통 도구
def log(msg: str):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    logdir = BASE / "logs"
    logdir.mkdir(exist_ok=True)
    with open(logdir / f"{datetime.now():%Y-%m}.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def load_config() -> dict:
    with open(BASE / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def get_password(user_id: str) -> str:
    pw = os.environ.get("CJU_PORTAL_PW")  # 테스트용
    if pw:
        return pw
    import keyring
    pw = keyring.get_password(KEYRING_SERVICE, user_id)
    if not pw:
        raise RuntimeError("저장된 비밀번호가 없습니다. 먼저 `python setup_credentials.py` 를 실행하세요.")
    return pw


def find(page, candidates: list[str], timeout_ms: int = 10000, visible=True):
    """페이지와 모든 iframe에서 후보 셀렉터를 순서대로 찾아 첫 번째 요소를 돌려준다."""
    deadline = time.time() + timeout_ms / 1000
    while True:
        if page.is_closed():
            return None
        for frame in page.frames:
            for sel in candidates:
                try:
                    loc = frame.locator(sel).first
                    if loc.count() and (not visible or loc.is_visible()):
                        return loc
                except PWError:
                    continue
        if time.time() > deadline:
            return None
        pause(page, 300)


def pause(page, ms):
    """창이 이미 닫혔어도 오류 없이 기다린다."""
    try:
        page.wait_for_timeout(ms)
    except PWError:
        time.sleep(ms / 1000)


def click_and_catch_popup(page, loc, wait_ms):
    """loc 을 클릭하고, 그 결과 새로 열린 창이 있으면 돌려준다 (없으면 None)."""
    ctx = page.context
    known = set(ctx.pages)
    loc.click()
    end = time.time() + wait_ms / 1000
    while time.time() < end:
        pause(page, 200)
        fresh = [pg for pg in ctx.pages if pg not in known and not pg.is_closed()]
        if fresh:
            new = fresh[-1]
            try:
                new.wait_for_load_state("domcontentloaded")
            except PWError:
                pass
            pause(new, 800)
            return new
    return None


def click(page, candidates: list[str], what: str, timeout_ms: int = 10000):
    """클릭 후 새 창이 열리면 새 창을, 아니면 기존 창을 돌려준다."""
    loc = find(page, candidates, timeout_ms)
    if loc is None:
        raise RuntimeError(f"'{what}' 을(를) 화면에서 찾지 못했습니다. 후보: {candidates}")
    new = click_and_catch_popup(page, loc, 1500)
    if new is not None:
        return new
    if page.is_closed():          # 클릭으로 창이 닫힌 경우 (승인 후 자동 닫힘 등)
        return page
    try:
        page.wait_for_load_state("networkidle", timeout=8000)
    except PWError:
        pass
    return page


# 목록 표 읽기: 머리글에 marker(예: 기안자)가 있는 표를 찾는다. 머리글/본문 표가 나뉜 화면도 처리.
READ_TABLE_JS = r"""
(marker) => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const tables = [...document.querySelectorAll('table')];
  for (let ti = 0; ti < tables.length; ti++) {
    const rows = [...tables[ti].rows];
    const hi = rows.findIndex(r => [...r.cells].some(c => clean(c.innerText).replace(/ /g,'') === marker));
    if (hi < 0) continue;
    const headers = [...rows[hi].cells].map(c => clean(c.innerText).replace(/ /g,''));
    let bodyTi = ti, start = hi + 1;
    if (rows.length <= hi + 1) {               // 본문이 다음 표에 있는 경우
      bodyTi = ti + 1; start = 0;
      if (bodyTi >= tables.length) return {headers, rows: [], bodyTi: -1};
    }
    const out = [];
    const bodyRows = [...tables[bodyTi].rows];
    for (let ri = start; ri < bodyRows.length; ri++) {
      const cells = [...bodyRows[ri].cells].map(c => clean(c.innerText));
      if (cells.length < Math.min(3, headers.length)) continue;   // 안내문 1칸짜리 행 제외
      out.push({ri, cells});
    }
    return {headers, rows: out, bodyTi};
  }
  return null;
}
"""

# 문서 화면에서 "항목명 | 값" 구조의 값을 읽는다.
READ_LABEL_JS = r"""
(labels) => {
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const res = {};
  const els = [...document.querySelectorAll('th,td,label,dt,span,div,strong,b')];
  for (const label of labels) {
    for (const el of els) {
      if (el.children.length > 2) continue;
      const t = clean(el.innerText).replace(/[\s:：*]/g,'');
      if (t !== label) continue;
      let v = el.nextElementSibling;
      if (el.tagName === 'DT') v = el.nextElementSibling;
      if (!v && el.parentElement) v = el.parentElement.nextElementSibling;
      const val = v ? clean(v.innerText) : '';
      if (val && val.length < 200) { res[label] = val; break; }
    }
  }
  return res;
}
"""


def read_list(page, cfg):
    marker = cfg["selectors"]["list"]["header_marker"]
    for frame in page.frames:
        try:
            data = frame.evaluate(READ_TABLE_JS, marker)
        except PWError:
            continue
        if data:
            data["frame"] = frame
            return data
    return None


def map_fields(headers, cells, fields) -> dict:
    out = {}
    for key, names in fields.items():
        for n in names:
            if n in headers and headers.index(n) < len(cells):
                out[key] = cells[headers.index(n)]
                break
    return out


def read_labels(page, fields) -> dict:
    labels = sorted({n for names in fields.values() for n in names})
    merged = {}
    for frame in page.frames:
        try:
            merged.update({k: v for k, v in frame.evaluate(READ_LABEL_JS, labels).items() if k not in merged})
        except PWError:
            continue
    out = {}
    for key, names in fields.items():
        for n in names:
            if merged.get(n):
                out[key] = merged[n]
                break
    return out


def is_empty_list(page, cfg) -> bool:
    texts = cfg["selectors"]["list"]["empty_texts"]
    return find(page, [f"text={t}" for t in texts], timeout_ms=500) is not None


# ---------------------------------------------------------------- 단계
def login(page, cfg, user_id, timeout):
    s = cfg["selectors"]["login"]
    if find(page, s["logged_in_marker"], 2000):
        log("기존 로그인 세션 사용")
        return
    log("로그인 시도")
    id_box = find(page, s["id"], timeout)
    pw_box = find(page, s["password"], timeout)
    if not id_box or not pw_box:
        raise RuntimeError("로그인 입력칸을 찾지 못했습니다 (config.yaml selectors.login 확인)")
    id_box.fill(user_id)
    pw_box.fill(get_password(user_id))
    click(page, s["submit"], "로그인 버튼", timeout)
    if not find(page, s["logged_in_marker"], timeout):
        raise RuntimeError("로그인 실패: 로그인 후 '로그아웃' 표시를 찾지 못했습니다. 아이디/비밀번호를 확인하세요.")
    log("로그인 성공")


def open_waiting_list(page, cfg, timeout):
    for i, step in enumerate(cfg["selectors"]["navigation"]):
        page = click(page, step, f"메뉴 {i + 1}({step[0]})", timeout)
    return page


def close_or_back(detail_page, list_page, cfg, timeout):
    if detail_page is not list_page:
        try:
            if not detail_page.is_closed():
                detail_page.close()
        except PWError:
            pass
    # 목록을 새로 고치기 위해 결재대기 메뉴를 다시 누른다
    back = cfg["selectors"]["detail"].get("back_to_list") or cfg["selectors"]["navigation"][-1]
    return click(list_page, back, "결재대기 목록으로", timeout)


def approve_one(detail_page, cfg, timeout) -> None:
    d = cfg["selectors"]["detail"]
    click(detail_page, d["approve_button"], "결재 승인 버튼", timeout)
    # 확인 레이어가 뜨면 눌러준다 (브라우저 alert/confirm 은 자동 수락)
    for _ in range(3):
        if detail_page.is_closed():
            return
        btn = find(detail_page, d["confirm_buttons"], 2500)
        if not btn:
            return
        try:
            btn.click()
        except PWError:
            return
        pause(detail_page, 1200)


def process(page, cfg, out_dir: Path, result: dict, ledger: Ledger | None):
    timeout = cfg["browser"]["timeout_ms"]
    dry = cfg["dry_run"]
    fields = cfg["fields"]
    tl_cfg = cfg["team_leader"]
    roster = {norm(k): v for k, v in (tl_cfg.get("roster") or {}).items()}
    shot_dir = out_dir / "screenshots" / datetime.now().strftime("%Y-%m-%d")
    attempted: set[str] = set()
    list_page = page

    while True:
        data = read_list(list_page, cfg)
        rows = data["rows"] if data else []
        if not rows:
            if data is None and not is_empty_list(list_page, cfg):
                raise RuntimeError("결재대기 목록 표를 찾지 못했습니다 (selectors.list.header_marker 확인)")
            break
        headers = data["headers"]
        target = None
        for r in rows:
            doc = map_fields(headers, r["cells"], fields)
            key = doc.get("doc_no") or "|".join(r["cells"])
            if key not in attempted:
                target = (r, doc, key)
                break
        if target is None:
            break
        if len(attempted) >= cfg["max_approvals_per_run"]:
            log(f"최대 처리 건수({cfg['max_approvals_per_run']}) 도달 — 나머지는 다음 실행에서 처리")
            break
        r, doc, key = target
        attempted.add(key)

        # 문서 열기
        col = next((c for c in cfg["selectors"]["list"]["open_column"] if c in headers), None)
        ci = headers.index(col) if col else min(1, len(r["cells"]) - 1)
        cell = data["frame"].locator("table").nth(data["bodyTi"]).locator("tr").nth(r["ri"]).locator("td").nth(ci)
        link = cell.locator("a, span[onclick], div[onclick]").first
        target_el = link if link.count() else cell   # 칸 안의 링크를 정확히 클릭
        detail = click_and_catch_popup(list_page, target_el, 2500) or list_page
        detail.wait_for_load_state("domcontentloaded")

        # 문서 화면에서 빠진 항목 보충
        for k, v in read_labels(detail, fields).items():
            doc.setdefault(k, v)
        if not doc.get("position") and norm(doc.get("drafter", "")) in roster:
            doc["position"] = roster[norm(doc["drafter"])]
        leader = is_team_leader(doc.get("position", ""), tl_cfg)

        shot_dir.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^\w가-힣-]", "_", key)[:60]
        try:
            detail.screenshot(path=str(shot_dir / f"{datetime.now():%H%M%S}_{safe}.png"), full_page=True)
        except PWError:
            pass

        item = {
            "doc_no": doc.get("doc_no", ""), "title": doc.get("title", ""),
            "drafter": doc.get("drafter", ""), "position": doc.get("position", ""),
            "team_leader": leader,
        }
        try:
            if dry:
                item["result"] = "시범(미승인)"
            else:
                approve_one(detail, cfg, timeout)
                item["result"] = "승인"
            log(f"{item['result']}: {item['title']} / {item['drafter']}({item['position']})"
                + (" [팀장 근태관리부]" if leader else ""))
        except Exception as e:  # 한 건 실패해도 다음 건 계속
            item["result"] = "실패"
            item["error"] = str(e)[:200]
            log(f"실패: {item['title']} — {e}")
        result["items"].append(item)
        list_page = close_or_back(detail, list_page, cfg, timeout)

        # 승인 확인: 목록을 다시 읽어 문서가 사라졌는지 본다 (문서번호가 있을 때)
        if item["result"] == "승인" and item["doc_no"]:
            again = read_list(list_page, cfg)
            still = again and any(
                map_fields(again["headers"], r2["cells"], fields).get("doc_no") == item["doc_no"]
                for r2 in again["rows"])
            if still:
                item["result"] = "실패"
                item["error"] = "승인 버튼을 눌렀지만 문서가 결재대기 목록에 남아 있음"
                log(f"확인필요: {item['title']} — 목록에 남아 있음")
        if leader and ledger is not None and item["result"] != "실패":
            ledger.add(build_row(doc, item["result"], cfg["attendance_types"]))

    # 남은 대기 건수 (승인 후 목록 재조회 기준)
    data = read_list(list_page, cfg)
    result["pending_left"] = len(data["rows"]) if data else 0


def inspect(page):
    print("\n=== 화면 구조 ===")
    for i, fr in enumerate(page.frames):
        print(f"[frame {i}] name={fr.name!r} url={fr.url}")
        try:
            heads = fr.evaluate("""() => [...document.querySelectorAll('table')].map(t =>
                 t.rows.length ? [...t.rows[0].cells].map(c=>c.innerText.trim()).join(' | ') : '')
                 .filter(Boolean).slice(0, 10)""")
            for h in heads:
                print("    표 머리글:", h[:150])
        except PWError:
            pass
    print("\nPlaywright Inspector 창에서 요소를 클릭해 셀렉터를 확인한 뒤, 재생(▶) 버튼으로 종료하세요.")
    page.pause()


# ---------------------------------------------------------------- 실행
def write_result(out_dir: Path, result: dict):
    items = result["items"]
    approved = sum(1 for i in items if i["result"] == "승인")
    trial = sum(1 for i in items if i["result"] == "시범(미승인)")
    failed = sum(1 for i in items if i["result"] == "실패")
    leaders = [i for i in items if i["team_leader"] and i["result"] != "실패"]
    result.update(approved=approved, trial=trial, failed=failed, team_leader_count=len(leaders))
    if result["status"] == "disabled":
        summary = "[결재자동화] 중단 스위치가 켜져 있어 실행하지 않음"
    elif result["status"] != "ok":
        summary = f"[결재자동화] 오류: {result.get('error', '')[:80]}"
    elif not items:
        summary = "[결재자동화] 결재대기 문서 없음"
    else:
        head = f"승인 {approved}건" if not result["dry_run"] else f"시범운영 {trial}건(미승인)"
        summary = f"[결재자동화] {head}" + (f", 실패 {failed}건" if failed else "")
        if leaders:
            summary += " / 팀장근태: " + ", ".join(f"{i['drafter']}" for i in leaders[:5])
    result["summary"] = summary

    out_dir.mkdir(parents=True, exist_ok=True)
    tmp = out_dir / (LATEST_NAME + ".tmp")
    tmp.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(out_dir / LATEST_NAME)
    hist = out_dir / "history"
    hist.mkdir(exist_ok=True)
    (hist / f"{datetime.now():%Y-%m-%d_%H%M}.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    log(summary)


def cleanup(out_dir: Path, days=90):
    limit = datetime.now() - timedelta(days=days)
    for sub in ("screenshots", "history"):
        d = out_dir / sub
        if not d.exists():
            continue
        for p in d.iterdir():
            if datetime.fromtimestamp(p.stat().st_mtime) < limit:
                if p.is_dir():
                    for f in p.iterdir():
                        f.unlink()
                    p.rmdir()
                else:
                    p.unlink()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--inspect", action="store_true")
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--config", default=None, help="다른 설정 파일 (테스트용)")
    args = ap.parse_args()

    cfg = load_config() if not args.config else yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    out_dir = Path(cfg["output_dir"])
    if not out_dir.parent.exists():
        log(f"output_dir 상위 폴더가 없어 로컬 폴더를 사용합니다: {out_dir}")
        out_dir = BASE / "output"
    result = {"run_at": datetime.now().isoformat(timespec="seconds"), "status": "ok",
              "dry_run": bool(cfg.get("dry_run")), "items": [], "pending_left": 0}

    if not cfg.get("enabled", True) or (BASE / "STOP").exists():
        result["status"] = "disabled"
        result["error"] = "중단 스위치가 켜져 있어 실행하지 않았습니다"
        write_result(out_dir, result)
        return 0

    lock = BASE / ".running.lock"
    if lock.exists() and time.time() - lock.stat().st_mtime < 1800:
        log("이전 실행이 아직 진행 중이라 이번 실행은 건너뜁니다")
        return 0
    lock.write_text(str(os.getpid()))

    state = BASE / "state" / "storage_state.json"
    state.parent.mkdir(exist_ok=True)
    ledger = None
    page = None
    try:
        ledger = Ledger(out_dir / cfg["team_leader"]["ledger_file"])
        with sync_playwright() as p:
            launch = {"headless": cfg["browser"]["headless"] and not (args.inspect or args.headed)}
            if cfg["browser"].get("channel"):
                launch["channel"] = cfg["browser"]["channel"]
            if cfg["browser"].get("executable_path"):
                launch["executable_path"] = cfg["browser"]["executable_path"]
            browser = p.chromium.launch(**launch)
            ctx = browser.new_context(storage_state=str(state) if state.exists() else None,
                                      locale="ko-KR", viewport={"width": 1600, "height": 1000})
            ctx.on("page", lambda pg: pg.on("dialog", lambda d: d.accept()))
            page = ctx.new_page()
            timeout = cfg["browser"]["timeout_ms"]
            page.set_default_timeout(timeout)
            page.goto(cfg["portal"]["url"], wait_until="domcontentloaded")
            login(page, cfg, cfg["portal"]["user_id"], timeout)
            ctx.storage_state(path=str(state))
            if args.inspect:
                inspect(page)
                page = open_waiting_list(page, cfg, timeout)
                inspect(page)
                return 0
            page = open_waiting_list(page, cfg, timeout)
            log("결재대기 문서함 진입")
            process(page, cfg, out_dir, result, ledger)
            ctx.storage_state(path=str(state))
            browser.close()
    except Exception as e:
        result["status"] = "error"
        result["error"] = str(e)[:300]
        log("오류: " + traceback.format_exc())
        if page is not None:
            try:
                (out_dir / "screenshots").mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(out_dir / "screenshots" / f"error_{datetime.now():%Y%m%d_%H%M}.png"))
            except Exception:
                pass
    finally:
        if ledger is not None:
            try:
                ledger.save()
            except PermissionError:
                # 사용자가 Excel 을 열어둔 경우: 기록을 잃지 않도록 별도 파일로 저장
                alt = ledger.path.with_name(f"{ledger.path.stem}_저장실패_{datetime.now():%m%d_%H%M}.xlsx")
                ledger.wb.save(alt)
                result["ledger_warning"] = f"근태관리부 파일이 열려 있어 {alt.name} 로 따로 저장했습니다. 원본을 닫고 이 파일로 바꿔주세요"
                log(result["ledger_warning"])
        lock.unlink(missing_ok=True)

    write_result(out_dir, result)
    cleanup(out_dir)
    return 0 if result["status"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
