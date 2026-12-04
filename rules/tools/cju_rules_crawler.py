#!/usr/bin/env python3
"""청주대학교 규정관리시스템(rule.cju.ac.kr) 규정 전문 수집기.

규정관리시스템(lmxsrv)은 다른 도메인의 웹앱에서 직접 읽을 수 없으므로(CORS),
이 스크립트로 규정 전문을 모아 rules/data/rules.json 으로 저장하면
모바일 앱(rules/index.html)이 그 파일을 읽어 검색·위임·중복 검증을 한다.

사용법
    pip install requests beautifulsoup4
    python rules/tools/cju_rules_crawler.py                 # 자동 탐색 + SEQ 범위 스캔
    python rules/tools/cju_rules_crawler.py --scan 1-2000   # SEQ 범위를 직접 지정
    python rules/tools/cju_rules_crawler.py --from-dir 저장한_HTML_폴더   # 브라우저로 저장한 파일에서 추출

동작 방식
    1. 메인 화면과 /lmxsrv/ 아래 목록 페이지를 따라가며 링크·스크립트에 들어 있는
       규정 번호(SEQ)를 모은다.
    2. 규정 보기 주소(--viewer 또는 자동 감지한 형식)로 각 SEQ의 전문을 받아
       "제1조(목적)" 형식의 조문이 있는 페이지만 규정으로 저장한다.
    3. 목록에서 SEQ를 찾지 못하면 SEQ 번호를 차례로 시도한다(연속 실패가
       --max-miss 회를 넘으면 중단).
학교 서버에 부담을 주지 않도록 요청 사이에 --delay 초(기본 0.5초) 쉰다.
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
import time
from collections import deque
from urllib.parse import urljoin, urlparse

try:
    import requests
    from bs4 import BeautifulSoup
except ImportError:  # pragma: no cover
    sys.exit('필요한 패키지가 없습니다: pip install requests beautifulsoup4')

DEFAULT_BASE = 'https://rule.cju.ac.kr'
START_PATH = '/lmxsrv/main/main.srv'

# lmxsrv 계열 규정관리시스템에서 쓰이는 규정 보기 주소 형식들 (앞에서부터 자동 감지)
VIEWER_TEMPLATES = [
    '/lmxsrv/law/lawFullView.srv?SEQ={seq}',
    '/lmxsrv/law/lawFullContent.srv?SEQ={seq}',
    '/lmxsrv/law/lawviewer.srv?SEQ={seq}',
    '/lmxsrv/law/lawView.srv?SEQ={seq}',
    '/lmxsrv/law/twoView.srv?SEQ={seq}',
    '/lmxsrv/law/lawFullView.do?SEQ={seq}',
    '/lmxsrv/law/twoView.do?SEQ={seq}',
]

# 조문 머리: "제1조(목적)" 또는 제목 없이 "제1조 이 규정은…"
ART_LINE_RE = re.compile(r'^\s*제\s*(\d+)\s*조(?:\s*의\s*\d+)?(?:\s*[(【]|\s+(?!에|의|및|또는|부터|까지)\S)', re.M)
SEQ_RES = [
    re.compile(r'[?&]SEQ=(\d+)', re.I),
    re.compile(r'''\bSEQ['"]?\s*[:=,]\s*['"]?(\d+)''', re.I),
    re.compile(r'''(?:fn|go|open)\w*(?:View|Law|Rule)\w*\(\s*['"]?(\d+)''', re.I),
]
CATEGORY_RE = re.compile(r'^\s*제\s*\d+\s*(편|장|부)\s*\S.{0,30}$')
TITLE_SUFFIX_RE = re.compile(r'(규정|학칙|세칙|규칙|지침|정관|요령|기준|내규|준칙|강령|운영방침|회칙|규약|요강|수칙|헌장|약관|규범)$')
GENERIC_TITLES = ('규정관리시스템', '규정정보시스템', 'LawMaker')  # 이 말이 들어가면 규정명이 아님
GENERIC_EXACT = {'청주대학교', '규정집', '법규', '규정', '현행규정', '전체규정', '규정정보'}  # 이것만 단독이면 규정명이 아님
BLOCK_TAGS = ['p', 'div', 'br', 'li', 'tr', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'table', 'dd', 'dt', 'pre', 'section', 'article']


def log(*a):
    print(*a, file=sys.stderr, flush=True)


class Client:
    def __init__(self, base, delay, verify=True, timeout=20):
        self.base = base.rstrip('/')
        self.host = urlparse(self.base).netloc
        self.delay = delay
        self.s = requests.Session()
        self.s.headers['User-Agent'] = 'Mozilla/5.0 (CJU-rules-mobile crawler; +https://github.com/)'
        self.s.verify = verify
        self.timeout = timeout
        self._last = 0.0

    def get(self, url):
        url = urljoin(self.base + '/', url)
        wait = self.delay - (time.time() - self._last)
        if wait > 0:
            time.sleep(wait)
        for attempt in range(3):
            try:
                r = self.s.get(url, timeout=self.timeout)
                self._last = time.time()
                if r.encoding is None or r.encoding.lower() in ('iso-8859-1', 'ascii'):
                    r.encoding = r.apparent_encoding or 'utf-8'
                return r
            except requests.RequestException as e:
                if attempt == 2:
                    log(f'  ! 요청 실패 {url}: {e}')
                    return None
                time.sleep(2 ** attempt)

    def post(self, url, data, referer=None):
        url = urljoin(self.base + '/', url)
        wait = self.delay - (time.time() - self._last)
        if wait > 0:
            time.sleep(wait)
        headers = {'Referer': referer} if referer else {}
        for attempt in range(3):
            try:
                r = self.s.post(url, data=data, headers=headers, timeout=max(self.timeout, 60))
                self._last = time.time()
                return r
            except requests.RequestException as e:
                if attempt == 2:
                    log(f'  ! 요청 실패 {url}: {e}')
                    return None
                time.sleep(2 ** attempt)

    def same_host(self, url):
        return urlparse(urljoin(self.base + '/', url)).netloc == self.host


def html_to_text(node):
    for t in node.find_all(['script', 'style', 'noscript']):
        t.decompose()
    for t in node.find_all(BLOCK_TAGS):
        t.insert_before('\n')
        t.insert_after('\n')
    text = node.get_text('')
    lines = [re.sub(r'[ \t 　]+', ' ', l).strip() for l in text.split('\n')]
    out, blank = [], False
    for l in lines:
        if not l:
            blank = True
            continue
        if blank and out:
            out.append('')
        out.append(l)
        blank = False
    return '\n'.join(out)


def content_node(soup):
    """조문 머리("제N조(")를 대부분 담고 있는 가장 안쪽 요소를 본문으로 본다."""
    total = len(ART_LINE_RE.findall(html_to_text(BeautifulSoup(str(soup), 'html.parser'))))
    if total == 0:
        return None, 0
    best = soup.body or soup
    for el in soup.find_all(['div', 'td', 'section', 'article', 'main', 'form']):
        txt = el.get_text('\n')
        n = len(ART_LINE_RE.findall(txt))
        if n >= max(1, int(total * 0.8)):
            best = el  # find_all은 문서 순서(바깥→안쪽)이므로 마지막 조건 충족 요소가 가장 안쪽
    return best, total


def _clean(c):
    c = re.sub(r'^\s*(제\s*목|규정명|법규명)\s*[:：]?\s*', '', c or '')  # 표의 '제목' 칸 이름이 붙은 줄
    return re.sub(r'\s*[(\[<].*$', '', c).strip()


NOT_TITLE_RE = re.compile(r'^(제\s*정|개\s*정|전부\s*개정|일부\s*개정|시행|공포|\d|제\s*\d+\s*(편|장|절|관)(\s|$))'
                          r'|별표|서식|부\s*칙|목\s*차|연\s*혁|신구|대비표|^전\s*문|인쇄|닫기|조문|본문|검색|^Home|^홈')


def _plausible(c):
    return 2 <= len(c) <= 60 and not any(g in c for g in GENERIC_TITLES) and c.replace(' ', '') not in GENERIC_EXACT \
        and not NOT_TITLE_RE.search(c)


TITLE_LABELS = ('제목', '규정명', '법규명')


def _label_values(soup):
    """'제목 | 학교법인청석학원정관 [개정]'처럼 표의 이름 칸 옆 값을 찾는다."""
    out = []
    for cell in soup.find_all(['th', 'td', 'dt', 'span', 'strong', 'label']):
        if re.sub(r'\s+', '', cell.get_text()) in TITLE_LABELS:
            nxt = cell.find_next_sibling(['td', 'dd', 'span', 'div'])
            if nxt:
                out.append(nxt.get_text(' ', strip=True))
    return out


SCRIPT_TITLE_RE = re.compile(r"(?:law_?nm|law_?name|lawTitle|rule_?nm|title)\s*[=:]\s*['\"]([^'\"\n]{2,60})['\"]", re.I)


def _lines_before_article(text):
    head = (text or '').split('\n')
    first_art = next((i for i, l in enumerate(head) if ART_LINE_RE.match(l)), 0)
    return list(reversed(head[:first_art]))  # 제1조에 가까운 줄부터


def title_candidates(soup, text, hint='', page_text=''):
    """규정명 후보를 믿을 만한 순서대로 [(구분, 후보)] 로 돌려준다."""
    c = [('표 제목칸', v) for v in _label_values(soup)]
    for el in soup.find_all(attrs={'class': re.compile(r'(law|rule|reg|kyu).?(name|title|nm|tit)', re.I)}):
        c.append(('규정명 요소', el.get_text(' ', strip=True)))
    for el in soup.find_all(attrs={'id': re.compile(r'(law|rule|reg|kyu).?(name|title|nm|tit)', re.I)}):
        c.append(('규정명 요소', el.get_text(' ', strip=True)))
    if hint:
        c.append(('목록 링크', hint))
    c += [('본문 앞줄', l) for l in _lines_before_article(text)]
    c += [('페이지 앞줄', l) for l in _lines_before_article(page_text)]
    c += [('머리글', h.get_text(' ', strip=True)) for h in soup.find_all(['h1', 'h2', 'h3', 'h4', 'strong', 'b'])]
    for sc in soup.find_all('script'):
        c += [('스크립트', m.group(1)) for m in SCRIPT_TITLE_RE.finditer(sc.get_text())]
    # 화면 글자가 아닌 곳(숨은 입력값, 버튼의 onclick 인자, 스크립트 문자열)에 규정명이 있는 경우
    for inp in soup.find_all('input'):
        if inp.get('value'):
            c.append(('입력값', inp['value']))
    for el in soup.find_all(True):
        for k, v in el.attrs.items():
            if k in ('onclick', 'href', 'title', 'alt', 'data-title', 'data-name') and isinstance(v, str):
                c += [('속성 ' + k, m) for m in re.findall(r"['\"]([^'\"\n]{2,60})['\"]", v)] + ([('속성 ' + k, v)] if k in ('title', 'alt', 'data-title', 'data-name') else [])
    for sc in soup.find_all('script'):
        c += [('스크립트 문자열', m) for m in re.findall(r"['\"]([^'\"\n<>]{2,60})['\"]", sc.get_text())]
    if soup.title:
        c.append(('<title>', re.split(r'\s*[-|:]\s*', soup.title.get_text(strip=True))[0]))
    return [(k, _clean(v)) for k, v in c if _clean(v)]


def guess_title(soup, text, hint='', page_text=''):
    cands = title_candidates(soup, text, hint, page_text)
    # 목록 링크·바깥 화면에서 받은 규정명이 이름 꼴이면 가장 믿는다.
    if hint and _plausible(_clean(hint)) and TITLE_SUFFIX_RE.search(_clean(hint)):
        return _clean(hint)
    # 1순위: 규정 이름 꼴(…규정/학칙/정관 등)로 끝나는 후보
    for _, v in cands:
        if _plausible(v) and TITLE_SUFFIX_RE.search(v):
            return v
    # 2순위: 표 제목칸·규정명 요소·목록 링크는 이름 꼴이 아니어도 믿는다
    for k, v in cands:
        if k in ('표 제목칸', '규정명 요소', '목록 링크') and _plausible(v):
            return v
    return ''


# 왼쪽 메뉴의 편 이름 (규정 화면에는 "[제3편]"처럼 번호만 나온다)
PART_NAMES = {
    1: '학교법인', 2: '학칙 및 학위수여 규정', 3: '일반행정', 4: '교무행정', 5: '학생행정', 6: '부속기관',
    7: '부설연구기관', 8: '각종위원회', 9: '대학원', 10: '기타', 11: '부록',
}


def outer_info(html):
    """규정 보기 화면 바깥쪽(본문 iframe을 감싼 페이지)에 있는 규정명과 편 번호."""
    page_text = html_to_text(BeautifulSoup(html, 'html.parser'))
    title, cat, after_part = '', '', ''
    lines = [l.strip() for l in page_text.split('\n') if l.strip()][:80]
    for i, raw in enumerate(lines):
        m = re.match(r'^\[?\s*제\s*(\d+)\s*편\s*\]?$', raw)
        if m and not cat:
            n = int(m.group(1))
            cat = f'제{n}편' + (f' {PART_NAMES[n]}' if n in PART_NAMES else '')
            # 화면 구조상 "[제3편]" 바로 다음 줄이 규정명이다.
            if i + 1 < len(lines) and _plausible(_clean(lines[i + 1])):
                after_part = _clean(lines[i + 1])
            continue
        c = _clean(raw)
        if not title and _plausible(c) and TITLE_SUFFIX_RE.search(c):
            title = c
    return after_part or title, cat


HEADING_LINE_RE = re.compile(r'^\s*(제\s*\d+\s*(조|장|절|관|편)(\s*의\s*\d+)?\s*(\([^)]*\))?\s*$|부\s*칙|내용\s*보기|별표|별지|.*\.(hwp|hwpx|pdf|docx?)$)')


def body_score(text):
    """조 제목만 늘어놓은 목차가 아니라 실제 조문 글이 얼마나 있는지(글자 수)."""
    return sum(len(l.strip()) for l in (text or '').split('\n') if l.strip() and not HEADING_LINE_RE.match(l))


ATTACH_NAME_RE = re.compile(r'\.(hwp|hwpx|pdf|docx?|xlsx?|zip)\s*$', re.I)
JS_PATH_RE = re.compile(r"""['"]((?:https?://|/)[^'"\s]+)['"]""")


def find_attachments(soup, page_url):
    """별표·서식 파일 링크 → [{'name', 'url'?, 'link'?}].
    href가 주소면 url로, 자바스크립트(onclick 등)면 원문을 link에 남긴다(받기 주소 형식 확인용)."""
    out = []
    for el in soup.find_all(True):
        name = _clean(el.get_text(' ', strip=True))
        if not name or len(name) > 120 or not ATTACH_NAME_RE.search(name):
            continue
        if el.find(lambda c: c is not el and ATTACH_NAME_RE.search(_clean(c.get_text(' ', strip=True)) or '')):
            continue  # 안쪽 요소에서 처리
        a = el if el.name == 'a' else el.find_parent('a') or el
        if not a.get('href') and not a.get('onclick'):
            a = next((p for p in [a] + list(a.parents)[:3] if p.get('onclick')), a)
        href = (a.get('href') or '').strip()
        js = ' '.join(v for v in (a.get('onclick'), href if href.lower().startswith('javascript') else '') if v).strip()
        item = {'name': name}
        if href and not href.lower().startswith(('javascript', '#')):
            item['url'] = urljoin(page_url, href)
        elif js:
            m = JS_PATH_RE.search(js)
            if m:
                item['url'] = urljoin(page_url, m.group(1))
            item['link'] = js[:300]
        out.append(item)
    return out


FILE_DOWN = {}  # 별표 받기 함수(fileDown 등)의 원문 — 받기 주소 형식을 알아내려고 rules.json에 남긴다


def capture_file_down(client, soup, page_url, attachments):
    """첨부 링크가 자바스크립트 함수(fileDown('3169', 'attach'))면 그 함수의 정의를 찾아 둔다."""
    if FILE_DOWN or not any(a.get('link') for a in attachments):
        return
    fn = (re.match(r'\s*(?:javascript:)?\s*([A-Za-z_$][\w$]*)\s*\(', next(a['link'] for a in attachments if a.get('link'))) or [None, ''])[1]
    if not fn:
        return
    pat = re.compile(r'function\s+' + re.escape(fn) + r'\s*\(|' + re.escape(fn) + r'\s*=\s*function')
    sources = [('inline', sc.string or sc.get_text() or '') for sc in soup.find_all('script') if not sc.get('src')]
    if client is not None:
        for sc in soup.find_all('script', src=True):
            src = urljoin(page_url, sc['src'])
            if client.same_host(src):
                r = client.get(src)
                if r is not None and r.ok:
                    sources.append((src, r.text))
    for where, js in sources:
        m = pat.search(js)
        if m:
            FILE_DOWN.update(function=fn, source=where, code=js[max(0, m.start() - 200):m.start() + 1500])
            forms = [str(f)[:800] for f in soup.find_all('form')]
            if forms:
                FILE_DOWN['forms'] = forms[:3]
            return


def merge_attachments(*lists):
    seen = {}
    for lst in lists:
        for a in lst or []:
            k = re.sub(r'\s+', '', a['name'])
            if k not in seen:
                seen[k] = dict(a)
            else:
                for key in ('url', 'link'):
                    if a.get(key) and not seen[k].get(key):
                        seen[k][key] = a[key]
    return list(seen.values())


def extract_rule(client, html, url, hint_title='', depth=0, category='', trace=None):
    """규정 보기 페이지 HTML → {title, category, text}.
    본문이 iframe에 있으면 모든 iframe을 따라가, 조 제목만 있는 목차가 아니라
    조문 글이 가장 많은 페이지를 본문으로 고른다."""
    soup = BeautifulSoup(html, 'html.parser')
    node, n = content_node(soup)
    o_title, o_cat = outer_info(html)
    category = category or o_cat
    hint = hint_title or o_title
    results = []
    attachments = find_attachments(soup, url)
    capture_file_down(client, soup, url, attachments)
    if n:
        page_text = html_to_text(BeautifulSoup(html, 'html.parser'))
        text = html_to_text(node)
        title = guess_title(BeautifulSoup(html, 'html.parser'), text, hint, page_text)
        results.append({'title': title, 'text_title': title_from_text(text), 'text': text, 'category': category})
    if trace is not None:
        trace.append((depth, url, n, body_score(results[0]['text']) if results else 0, html))
    if depth < 2 and client is not None:
        for fr in soup.find_all(['iframe', 'frame']):
            src = fr.get('src')
            if not src or src.startswith(('javascript', 'about:')) or not client.same_host(src):
                continue
            r = client.get(urljoin(url, src))
            if r is not None and r.ok:
                got = extract_rule(client, r.text, r.url, hint, depth + 1, category, trace)
                if got:
                    results.append(got)
                    attachments = merge_attachments(attachments, got.get('attachments'))
    if results:
        best = max(results, key=lambda g: (body_score(g['text']), len(g['text'])))
        if not best['title'] and hint:
            best['title'] = hint
        best['attachments'] = merge_attachments(attachments, best.get('attachments'))
        return best
    got = extract_without_articles(html, hint)
    if got:
        got['category'] = category
        got['attachments'] = attachments
    return got


def extract_without_articles(html, hint_title=''):
    """조문(제N조) 형식이 아닌 규정(번호 목록으로 된 요령·기준 등)은 규정명 줄 아래 글 전체를 본문으로 쓴다."""
    page_text = html_to_text(BeautifulSoup(html, 'html.parser'))
    title = guess_title(BeautifulSoup(html, 'html.parser'), '', hint_title, '')
    lines = page_text.split('\n')
    if not title or not TITLE_SUFFIX_RE.search(title):
        title = next((_clean(l) for l in lines if _plausible(_clean(l)) and TITLE_SUFFIX_RE.search(_clean(l))), '')
    if not title:
        return None
    start = next((i for i, l in enumerate(lines) if _clean(l) == title), None)
    if start is None:
        return None
    body = '\n'.join(lines[start + 1:]).strip()
    if len(re.sub(r'\s', '', body)) < 200:
        return None
    return {'title': title, 'text_title': '', 'text': body, 'no_articles': True}


def title_from_text(text, loose=False):
    """본문에서 제1조 앞에 있는 규정명 줄을 찾는다. loose면 이름 꼴이 아니어도 첫 후보를 쓴다."""
    head = text.split('\n')
    first_art = next((i for i, l in enumerate(head) if ART_LINE_RE.match(l)), len(head))
    cands = [_clean(l) for l in head[:first_art]]
    for c in reversed(cands):
        if _plausible(c) and TITLE_SUFFIX_RE.search(c):
            return c
    if loose:
        return next((c for c in cands if _plausible(c)), '')
    return ''


def discover(client, max_pages):
    """메인·목록 페이지를 따라가며 SEQ 번호와 (가능하면) 규정명·분류를 모은다."""
    found = {}
    seen = set()
    q = deque([START_PATH])
    while q and len(seen) < max_pages:
        path = q.popleft()
        if path in seen:
            continue
        seen.add(path)
        r = client.get(path)
        if r is None or not r.ok or 'html' not in r.headers.get('Content-Type', 'html'):
            continue
        log(f'  목록 탐색: {path}')
        soup = BeautifulSoup(r.text, 'html.parser')
        category = ''
        for el in soup.find_all(True):
            own = el.find(string=True, recursive=False)
            if own and CATEGORY_RE.match(own.strip()):
                category = own.strip()
            attrs = ' '.join(str(v) for k, v in el.attrs.items() if k in ('href', 'onclick', 'data-seq', 'value'))
            for rx in SEQ_RES:
                for m in rx.finditer(attrs):
                    seq = int(m.group(1))
                    label = el.get_text(' ', strip=True)
                    if seq not in found or (not found[seq]['title'] and label):
                        found[seq] = {'title': label if 0 < len(label) <= 60 else '', 'category': category}
            href = el.get('href') if el.name == 'a' else None
            if href and not href.startswith(('javascript', '#', 'mailto')) and client.same_host(href):
                p = urlparse(urljoin(r.url, href))
                nxt = p.path + ('?' + p.query if p.query else '')
                if p.path.startswith('/lmxsrv/') and not re.search(r'SEQ=', p.query, re.I) and \
                        not re.search(r'\.(hwp|pdf|zip|doc|xls|jpg|png|gif)$', p.path, re.I):
                    q.append(nxt)
        for script in soup.find_all('script'):
            for rx in SEQ_RES[1:]:
                for m in rx.finditer(script.get_text()):
                    found.setdefault(int(m.group(1)), {'title': '', 'category': ''})
    return found


def detect_viewer(client, seqs, forced):
    if forced:
        return forced, 0
    # 목록에서 찾은 번호가 없으면 앞 번호와 듬성듬성한 번호를 시험한다.
    probe = sorted(seqs)[:5] or list(range(1, 30)) + list(range(30, 1001, 10))
    for tpl in VIEWER_TEMPLATES:
        for seq in probe:
            r = client.get(tpl.format(seq=seq))
            if r is not None and r.ok and extract_rule(client, r.text, r.url):
                log(f'  규정 보기 주소 형식: {tpl}')
                return tpl, seq
    return None, 0


def parse_range(s):
    a, _, b = s.partition('-')
    return range(int(a), int(b or a) + 1)


def crawl(args):
    client = Client(args.base, args.delay, verify=not args.insecure)
    log(f'[1/3] 규정 목록 탐색: {args.base}{START_PATH}')
    found = {} if args.no_discover else discover(client, args.max_pages)
    log(f'  → 목록에서 찾은 SEQ {len(found)}개')

    log('[2/3] 규정 보기 주소 형식 확인')
    tpl, first_seq = detect_viewer(client, found.keys(), args.viewer)
    if not tpl:
        sys.exit('규정 보기 주소를 찾지 못했습니다. 브라우저에서 규정 하나를 연 뒤 주소창의 형식을 '
                 '--viewer "/lmxsrv/law/....srv?SEQ={seq}" 로 지정해 주세요.')

    if args.scan:
        seqs = list(parse_range(args.scan))
        last_known = 0
    else:
        # 목록 화면에는 일부 규정만 보이는 경우가 많으므로, 찾은 번호와 관계없이
        # 1번부터 차례로 시도하고 마지막으로 확인된 번호 뒤로 빈 번호가 --max-miss 회
        # 이어지면 멈춘다.
        seqs = None
        last_known = max([first_seq] + list(found))

    log('[3/3] 규정 전문 수집' + ('' if args.scan else f' (SEQ 1번부터, {last_known}번 이후 빈 번호 {args.max_miss}회 연속이면 종료)'))
    pages, misses, seq, tried = [], 0, 0, 0
    it = iter(seqs) if seqs is not None else None
    try:
        while True:
            if it is not None:
                seq = next(it, None)
                if seq is None:
                    break
            else:
                seq += 1
                if misses >= args.max_miss and seq > last_known:
                    break
            tried += 1
            if tried % 100 == 0:
                log(f'  … SEQ {seq}까지 확인, 규정 페이지 {len(pages)}개')
            url = urljoin(client.base + '/', tpl.format(seq=seq))
            r = client.get(url)
            got = extract_rule(client, r.text, r.url, found.get(seq, {}).get('title', '')) if r is not None and r.ok else None
            if not got:
                misses += 1
                continue
            misses = 0
            last_known = max(last_known, seq)
            got.update(seq=seq, url=url, category=got.get('category') or found.get(seq, {}).get('category', ''))
            pages.append(got)
            log(f'  [{len(pages):>4}] SEQ {seq}: {got["title"] or got["text_title"] or "(규정명 미확인)"}'
                + (' ※ 조문 형식 아님(본문 전체 저장)' if got.get('no_articles') else '')
                + (' ※ 조 제목만 있고 조문 글 없음' if not got.get('no_articles') and body_score(got['text']) < 50 else ''))
            if args.limit and len(pages) >= args.limit:
                break
    except KeyboardInterrupt:
        log(f'\n  중단됨(Ctrl+C) — SEQ {seq}까지 받은 규정 {len(pages)}개를 저장합니다.')
    return finalize(pages)


def finalize(pages):
    """페이지 목록 → 규정 목록. 같은 본문만 중복으로 보고, 이름이 겹치면 SEQ를 붙여 구분한다."""
    seen_text = set()
    kept = []
    for p in sorted(pages, key=lambda p: p.get('seq') or 0):
        if p['text'] in seen_text:
            continue
        seen_text.add(p['text'])
        p['title'] = p['title'] or p.get('text_title') or (f"규정(SEQ {p['seq']})" if p.get('seq') else '(제목 없음)')
        kept.append(p)
    count = {}
    for p in kept:
        k = re.sub(r'\s+', '', p['title'])
        count[k] = count.get(k, 0) + 1
    for p in kept:
        if count[re.sub(r'\s+', '', p['title'])] > 1 and p.get('seq'):
            p['title'] = f"{p['title']} (SEQ {p['seq']})"

    rules = []
    for i, p in enumerate(kept, 1):
        text = p['text']
        # 본문 맨 앞에 규정명이 없으면 붙여 둔다(앱의 파서가 첫 줄을 제목 후보로 쓴다).
        if not text.lstrip().startswith(p['title']):
            text = p['title'] + '\n' + text
        rules.append({
            'id': f"seq{p['seq']}" if p.get('seq') else f'f{i}',
            'seq': p.get('seq'),
            'title': p['title'],
            'category': p.get('category', ''),
            'url': p.get('url', ''),
            'text': text,
        })
        if p.get('no_articles'):
            rules[-1]['noArticles'] = True
        if p.get('attachments'):
            rules[-1]['attachments'] = p['attachments']
    log(f'  → 규정 페이지 {len(pages)}개 중 중복 제외 {len(rules)}건'
        + (f" (조문 형식이 아닌 규정 {sum(1 for r in rules if r.get('noArticles'))}건 포함)" if any(r.get('noArticles') for r in rules) else ''))
    return rules


def from_dir(path):
    pages = []
    for root, _, files in os.walk(path):
        for fn in sorted(files):
            fp = os.path.join(root, fn)
            ext = fn.lower().rsplit('.', 1)[-1]
            if ext not in ('html', 'htm', 'txt'):
                continue
            raw = open(fp, 'rb').read()
            for enc in ('utf-8', 'cp949'):
                try:
                    content = raw.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            else:
                content = raw.decode('utf-8', 'replace')
            if ext == 'txt':
                got = {'title': '', 'text_title': title_from_text(content), 'text': content} if ART_LINE_RE.search(content) else None
            else:
                got = extract_rule(None, content, fp, os.path.splitext(fn)[0])
            if not got or not (got['title'] or got['text_title']):
                log(f'  - 건너뜀(조문 없음): {fp}')
                continue
            pages.append(got)
            log(f'  [{len(pages):>4}] {got["title"] or got["text_title"]}')
    return finalize(pages)


def debug_page(args):
    client = Client(args.base, 0, verify=not args.insecure)
    tpl = args.viewer or VIEWER_TEMPLATES[0]
    r = client.get(tpl.format(seq=args.debug))
    if r is None:
        sys.exit('페이지를 받지 못했습니다.')
    print(f'주소: {r.url}  상태: {r.status_code}  인코딩: {r.encoding}')
    o_title, o_cat = outer_info(r.text)
    print(f'바깥 페이지 규정명: {o_title or "(없음)"}  /  편: {o_cat or "(없음)"}')
    trace = []
    got = extract_rule(client, r.text, r.url, trace=trace)
    print('--- 받은 페이지 (깊이, 조문 머리 수, 조문 글자 수, 주소) ---')
    for i, (depth, url, n, score, html) in enumerate(trace):
        out = f'debug_{args.debug}_{i}.html'
        with open(out, 'w', encoding='utf-8') as f:
            f.write(html)
        print(f'  [{i}] 깊이 {depth}  조문머리 {n:>3}  조문글자 {score:>6}  {url}  → {out}')
    print('--- 수집 결과 ---')
    if not got:
        print('규정으로 인식하지 못함')
    else:
        print(f'규정명: {got["title"] or "(없음)"}  /  분류: {got.get("category") or "(없음)"}  /  조문 글자 수: {body_score(got["text"])}'
              + ('  /  조문 형식 아님' if got.get('no_articles') else ''))
        print('\n'.join([l for l in got['text'].split('\n') if l.strip()][:12]))
        if FILE_DOWN:
            print(f"--- 첨부 받기 함수 {FILE_DOWN['function']} ({FILE_DOWN['source']}) ---")
            print(FILE_DOWN['code'][:800])
        print(f'--- 별표·서식 {len(got.get("attachments") or [])}개 ---')
        for a in (got.get('attachments') or [])[:10]:
            print(f"  {a['name']}  주소: {a.get('url') or '(없음)'}" + (f"  링크: {a['link']}" if a.get('link') else ''))


HIST_RE = re.compile(r'SEQ_HISTORY', re.I)
HIST_LIST_GUESSES = [
    '/lmxsrv/law/lawHistoryList.srv?SEQ={seq}', '/lmxsrv/law/lawHistory.srv?SEQ={seq}',
    '/lmxsrv/law/historyList.srv?SEQ={seq}', '/lmxsrv/law/lawHistoryView.srv?SEQ={seq}',
    '/lmxsrv/law/lawRevision.srv?SEQ={seq}', '/lmxsrv/law/lawYeonhyeok.srv?SEQ={seq}',
]


def history_probe(args):
    """규정 개정 판(SEQ_HISTORY) 목록을 어디서 얻을 수 있는지 확인한다(문제 확인용).
    결과를 history_probe.txt와 history_probe_*.html로 저장한다."""
    client = Client(args.base, 0.3, verify=not args.insecure)
    seq = args.history_probe
    out = []

    def say(*a):
        line = ' '.join(str(x) for x in a)
        print(line)
        out.append(line)

    def hist_context(name, html, limit=12):
        hits = [m.start() for m in HIST_RE.finditer(html or '')]
        say(f'  SEQ_HISTORY 표시 {len(hits)}곳')
        for pos in hits[:limit]:
            say('   …' + re.sub(r'\s+', ' ', html[max(0, pos - 160):pos + 160]) + '…')
        nums = sorted(set(int(x) for x in re.findall(r'SEQ_HISTORY\W{0,6}(\d+)', html or '', re.I)))
        if nums:
            say(f'  찾은 SEQ_HISTORY 번호 {len(nums)}개: {nums[:40]}')
        return nums

    def save(name, html):
        fn = f'history_probe_{name}.html'
        with open(fn, 'w', encoding='utf-8') as f:
            f.write(html or '')
        return fn

    say(f'=== 1) 현재 규정 보기 SEQ={seq} ===')
    r = client.get(f'/lmxsrv/law/lawFullView.srv?SEQ={seq}')
    if r is not None:
        say(f'  주소 {r.url} 상태 {r.status_code} 길이 {len(r.text)} → {save("current", r.text)}')
        hist_context('current', r.text)
        soup = BeautifulSoup(r.text, 'html.parser')
        for fr in soup.find_all(['iframe', 'frame']):
            src = fr.get('src')
            if src:
                rr = client.get(urljoin(r.url, src))
                if rr is not None:
                    say(f'  안쪽 프레임 {rr.url} 상태 {rr.status_code} 길이 {len(rr.text)} → {save("frame_" + str(len(out)), rr.text)}')
                    hist_context('frame', rr.text)
        for sel in soup.find_all('select'):
            opts = [(o.get('value'), o.get_text(' ', strip=True)) for o in sel.find_all('option')]
            say(f'  선택 상자 name={sel.get("name")} id={sel.get("id")} 항목 {len(opts)}개: {opts[:8]}')

    say('\n=== 2) 개정 이력 목록 주소 추측 ===')
    for tpl in HIST_LIST_GUESSES:
        r = client.get(tpl.format(seq=seq))
        if r is None:
            continue
        say(f'  {tpl.format(seq=seq)} → 상태 {r.status_code} 길이 {len(r.text)}')
        if r.status_code == 200 and HIST_RE.search(r.text):
            save('guess', r.text)
            hist_context('guess', r.text)

    say('\n=== 3) 최신제·개정정보 목록 ===')
    r = client.get(START_PATH)
    if r is not None:
        soup = BeautifulSoup(r.text, 'html.parser')
        cands = []
        for a in soup.find_all('a'):
            t = a.get_text(' ', strip=True)
            href = a.get('href') or ''
            onclick = a.get('onclick') or ''
            if re.search(r'제\s*·?\s*개정|규정정보|최신', t):
                cands.append((t, href, onclick))
        say(f'  메인에서 찾은 메뉴 {len(cands)}개')
        for t, href, oc in cands[:15]:
            say(f'   [{t}] href={href[:150]} onclick={oc[:150]}')
        tried = set()
        for t, href, oc in cands:
            m = re.search(r"(/lmxsrv/[^'\"\s)]+)", href + ' ' + oc)
            if not m or m.group(1) in tried:
                continue
            tried.add(m.group(1))
            rr = client.get(m.group(1))
            if rr is None:
                continue
            say(f'  {m.group(1)} → 상태 {rr.status_code} 길이 {len(rr.text)} → {save("list_" + str(len(tried)), rr.text)}')
            hist_context('list', rr.text, limit=4)
            forms = BeautifulSoup(rr.text, 'html.parser').find_all('form')
            for fm in forms[:3]:
                say(f'   form action={fm.get("action")} method={fm.get("method")} 입력={[i.get("name") for i in fm.find_all("input")][:15]}')
            scripts = re.findall(r'function\s+(\w*(?:page|Page|list|List|search|Search|go|Go)\w*)\s*\([^)]*\)\s*\{[^}]{0,300}', rr.text)
            for sc in scripts[:6]:
                say(f'   스크립트 함수: {sc}')
            if len(tried) >= 6:
                break

    hist = args.history_id
    if hist:
        say(f'\n=== 4) 과거 판 SEQ={seq}&SEQ_HISTORY={hist} ===')
        r = client.get(f'/lmxsrv/law/lawFullView.srv?SEQ={seq}&SEQ_HISTORY={hist}')
        if r is not None:
            say(f'  상태 {r.status_code} 길이 {len(r.text)} → {save("old", r.text)}')
            got = extract_rule(client, r.text, r.url)
            if got:
                lines = [l for l in got['text'].split('\n') if l.strip()]
                say(f'  규정명 {got["title"]} / 조문 글자 {body_score(got["text"])}')
                for l in lines[:6]:
                    say('   ' + l[:120])
                dates = re.findall(r'(\d{4})\s*[.\-년]\s*(\d{1,2})\s*[.\-월]\s*(\d{1,2})', r.text)
                say(f'  페이지 속 날짜(앞 10개): {[".".join(d) for d in dates[:10]]}')
    with open('history_probe.txt', 'w', encoding='utf-8') as f:
        f.write('\n'.join(out))
    print('\n결과를 history_probe.txt에 저장했습니다. 이 파일을 보내 주세요.')


def history_probe2(args):
    """조항 연혁(joHistory)·개정정보(lawRevisionInfo)·최신제개정 메뉴 화면을 받아 저장한다(문제 확인용).
    결과는 history_probe2.txt와 history_probe2_*.html"""
    client = Client(args.base, 0.3, verify=not args.insecure)
    seq, art = args.history_probe2, str(args.article or 1)
    out = []

    def say(*a):
        line = ' '.join(str(x) for x in a)
        print(line)
        out.append(line)

    def save(name, html):
        fn = f'history_probe2_{name}.html'
        with open(fn, 'w', encoding='utf-8') as f:
            f.write(html or '')
        return fn

    def text_of(html, n=3000):
        soup = BeautifulSoup(html or '', 'html.parser')
        for t in soup(['script', 'style']):
            t.decompose()
        return re.sub(r'\n\s*\n+', '\n', soup.get_text('\n', strip=True))[:n]

    r = client.get(f'/lmxsrv/law/lawFullView.srv?SEQ={seq}')
    cur = re.search(r'SEQ_HISTORY=(\d+)', r.text).group(1) if r is not None and re.search(r'SEQ_HISTORY=(\d+)', r.text) else ''
    say(f'=== 현재 판 SEQ_HISTORY={cur} ===')
    r = client.get(f'/lmxsrv/law/lawFullContent.srv?SEQ={seq}&SEQ_HISTORY={cur}')
    html = r.text if r is not None else ''
    m = re.search(r'제\s*' + art + r'\s*조(?!\s*의)', html)
    say(f'본문에서 제{art}조 위치: {m.start() if m else "못 찾음"}')
    links = []
    if m:
        # 제N조 앞뒤의 조항 연혁 링크(가까운 것부터)
        for jm in re.finditer(r"joHistory\.srv\?([^'\"]+)", html):
            links.append((abs(jm.start() - m.start()), jm.start() > m.start(), jm.group(1)))
        links.sort()
    for dist, after, q in links[:2]:
        say(f'\n=== 조항 연혁 {q} (거리 {dist}, {"뒤" if after else "앞"}) ===')
        rr = client.get('/lmxsrv/law/joHistory.srv?' + q.replace('&amp;', '&'))
        if rr is None:
            continue
        fn = save('jo_' + re.search(r'SEQ_CONTENTS=(\d+)', q).group(1), rr.text)
        say(f'  상태 {rr.status_code} 길이 {len(rr.text)} → {fn}')
        say(text_of(rr.text))
        say('  링크·함수: ' + ' | '.join(sorted(set(re.findall(r"(\w+\.srv\?[^'\"\s<>]{0,120})", rr.text)))[:20]))
        frs = BeautifulSoup(rr.text, 'html.parser').find_all(['iframe', 'frame'])
        for fr in frs[:3]:
            src = fr.get('src')
            if src:
                r3 = client.get(urljoin(rr.url, src))
                if r3 is not None:
                    say(f'  안쪽 프레임 {r3.url} → {save("jo_frame_" + str(len(out)), r3.text)}')
                    say(text_of(r3.text))
    say(f'\n=== 담당부서 및 개정정보 lawRevisionInfo.srv?SEQ_HISTORY={cur} ===')
    r = client.get(f'/lmxsrv/law/lawRevisionInfo.srv?SEQ_HISTORY={cur}')
    if r is not None:
        say(f'  상태 {r.status_code} → {save("revinfo", r.text)}')
        say(text_of(r.text, 2000))
    say('\n=== 메인 화면 메뉴 함수 ===')
    r = client.get(START_PATH)
    if r is not None:
        for fm in re.finditer(r'function\s+menu_go\s*\([^)]*\)\s*\{', r.text):
            say(r.text[fm.start():fm.start() + 1500])
        for src in re.findall(r'<script[^>]+src="([^"]+)"', r.text)[:15]:
            rs = client.get(urljoin(r.url, src))
            if rs is not None and 'menu_go' in rs.text:
                i = rs.text.find('menu_go')
                say(f'  {src}:\n' + rs.text[max(0, i - 100):i + 1500])
    with open('history_probe2.txt', 'w', encoding='utf-8') as f:
        f.write('\n'.join(out))
    print('\n결과를 history_probe2.txt에 저장했습니다.')


# ---------------- 조문 연혁(과거 판 문구) ----------------
SHOWDATE_RE = re.compile(r"<script[^>]*>\s*showDate\(\s*'(\d{4})(\d{2})(\d{2})'[^)]*\)\s*;?\s*</script>", re.I)
DATE_ONLY_RE = re.compile(r'^\s*(\d{4})[-.](\d{2})[-.](\d{2})\s*$')
ART_HEAD_RE = re.compile(r'^\s*제\s*(\d+)\s*조(?:\s*의\s*(\d+))?\s*(?:\(([^()\n]{0,60})\))?')


def _date_text(html):
    """showDate('20040913', …) 스크립트를 '2004-09-13' 글자로 바꾼다(브라우저에서만 그려지는 날짜)."""
    return SHOWDATE_RE.sub(lambda m: f'{m.group(1)}-{m.group(2)}-{m.group(3)}', html or '')


def parse_jo_history(html):
    """조항 연혁 내용(joHistoryContent) → [{'date': 'YYYY-MM-DD', 'text': 조문 전문}] (오래된 판부터).
    날짜 머리가 있는 칸마다 그 판의 조문 문구가 있다. 표(머리 줄 + 내용 줄)와 칸별 묶음 둘 다 처리한다."""
    soup = BeautifulSoup(_date_text(html), 'html.parser')
    for t in soup(['script', 'style']):
        t.decompose()
    heads = [el for el in soup.find_all(True) if el.find(True) is None or el.name in ('td', 'th', 'div', 'span', 'p')]
    heads = [el for el in heads if DATE_ONLY_RE.match(el.get_text(' ', strip=True) or '')]
    # 같은 날짜를 감싼 바깥 요소가 겹치지 않게 가장 안쪽만
    heads = [h for h in heads if not any(o is not h and h in o.parents for o in heads)]
    seen, uniq = set(), []
    for h in heads:
        if id(h) not in seen:
            seen.add(id(h)); uniq.append(h)
    heads = uniq
    out = []

    def date_of(el):
        m = DATE_ONLY_RE.match(el.get_text(' ', strip=True))
        return f'{m.group(1)}-{m.group(2)}-{m.group(3)}'

    # 1) 표: 머리 칸들이 한 줄(tr)에 있고, 다음 줄에 같은 순서로 내용 칸
    rows = {}
    for h in heads:
        cell = h if h.name in ('td', 'th') else h.find_parent(['td', 'th'])
        tr = cell.find_parent('tr') if cell else None
        if tr is not None:
            rows.setdefault(id(tr), (tr, []))[1].append((cell, h))
    for tr, cells in rows.values():
        if len(cells) < 1:
            continue
        nxt = tr.find_next_sibling('tr')
        while nxt is not None and not nxt.get_text(strip=True):
            nxt = nxt.find_next_sibling('tr')
        if nxt is None:
            continue
        head_cells = tr.find_all(['td', 'th'], recursive=False)
        body_cells = nxt.find_all(['td', 'th'], recursive=False)
        if len(head_cells) != len(body_cells):
            continue
        for cell, h in cells:
            try:
                i = head_cells.index(cell)
            except ValueError:
                continue
            txt = html_to_text(body_cells[i]).strip()
            if txt:
                out.append({'date': date_of(h), 'text': txt})
        if out:
            break
    # 2) 칸별 묶음: 날짜 하나만 품은 가장 바깥 조상의 글이 그 판의 내용
    if not out:
        for h in heads:
            box = h
            for anc in h.parents:
                if anc.name in ('body', 'html', '[document]'):
                    break
                if sum(1 for x in heads if x is h or anc in x.parents) > 1:
                    break
                box = anc
            txt = html_to_text(box).strip()
            d = date_of(h)
            txt = re.sub(r'^\s*' + re.escape(d) + r'\s*', '', txt)
            if txt:
                out.append({'date': d, 'text': txt})
    out.sort(key=lambda v: v['date'])
    return out


def collect_rule_history(client, seq, old=None, log_sample=False):
    """규정 하나의 조문별 연혁. 현재 판 번호(SEQ_HISTORY)가 old와 같으면 그대로 돌려준다."""
    r = client.get(f'/lmxsrv/law/lawFullView.srv?SEQ={seq}')
    if r is None or r.status_code != 200:
        return None
    m = re.search(r'SEQ_HISTORY=(\d+)', r.text)
    if not m:
        return None
    hist = m.group(1)
    if old and old.get('hist') == hist and old.get('articles'):
        return old
    rc = client.get(f'/lmxsrv/law/lawFullContent.srv?SEQ={seq}&SEQ_HISTORY={hist}')
    if rc is None:
        return None
    ids = []
    for cm in re.finditer(r'joHistory\.srv\?[^\'"]*?SEQ_CONTENTS=(\d+)', rc.text):
        if cm.group(1) not in ids:
            ids.append(cm.group(1))
    if not ids:
        return {'seq': seq, 'hist': hist, 'dates': [], 'articles': []}
    # 연혁 날짜 범위(규정의 모든 판 날짜)는 첫 조항 연혁 화면의 선택 상자에서
    rj = client.get(f'/lmxsrv/law/joHistory.srv?SEQ={seq}&SEQ_HISTORY={hist}&SEQ_CONTENTS={ids[0]}')
    dates = sorted(set(re.findall(r'<option[^>]*value="(\d{8})"', rj.text if rj is not None else '')))
    lo, hi = (dates[0], dates[-1]) if dates else ('19000101', dt.date.today().strftime('%Y%m%d'))
    arts = []
    for cid in ids:
        rh = client.get(f'/lmxsrv/law/joHistoryContent.srv?SEQ={seq}&SEQ_CONTENTS={cid}&DATE_START={lo}&DATE_END={hi}')
        if rh is None or rh.status_code != 200:
            continue
        vers = parse_jo_history(rh.text)
        if not vers:
            continue
        hm = ART_HEAD_RE.match(vers[-1]['text'])
        key = (f'{int(hm.group(1))}-{int(hm.group(2))}' if hm.group(2) else str(int(hm.group(1)))) if hm else ''
        arts.append({'key': key, 'contents': cid, 'versions': vers})
        if log_sample and len(vers) > 1 and log_sample is True:
            log(f'    예) {key or cid}: 판 {len(vers)}개 ' + ', '.join(v['date'] for v in vers))
            log('      ' + vers[0]['text'].replace('\n', ' / ')[:150])
            log_sample = 'done'
    # 이어진 조(제43조·제43조의2…)의 연혁이 한 묶음으로 오므로, 판마다 자기 조 번호로 다시 나누고 겹친 판은 하나만
    groups = {}
    for a in arts:
        for v in a['versions']:
            hm = ART_HEAD_RE.match(v['text'])
            k = (f'{int(hm.group(1))}-{int(hm.group(2))}' if hm.group(2) else str(int(hm.group(1)))) if hm else a['key']
            g = groups.setdefault(k, {'key': k, 'contents': a['contents'], 'versions': [], '_seen': set()})
            sig = (v['date'], re.sub(r'\s+', '', v['text']))
            if sig not in g['_seen']:
                g['_seen'].add(sig)
                g['versions'].append(v)
    arts = []
    for g in groups.values():
        g.pop('_seen')
        g['versions'].sort(key=lambda v: v['date'])
        arts.append(g)
    return {'seq': seq, 'hist': hist, 'dates': [f'{d[:4]}-{d[4:6]}-{d[6:]}' for d in dates], 'articles': arts}


FILE_LINK_RE = re.compile(r"\(\s*['\"]?(\d+)['\"]?\s*,\s*['\"](\w+)['\"]\s*\)")
FILE_MAX = 15 * 1024 * 1024


def collect_files(args):
    """별표·서식 파일을 --files-dir/<파일번호>.<확장자>로 받는다(받아 둔 파일은 건너뜀).
    규정관리시스템은 휴대폰·학교 밖에서 파일 받기를 끊는 일이 있어, 받은 파일을 규정집 사이트에 함께 올려 앱이 바로 연다."""
    with open(args.rules_in or args.out, encoding='utf-8') as f:
        data = json.load(f)
    client = Client(args.base, args.delay, verify=not args.insecure)
    os.makedirs(args.files_dir, exist_ok=True)
    idx_path = os.path.join(args.files_dir, 'index.json')
    try:
        with open(idx_path, encoding='utf-8') as f:
            index = json.load(f).get('files', {})
    except (OSError, ValueError):
        index = {}
    todo = []
    for r in data['rules']:
        for a in r.get('attachments') or []:
            m = FILE_LINK_RE.search(str(a.get('link') or ''))
            if m:
                todo.append((r, a, m.group(1), m.group(2)))
    if args.limit:
        todo = todo[:args.limit]
    changed, failed, visited = [], 0, set()
    for i, (r, a, fseq, ftype) in enumerate(todo, 1):
        # 파일번호 폴더 안에 원래 이름으로 둔다(주소 끝이 파일 이름이라 휴대폰에서도 그 이름으로 받아진다)
        base = re.sub(r'[\\/:*?"<>|\s]+', '_', (a.get('name') or '').strip()).strip('._') or f'{fseq}.bin'
        fname = f'{fseq}/{base}'
        if fseq in index and os.path.exists(os.path.join(args.files_dir, fname)):
            continue
        if r.get('url') and r['url'] not in visited:  # 원래 화면을 먼저 열어 접속 기록(쿠키)을 만든다
            client.get(r['url'])
            visited.add(r['url'])
        res = client.post('/lmxsrv/fileDown.srv', {'FILE_SEQ': fseq, 'FILE_TYPE': ftype}, referer=r.get('url'))
        body = res.content if res is not None and res.status_code == 200 else b''
        ctype = (res.headers.get('Content-Type', '') if res is not None else '').lower()
        if not body or 'text/html' in ctype or body[:200].lstrip().lower().startswith((b'<!doctype', b'<html', b'<script')):
            failed += 1
            log(f"  [{i}/{len(todo)}] {r['title']} {a.get('name')}: 받지 못함 ({res.status_code if res is not None else '연결 실패'}, {ctype or '-'}, {len(body)}바이트)")
            continue
        if len(body) > FILE_MAX:
            log(f"  [{i}/{len(todo)}] {r['title']} {a.get('name')}: {len(body) // 1024 // 1024}MB라 올리지 않음")
            continue
        os.makedirs(os.path.join(args.files_dir, fseq), exist_ok=True)
        with open(os.path.join(args.files_dir, fname), 'wb') as f:
            f.write(body)
        index[fseq] = {'file': fname, 'name': a.get('name') or fname, 'rule': r['title'], 'size': len(body)}
        changed.append(fname)
        log(f"  [{i}/{len(todo)}] {r['title']} {a.get('name')}: {max(1, len(body) // 1024)}KB")
    with open(os.path.join(args.files_dir, '_changed.json'), 'w', encoding='utf-8') as f:
        json.dump(changed, f)
    with open(idx_path, 'w', encoding='utf-8') as f:
        json.dump({'updatedAt': dt.date.today().isoformat(), 'files': index}, f, ensure_ascii=False, separators=(',', ':'))
    log(f'별표·서식: {len(todo)}개 중 {len(changed)}개 새로 받음, {failed}개 실패 → {os.path.abspath(args.files_dir)}')
    if todo and failed == len(todo):
        sys.exit('별표·서식 파일을 하나도 받지 못했습니다.')


def collect_history(args):
    """rules.json의 규정마다 조문 연혁을 받아 --history-dir/<SEQ>.json으로 저장(바뀐 규정만)."""
    want = set(s.strip() for s in (args.history_seqs or '').split(',') if s.strip())
    src = args.rules_in or args.out
    if os.path.exists(src):
        with open(src, encoding='utf-8') as f:
            rules = json.load(f)['rules']
    elif want:  # 규정 목록 파일 없이 번호만으로(시험용)
        rules = [{'seq': s, 'title': f'SEQ {s}'} for s in sorted(want)]
    else:
        sys.exit(f'규정 목록 파일이 없습니다: {src}')
    client = Client(args.base, args.delay, verify=not args.insecure)
    os.makedirs(args.history_dir, exist_ok=True)
    todo = [r for r in rules if str(r.get('seq') or '').isdigit() and (not want or str(r['seq']) in want)]
    if args.limit:
        todo = todo[:args.limit]
    changed = 0
    changed_seqs = []
    for i, r in enumerate(todo, 1):
        path = os.path.join(args.history_dir, f"{r['seq']}.json")
        old = None
        if os.path.exists(path) and not args.history_full:
            try:
                with open(path, encoding='utf-8') as f:
                    old = json.load(f)
            except ValueError:
                old = None
        got = collect_rule_history(client, r['seq'], old, log_sample=bool(want))
        if got is None:
            log(f"  [{i}/{len(todo)}] {r['title']}: 받지 못함")
            continue
        if got is old:
            continue
        got['title'] = r['title']
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(got, f, ensure_ascii=False, separators=(',', ':'))
        changed += 1
        changed_seqs.append(str(r['seq']))
        nv = sum(len(a['versions']) for a in got['articles'])
        log(f"  [{i}/{len(todo)}] {r['title']}: 판 날짜 {len(got['dates'])}개, 조문 {len(got['articles'])}개, 조문 판 {nv}개")
    # 업로드용: 이번에 바뀐 규정 목록과 전체 색인(앱이 연혁 파일이 있는 규정을 알 수 있게)
    with open(os.path.join(args.history_dir, '_changed.json'), 'w', encoding='utf-8') as f:
        json.dump(changed_seqs, f)
    index = {}
    for fn in os.listdir(args.history_dir):
        if re.match(r'^\d+\.json$', fn):
            try:
                with open(os.path.join(args.history_dir, fn), encoding='utf-8') as f:
                    d = json.load(f)
                index[d['seq']] = {'title': d.get('title', ''), 'hist': d.get('hist', ''),
                                   'from': (d.get('dates') or [''])[0], 'to': (d.get('dates') or [''])[-1],
                                   'articles': len(d.get('articles') or [])}
            except (ValueError, KeyError, OSError):
                pass
    with open(os.path.join(args.history_dir, 'index.json'), 'w', encoding='utf-8') as f:
        json.dump({'updatedAt': dt.date.today().isoformat(), 'rules': index}, f, ensure_ascii=False, separators=(',', ':'))
    log(f'조문 연혁: 규정 {len(todo)}건 중 {changed}건 새로 받음 → {os.path.abspath(args.history_dir)}')


def main():
    ap = argparse.ArgumentParser(description='청주대학교 규정관리시스템 규정 전문 수집기')
    ap.add_argument('--base', default=DEFAULT_BASE, help='규정관리시스템 주소 (기본: %(default)s)')
    ap.add_argument('--out', default=os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'data', 'rules.json'),
                    help='저장할 JSON 경로 (기본: rules/data/rules.json)')
    ap.add_argument('--viewer', help='규정 보기 주소 형식. 예: "/lmxsrv/law/lawFullView.srv?SEQ={seq}"')
    ap.add_argument('--scan', help='수집할 SEQ 범위. 예: 1-2000')
    ap.add_argument('--no-discover', action='store_true', help='목록 탐색을 건너뛰고 SEQ 스캔만')
    ap.add_argument('--max-pages', type=int, default=200, help='목록 탐색 최대 페이지 수')
    ap.add_argument('--max-miss', type=int, default=300, help='범위 미지정 스캔 시 연속 실패 허용 횟수')
    ap.add_argument('--limit', type=int, default=0, help='최대 수집 규정 수 (시험용)')
    ap.add_argument('--delay', type=float, default=0.5, help='요청 간 대기(초)')
    ap.add_argument('--insecure', action='store_true', help='서버 인증서 검증 생략 (인증서 오류가 날 때만)')
    ap.add_argument('--debug', type=int, metavar='SEQ', help='해당 SEQ 페이지의 규정명 후보와 본문 앞부분만 출력 (문제 확인용)')
    ap.add_argument('--history-probe', type=int, metavar='SEQ', help='개정 판(SEQ_HISTORY) 목록을 얻을 곳을 확인 (문제 확인용)')
    ap.add_argument('--history-id', type=int, help='--history-probe와 함께: 이 SEQ_HISTORY 판도 받아 봄')
    ap.add_argument('--history-probe2', type=int, metavar='SEQ', help='조항 연혁·개정정보 화면 확인 (문제 확인용)')
    ap.add_argument('--article', type=int, help='--history-probe2와 함께: 조 번호')
    ap.add_argument('--history-dir', help='조문 연혁(과거 판 문구)을 이 폴더에 규정별로 저장 (예: rules/data/history)')
    ap.add_argument('--history-seqs', help='--history-dir와 함께: 이 SEQ만 (쉼표로 구분, 예: 23)')
    ap.add_argument('--history-full', action='store_true', help='--history-dir와 함께: 받아 둔 연혁도 다시 받기')
    ap.add_argument('--rules-in', help='--history-dir·--files-dir와 함께: 규정 목록 파일 (기본: --out 파일)')
    ap.add_argument('--files-dir', help='별표·서식 파일을 이 폴더에 받기 (--rules-in 규정 목록 기준)')
    ap.add_argument('--from-dir', help='브라우저로 저장한 규정 HTML/TXT 파일 폴더에서 추출')
    args = ap.parse_args()

    if args.debug:
        return debug_page(args)
    if args.history_probe:
        return history_probe(args)
    if args.history_probe2:
        return history_probe2(args)
    if args.files_dir:
        return collect_files(args)
    if args.history_dir and (args.history_seqs or args.rules_in):
        return collect_history(args)

    if args.from_dir:
        rules = from_dir(args.from_dir)
        source = f'저장한 파일 ({os.path.basename(os.path.abspath(args.from_dir))})'
    else:
        rules = crawl(args)
        source = f'{args.base}{START_PATH}'

    if not rules:
        sys.exit('수집된 규정이 없습니다. --viewer, --scan 옵션 또는 --from-dir 방식을 시도해 주세요.')

    rules.sort(key=lambda r: (r['category'], r['title']))
    data = {
        'source': source,
        'fetchedAt': dt.datetime.now().astimezone().isoformat(timespec='seconds'),
        'rules': rules,
    }
    if FILE_DOWN:
        data['fileDown'] = FILE_DOWN
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    log(f'완료: 규정 {len(rules)}건 → {os.path.abspath(args.out)}')
    if len(rules) < 30 and not args.from_dir and not args.limit:
        log('※ 수집된 규정이 예상보다 적습니다. 브라우저로 규정 하나를 열어 주소창의 SEQ 번호를 확인한 뒤\n'
            '  --scan 1-5000 처럼 범위를 넓히거나, 그 주소 형식을 --viewer 로 지정해 다시 실행해 보세요.')


if __name__ == '__main__':
    main()
