# -*- coding: utf-8 -*-
"""라이브러리 닥터 - 읽기 전용 메타데이터 품질/중복 후보 진단.

자동 삭제, 자동 병합, 메타데이터 수정을 하지 않는다. 결과는 6시간 캐시한다.
기존 깨진 파일 검사(file_health), 빠진 권 찾기(missing_volumes),
메타데이터 자동 보강(meta_enrich)과 겹치지 않게 전체 품질 점수와
중복 후보, 보강 우선순위를 한 화면에 모은다.
"""
import json
import threading
from datetime import datetime

from plugins.metadata.base import BaseMetadataProvider

CACHE_KEY = "report:v1"
CACHE_TTL = 6 * 3600
_COMPUTE_LOCK = threading.Lock()
FIELDS = [
    ("cover", "표지", "cover_image", 25),
    ("author", "작가", "author", 20),
    ("summary", "소개글", "summary", 20),
    ("genre", "장르", "genre", 10),
    ("publisher", "출판사", "publisher", 10),
    ("release_date", "발행일", "release_date", 10),
    ("isbn", "ISBN", "isbn", 5),
]


def _num(v):
    try:
        return int(v or 0)
    except Exception:
        return 0


def _pct(miss, total):
    return round((miss * 100.0 / total), 1) if total else 0.0


class LibraryDoctorMetadataProvider(BaseMetadataProvider):
    id = "library_doctor"
    name = "라이브러리 닥터"
    is_searchable = False
    admin_only = True
    config_schema = []
    dashboard_widget = {
        "title": "라이브러리 닥터",
        "subtitle": "메타데이터 품질 · 중복 후보",
        "icon": "fa-solid fa-stethoscope",
        "limit": 8,
        "supported_types": ["general", "adult", "audiobook", "video"],
    }
    category_tab = {
        "title": "라이브러리 닥터",
        "icon": "fa-solid fa-stethoscope",
        "order": 71,
        "sessions": "all",
    }

    def search(self, db_type, query):
        return []

    def apply(self, db_type, book_id, item_data):
        return False, "라이브러리 닥터는 읽기 전용 진단 플러그인입니다."

    def _compute(self, db_type):
        gw = self.get_db_gateway(db_type or "general")
        miss_expr = ", ".join(
            f"SUM(CASE WHEN b.{col} IS NULL OR TRIM(CAST(b.{col} AS CHAR))='' THEN 1 ELSE 0 END) AS miss_{key}"
            for key, _label, col, _w in FIELDS
        )
        rows = gw.fetch_all(f"""
            SELECT b.library_id, l.name AS lib_name, COALESCE(l.content_kind,'') AS content_kind,
                   COUNT(*) AS total, {miss_expr}
            FROM books b JOIN libraries l ON l.id=b.library_id
            WHERE COALESCE(b.is_deleted,0)=0
            GROUP BY b.library_id, l.name, l.content_kind
            ORDER BY total DESC
        """) or []

        libraries = []
        totals = {"total": 0}
        for key, _label, _col, _w in FIELDS:
            totals["miss_" + key] = 0
        for r in rows:
            total = _num(r.get("total"))
            if not total:
                continue
            missing = {}
            penalty = 0.0
            for key, label, _col, weight in FIELDS:
                miss = _num(r.get("miss_" + key))
                missing[key] = {"label": label, "count": miss, "pct": _pct(miss, total)}
                penalty += weight * miss / total
                totals["miss_" + key] += miss
            totals["total"] += total
            libraries.append({
                "library_id": r.get("library_id"),
                "lib_name": r.get("lib_name") or "",
                "content_kind": r.get("content_kind") or "",
                "total": total,
                "score": round(max(0.0, 100.0 - penalty), 1),
                "missing": missing,
            })
        libraries.sort(key=lambda x: (x["score"], -x["total"]))

        total_all = totals["total"]
        overall_missing = {}
        penalty = 0.0
        for key, label, _col, weight in FIELDS:
            miss = totals["miss_" + key]
            overall_missing[key] = {"label": label, "count": miss, "pct": _pct(miss, total_all)}
            if total_all:
                penalty += weight * miss / total_all
        overall = {
            "total": total_all,
            "libraries": len(libraries),
            "score": round(max(0.0, 100.0 - penalty), 1) if total_all else 0,
            "missing": overall_missing,
        }

        # 중복 후보 1: 같은 파일 크기 + 같은 제목 (신뢰도 높음)
        dup_size = gw.fetch_all("""
            SELECT MIN(b.title) AS title, MIN(b.author) AS author, MIN(b.series_name) AS series_name,
                   MIN(b.id) AS book_id, MIN(b.library_id) AS library_id,
                   b.file_size, COUNT(*) AS n, COUNT(DISTINCT b.library_id) AS libs
            FROM books b
            WHERE COALESCE(b.is_deleted,0)=0 AND b.file_size>10240
              AND COALESCE(b.title,'')<>'' AND b.title NOT REGEXP '^[0-9]+$'
            GROUP BY LOWER(TRIM(b.title)), b.file_size
            HAVING n>1
            ORDER BY libs DESC, n DESC
            LIMIT 100
        """) or []
        # 중복 후보 2: 같은 제목+작가+시리즈가 여러 라이브러리에 있음
        dup_cross = gw.fetch_all("""
            SELECT MIN(b.title) AS title, MIN(b.author) AS author, MIN(b.series_name) AS series_name,
                   MIN(b.id) AS book_id, MIN(b.library_id) AS library_id,
                   COUNT(*) AS n, COUNT(DISTINCT b.library_id) AS libs
            FROM books b
            WHERE COALESCE(b.is_deleted,0)=0
              AND COALESCE(b.title,'')<>'' AND COALESCE(b.author,'')<>''
              AND b.title NOT REGEXP '^[0-9]+$'
            GROUP BY LOWER(TRIM(b.title)), LOWER(TRIM(b.author)), LOWER(TRIM(COALESCE(b.series_name,'')))
            HAVING libs>1
            ORDER BY libs DESC, n DESC
            LIMIT 100
        """) or []

        duplicates = []
        seen = set()
        for kind, confidence, src in (
            ("같은 제목 · 같은 파일 크기", "높음", dup_size),
            ("여러 라이브러리에 같은 제목·작가", "보통", dup_cross),
        ):
            for r in src:
                key = (str(r.get("title") or "").strip().lower(), str(r.get("author") or "").strip().lower(), _num(r.get("n")))
                if key in seen:
                    continue
                seen.add(key)
                duplicates.append({
                    "kind": kind,
                    "confidence": confidence,
                    "title": r.get("title") or "",
                    "author": r.get("author") or "",
                    "series_name": r.get("series_name") or "",
                    "book_id": r.get("book_id"),
                    "library_id": r.get("library_id"),
                    "count": _num(r.get("n")),
                    "libraries": _num(r.get("libs")),
                    "file_size": _num(r.get("file_size")),
                })

        # 보강 큐: 표지/작가/소개글이 비어 있는 최근 항목 표본
        queue = gw.fetch_all("""
            SELECT b.id AS book_id, b.library_id, l.name AS lib_name, b.title, b.series_name, b.author,
                   CASE WHEN b.cover_image IS NULL OR b.cover_image='' THEN 1 ELSE 0 END AS no_cover,
                   CASE WHEN b.author IS NULL OR b.author='' THEN 1 ELSE 0 END AS no_author,
                   CASE WHEN b.summary IS NULL OR b.summary='' THEN 1 ELSE 0 END AS no_summary,
                   CASE WHEN b.isbn IS NULL OR b.isbn='' THEN 1 ELSE 0 END AS no_isbn
            FROM books b JOIN libraries l ON l.id=b.library_id
            WHERE COALESCE(b.is_deleted,0)=0 AND (
                b.cover_image IS NULL OR b.cover_image='' OR
                b.author IS NULL OR b.author='' OR
                b.summary IS NULL OR b.summary='')
            ORDER BY b.id DESC
            LIMIT 100
        """) or []
        enrich_queue = []
        for r in queue:
            lacks = []
            if _num(r.get("no_cover")):
                lacks.append("표지")
            if _num(r.get("no_author")):
                lacks.append("작가")
            if _num(r.get("no_summary")):
                lacks.append("소개글")
            if _num(r.get("no_isbn")):
                lacks.append("ISBN")
            enrich_queue.append({
                "book_id": r.get("book_id"),
                "library_id": r.get("library_id"),
                "lib_name": r.get("lib_name") or "",
                "title": r.get("title") or "",
                "series_name": r.get("series_name") or "",
                "author": r.get("author") or "",
                "lacks": lacks,
            })

        return {
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "overall": overall,
            "libraries": libraries,
            "duplicates": duplicates[:100],
            "enrich_queue": enrich_queue,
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
        # 동시 요청이 같은 전체 진단을 중복 실행해 DB를 막지 않게 한 번만 계산한다.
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
        # category_tab UI는 limit=100000(캐시), 새로고침은 limit=100001 로 호출한다.
        limit = int(limit or 10)
        if limit >= 100000:
            report = self._report(db_type, refresh=limit >= 100001)
            return {"success": True, "report": report, "items": []}
        # 대시보드 위젯은 캐시만 읽는다. 캐시 미스 때 전체 진단(수십 초)을
        # 위젯 요청 안에서 돌리면 홈/플러그인 화면 로딩이 함께 걸린다.
        report = self._cached_report(db_type)
        if not report:
            return {"success": True, "items": [{
                "item_type": "metric",
                "metric": "진단 준비 중",
                "value": "-",
                "description": "사이드바 라이브러리 닥터에서 한 번 열면 결과가 캐시됩니다.",
            }]}
        overall = report["overall"]
        items = [{
            "item_type": "metric",
            "metric": f"품질 점수 {overall['score']}점",
            "value": f"{overall['total']:,}권",
            "description": f"라이브러리 {overall['libraries']}개 · 중복 후보 {len(report['duplicates'])}건 · {report['generated_at']} 기준",
        }]
        for lib in report["libraries"][:max(0, limit - 1)]:
            worst = sorted(lib["missing"].values(), key=lambda x: -x["pct"])[:2]
            desc = " · ".join(f"{w['label']} 누락 {w['pct']}%" for w in worst if w["pct"] > 0)
            items.append({
                "item_type": "metric",
                "metric": lib["lib_name"],
                "value": f"{lib['score']}점",
                "description": f"{lib['total']:,}권" + (f" · {desc}" if desc else ""),
            })
        return {"success": True, "items": items}
