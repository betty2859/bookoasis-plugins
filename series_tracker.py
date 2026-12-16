# -*- coding: utf-8 -*-
"""시리즈 추적 센터 - 연재/완결/휴재, 최근 업데이트, 읽는 중, 찜 시리즈 통합.

series_summary(코어 유지 테이블)를 기반으로 빠르게 집계하고
30분 캐시한다. 빠진 권 찾기(missing_volumes), 새 책 알림(group_new_books/
webhook)과 겹치지 않게 '시리즈 단위 상태판'만 담당한다.
publication_status: 0=연재, 1=휴재, 2=완결 (코어 detail 배지와 동일).

외부 검증: 표시 항목 전체(최대 2,000개)에 외부 플랫폼 상태를 대조한다.
기본은 카카오페이지/리디/네이버웹툰이고, 거기서 못 찾으면 네이버시리즈/
원스토리/레진코믹스/봄툰/미스터블루/마나부/북큐브/탑툰/투믹스 순으로
이어서 찾는다(확정되면 멈춤). 교보문고는 완결 표시만 확정할 수 있어
수동 선택/교보 보관함일 때만 쓴다. 알라딘/예스24는 시리즈 상태 필드가
없어(권 단위 서점) 넣지 않았다. 보관함 이름에 플랫폼명이 있으면 그
플랫폼으로 먼저 검증한다. 제목 끝 "(숫자)" ID가 있으면 카카오
series_id/네이버 titleId로 직접 조회하고, 없으면 정규화 제목(+작가)으로
검색해 정확히 일치할 때만 확정한다. 결과는 시리즈별 24시간 캐시하며,
캐시에 있는 항목은 상한을 소모하지 않는다. 한 번의 집계에서 새로 외부
조회하는 항목만 600개로 제한해(나머지는 다음 집계에서 채움) 70만 권
규모에서도 외부 사이트에 몰리지 않게 한다. 낮은 신뢰도·미발견 항목은
관리자가 검색 제목·작가·플랫폼·외부 ID를 고쳐 다시 검증할 수 있고,
외부 ID는 전 플랫폼에서 직접 조회할 수 있고 작품 URL을 붙여넣어도
ID를 뽑아 쓴다(ID 조회는 작가 메타가 틀려도 신뢰도 100). 제목 검색에서
작가가 서로 다르면 동명 오탐 방지를 위해 확정하지 않고 확인 필요로
돌리며, 관리자가 ID를 넣거나 같은 작품임을 확인하면 확정된다.
검증에 성공한 검색어만 실제 메타를 바꾸지 않는 별칭으로 저장해
재사용한다. 메타 수정은 관리자만, 신뢰도 95% 이상(ID 일치 100%,
제목·작가 일치 95%, 또는 관리자가 같은 작품임을 확인한 수동 확정 95%)
불일치만, 미리보기 확인 후 시리즈 전체 권의 publication_status를
바꾼다. 휴재를 구분할 수 있는 플랫폼(네이버웹툰/원스토리/레진/마나부/
탑툰)만 메타 휴재와의 불일치를 확정하고, 나머지는 메타 휴재 + 외부
연재를 불일치로 치지 않는다. 마나부는 전체이용가(GENERAL)만 조회한다.
"""
import hashlib
import html as _html
import json
import re
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from difflib import SequenceMatcher

from plugins.metadata.base import BaseMetadataProvider

CACHE_KEY = "report:v10"
DISPLAY_LIMIT = 300     # 메인 목록 표시 상한 (하단 패널 제거 후 120 -> 300)
STALLED_LIMIT = 120     # 오래 멈춘 연재 표시 상한 (60 -> 120)
CACHE_TTL = 30 * 60
EXT_TTL = 24 * 60 * 60
EXT_FAIL_TTL = 60 * 60
EXT_MAX = 2000          # 표시 항목 중 검증 대상 상한 (캐시 포함)
EXT_NET_MAX = 600       # 한 집계에서 새로 외부 조회할 상한 (캐시 제외)
EXT_WORKERS = 12
_COMPUTE_LOCK = threading.Lock()
_OVERRIDE_LOCK = threading.Lock()
_OVERRIDE_CONFIG_KEY = "manual_verify_overrides"
_MANUAL_PLATFORMS = {"", "auto", "kakao", "ridi", "naver", "naver_series",
                     "onestory", "lezhin", "bomtoon", "mrblue", "manaboo",
                     "bookcube", "toptoon", "toomics", "kyobo"}
# 외부 ID/URL 직접 조회를 지원하는 플랫폼 전부. ID 형식은 플랫폼마다
# 다르다(숫자 ID, 레진/봄툰/탑툰 alias, 교보 E... 등). URL을 붙여넣으면
# 플랫폼을 자동 판별하고 ID만 뽑아 쓴다.
_ID_PLATFORMS = {"kakao", "ridi", "naver", "naver_series", "onestory",
                 "lezhin", "bomtoon", "mrblue", "manaboo", "bookcube",
                 "toptoon", "toomics", "kyobo"}
STATUS = {"0": "연재", "1": "휴재", "2": "완결"}
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
_ID_RE = re.compile(r"\((\d{6,})\)\s*$")
_WEB_LIB_HINTS = ("웹소설", "웹툰", "만화", "로맨스", "판타지", "무협", "라이트", "소설")

_BASE = """
    SELECT ss.series_key AS series_name, ss.library_id, ss.series_book_count AS book_count,
           ss.latest_added, ss.representative_book_id AS book_id,
           l.name AS lib_name, COALESCE(l.content_kind,'') AS content_kind,
           b.author, b.title AS rep_title, COALESCE(b.publication_status,'') AS status,
           b.score
    FROM series_summary ss
    JOIN libraries l ON l.id = ss.library_id
    LEFT JOIN books b ON b.id = ss.representative_book_id
"""


def _num(v):
    try:
        return int(v or 0)
    except Exception:
        return 0


def _item(r, extra=None):
    d = {
        "series_name": r.get("series_name") or "",
        "library_id": r.get("library_id"),
        "lib_name": r.get("lib_name") or "",
        "content_kind": r.get("content_kind") or "",
        "book_id": r.get("book_id"),
        "book_count": _num(r.get("book_count")),
        "latest_added": str(r.get("latest_added") or ""),
        "author": r.get("author") or "",
        "status": STATUS.get(str(r.get("status") or ""), ""),
        "status_code": str(r.get("status") or ""),
    }
    if extra:
        d.update(extra)
    return d


def _clean_title(name):
    """검색용 제목: 끝 ID 제거, '_'를 공백으로, 상태 태그 제거."""
    t = _ID_RE.sub("", str(name or "")).strip()
    t = re.sub(r"\[\s*(휴재|완결|연재|연재중|완결작)\s*\]", "", t)
    t = t.replace("_", " ")
    return re.sub(r"\s+", " ", t).strip(" -·:")


def _norm(text):
    """비교용 정규화: 공백·구두점·기호 제거, 소문자화.
    '정령사_ 나타르 전기'와 '정령사: 나타르 전기'가 같아진다."""
    t = unicodedata.normalize("NFKC", _clean_title(text)).lower()
    return re.sub(r"[^0-9a-z가-힣]", "", t)


def _ext_id(name):
    m = _ID_RE.search(str(name or ""))
    return m.group(1) if m else ""


def _http(url, headers=None, timeout=6):
    h = {"User-Agent": _UA, "Accept-Language": "ko-KR,ko;q=0.9"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "ignore")


def _http_post(url, body, headers=None, timeout=8):
    h = {"User-Agent": _UA, "Accept-Language": "ko-KR,ko;q=0.9"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=body, headers=h, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "ignore")


def _strip_tags(text):
    return re.sub(r"\s+", " ", _html.unescape(
        re.sub(r"<[^>]+>", " ", str(text or "")))).strip()


def _candidate_title(text):
    """외부 후보 제목 정제: 앞뒤 대괄호 태그([독점]/[단행본]/[BL] 등)와
    말미 권수 표기를 떼어 정규화 비교가 되게 한다."""
    t = _strip_tags(text)
    t = re.sub(r"^\s*\[[^\]]{1,20}\]\s*", "", t)
    t = re.sub(r"\s*\[[^\]]{1,20}\]\s*$", "", t)
    # 말미 영문 부제 표기 제거 (예: 페이백(PAYBACK))
    t = re.sub(r"\s*\([A-Za-z0-9][A-Za-z0-9 .&'_-]{0,40}\)\s*$", "", t)
    t = re.sub(r"\s*[.·]\s*\d+\s*(권)?\s*$", "", t)
    return t.strip(" -·:")


def _ext_result(source, ext_id, title, code, confidence, count=0, updated="",
                url="", can_hiatus=False, unit_rank=1, method="title",
                author=""):
    return {
        "source": source, "ext_id": str(ext_id or ""),
        "ext_title": _candidate_title(title),
        "ext_author": _strip_tags(author),
        "ext_status_code": code, "ext_status": STATUS.get(code, ""),
        "confidence": confidence, "method": method,
        "ext_updated": str(updated or "")[:10], "ext_count": _num(count),
        "url": url or "", "can_hiatus": bool(can_hiatus),
        "_unit_rank": unit_rank,
    }


def _agree(meta, ext):
    """메타 상태와 외부 상태의 일치 여부. 휴재를 구분 못 하는 플랫폼의
    '연재'는 메타 휴재와 불일치로 확정하지 않는다(None)."""
    code = str((ext or {}).get("ext_status_code") or "")
    if meta in ("0", "1", "2") and code:
        if meta == "1" and code == "0" and not (ext or {}).get("can_hiatus"):
            return None
        return meta == code
    return None


def _kakao_headers(query=""):
    return {"Origin": "https://page.kakao.com",
            "Referer": "https://page.kakao.com/search/result?" +
                       urllib.parse.urlencode({"keyword": query})}


def _kakao_status(content):
    on = str(content.get("on_issue") or "").upper()
    if on in ("Y", "P"):
        return "0", "연재"
    if on == "N":
        return "2", "완결"
    return "", ""


def _kakao_result(content, method, confidence):
    code, label = _kakao_status(content)
    sid = str(content.get("series_id") or content.get("id") or "")
    return {
        "source": "카카오페이지", "ext_id": sid,
        "ext_title": str(content.get("title") or "").strip(),
        "ext_author": _strip_tags(content.get("authors") or ""),
        "ext_status_code": code, "ext_status": label,
        "confidence": confidence, "method": method,
        "ext_updated": str(content.get("last_slide_added_dt") or "")[:10],
        "ext_count": _num(content.get("on_sale_count")),
        "url": f"https://page.kakao.com/content/{sid}" if sid else "",
        "can_hiatus": False,
    }


def _kakao_by_id(sid):
    url = ("https://bff-page.kakao.com/api/gateway/api/v1/content/overview?" +
           urllib.parse.urlencode({"series_id": sid}))
    data = json.loads(_http(url, _kakao_headers()))
    content = (data.get("result") or {}).get("content") or {}
    if not content.get("title"):
        return None
    return _kakao_result(content, "id", 100)


def _kakao_search(title, author, lib_name):
    category = 10 if any(h in lib_name for h in ("웹툰", "만화")) else 11
    params = urllib.parse.urlencode({
        "keyword": title, "category_uid": category, "is_complete": "false",
        "sort_type": "ACCURACY", "page": 0, "size": 20})
    url = f"https://bff-page.kakao.com/api/gateway/api/v2/search/series?{params}"
    data = json.loads(_http(url, _kakao_headers(title)))
    items = ((data.get("result") or {}).get("list")) or []
    return _pick_candidate(
        items, title, author,
        title_of=lambda i: i.get("title"),
        author_of=lambda i: i.get("authors"),
        make=lambda i, conf: _kakao_result(i, "title", conf))


def _ridi_search(title, author):
    url = "https://ridibooks.com/search?" + urllib.parse.urlencode({"q": title})
    text = _http(url, {"Referer": "https://ridibooks.com/"}, timeout=8)
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', text, re.S)
    if not m:
        return None
    data = json.loads(m.group(1))
    cells = ((((data.get("props") or {}).get("pageProps") or {})
              .get("gridData") or {}).get("riGrid", {}).get("grid", {})
             .get("cells", []))
    books = []
    for cell in cells:
        bc = cell.get("cell__SearchBookListWithTab") if isinstance(cell, dict) else None
        if bc:
            books.extend(bc.get("books") or [])

    def make(item, conf):
        book = item.get("book") or {}
        ser = book.get("series") or {}
        done = ser.get("isCompleted")
        rid = str(item.get("id") or ser.get("id") or book.get("id") or "")
        return {
            "source": "리디", "ext_id": rid,
            "ext_title": str(ser.get("title") or book.get("title") or "").strip(),
            "ext_author": ", ".join(
                str(a.get("name") or "") for a in (book.get("authors") or [])
                if isinstance(a, dict) and a.get("name")),
            "ext_status_code": "2" if done else "0",
            "ext_status": "완결" if done else "연재",
            "confidence": conf, "method": "title",
            "ext_updated": "", "ext_count": _num(ser.get("totalEpisodeCount")),
            "url": f"https://ridibooks.com/books/{rid}" if rid else "",
            "can_hiatus": False,
        }

    return _pick_candidate(
        books, title, author,
        title_of=lambda i: ((i.get("book") or {}).get("series") or {}).get("title")
                           or (i.get("book") or {}).get("title"),
        author_of=lambda i: ", ".join(
            str(a.get("name") or "") for a in ((i.get("book") or {}).get("authors") or [])
            if isinstance(a, dict)),
        make=make)

def _naver_result(item, method, confidence):
    finished = bool(item.get("finished"))
    rest = bool(item.get("rest"))
    code, label = ("2", "완결") if finished else ("1", "휴재") if rest else ("0", "연재")
    tid = str(item.get("titleId") or "")
    date = str(item.get("lastArticleServiceDate") or "")
    if re.match(r"^\d{2}\.\d{2}\.\d{2}$", date):
        date = "20" + date.replace(".", "-")
    return {
        "source": "네이버웹툰", "ext_id": tid,
        "ext_title": str(item.get("titleName") or "").strip(),
        "ext_author": _strip_tags(item.get("displayAuthor") or ", ".join(
            str(a.get("name") or "") for a in (item.get("communityArtists") or [])
            if isinstance(a, dict))),
        "ext_status_code": code, "ext_status": label,
        "confidence": confidence, "method": method,
        "ext_updated": date,
        "ext_count": _num(item.get("articleTotalCount") or item.get("totalCount")),
        "url": f"https://comic.naver.com/webtoon/list?titleId={tid}" if tid else "",
        "can_hiatus": True,
    }


def _naver_headers():
    return {"Referer": "https://comic.naver.com/"}


def _naver_by_id(tid):
    # 제목 끝 "(858602)"가 네이버 titleId다. info API가 finished/rest를 준다.
    url = ("https://comic.naver.com/api/article/list/info?" +
           urllib.parse.urlencode({"titleId": tid}))
    data = json.loads(_http(url, _naver_headers()))
    if not data.get("titleName"):
        return None
    return _naver_result(data, "id", 100)


def _naver_search(title, author):
    url = ("https://comic.naver.com/api/search/all?" +
           urllib.parse.urlencode({"keyword": title}))
    data = json.loads(_http(url, _naver_headers(), timeout=8))
    items = ((data.get("searchWebtoonResult") or {}).get("searchViewList")) or []
    return _pick_candidate(
        items, title, author,
        title_of=lambda i: i.get("titleName"),
        author_of=lambda i: i.get("displayAuthor") or ", ".join(
            str(a.get("name") or "") for a in (i.get("communityArtists") or [])
            if isinstance(a, dict)),
        make=lambda i, conf: _naver_result(i, "title", conf))


def _author_overlap(want_author, cand_author):
    """작가 표기 겹침 여부. 한쪽이 비면 판단 불가(None).
    '사와타 요네' vs '유성'처럼 둘 다 있는데 겹치는 토큰이 없으면
    동명 다른 작품일 수 있어 False. 영문/한글 표기 차이도 False가
    되므로, 그 경우는 관리자가 ID/같은 작품 확인으로 확정한다."""
    want = _norm(want_author)
    cand = _norm(cand_author)
    if not want or not cand:
        return None
    if want in cand or cand in want:
        return True
    tokens = [t for t in re.split(r"[^0-9a-z가-힣]+",
                                  unicodedata.normalize("NFKC", str(want_author)).lower())
              if len(t) >= 2]
    return any(_norm(t) in cand for t in tokens)


def _pick_candidate(items, title, author, title_of, author_of, make):
    """정규화 제목 정확 일치(+작가 일치)만 확정. 같은 제목 후보들의
    상태가 서로 다르면(리디 화/권 판본 등) ambiguous로 돌려준다.
    제목은 같은데 작가가 서로 다르면 동명 오탐일 수 있어 확정하지
    않고 ambiguous(작가 불일치)로 돌려준다. 메타 작가가 틀린 경우
    관리자가 외부 ID를 넣거나 같은 작품임을 확인하면 확정된다."""
    want, want_author = _norm(title), _norm(author)
    exact = []
    best = None
    for item in items or []:
        cand_title = title_of(item) or ""
        if not cand_title:
            continue
        ratio = SequenceMatcher(None, want, _norm(cand_title)).ratio() if want else 0
        cand_author = author_of(item) or ""
        overlap = _author_overlap(author, cand_author)
        author_hit = overlap is True
        if _norm(cand_title) == want:
            cand = make(item, 95 if author_hit else 85)
            if overlap is False:
                cand["author_mismatch"] = True
            exact.append(cand)
        elif ratio >= 0.92 and author_hit and (best is None or ratio > best[0]):
            best = (ratio, make(item, 75))
    if exact:
        # 작가까지 일치한 후보를 제목만 일치한 후보보다, 연재본(화/회)을
        # 단행본(권)보다 우선한다. 그래도 상태가 갈리면 확정하지 않는다.
        top_conf = max(e["confidence"] for e in exact)
        exact = [e for e in exact if e["confidence"] == top_conf]
        best_rank = min(e.get("_unit_rank", 1) for e in exact)
        exact = [e for e in exact if e.get("_unit_rank", 1) == best_rank]
        statuses = {e["ext_status_code"] for e in exact if e["ext_status_code"]}
        if len(statuses) > 1:
            top = dict(exact[0], ext_status="", ext_status_code="",
                       state="ambiguous",
                       note=f"같은 제목 판본 {len(exact)}개의 상태가 서로 달라요")
            top.pop("_unit_rank", None)
            return top
        result = dict(exact[0])
        result.pop("_unit_rank", None)
        if result.get("author_mismatch"):
            # 상태는 보관하되 확정으로 쓰지 않는다. agree/메타 수정은
            # ext_status_code가 비어 있어 자동으로 막히고, 수동 확정
            # (같은 작품 확인/외부 ID)에서만 되살린다.
            result["_pending_status_code"] = result.get("ext_status_code") or ""
            result["_pending_status"] = result.get("ext_status") or ""
            result["ext_status_code"] = ""
            result["ext_status"] = ""
            result["state"] = "ambiguous"
            result["note"] = (
                f"제목은 같지만 작가가 달라요 (메타 {author} ≠ 외부 "
                f"{result.get('ext_author') or '미상'}). 동명 다른 작품이거나 "
                f"메타 작가가 틀린 경우예요. 작품 URL/외부 ID를 넣거나 "
                f"같은 작품임을 확인해 주세요")
        return result
    if best:
        result = dict(best[1])
        result.pop("_unit_rank", None)
        return result
    return None


def _naver_series_search(title, author):
    url = ("https://series.naver.com/search/search.series?" +
           urllib.parse.urlencode({"t": "all", "q": title}))
    text = _http(url, {"Referer": "https://series.naver.com/"}, timeout=8)
    items = []
    for li in re.findall(r"<li>(.*?)</li>", text, re.S):
        m = re.search(r'href="(/(\w+)/detail\.series\?productNo=(\d+))"[^>]*>'
                      r"(.*?)</a>\s*</h3>", li, re.S)
        if not m:
            continue
        raw = _strip_tags(m.group(4))
        sm = re.search(r"\(총\s*(\d+)\s*(화|권)\s*/\s*(완결|미완결)\)\s*$", raw)
        if not sm:
            continue
        am = re.search(r'<span class="author">(.*?)</span>', li, re.S)
        items.append({
            "title": _candidate_title(raw[:sm.start()]),
            "author": _strip_tags(am.group(1)) if am else "",
            "code": "2" if sm.group(3) == "완결" else "0",
            "count": _num(sm.group(1)), "unit": sm.group(2),
            "id": m.group(3), "url": "https://series.naver.com" + m.group(1),
        })
    return _pick_candidate(
        items, title, author,
        title_of=lambda i: i["title"], author_of=lambda i: i["author"],
        make=lambda i, conf: _ext_result(
            "네이버시리즈", i["id"], i["title"], i["code"], conf,
            count=i["count"], url=i["url"],
            unit_rank=0 if i["unit"] == "화" else 1, author=i["author"]))


def _onestory_search(title, author):
    url = ("https://onestory.co.kr/api/search/unified?" +
           urllib.parse.urlencode({"searchQuery": title}))
    data = json.loads(_http(url, {"Referer": "https://onestory.co.kr/search"},
                            timeout=8))
    status_map = {"continue": "0", "rest": "1", "completed": "2"}
    items = []
    for group in ((data.get("params") or {}).get("searchResult") or []):
        for p in (group.get("productList") or []):
            code = status_map.get(str(p.get("completedStatus") or ""))
            if not code:
                continue
            items.append({
                "title": _candidate_title(p.get("prodNm")),
                "author": " ".join(str(p.get(k) or "") for k in
                                   ("artistNm", "artistNmSub")).strip(),
                "code": code, "count": _num(p.get("totalCount")),
                "unit": str(p.get("bookUnit") or ""),
                "id": str(p.get("prodId") or ""),
            })
    return _pick_candidate(
        items, title, author,
        title_of=lambda i: i["title"], author_of=lambda i: i["author"],
        make=lambda i, conf: _ext_result(
            "원스토리", i["id"], i["title"], i["code"], conf,
            count=i["count"], can_hiatus=True,
            url=f"https://onestory.co.kr/detail/{i['id']}" if i["id"] else "",
            unit_rank=0 if i["unit"] in ("회", "화") else 1, author=i["author"]))


def _lezhin_search(title, author):
    def fetch(extra):
        params = {"q": title, "t": "title", "order": "popular",
                  "offset": 0, "limit": 30}
        params.update(extra)
        url = "https://api.lezhin.com/v2/advanced-search?" + \
            urllib.parse.urlencode(params)
        data = json.loads(_http(url, {"Accept": "application/json",
                                      "Referer": "https://www.lezhin.com/"},
                                timeout=8))
        return data.get("data") or []

    want = _norm(title)
    exact = [i for i in fetch({})
             if _norm(_candidate_title(i.get("title"))) == want]
    if not exact:
        return None
    completed = {str(i.get("alias") or "") for i in fetch({"state": "completed"})}

    def make(item, conf):
        alias = str(item.get("alias") or "")
        badges = item.get("badges") or ""
        if isinstance(badges, (list, tuple)):
            badges = "".join(str(b) for b in badges)
        # badges 'x' = 휴재(Zzz). 완결 필터에 남으면 완결이 우선이다.
        code = "2" if alias in completed else "1" if "x" in str(badges) else "0"
        return _ext_result(
            "레진코믹스", alias, item.get("title"), code, conf,
            updated=str(item.get("updatedAt") or "")[:10], can_hiatus=True,
            url=f"https://www.lezhin.com/ko/comic/{alias}" if alias else "",
            unit_rank=0, author=", ".join(
                str(a.get("name") or "") for a in (item.get("artists") or [])
                if isinstance(a, dict)))

    return _pick_candidate(
        exact, title, author,
        title_of=lambda i: _candidate_title(i.get("title")),
        author_of=lambda i: ", ".join(
            str(a.get("name") or "") for a in (i.get("artists") or [])
            if isinstance(a, dict)),
        make=make)


def _bomtoon_search(title, author, lib_name=""):
    headers = {"x-balcony-id": "BOMTOON_COM",
               "x-balcony-timeZone": "Asia/Seoul", "x-platform": "WEB",
               "Accept": "application/json",
               "Referer": "https://www.bomtoon.com/"}

    def fetch(only_complete):
        params = {"searchText": title, "contentsType": "ALL", "page": 0,
                  "size": 50, "device": "WEB", "isExcludeAdult": "false",
                  "onlyComplete": "true" if only_complete else "false",
                  "isSearchTool": "false", "sortType": "ACCURACY"}
        url = ("https://www.bomtoon.com/api/balcony-search-api/search?" +
               urllib.parse.urlencode(params))
        data = json.loads(_http(url, headers, timeout=8))
        return ((data.get("data") or {}).get("results")) or []

    want = _norm(title)
    exact = [i for i in fetch(False)
             if _norm(_candidate_title(i.get("title"))) == want]
    if not exact:
        return None
    completed = {str(i.get("contentsId") or "") for i in fetch(True)}
    novel_lib = "소설" in lib_name and not any(
        h in lib_name for h in ("웹툰", "만화"))

    def make(item, conf):
        alias = str(item.get("alias") or "")
        code = "2" if str(item.get("contentsId") or "") in completed else "0"
        is_comic = str(item.get("contentsType") or "").lower() == "comic"
        return _ext_result(
            "봄툰", item.get("contentsId"), item.get("title"), code, conf,
            url=f"https://www.bomtoon.com/detail/{alias}" if alias else "",
            unit_rank=0 if is_comic != novel_lib else 1,
            author=", ".join(str(a) for a in (item.get("author") or [])))

    return _pick_candidate(
        exact, title, author,
        title_of=lambda i: _candidate_title(i.get("title")),
        author_of=lambda i: ", ".join(str(a) for a in (i.get("author") or [])),
        make=make)


def _mrblue_search(title, author):
    url = ("https://www.mrblue.com/search/content?" +
           urllib.parse.urlencode({"keyword": title}))
    text = _http(url, {"Referer": "https://www.mrblue.com/"}, timeout=8)
    if "총 0 작품" in text or "검색 결과가 없습니다" in text:
        return None
    items = []
    for li in re.findall(r"<li[^>]*data-pid=.*?</li>", text, re.S):
        tm = re.search(r'<p class="tit">\s*<a href="([^"]+)" title="([^"]+)"',
                       li, re.S)
        if not tm:
            continue
        im = re.search(r'<p class="info">(.*?)</p>', li, re.S)
        info = _strip_tags(im.group(1)) if im else ""
        sm = re.search(r"(\d+)\s*(화|권)\s*(연재|완결)\s*(?:\||$|\s)", info + " ")
        if not sm:
            sm = re.search(r"(\d+)\s*(화|권)\s*(연재|완결)", info)
        if not sm:
            continue
        nm = re.search(r'<p class="name">(.*?)</p>', li, re.S)
        items.append({
            "title": _candidate_title(tm.group(2)),
            "author": _strip_tags(nm.group(1)) if nm else "",
            "code": "2" if sm.group(3) == "완결" else "0",
            "count": _num(sm.group(1)), "unit": sm.group(2),
            "url": "https://www.mrblue.com" + tm.group(1),
            "id": (re.search(r"/(comic|webtoon|novel)/(?:detail/)?([A-Za-z0-9_]+)",
                             tm.group(1)) or [None, "", ""])[1] + "/" +
                  (re.search(r"/(comic|webtoon|novel)/(?:detail/)?([A-Za-z0-9_]+)",
                             tm.group(1)) or [None, "", ""])[2]
                  if re.search(r"/(comic|webtoon|novel)/(?:detail/)?([A-Za-z0-9_]+)",
                               tm.group(1)) else "",
        })
    return _pick_candidate(
        items, title, author,
        title_of=lambda i: i["title"], author_of=lambda i: i["author"],
        make=lambda i, conf: _ext_result(
            "미스터블루", i.get("id") or "", i["title"], i["code"], conf,
            count=i["count"], url=i["url"],
            unit_rank=0 if i["unit"] == "화" else 1, author=i["author"]))


def _manaboo_search(title, author):
    # 전체이용가(GENERAL)만 조회한다. 성인 등급은 로그인+본인인증 영역이고,
    # contentRatings를 빼면 응답이 크게 느려진다(실측 타임아웃).
    query = (
        "query($query:String!,$contentRatings:[ContentRating!]){"
        "seriesPagination(first:20,filter:{query:$query,"
        "restrictedLevel:SEARCH,availableStates:[AVAILABLE],"
        "contentRatings:$contentRatings}){totalCount edges{node{"
        "id title type publishState contentRating availableEpisodeCount "
        "authorLinks{author{id name} role}}}}}")
    body = json.dumps({
        "query": query,
        "variables": {"query": title, "contentRatings": ["GENERAL"]},
    }).encode("utf-8")
    data = json.loads(_http_post(
        "https://api.mana.boo/graphql", body,
        {"Content-Type": "application/json", "Origin": "https://mana.boo",
         "Referer": "https://mana.boo/search/result"}, timeout=10))
    status_map = {"ONGOING": "0", "STREAMING": "0", "PAUSED": "1",
                  "COMPLETED": "2"}
    edges = (((data.get("data") or {}).get("seriesPagination") or {})
             .get("edges")) or []
    items = []
    for edge in edges:
        node = (edge or {}).get("node") or {}
        code = status_map.get(str(node.get("publishState") or ""))
        if not code:
            continue
        items.append({
            "title": _candidate_title(node.get("title")),
            "author": ", ".join(
                str((link.get("author") or {}).get("name") or "")
                for link in (node.get("authorLinks") or [])
                if isinstance(link, dict)),
            "code": code, "count": _num(node.get("availableEpisodeCount")),
            "type": str(node.get("type") or ""), "id": str(node.get("id") or ""),
        })
    return _pick_candidate(
        items, title, author,
        title_of=lambda i: i["title"], author_of=lambda i: i["author"],
        make=lambda i, conf: _ext_result(
            "마나부", i["id"], i["title"], i["code"], conf,
            count=i["count"], can_hiatus=True,
            url=f"https://mana.boo/series/{i['id']}" if i["id"] else "",
            unit_rank=1 if i["type"] == "VOLUME" else 0, author=i["author"]))


def _bookcube_search(title, author):
    url = ("https://www.bookcube.com/search.asp?" + urllib.parse.urlencode(
        {"searchpage": "normal", "page": "", "searchString": title}))
    text = _http(url, {"Referer": "https://www.bookcube.com/"}, timeout=8)
    items = []
    for li in re.findall(r"<li>(.*?)</li>", text, re.S):
        tm = re.search(r'class="hot-title"><a href="/detail\.asp\?series_num=(\d+)">'
                       r"(.*?)</a>", li, re.S)
        sm = re.search(r"총\s*(\d+)\s*권\s*(?:<em[^>]*>)?\s*(완결|미완결)", li)
        if not tm or not sm:
            continue
        am = re.search(r'class="hot-author"><a[^>]*>(.*?)</a>\s*저', li, re.S)
        items.append({
            "title": _candidate_title(tm.group(2)),
            "author": _strip_tags(am.group(1)) if am else "",
            "code": "2" if sm.group(2) == "완결" else "0",
            "count": _num(sm.group(1)), "id": tm.group(1),
        })
    return _pick_candidate(
        items, title, author,
        title_of=lambda i: i["title"], author_of=lambda i: i["author"],
        make=lambda i, conf: _ext_result(
            "북큐브", i["id"], i["title"], i["code"], conf,
            count=i["count"], unit_rank=1,
            url=f"https://www.bookcube.com/detail.asp?series_num={i['id']}",
            author=i["author"]))


_TOPTOON_LOCK = threading.Lock()
_TOPTOON_CACHE = {"at": 0.0, "index": None}
_TOPTOON_TTL = 12 * 60 * 60


def _toptoon_index():
    """탑툰은 검색 API가 없어 전체 카탈로그 JSON(약 7MB)을 받아 로컬에서
    찾는다. 해시 URL이 수시로 바뀌므로 해시태그 페이지에서 추출하고,
    카탈로그는 프로세스 안에서 12시간 캐시한다."""
    now = time.time()
    if _TOPTOON_CACHE["index"] is not None and \
            now - _TOPTOON_CACHE["at"] < _TOPTOON_TTL:
        return _TOPTOON_CACHE["index"]
    with _TOPTOON_LOCK:
        now = time.time()
        if _TOPTOON_CACHE["index"] is not None and \
                now - _TOPTOON_CACHE["at"] < _TOPTOON_TTL:
            return _TOPTOON_CACHE["index"]
        page = _http("https://toptoon.com/hashtag",
                     {"Referer": "https://toptoon.com/"}, timeout=10)
        m = re.search(r"fileUrl:\s*'(https://[^']+/comicTotal/[^']+\.json)'",
                      page)
        if not m:
            raise ValueError("toptoon catalog url not found")
        catalog = json.loads(_http(m.group(1), timeout=30))
        index = {}
        for entry in catalog if isinstance(catalog, list) else []:
            meta = (entry or {}).get("meta") or {}
            name = _candidate_title(meta.get("title"))
            if not name:
                continue
            types = [str(t) for t in (meta.get("type") or [])]
            labels = [str(b.get("label") or "") for b in (entry.get("badge") or [])
                      if isinstance(b, dict)]
            ribbon = entry.get("ribbon") or {}
            if "complete" in types or any(
                    lb in ("complete", "latestComplete") for lb in labels):
                code = "2"
            elif ribbon.get("delayed"):
                code = "1"
            else:
                code = "0"
            author = ""
            author_list = meta.get("authorList") or {}
            if isinstance(author_list, dict):
                author = str(author_list.get("authorStr") or "")
            if not author and isinstance(meta.get("author"), dict):
                author = str(meta["author"].get("authorString") or "")
            path = str(meta.get("comicsListUrl") or "")
            index.setdefault(_norm(name), []).append({
                "title": name, "author": author, "code": code,
                "count": _num(meta.get("episodeTotalCount")),
                "id": path.rstrip("/").rsplit("/", 1)[-1] if path else "",
                "url": "https://toptoon.com" + path if path else "",
            })
        _TOPTOON_CACHE["at"] = now
        _TOPTOON_CACHE["index"] = index
        return index


def _toptoon_search(title, author):
    items = _toptoon_index().get(_norm(title)) or []
    if not items:
        return None
    return _pick_candidate(
        items, title, author,
        title_of=lambda i: i["title"], author_of=lambda i: i["author"],
        make=lambda i, conf: _ext_result(
            "탑툰", i["id"], i["title"], i["code"], conf,
            count=i["count"], url=i["url"], can_hiatus=True, unit_rank=0,
            author=i["author"]))


def _toomics_search(title, author):
    url = ("https://toomics.com/kr/webtoon/get_search_data_v2?" +
           urllib.parse.urlencode({"keyword": title, "page": 1}))
    data = json.loads(_http(
        url, {"Referer": "https://toomics.com/kr/",
              "X-Requested-With": "XMLHttpRequest"}, timeout=8))
    hits = (((data.get("searchResult") or {}).get("hits") or {})
            .get("hits")) or []
    want = _norm(title)
    exact = []
    for hit in hits:
        src = (hit or {}).get("_source") or {}
        if _norm(_candidate_title(src.get("title"))) == want:
            exact.append(src)
    if not exact:
        return None
    items = []
    for src in exact[:3]:
        idx = str(src.get("toon_idx") or "")
        if not idx:
            continue
        detail_url = f"https://toomics.com/kr/webtoon/episode/toon/{idx}"
        page = _http(detail_url, {"Referer": "https://toomics.com/kr/"},
                     timeout=10)
        page = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", page, flags=re.S)
        plain = _strip_tags(page)
        pos = plain.find("ⓒ")
        if pos < 0:
            continue  # 헤더를 못 찾으면 연재로 단정하지 않는다
        header = plain[max(0, pos - 80):pos]
        author_obj = src.get("author") or {}
        items.append({
            "title": _candidate_title(src.get("title")),
            "author": " ".join(str(author_obj.get(k) or "")
                               for k in ("painter", "writer")).strip()
                      if isinstance(author_obj, dict) else str(author_obj),
            "code": "2" if "완결" in header else "0",
            "id": idx, "url": detail_url,
        })
    if not items:
        return None
    return _pick_candidate(
        items, title, author,
        title_of=lambda i: i["title"], author_of=lambda i: i["author"],
        make=lambda i, conf: _ext_result(
            "투믹스", i["id"], i["title"], i["code"], conf,
            url=i["url"], unit_rank=0, author=i["author"]))


def _kyobo_search(title, author):
    """교보문고 eBook은 완결 표시((완결) 별칭)만 확정할 수 있다.
    연재 표시를 확인하지 못해, 완결이 아니면 의견을 내지 않는다.
    검색 1회 + 상세 최대 5회라 자동 폴백에는 넣지 않는다."""
    url = ("https://search.kyobobook.co.kr/search?" +
           urllib.parse.urlencode({"keyword": title}))
    text = _http(url, {"Referer": "https://www.kyobobook.co.kr/"}, timeout=10)
    ids = []
    for eid in re.findall(r"ebook-product\.kyobobook\.co\.kr/dig/epd/ebook/(E\d+)",
                          text):
        if eid not in ids:
            ids.append(eid)
    want, want_author = _norm(title), _norm(author)
    found_no_status = None
    for eid in ids[:5]:
        detail_url = f"https://ebook-product.kyobobook.co.kr/dig/epd/ebook/{eid}"
        page = _http(detail_url, {"Referer": "https://search.kyobobook.co.kr/"},
                     timeout=10)
        tm = re.search(r'<h1 class="prod_title">(.*?)</h1>', page, re.S)
        if not tm:
            continue
        name = _candidate_title(tm.group(1))
        if _norm(name) != want:
            continue
        # prod_alias가 여러 개다([웹소설] 분류, (완결) 상태 등). 전부 모은다.
        alias = " ".join(_strip_tags(a) for a in re.findall(
            r'<span class="prod_alias">(.*?)</span>', page, re.S))
        plain = _strip_tags(page)
        author_hit = bool(want_author) and want_author in _norm(plain[:4000])
        if "완결" in alias:
            return _ext_result(
                "교보문고", eid, name, "2", 95 if author_hit else 85,
                url=detail_url, unit_rank=1)
        found_no_status = {
            "source": "교보문고", "ext_id": eid, "ext_title": name,
            "ext_status_code": "", "ext_status": "", "confidence": 0,
            "method": "title", "ext_updated": "", "ext_count": 0,
            "url": detail_url, "can_hiatus": False, "state": "ambiguous",
            "note": "교보문고에서 찾았지만 완결 표시가 없어 연재 여부를 "
                    "확정할 수 없어요",
        }
    return found_no_status



# ── 외부 ID/URL 직접 조회 ──────────────────────────────────────────
# 수동 검증에서 작품 URL을 통째로 붙여넣거나 플랫폼별 ID/alias를
# 입력하면 제목·작가 검색을 거치지 않고 그 작품을 직접 조회한다.
# 메타 작가가 틀려 있어도 ID가 가리키는 작품이 정답이므로 신뢰도 100.
# URL 패턴: (플랫폼, 호스트 힌트, ID 추출 정규식)
_URL_ID_PATTERNS = (
    ("kakao", "page.kakao.com", r"/content/(\d+)"),
    ("kakao", "kakao.com", r"[?&]series_id=(\d+)"),
    ("ridi", "ridibooks.com", r"/books/(\d+)"),
    ("naver_series", "series.naver.com", r"[?&]productNo=(\d+)"),
    ("naver", "comic.naver.com", r"[?&]titleId=(\d+)"),
    ("onestory", "onestory.co.kr", r"/detail/([A-Za-z0-9]+)"),
    ("onestory", "onestory.co.kr", r"[?&]prodId=([A-Za-z0-9]+)"),
    ("lezhin", "lezhin.com", r"/comic/([A-Za-z0-9_-]+)"),
    ("bomtoon", "bomtoon.com", r"/detail/([A-Za-z0-9_-]+)"),
    ("bomtoon", "bomtoon.com", r"/comic/ep_list/([A-Za-z0-9_-]+)"),
    ("mrblue", "mrblue.com", r"/(comic|webtoon|novel)/(?:detail/)?([A-Za-z0-9_]+)"),
    ("mrblue", "mrblue.com", r"[?&]pid=([A-Za-z0-9_]+)"),
    ("manaboo", "mana.boo", r"/series/(\d+)"),
    ("bookcube", "bookcube.com", r"[?&]series_num=(\d+)"),
    ("toptoon", "toptoon.com", r"/comic/(?:ep_list|ep_view)/([A-Za-z0-9_]+)"),
    ("toomics", "toomics.", r"/episode/toon/(\d+)"),
    ("toomics", "enjoytoon.kr", r"/episode/toon/(\d+)"),
    ("kyobo", "kyobobook.co.kr", r"/dig/epd/(?:ebook|sam)/([A-Za-z0-9]+)"),
)
_NUMERIC_ID_PLATFORMS = {"kakao", "ridi", "naver", "naver_series",
                         "bookcube", "toomics", "manaboo"}
_ALIAS_ID_PLATFORMS = {"onestory", "lezhin", "bomtoon", "mrblue",
                       "toptoon", "kyobo"}


def _parse_ext_id_input(platform, raw):
    """외부 ID 입력(숫자/alias/작품 URL)을 (플랫폼, ID)로 정규화.

    URL이면 호스트로 플랫폼을 판별한다(선택한 플랫폼과 달라도 URL이
    우선). raw ID는 플랫폼이 정해져 있어야 한다. 실패 시 (None, 오류).
    """
    text = str(raw or "").strip()
    if not text:
        return platform, ""
    if "://" in text or "/" in text and "." in text.split("/")[0]:
        url = text if "://" in text else "https://" + text
        host = urllib.parse.urlparse(url).netloc.lower()
        for key, hint, pattern in _URL_ID_PATTERNS:
            if hint not in host:
                continue
            m = re.search(pattern, url)
            if not m:
                continue
            if key == "mrblue" and len(m.groups()) == 2:
                return key, f"{m.group(1)}/{m.group(2)}"
            return key, m.group(1)
        return None, ("붙여넣은 URL에서 작품 ID를 찾지 못했습니다. 작품 상세 "
                      "페이지 URL인지 확인하거나 ID만 입력해 주세요.")
    if platform in ("", "auto"):
        return None, ("ID만 입력할 때는 플랫폼을 먼저 골라 주세요. "
                      "작품 URL을 붙여넣으면 플랫폼이 자동 판별됩니다.")
    if platform in _NUMERIC_ID_PLATFORMS:
        if not text.isdigit() or len(text) > 20:
            return None, "이 플랫폼의 외부 ID는 숫자입니다. 작품 URL을 붙여넣어도 됩니다."
        return platform, text
    if platform == "kyobo" and re.fullmatch(r"[eE]\d+", text):
        return platform, "E" + text[1:]
    if platform == "mrblue" and "/" in text:
        seg, _, pid = text.partition("/")
        if seg in ("comic", "webtoon", "novel") and re.fullmatch(r"[A-Za-z0-9_]+", pid):
            return platform, text
        return None, "미스터블루 ID 형식이 올바르지 않습니다. 작품 URL을 붙여넣어 주세요."
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", text):
        return None, "외부 ID 형식이 올바르지 않습니다. 작품 URL을 붙여넣어도 됩니다."
    return platform, text


def _page_title(text):
    m = re.search(r"<title[^>]*>(.*?)</title>", text, re.S | re.I)
    return _strip_tags(m.group(1)) if m else ""


def _og_title(text):
    m = re.search(r'property="og:title"[^>]*content="([^"]+)"', text)
    if not m:
        m = re.search(r'content="([^"]+)"[^>]*property="og:title"', text)
    return _html.unescape(m.group(1)).strip() if m else ""


def _ridi_by_id(rid, title="", author="", lib=""):
    url = f"https://ridibooks.com/books/{rid}"
    text = _http(url, {"Referer": "https://ridibooks.com/"}, timeout=10)
    # __NEXT_DATA__ 안에서 series/isCompleted를 재귀 탐색한다.
    found = []

    def walk(node):
        if isinstance(node, dict):
            ser = node.get("series")
            if isinstance(ser, dict) and "isCompleted" in ser:
                found.append((node, ser))
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', text, re.S)
    if m:
        try:
            walk(json.loads(m.group(1)))
        except Exception:
            pass
    if found:
        book, ser = found[0]
        done = bool(ser.get("isCompleted"))

        def _t(v):
            return v.get("title") if isinstance(v, dict) else v

        return _ext_result(
            "리디", rid, _t(ser.get("title")) or _t(book.get("title")) or title,
            "2" if done else "0", 100,
            count=(ser.get("totalEpisodeCount") or ser.get("episodeCount")
                   or book.get("totalEpisodeCount")),
            url=url, method="id",
            author=", ".join(str(a.get("name") or "")
                             for a in (book.get("authors") or [])
                             if isinstance(a, dict) and a.get("name")))
    plain = _strip_tags(re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text, flags=re.S))
    cm = re.search(r"총\s*([\d,]+)\s*(화|권)\s*(완결)?", plain)
    if not cm or _num(cm.group(1).replace(",", "")) == 0:
        return None
    done = bool(cm.group(3)) or "(완결)" in plain[:6000]
    return _ext_result(
        "리디", rid, _og_title(text) or _page_title(text) or title,
        "2" if done else "0", 100,
        count=_num(cm.group(1).replace(",", "")), url=url, method="id")


def _naver_series_by_id(pid, title="", author="", lib=""):
    for seg in ("novel", "comic"):
        url = f"https://series.naver.com/{seg}/detail.series?productNo={pid}"
        try:
            text = _http(url, {"Referer": "https://series.naver.com/"}, timeout=10)
        except Exception:
            continue
        plain = _strip_tags(re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text, flags=re.S))
        cm = re.search(r"총\s*([\d,]+)\s*(화|권)", plain)
        sm = re.search(r"(연재중|완결)", plain[:4000])
        name = _og_title(text) or _page_title(text)
        name = re.sub(r"\s*[-|].*$", "", name).strip()
        if cm and sm and name:
            am = re.search(r"(?:글|그림|원작)\s*([^\s]+)", plain[:4000])
            return _ext_result(
                "네이버시리즈", pid, name,
                "2" if sm.group(1) == "완결" else "0", 100,
                count=_num(cm.group(1).replace(",", "")), url=url,
                method="id", author=am.group(1) if am else "")
    # 상세 페이지가 막히면(403 등) 제목 검색 결과에서 productNo로 맞춘다.
    if title:
        result = _naver_series_search(title, author)
        if result and str(result.get("ext_id")) == str(pid):
            result.update(confidence=100, method="id")
            result.pop("author_mismatch", None)
            if result.get("_pending_status_code"):
                result["ext_status_code"] = result.pop("_pending_status_code")
                result["ext_status"] = result.pop("_pending_status", "")
                result["state"] = "verified"
                result.pop("note", None)
            return result
    return None


def _onestory_by_id(pid, title="", author="", lib=""):
    url = f"https://onestory.co.kr/detail/{pid}"
    text = _http(url, {"Referer": "https://onestory.co.kr/"}, timeout=10)
    plain = _strip_tags(re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text, flags=re.S))
    m = re.search(r"총\s*([\d,]+)\s*(?:화|회|권)\s*·\s*(연재중|완결|휴재)", plain)
    if not m:
        return None
    code = {"연재중": "0", "휴재": "1", "완결": "2"}[m.group(2)]
    name = re.sub(r"\s*-\s*원스토리\s*$", "", _page_title(text)).strip()
    return _ext_result(
        "원스토리", pid, name or title, code, 100,
        count=_num(m.group(1).replace(",", "")), url=url,
        can_hiatus=True, method="id")


def _lezhin_by_id(alias, title="", author="", lib=""):
    url = f"https://www.lezhin.com/ko/comic/{alias}"
    text = _http(url, {"Referer": "https://www.lezhin.com/"}, timeout=10)
    page = _page_title(text)
    tm = re.match(r"(.+?)\s*-\s*(.+?)\s*-\s*웹툰\s*-\s*레진코믹스", page)
    plain = _strip_tags(re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text, flags=re.S))
    head = plain[:3000]
    if re.search(r"(전체|19세|15세|12세)\s*이용가[^.]{0,40}완결", head) or "완결" in head[:800]:
        code = "2"
    elif re.search(r"매주\s*\S+\s*연재|\d+일\s*연재|연재중", head):
        code = "0"
    else:
        # 헤더로 못 가리면(성인 로그인 게이트 등) 제목 검색 + alias
        # 일치로 판정한다.
        if title or alias:
            result = _lezhin_search(title or alias, author)
            if result and str(result.get("ext_id")) == alias:
                result.update(confidence=100, method="id")
                result.pop("author_mismatch", None)
                if result.get("_pending_status_code"):
                    result["ext_status_code"] = result.pop("_pending_status_code")
                    result["ext_status"] = result.pop("_pending_status", "")
                    result["state"] = "verified"
                    result.pop("note", None)
                return result
        return None
    return _ext_result(
        "레진코믹스", alias, tm.group(1) if tm else title, code, 100,
        url=url, can_hiatus=True, method="id",
        author=tm.group(2).replace("/", ", ") if tm else "")


def _bomtoon_by_id(alias, title="", author="", lib=""):
    if alias.isdigit():
        # contentsId만으로는 상세 URL을 만들 수 없어 제목 검색에서 맞춘다.
        if not title:
            return None
        result = _bomtoon_search(title, author, lib)
        if result and str(result.get("ext_id")) == alias:
            result.update(confidence=100, method="id")
            result.pop("author_mismatch", None)
            if result.get("_pending_status_code"):
                result["ext_status_code"] = result.pop("_pending_status_code")
                result["ext_status"] = result.pop("_pending_status", "")
                result["state"] = "verified"
                result.pop("note", None)
            return result
        return None
    url = f"https://www.bomtoon.com/detail/{alias}"
    text = _http(url, {"Referer": "https://www.bomtoon.com/"}, timeout=10)
    page = _page_title(text)
    tm = re.match(r"(.+?)\s*-\s*(.+?)\s*-\s*(?:웹툰|소설)\s*-\s*봄툰", page)
    if not tm and not _og_title(text):
        return None
    done = "ic-comm-badge-complete" in text or "<최종화>" in text
    return _ext_result(
        "봄툰", alias, tm.group(1) if tm else _og_title(text) or title,
        "2" if done else "0", 100, url=url, method="id",
        author=tm.group(2) if tm else "")


def _search_match_id(search_fn, want_id, title, author, lib=""):
    """상세 페이지가 로그인/성인 게이트에 막힌 플랫폼은 제목 검색
    결과에서 ID가 같은 항목을 찾아 ID 확정으로 승격한다."""
    if not title:
        return None
    try:
        result = search_fn(title, author, lib)
    except TypeError:
        result = search_fn(title, author)
    if result and str(result.get("ext_id")) == str(want_id):
        result.update(confidence=100, method="id")
        result.pop("author_mismatch", None)
        if result.get("_pending_status_code"):
            result["ext_status_code"] = result.pop("_pending_status_code")
            result["ext_status"] = result.pop("_pending_status", "")
            result["state"] = "verified"
            result.pop("note", None)
        return result
    return None


def _mrblue_by_id(pid, title="", author="", lib=""):
    if "/" in pid:
        seg, _, raw = pid.partition("/")
    else:
        raw = pid
        seg = "webtoon" if raw.startswith("wt_") else \
            "comic" if raw.startswith("C") else \
            "novel" if raw.startswith("E") else "webtoon"
    url = f"https://www.mrblue.com/{seg}/{raw}"
    text = _http(url, {"Referer": "https://www.mrblue.com/"}, timeout=10)
    plain = _strip_tags(re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text, flags=re.S))
    if "#완결" in plain[:8000]:
        code = "2"
    elif "#연재중" in plain[:8000] or "연재중" in plain[:2000]:
        code = "0"
    else:
        # 성인 작품은 로그인 게이트라 제목 검색에서 pid로 맞춘다.
        return _search_match_id(
            lambda t, a, lib="": _mrblue_search(t, a),
            f"{seg}/{raw}", title, author)
    name = re.split(r"\s*[|\-]\s*(?:미스터블루|웹툰|소설|만화)", _page_title(text))[0].strip()
    cm = re.search(r"총\s*([\d,]+)\s*(?:화|권)", plain[:4000])
    return _ext_result(
        "미스터블루", f"{seg}/{raw}", name or title, code, 100,
        count=_num(cm.group(1).replace(",", "")) if cm else 0,
        url=url, method="id")


def _manaboo_by_id(mid, title="", author="", lib=""):
    # 검색 GraphQL로 제목을 찾아 id가 같은 항목을 확정한다. 전체이용가만.
    if title:
        result = _manaboo_search(title, author)
        if result and str(result.get("ext_id")) == str(mid):
            result.update(confidence=100, method="id")
            result.pop("author_mismatch", None)
            if result.get("_pending_status_code"):
                result["ext_status_code"] = result.pop("_pending_status_code")
                result["ext_status"] = result.pop("_pending_status", "")
                result["state"] = "verified"
                result.pop("note", None)
            return result
    return None


def _bookcube_by_id(num, title="", author="", lib=""):
    url = f"https://www.bookcube.com/detail.asp?series_num={num}"
    text = _http(url, {"Referer": "https://www.bookcube.com/"}, timeout=10)
    plain = _strip_tags(re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text, flags=re.S))
    m = re.search(r"총\s*([\d,]+)\s*권\s*(완결|미완결)?", plain)
    if not m:
        return None
    tm = re.search(r'도서 이미지\s*-\s*([^"]+)"', text)
    am = re.search(r"([^\s|]{1,30})\s*저\s", plain[:3000])
    return _ext_result(
        "북큐브", num, _candidate_title(tm.group(1)) if tm else title,
        "2" if m.group(2) == "완결" else "0", 100,
        count=_num(m.group(1).replace(",", "")), url=url, method="id",
        author=am.group(1) if am else "")


def _toptoon_by_id(slug, title="", author="", lib=""):
    for items in _toptoon_index().values():
        for item in items:
            if item.get("id") == slug:
                return _ext_result(
                    "탑툰", slug, item["title"], item["code"], 100,
                    count=item["count"], url=item["url"],
                    can_hiatus=True, method="id", author=item["author"])
    return None


def _toomics_by_id(idx, title="", author="", lib=""):
    url = f"https://toomics.com/kr/webtoon/episode/toon/{idx}"
    # 상세 헤더(ⓒ/완결)가 있는 응답과 없는 응답이 섞여 와서 재시도한다.
    text = ""
    for _ in range(3):
        text = _http(url, {"Referer": "https://toomics.com/kr/"}, timeout=10)
        if "ⓒ" in text:
            break
    plain = _strip_tags(re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text, flags=re.S))
    # 헤더의 ⓒ 앞 200자 안에 완결 표기가 있으면 완결. CSS 조각이
    # 섞여 있어 첫 ⓒ가 헤더가 아닐 수 있어 앞부분 전체를 본다.
    head = plain[:6000]
    pos = head.find("ⓒ")
    if pos < 0:
        return _search_match_id(
            lambda t, a, lib="": _toomics_search(t, a), idx, title, author)
    header = head[max(0, pos - 250):pos]
    name = _og_title(text)
    name = re.sub(r"^투믹스[^\-]*-\s*", "", name).strip()
    if not name:
        name = re.split(r"\s*[|\-]", _page_title(text))[0].strip()
    am = re.search(r"ⓒ\s*([^/]{1,60})/", head)
    return _ext_result(
        "투믹스", idx, name or title, "2" if "완결" in header else "0",
        100, url=url, method="id",
        author=_strip_tags(am.group(1)) if am else "")


def _kyobo_by_id(eid, title="", author="", lib=""):
    url = f"https://ebook-product.kyobobook.co.kr/dig/epd/ebook/{eid}"
    text = _http(url, {"Referer": "https://search.kyobobook.co.kr/"}, timeout=10)
    tm = re.search(r'<h1 class="prod_title">(.*?)</h1>', text, re.S)
    if not tm:
        return None
    name = _candidate_title(tm.group(1))
    alias = " ".join(_strip_tags(a) for a in re.findall(
        r'<span class="prod_alias">(.*?)</span>', text, re.S))
    if "완결" in alias:
        return _ext_result("교보문고", eid, name, "2", 100,
                           url=url, method="id")
    return {"source": "교보문고", "ext_id": eid, "ext_title": name,
            "ext_author": "", "ext_status_code": "", "ext_status": "",
            "confidence": 0, "method": "id", "ext_updated": "",
            "ext_count": 0, "url": url, "can_hiatus": False,
            "state": "ambiguous",
            "note": "교보문고에서 찾았지만 완결 표시가 없어 연재 여부를 "
                    "확정할 수 없어요"}


_ID_LOOKUP = {
    "kakao": lambda i, t, a, lib: _kakao_by_id(i),
    "ridi": _ridi_by_id,
    "naver": lambda i, t, a, lib: _naver_by_id(i),
    "naver_series": _naver_series_by_id,
    "onestory": _onestory_by_id,
    "lezhin": _lezhin_by_id,
    "bomtoon": _bomtoon_by_id,
    "mrblue": _mrblue_by_id,
    "manaboo": _manaboo_by_id,
    "bookcube": _bookcube_by_id,
    "toptoon": _toptoon_by_id,
    "toomics": _toomics_by_id,
    "kyobo": _kyobo_by_id,
}

# 플랫폼 키 -> (표시명, 검색 함수(title, author, lib_name), 보관함 이름 힌트)
_PROVIDERS = {
    "naver_series": ("네이버시리즈",
                     lambda t, a, lib: _naver_series_search(t, a),
                     ("네이버시리즈", "naver series", "series.naver")),
    "onestory": ("원스토리", lambda t, a, lib: _onestory_search(t, a),
                 ("원스토리", "onestory")),
    "lezhin": ("레진코믹스", lambda t, a, lib: _lezhin_search(t, a),
               ("레진", "lezhin")),
    "bomtoon": ("봄툰", lambda t, a, lib: _bomtoon_search(t, a, lib),
                ("봄툰", "bomtoon")),
    "mrblue": ("미스터블루", lambda t, a, lib: _mrblue_search(t, a),
               ("미스터블루", "mrblue")),
    "manaboo": ("마나부", lambda t, a, lib: _manaboo_search(t, a),
                ("마나부", "manaboo", "mana.boo")),
    "bookcube": ("북큐브", lambda t, a, lib: _bookcube_search(t, a),
                 ("북큐브", "bookcube")),
    "toptoon": ("탑툰", lambda t, a, lib: _toptoon_search(t, a),
                ("탑툰", "toptoon")),
    "toomics": ("투믹스", lambda t, a, lib: _toomics_search(t, a),
                ("투믹스", "toomics")),
    "kyobo": ("교보문고", lambda t, a, lib: _kyobo_search(t, a),
              ("교보", "kyobo")),
}
# 기본 3곳에서 못 찾았을 때 이어서 찾는 순서 (교보는 완결 전용이라 제외)
_FALLBACK_ORDER = ("naver_series", "onestory", "lezhin", "bomtoon",
                   "mrblue", "manaboo", "bookcube", "toptoon", "toomics")


class SeriesTrackerMetadataProvider(BaseMetadataProvider):
    id = "series_tracker"
    name = "시리즈 추적 센터"
    is_searchable = False
    admin_only = True
    config_schema = []
    dashboard_widget = {
        "title": "시리즈 추적 센터",
        "subtitle": "연재 · 최근 업데이트 · 읽는 중",
        "icon": "fa-solid fa-tower-broadcast",
        "limit": 8,
        "supported_types": ["general", "adult", "audiobook", "video"],
    }
    category_tab = {
        "title": "시리즈 추적 센터",
        "icon": "fa-solid fa-tower-broadcast",
        "order": 72,
        "sessions": "all",
    }
    # 플러그인 허브 검증/자동 업데이트 계약 (가이드 update_manifest).
    # 저장소 루트에 플러그인 파일이 그대로 놓이는 구조라 raw_base_url은
    # 저장소 루트를 가리킨다. 리터럴 dict로 선언해야 정적 검증이 읽는다.
    update_manifest = {
        "enabled": True,
        "provider": "github-raw",
        "raw_base_url": "https://raw.githubusercontent.com/betty2859/bookoasis-plugins/main",
        "files": [
            "series_tracker.py", "__init__.py", "VERSION", "README.md",
            "index.html", "style.css", "script.js",
        ],
        "version_file": "VERSION",
        "version_key": "plugin version",
        "show_sample_update_button": True,
    }

    def search(self, db_type, query):
        return []

    def apply(self, db_type, book_id, item_data):
        return False, "시리즈 추적 센터의 메타 수정은 카드의 [메타 수정] 버튼으로 해 주세요."

    # ── 메타 수정 (관리자 전용, 고신뢰도만, 미리보기 후 확인) ──
    FIX_MIN_CONFIDENCE = 95

    @staticmethod
    def _is_admin():
        try:
            from flask import has_request_context, session
            return bool(has_request_context() and session.get("user_id")
                        and session.get("role") == "admin")
        except Exception:
            return False

    @staticmethod
    def _override_key(library_id, series_name):
        return hashlib.sha1(
            f"{library_id}|{series_name}".encode("utf-8")).hexdigest()

    def _manual_overrides(self, db_type):
        try:
            config = self.get_plugin_config(db_type or "general", default={}) or {}
            overrides = config.get(_OVERRIDE_CONFIG_KEY)
            return dict(overrides) if isinstance(overrides, dict) else {}
        except Exception:
            return {}

    def _attach_manual_override(self, db_type, item, overrides=None):
        if overrides is None:
            overrides = self._manual_overrides(db_type)
        key = self._override_key(item.get("library_id"), item.get("series_name") or "")
        override = overrides.get(key)
        if isinstance(override, dict):
            item["manual_search"] = {
                "search_title": str(override.get("search_title") or ""),
                "search_author": str(override.get("search_author") or ""),
                "platform": str(override.get("platform") or "auto"),
                "ext_id": str(override.get("ext_id") or ""),
                "confirm_same": bool(override.get("confirm_same")),
            }
        return item

    def _save_manual_override(self, db_type, item, override):
        """검증에 성공한 수동 검색어만 플러그인 설정에 별칭으로 저장한다.

        실제 series_name/author 메타는 바꾸지 않는다. 다음 집계와 메타
        수정 미리보기가 같은 검색어를 재사용하기 위한 저장이다.
        """
        with _OVERRIDE_LOCK:
            config = dict(self.get_plugin_config(db_type or "general", default={}) or {})
            overrides = config.get(_OVERRIDE_CONFIG_KEY)
            overrides = dict(overrides) if isinstance(overrides, dict) else {}
            key = self._override_key(item.get("library_id"), item.get("series_name") or "")
            overrides[key] = {
                "library_id": item.get("library_id"),
                "series_name": item.get("series_name") or "",
                **override,
                "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            }
            config[_OVERRIDE_CONFIG_KEY] = overrides
            self.get_db_gateway(db_type or "general").set_plugin_config(self.id, config)

    def _delete_manual_override(self, db_type, item):
        with _OVERRIDE_LOCK:
            config = dict(self.get_plugin_config(db_type or "general", default={}) or {})
            overrides = config.get(_OVERRIDE_CONFIG_KEY)
            overrides = dict(overrides) if isinstance(overrides, dict) else {}
            key = self._override_key(item.get("library_id"), item.get("series_name") or "")
            existed = key in overrides
            overrides.pop(key, None)
            config[_OVERRIDE_CONFIG_KEY] = overrides
            self.get_db_gateway(db_type or "general").set_plugin_config(self.id, config)
            return existed

    @staticmethod
    def _clean_manual_input(context):
        context = context or {}
        title = re.sub(r"\s+", " ", str(context.get("search_title") or "")).strip()
        author = re.sub(r"\s+", " ", str(context.get("search_author") or "")).strip()
        platform = str(context.get("platform") or "auto").strip().lower()
        ext_id = str(context.get("ext_id") or "").strip()
        if len(title) > 200 or len(author) > 200:
            return None, "검색 제목과 작가는 각각 200자 이내로 입력해 주세요."
        if platform not in _MANUAL_PLATFORMS:
            return None, "검증 플랫폼이 올바르지 않습니다."
        if len(ext_id) > 300:
            return None, "외부 ID/URL이 너무 깁니다."
        if ext_id:
            # 작품 URL을 붙여넣으면 플랫폼 자동 판별 + ID 추출.
            # 전 플랫폼 ID 직접 조회 지원 (숫자/alias/교보 E... 등).
            platform, ext_id_or_err = _parse_ext_id_input(platform, ext_id)
            if platform is None:
                return None, ext_id_or_err
            ext_id = ext_id_or_err
        if not title and not ext_id:
            return None, "검색 제목을 입력하거나 작품 URL/외부 ID를 넣어 주세요."
        return {
            "search_title": title,
            "search_author": author,
            "platform": platform or "auto",
            "ext_id": ext_id,
            "confirm_same": context.get("confirm_same") is True,
        }, ""

    def _series_item(self, db_type, context):
        context = context or {}
        series_name = str(context.get("series_name") or "").strip()
        try:
            library_id = int(context.get("library_id"))
        except Exception:
            return None, "library_id가 올바르지 않습니다."
        if not series_name:
            return None, "series_name이 없습니다."
        gw = self.get_db_gateway(db_type or "general")
        rows = gw.fetch_all(_BASE + """
            WHERE ss.library_id = ? AND ss.series_key = ?
            LIMIT 1
        """, (library_id, series_name)) or []
        if not rows:
            return None, "시리즈를 찾을 수 없습니다."
        return _item(rows[0]), ""

    def _fix_candidate(self, db_type, context):
        """서버에서 현재 메타와 외부 상태를 다시 대조해 수정 후보를 만든다.

        클라이언트가 보낸 상태값은 믿지 않는다. series_name/library_id만
        받고, 바꿀 값은 외부 검증 결과에서 서버가 정한다.
        """
        item, err = self._series_item(db_type, context)
        if err:
            return None, err
        series_name = item.get("series_name") or ""
        library_id = item.get("library_id")
        gw = self.get_db_gateway(db_type or "general")
        self._attach_manual_override(db_type, item)
        ext = self._cached_ext(item)
        if ext is None:
            ext = self._verify_one(item)
        ext = dict(ext or {})
        meta = str(item.get("status_code") or "")
        after = str(ext.get("ext_status_code") or "")
        # 캐시된 agree는 옛 메타 기준일 수 있어 현재 메타로 다시 계산한다.
        ext["agree"] = _agree(meta, ext)
        item["ext"] = ext
        if ext.get("state") != "verified" or after not in ("0", "1", "2"):
            return None, "외부 상태가 확정되지 않아 수정할 수 없습니다."
        if _num(ext.get("confidence")) < self.FIX_MIN_CONFIDENCE:
            return None, (f"신뢰도 {ext.get('confidence')}%라 자동 수정 대상이 아닙니다. "
                          f"(ID 일치 100% 또는 제목·작가 일치 95% 이상만 가능) "
                          f"카드의 [제목·작가 수정 검증]으로 검색어를 고쳐 다시 검증해 주세요.")
        if ext.get("agree") is not False:
            return None, "현재 메타와 외부 상태가 이미 같거나, 휴재 여부를 외부에서 확정할 수 없습니다."
        counts = gw.fetch_all("""
            SELECT COALESCE(publication_status,'') AS s, COUNT(*) AS n
            FROM books
            WHERE library_id = ? AND series_name = ? AND COALESCE(is_deleted,0)=0
            GROUP BY s
        """, (library_id, series_name)) or []
        affected = sum(_num(r.get("n")) for r in counts)
        dist = {STATUS.get(str(r.get("s") or ""), "미상"): _num(r.get("n")) for r in counts}
        return {
            "series_name": series_name, "library_id": library_id,
            "lib_name": item.get("lib_name") or "", "author": item.get("author") or "",
            "book_count": item.get("book_count") or affected,
            "affected_books": affected, "status_distribution": dist,
            "before_code": meta, "before": STATUS.get(meta, "미상"),
            "after_code": after, "after": STATUS.get(after, ""),
            "source": ext.get("source") or "", "ext_title": ext.get("ext_title") or "",
            "ext_author": ext.get("ext_author") or "",
            "confidence": _num(ext.get("confidence")), "method": ext.get("method") or "",
            "ext_count": _num(ext.get("ext_count")), "ext_updated": ext.get("ext_updated") or "",
            "url": ext.get("url") or "", "manual": bool(ext.get("manual")),
            "search_title": ext.get("search_title") or "",
            "search_author": ext.get("search_author") or "",
            "_item": item,
        }, ""

    def _manual_reverify(self, db_type, context):
        item, err = self._series_item(db_type, context)
        if err:
            return {"success": False, "error": err}
        override, err = self._clean_manual_input(context)
        if err:
            return {"success": False, "error": err}
        item["manual_search"] = override
        result = dict(self._verify_one(item) or {})
        saved = False
        # 실패한 실험 검색어로 기존의 정상 별칭을 덮지 않는다.
        if result.get("state") == "verified" and result.get("ext_status_code"):
            self._save_manual_override(db_type, item, override)
            saved = True
            try:
                self.cache_delete(f"{CACHE_KEY}:{db_type or 'general'}")
            except Exception:
                pass
        fixable = bool(
            result.get("state") == "verified" and result.get("agree") is False
            and _num(result.get("confidence")) >= self.FIX_MIN_CONFIDENCE
            and result.get("ext_status_code"))
        return {
            "success": True,
            "saved": saved,
            "fixable": fixable,
            "series_name": item.get("series_name") or "",
            "library_id": item.get("library_id"),
            "status": item.get("status") or "",
            "status_code": item.get("status_code") or "",
            "manual_search": override,
            "ext": result,
            "message": (
                "수동 검색어를 저장했습니다. 새로고침하면 카드에 반영됩니다."
                if saved else
                "외부 상태를 확정하지 못해 수동 검색어를 저장하지 않았습니다."),
        }

    def _manual_reset(self, db_type, context):
        item, err = self._series_item(db_type, context)
        if err:
            return {"success": False, "error": err}
        self._attach_manual_override(db_type, item)
        try:
            self.cache_delete(self._ext_cache_key(item))
        except Exception:
            pass
        existed = self._delete_manual_override(db_type, item)
        item.pop("manual_search", None)
        try:
            self.cache_delete(self._ext_cache_key(item))
            self.cache_delete(f"{CACHE_KEY}:{db_type or 'general'}")
        except Exception:
            pass
        return {"success": True, "deleted": existed,
                "message": "수동 검색어를 삭제했습니다. 새로고침하면 원래 제목·작가로 검증합니다."}

    def run_context_menu_action(self, db_type, action_id, context):
        if action_id not in ("preview_meta_fix", "apply_meta_fix",
                             "manual_reverify", "manual_reset"):
            return {"success": False, "error": f"지원하지 않는 액션입니다: {action_id}"}
        if not self._is_admin():
            return {"success": False, "error": "관리자만 메타와 수동 검색어를 수정할 수 있습니다."}
        try:
            if action_id == "manual_reverify":
                return self._manual_reverify(db_type, context)
            if action_id == "manual_reset":
                return self._manual_reset(db_type, context)
            cand, err = self._fix_candidate(db_type, context)
            if err:
                return {"success": False, "error": err}
            public = {k: v for k, v in cand.items() if not k.startswith("_")}
            if action_id == "preview_meta_fix":
                return {"success": True, "preview": public}
            context = context or {}
            if context.get("confirm") is not True:
                return {"success": False, "error": "미리보기 확인이 필요합니다."}
            if (str(context.get("expected_before") or "") != cand["before_code"]
                    or str(context.get("expected_after") or "") != cand["after_code"]):
                return {"success": False,
                        "error": "미리보기 이후 상태가 바뀌었습니다. 다시 확인해 주세요."}
            # 코어 부분 수정 경로: 다른 필드는 현재 값 유지, 시리즈 전체 권
            # 업데이트 + metadata_locked=1 + 캐시 무효화가 함께 일어난다.
            try:
                from services.series_metadata_patch import apply_fields
                changed, ok, message = apply_fields(
                    db_type or "general", cand["series_name"], cand["library_id"],
                    {"publication_status": cand["after_code"]})
            except ImportError:
                gw = self.get_db_gateway(db_type or "general")
                gw.execute("""
                    UPDATE books SET publication_status = ?, metadata_locked = 1,
                           cover_updated_at = CURRENT_TIMESTAMP
                    WHERE library_id = ? AND series_name = ?
                      AND COALESCE(is_deleted,0)=0
                """, (cand["after_code"], cand["library_id"], cand["series_name"]))
                changed, ok, message = {}, True, "수정했습니다."
            if not ok:
                return {"success": False, "error": message or "메타 수정에 실패했습니다."}
            # 외부 검증 캐시의 agree를 새 메타 기준으로 맞추고 리포트 캐시 삭제
            try:
                ext = dict(cand["_item"].get("ext") or {})
                ext["agree"] = True
                self.cache_set(self._ext_cache_key(cand["_item"]),
                               json.dumps(ext, ensure_ascii=False), ttl=EXT_TTL)
                self.cache_delete(f"{CACHE_KEY}:{db_type or 'general'}")
            except Exception:
                pass
            return {"success": True, "preview": public, "changed": changed,
                    "message": (f"{cand['series_name']}: {cand['before']} → {cand['after']} "
                                f"({cand['affected_books']}권 적용)")}
        except Exception as e:
            return {"success": False, "error": f"메타 수정 처리 중 오류: {e}"}

    @staticmethod
    def _ext_cache_key(item):
        manual = item.get("manual_search") or {}
        manual_key = "|".join([
            str(manual.get("search_title") or ""),
            str(manual.get("search_author") or ""),
            str(manual.get("platform") or ""),
            str(manual.get("ext_id") or ""),
            "1" if manual.get("confirm_same") else "0",
        ]) if manual else ""
        return "ext:v5:" + hashlib.sha1(
            f"{item.get('lib_name') or ''}|{item.get('series_name')}|{manual_key}".encode("utf-8")
        ).hexdigest()

    def _cached_ext(self, item):
        try:
            hit = self.cache_get(self._ext_cache_key(item))
            if hit:
                return json.loads(hit)
        except Exception:
            pass
        return None

    def _verify_one(self, item):
        """한 시리즈의 외부 상태(캐시 미스 전제). 실패해도 예외를 내지 않는다."""
        lib = item.get("lib_name") or ""
        lib_low = lib.lower()
        manual = item.get("manual_search") or {}
        title = _clean_title(manual.get("search_title") or item.get("series_name"))
        author = str(manual.get("search_author") if manual else item.get("author") or "")
        sid = str(manual.get("ext_id") or "") if manual else _ext_id(item.get("series_name"))
        platform = str(manual.get("platform") or "auto").lower() if manual else "auto"
        # 보관함 이름에 플랫폼명이 있으면 그 플랫폼이 정답에 가장 가깝다.
        # 네이버시리즈처럼 이름이 겹치는 경우를 위해 구체적인 힌트부터 본다.
        lib_platform = ""
        for key, (_label, _fn, hints) in _PROVIDERS.items():
            if any(h in lib or h in lib_low for h in hints):
                lib_platform = key
                break
        is_kakao_lib = "kakao" in lib_low or "카카오" in lib
        is_ridi_lib = "ridi" in lib_low or "리디" in lib
        is_naver_lib = ("naver" in lib_low or "네이버" in lib) and \
            lib_platform != "naver_series"
        if platform == "auto" and not (lib_platform or is_kakao_lib or
                is_ridi_lib or is_naver_lib or
                any(h in lib for h in _WEB_LIB_HINTS)):
            return {"state": "skipped",
                    "note": "외부 검증 대상 보관함이 아니에요. 수동 검증에서 플랫폼을 골라 주세요",
                    "manual": bool(manual),
                    "search_title": title, "search_author": author}
        cache_key = self._ext_cache_key(item)
        result = None
        errors = []
        try:
            if manual and sid and platform in _ID_LOOKUP:
                # ID/URL 직접 조회: 메타 작가·제목이 틀려도 ID가 정답이다.
                result = _ID_LOOKUP[platform](sid, title, author, lib)
                if result is None:
                    result = {"state": "not_found",
                              "note": "입력한 외부 ID/URL로 작품을 찾지 못했어요. "
                                      "ID와 플랫폼을 확인해 주세요"}
                elif result.get("ext_status_code"):
                    meta_author = str(item.get("author") or "")
                    if _author_overlap(meta_author,
                                       result.get("ext_author") or "") is False:
                        result["author_mismatch"] = True
                        result["note"] = (
                            f"ID로 확정한 작품이에요. 메타 작가({meta_author})와 "
                            f"외부 작가({result.get('ext_author')})가 달라 "
                            f"메타 작가가 틀린 것으로 보여요")
                    elif _norm(result.get("ext_title")) != _norm(title):
                        result["note"] = "ID는 일치하지만 제목 표기가 달라요"
            elif platform in _PROVIDERS:
                result = _PROVIDERS[platform][1](title, author, lib)
            elif platform == "naver" or (platform == "auto" and is_naver_lib
                                         and not lib_platform):
                result = _naver_by_id(sid) if sid else _naver_search(title, author)
                if result and sid and _norm(result["ext_title"]) != _norm(title):
                    result["note"] = "ID는 일치하지만 제목 표기가 달라요"
            elif platform == "kakao" or (platform == "auto" and is_kakao_lib
                                         and not lib_platform):
                result = _kakao_by_id(sid) if sid else _kakao_search(title, author, lib)
                if result and sid and _norm(result["ext_title"]) != _norm(title):
                    result["note"] = "ID는 일치하지만 제목 표기가 달라요"
            elif platform == "ridi" or (platform == "auto" and is_ridi_lib
                                        and not lib_platform):
                result = _ridi_search(title, author)
            elif manual and sid:
                result = {"state": "error",
                          "note": "외부 ID를 쓸 플랫폼을 골라 주거나 작품 URL을 붙여넣어 주세요"}
            elif platform == "auto" and lib_platform:
                # 보관함 플랫폼에서 못 찾으면 기본 3곳으로 이어서 찾는다.
                result = _PROVIDERS[lib_platform][1](title, author, lib)
                if not result or not result.get("ext_status_code"):
                    fallback = self._verify_fallback(title, author, lib, errors,
                                                     skip={lib_platform})
                    if fallback and (fallback.get("ext_status_code") or not result):
                        result = fallback
            else:
                found = []
                for fn in (lambda: _kakao_search(title, author, lib),
                           lambda: _ridi_search(title, author),
                           lambda: _naver_search(title, author)):
                    try:
                        r = fn()
                        if r:
                            found.append(r)
                    except Exception as e:  # 한쪽 실패가 다른 쪽을 막지 않게
                        errors.append(type(e).__name__)
                if found:
                    statuses = {r["ext_status_code"] for r in found
                                if r["ext_status_code"]}
                    if len(statuses) > 1:
                        top = max(found, key=lambda r: r["confidence"])
                        result = dict(top, ext_status="", ext_status_code="",
                                      state="ambiguous",
                                      note="외부 플랫폼끼리 상태가 서로 달라요")
                    else:
                        verified = [r for r in found if r["ext_status_code"]]
                        result = max(verified or found,
                                     key=lambda r: r["confidence"])
                if not result or not result.get("ext_status_code"):
                    # 기본 3곳에서 확정 못 하면 나머지 플랫폼을 순서대로
                    # 찾는다. 확정되면 멈춰 요청 수를 제한한다.
                    fallback = self._verify_fallback(title, author, lib, errors)
                    if fallback and (fallback.get("ext_status_code") or not result):
                        result = fallback
        except Exception as e:
            errors.append(type(e).__name__)
        if result is None:
            result = {"state": "error" if errors else "not_found",
                      "note": "외부 조회 실패" if errors else "외부에서 같은 제목을 못 찾았어요"}
        result.pop("_unit_rank", None)
        result.setdefault("state", "verified" if result.get("ext_status") else "not_found")
        if manual:
            result["manual"] = True
            result["search_title"] = title
            result["search_author"] = author
            result["search_platform"] = platform
            result["search_ext_id"] = sid
            # 관리자가 같은 작품임을 명시 확인하고 외부 제목까지 정확히
            # 일치하면 제목만 일치(85%)를 수동 확정(95%)으로 올린다.
            # 판본 상태가 갈리는 ambiguous에는 적용하지 않는다.
            if (manual.get("confirm_same")
                    and _norm(result.get("ext_title")) == _norm(title)
                    and _num(result.get("confidence")) < 95
                    and (result.get("state") == "verified"
                         or result.get("_pending_status_code"))):
                # 작가 불일치로 보류됐던 후보도 같은 작품 확인이면 확정.
                if result.get("_pending_status_code"):
                    result["ext_status_code"] = result.pop("_pending_status_code")
                    result["ext_status"] = result.pop("_pending_status", "")
                    result["state"] = "verified"
                result["confidence"] = 95
                result["method"] = "manual"
                result["note"] = "관리자가 같은 작품임을 확인했어요"
        result.pop("_pending_status_code", None)
        result.pop("_pending_status", None)
        result["agree"] = _agree(str(item.get("status_code") or ""), result)
        try:
            self.cache_set(cache_key, json.dumps(result, ensure_ascii=False),
                           ttl=EXT_TTL if result["state"] == "verified" else EXT_FAIL_TTL)
        except Exception:
            pass
        return result

    @staticmethod
    def _verify_fallback(title, author, lib, errors, skip=()):
        """추가 플랫폼들을 순서대로 조회해 처음 확정된 결과를 돌려준다.
        판본 충돌(ambiguous)은 보관해 두고 다음 플랫폼이 확정하면 그걸 쓴다."""
        ambiguous = None
        local_errors = []
        responded = False
        for key in _FALLBACK_ORDER:
            if key in skip:
                continue
            try:
                r = _PROVIDERS[key][1](title, author, lib)
            except Exception as e:
                local_errors.append(type(e).__name__)
                continue
            responded = True  # 응답은 왔고 못 찾은 것
            if not r:
                continue
            if r.get("ext_status_code"):
                return r
            if ambiguous is None and r.get("state") == "ambiguous":
                ambiguous = r
        # 한 곳이 실패해도 다른 곳이 응답했으면 '조회 실패'가 아니라
        # '못 찾음'이다. 전부 실패했을 때만 오류로 올린다.
        if not responded:
            errors.extend(local_errors)
        return ambiguous

    def _attach_external(self, sections, db_type="general"):
        """표시 항목에 외부 검증을 붙이고 요약 카운트를 돌려준다.

        캐시(24시간)에 있는 항목은 상한을 소모하지 않고 전부 붙인다.
        새로 외부 조회하는 항목만 한 집계당 EXT_NET_MAX개로 제한하고,
        우선순위(휴재·멈춘 연재·읽는 중·찜·최근 → 상태별 목록) 순으로
        채운다. 못 채운 항목은 pending으로 남아 다음 집계(30분 뒤 또는
        새로고침)에서 이어서 검증된다. 전체 70만 권을 한 번에 조회하지
        않으므로 외부 사이트 차단 위험이 낮고, 표시되는 항목부터
        점진적으로 캐시가 쌓인다.
        """
        overrides = self._manual_overrides(db_type)
        unique = {}
        for arr in sections.values():
            for item in arr:
                self._attach_manual_override(db_type, item, overrides)
                unique.setdefault((item.get("library_id"), item.get("series_name")), item)
        priority = []
        for name in ("hiatus", "stalled", "reading", "favorites", "recent",
                     "ongoing", "completed"):
            for item in sections.get(name, []):
                key = (item.get("library_id"), item.get("series_name"))
                if key not in priority:
                    priority.append(key)
        targets = priority[:EXT_MAX]
        results = {}
        uncached = []
        for key in targets:
            hit = self._cached_ext(unique[key])
            if hit is not None:
                results[key] = hit
            else:
                uncached.append(key)
        net_targets = uncached[:EXT_NET_MAX]
        if net_targets:
            with ThreadPoolExecutor(max_workers=EXT_WORKERS) as pool:
                for key, res in zip(net_targets, pool.map(
                        lambda k: self._verify_one(unique[k]), net_targets)):
                    results[key] = res
        summary = {"checked": len(results), "verified": 0, "mismatch": 0,
                   "ambiguous": 0, "not_found": 0, "error": 0,
                   "skipped": 0, "cached": len(results) - len(net_targets),
                   "fetched": len(net_targets),
                   "pending": len(targets) - len(results)}
        for res in results.values():
            state = res.get("state") or "not_found"
            if state in summary:
                summary[state] += 1
            if res.get("agree") is False:
                summary["mismatch"] += 1
        for arr in sections.values():
            for item in arr:
                key = (item.get("library_id"), item.get("series_name"))
                item["ext"] = results.get(key) or {
                    "state": "pending",
                    "note": "검증 대기 중이에요 (새로고침하면 이어서 검증)"}
        return summary

    def _compute(self, db_type):
        gw = self.get_db_gateway(db_type or "general")

        kpi_rows = gw.fetch_all("""
            SELECT COALESCE(b.publication_status,'') AS s, COUNT(*) AS n,
                   SUM(ss.latest_added >= NOW() - INTERVAL 7 DAY) AS recent7,
                   SUM(ss.latest_added >= NOW() - INTERVAL 30 DAY) AS recent30
            FROM series_summary ss
            LEFT JOIN books b ON b.id = ss.representative_book_id
            GROUP BY s
        """) or []
        by_status = {str(r.get("s") or ""): _num(r.get("n")) for r in kpi_rows}
        recent7_total = sum(_num(r.get("recent7")) for r in kpi_rows)
        by_status30 = {str(r.get("s") or ""): _num(r.get("recent30")) for r in kpi_rows}
        multi = gw.fetch_all(
            "SELECT COUNT(*) AS n FROM series_summary WHERE series_book_count >= 3") or [{}]

        # 최근 업데이트: 단권 임포트 노이즈를 줄이기 위해 2권 이상이거나 상태가 있는 시리즈
        recent = gw.fetch_all(_BASE + f"""
            WHERE ss.latest_added >= NOW() - INTERVAL 30 DAY
              AND (ss.series_book_count >= 2 OR COALESCE(b.publication_status,'') IN ('0','1','2'))
            ORDER BY ss.latest_added DESC
            LIMIT {DISPLAY_LIMIT}
        """) or []

        # 최근 7일 새 권 수 (위 후보 시리즈만)
        new7 = {}
        if recent:
            keys = {(r.get("series_name"), r.get("library_id")) for r in recent}
            rows = gw.fetch_all("""
                SELECT series_name, library_id, COUNT(*) AS n
                FROM books
                WHERE COALESCE(is_deleted,0)=0 AND created_at >= NOW() - INTERVAL 7 DAY
                GROUP BY series_name, library_id
            """) or []
            for r in rows:
                k = (r.get("series_name"), r.get("library_id"))
                if k in keys:
                    new7[k] = _num(r.get("n"))

        # 읽는 중: 진행 중(미완독) 기록이 있는 시리즈
        reading_rows = gw.fetch_all(f"""
            SELECT b.series_name, b.library_id, l.name AS lib_name,
                   COALESCE(l.content_kind,'') AS content_kind,
                   MIN(b.id) AS book_id, MIN(b.author) AS author,
                   COALESCE(MIN(b.publication_status),'') AS status,
                   COUNT(DISTINCT p.book_id) AS started,
                   SUM(p.is_completed) AS completed,
                   MAX(p.last_read_at) AS last_read_at,
                   ss.series_book_count AS book_count, ss.latest_added
            FROM user_progress p
            JOIN books b ON b.id = p.book_id
            JOIN libraries l ON l.id = b.library_id
            LEFT JOIN series_summary ss
                   ON ss.library_id = b.library_id AND ss.series_key = b.series_name
            WHERE COALESCE(b.is_deleted,0)=0 AND COALESCE(b.series_name,'')<>''
            GROUP BY b.series_name, b.library_id, l.name, l.content_kind,
                     ss.series_book_count, ss.latest_added
            HAVING SUM(COALESCE(p.is_completed,0)=0) > 0
            ORDER BY last_read_at DESC
            LIMIT {DISPLAY_LIMIT}
        """) or []

        fav_rows = gw.fetch_all(f"""
            SELECT b.series_name, b.library_id, l.name AS lib_name,
                   COALESCE(l.content_kind,'') AS content_kind,
                   MIN(b.id) AS book_id, MIN(b.author) AS author,
                   COALESCE(MIN(b.publication_status),'') AS status,
                   COUNT(DISTINCT f.user_id) AS fans, MAX(f.created_at) AS fav_at,
                   ss.series_book_count AS book_count, ss.latest_added
            FROM user_favorites f
            JOIN books b ON b.id = f.book_id
            JOIN libraries l ON l.id = b.library_id
            LEFT JOIN series_summary ss
                   ON ss.library_id = b.library_id AND ss.series_key = b.series_name
            WHERE COALESCE(b.is_deleted,0)=0 AND COALESCE(b.series_name,'')<>''
            GROUP BY b.series_name, b.library_id, l.name, l.content_kind,
                     ss.series_book_count, ss.latest_added
            ORDER BY fav_at DESC
            LIMIT {DISPLAY_LIMIT}
        """) or []

        # 오래 멈춘 연재: 연재 상태인데 60일 넘게 새 권이 없음
        stalled = gw.fetch_all(_BASE + f"""
            WHERE b.publication_status = '0' AND ss.series_book_count >= 3
              AND ss.latest_added < NOW() - INTERVAL 60 DAY
            ORDER BY ss.latest_added ASC
            LIMIT {STALLED_LIMIT}
        """) or []

        hiatus = gw.fetch_all(_BASE + f"""
            WHERE b.publication_status = '1'
            ORDER BY ss.latest_added DESC
            LIMIT {DISPLAY_LIMIT}
        """) or []

        # 상태별 목록: 연재/완결은 최근 30일 기준을 유지한다(전용 목록,
        # 최근 업데이트순 DISPLAY_LIMIT개). 휴재는 최근 30일 내 업데이트가
        # 0개라 30일 기준을 적용하면 항상 비어 버리므로 전체를 표시한다.
        ongoing = gw.fetch_all(_BASE + f"""
            WHERE b.publication_status = '0'
              AND ss.latest_added >= NOW() - INTERVAL 30 DAY
            ORDER BY ss.latest_added DESC
            LIMIT {DISPLAY_LIMIT}
        """) or []
        completed = gw.fetch_all(_BASE + f"""
            WHERE b.publication_status = '2'
              AND ss.latest_added >= NOW() - INTERVAL 30 DAY
            ORDER BY ss.latest_added DESC
            LIMIT {DISPLAY_LIMIT}
        """) or []

        # KPI는 표시 상한(60)이 아닌 실제 전체 개수
        totals = gw.fetch_all("""
            SELECT
              (SELECT COUNT(*) FROM (
                 SELECT 1 FROM user_progress p JOIN books b ON b.id=p.book_id
                 WHERE COALESCE(b.is_deleted,0)=0 AND COALESCE(b.series_name,'')<>''
                 GROUP BY b.series_name, b.library_id
                 HAVING SUM(COALESCE(p.is_completed,0)=0) > 0) x) AS reading_total,
              (SELECT COUNT(DISTINCT CONCAT(b.library_id,'|',b.series_name))
                 FROM user_favorites f JOIN books b ON b.id=f.book_id
                 WHERE COALESCE(b.is_deleted,0)=0 AND COALESCE(b.series_name,'')<>'') AS fav_total,
              (SELECT COUNT(*) FROM series_summary ss
                 JOIN books b ON b.id=ss.representative_book_id
                 WHERE b.publication_status='0' AND ss.series_book_count>=3
                   AND ss.latest_added < NOW() - INTERVAL 60 DAY) AS stalled_total
        """) or [{}]
        reading_keys = {(r.get("series_name"), r.get("library_id")) for r in reading_rows}
        fav_keys = {(r.get("series_name"), r.get("library_id")) for r in fav_rows}

        def _flags(r):
            key = (r.get("series_name"), r.get("library_id"))
            return {"reading": key in reading_keys, "favorite": key in fav_keys}

        sections = {
            "recent": [_item(r, {
                "new7": new7.get((r.get("series_name"), r.get("library_id")), 0),
                **_flags(r),
            }) for r in recent],
            "ongoing": [_item(r, _flags(r)) for r in ongoing],
            "hiatus": [_item(r, _flags(r)) for r in hiatus],
            "completed": [_item(r, _flags(r)) for r in completed],
            "reading": [_item(r, {
                "started": _num(r.get("started")),
                "completed": _num(r.get("completed")),
                "last_read_at": str(r.get("last_read_at") or ""),
                **_flags(r), "reading": True,
            }) for r in reading_rows],
            "favorites": [_item(r, {
                "fans": _num(r.get("fans")),
                "fav_at": str(r.get("fav_at") or ""),
                **_flags(r), "favorite": True,
            }) for r in fav_rows],
            "stalled": [_item(r, _flags(r)) for r in stalled],
        }
        external = self._attach_external(sections, db_type)
        return {
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "external": external,
            "kpi": {
                "ongoing": by_status.get("0", 0),
                "hiatus": by_status.get("1", 0),
                "completed": by_status.get("2", 0),
                "recent7": recent7_total,
                "ongoing30": by_status30.get("0", 0),
                "hiatus30": by_status30.get("1", 0),
                "completed30": by_status30.get("2", 0),
                "display_limit": DISPLAY_LIMIT,
                "multi": _num(multi[0].get("n")) if multi else 0,
                "reading": _num(totals[0].get("reading_total")) if totals else len(reading_rows),
                "favorites": _num(totals[0].get("fav_total")) if totals else len(fav_rows),
                "stalled": _num(totals[0].get("stalled_total")) if totals else len(stalled),
            },
            **sections,
        }

    def _cached_report(self, db_type):
        try:
            hit = self.cache_get(f"{CACHE_KEY}:{db_type or 'general'}")
            if hit:
                return json.loads(hit)
        except Exception:
            pass
        return None

    def _report(self, db_type, refresh=False):
        if not refresh:
            hit = self._cached_report(db_type)
            if hit:
                return hit
        with _COMPUTE_LOCK:
            if not refresh:
                hit = self._cached_report(db_type)
                if hit:
                    return hit
            data = self._compute(db_type)
            try:
                self.cache_set(f"{CACHE_KEY}:{db_type or 'general'}",
                               json.dumps(data, ensure_ascii=False), ttl=CACHE_TTL)
            except Exception:
                pass
            return data

    def get_dashboard_data(self, db_type, limit=10):
        limit = int(limit or 10)
        if limit >= 100000:
            return {"success": True, "report": self._report(db_type, refresh=limit >= 100001),
                    "items": []}
        report = self._cached_report(db_type)
        if not report:
            return {"success": True, "items": [{
                "item_type": "metric", "metric": "추적 준비 중", "value": "-",
                "description": "사이드바 시리즈 추적 센터에서 한 번 열면 결과가 캐시됩니다."}]}
        k = report["kpi"]
        items = [{
            "item_type": "metric",
            "metric": f"연재 중 {k['ongoing']:,}개",
            "value": f"최근 7일 {k['recent7']:,}개 업데이트",
            "description": f"읽는 중 {k['reading']} · 찜 {k['favorites']} · 휴재 {k['hiatus']} · {report['generated_at']} 기준",
        }]
        for s in report["recent"][:max(0, limit - 1)]:
            items.append({
                "item_type": "metric",
                "metric": s["series_name"],
                "value": s["status"] or f"{s['book_count']}권",
                "description": f"{s['lib_name']} · {s['book_count']}권 · {s['latest_added'][:16]}",
            })
        return {"success": True, "items": items}
