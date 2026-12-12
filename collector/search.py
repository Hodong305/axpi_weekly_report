"""D1 고정 목록 순회 ② 검색어(설계서 4.3, 2026-12-03 추가, 2026-12-04 D3에서 D1로 묶음): queries.yaml의 news_search 검색어로 뉴스 검색 RSS를 돌려 후보 URL을 모은다.

LLM 탐색(D2)은 모델·사람 손에 따라 주마다 양이 크게 흔들리고(W49: GPT 30, Gemini 3, Claude 0),
레지스트리 피드(D1)는 최근 항목만 담아 기간을 덮지 못하는 매체가 많다. 이 경로는 같은 검색어를 매주 같은 방식으로 돌려
경쟁사·분야별 소식을 일정하게 모은다. 후보 URL만 모으고 본문·날짜·제목 판정은 레코드 만들기(build_record)가 그대로 한다.

검색 엔진은 Bing 뉴스 RSS(`format=rss`)다. 결과 링크의 `url=` 매개변수에 원문 주소가 들어 있어 별도 해석 없이 원문을 연다.
"""
import re
from datetime import timedelta
from urllib.parse import parse_qs, quote_plus, urlsplit, urljoin

from .registry import _parse_rss, _in_scan_range, filter_keywords, title_passes

BING_NEWS = "https://www.bing.com/news/search?q={q}&format=rss&setmkt={mkt}&qft=interval%3d%229%22&count=50"   # interval 9 = 지난 한 달
# zh: Bing이 zh-CN 뉴스 RSS를 첫 화면으로 돌려보내(302, 2026-12-12 확인) zh-HK를 쓴다. 간체 검색어도 결과가 나온다.
MARKETS = {"ko": "ko-KR", "en": "en-US", "ja": "ja-JP", "zh": "zh-HK"}


def unwrap(url):
    """Bing 뉴스 결과 링크(apiclick.aspx?…&url=원문)를 원문 주소로 바꾼다. 원문 주소가 아니면 그대로."""
    parts = urlsplit(url)
    if parts.hostname and parts.hostname.endswith("bing.com"):
        got = parse_qs(parts.query).get("url")
        if got:
            return got[0]
    return url


def build_queries(queries_cfg):
    """news_search 설정 → [(검색어, 언어, 분야 힌트 목록)].
    - queries: [{q, lang, topics}] 고정 검색어
    - competitor_terms: {lang: [키워드…]} × competitors 이름(언어별 표기) → '회사 키워드' 검색어"""
    ns = (queries_cfg or {}).get("news_search") or {}
    out = []
    for q in ns.get("queries") or []:
        out.append((q["q"], q.get("lang", "en"), list(q.get("topics") or [])))
    terms = ns.get("competitor_terms") or {}
    for c in ns.get("competitors") or []:
        for lang, names in (c.get("names") or {}).items():
            for name in names:
                for t in terms.get(lang) or []:
                    out.append((f"{name} {t}", lang, ["T1_CHIPMAKER"]))
    seen, uniq = set(), []
    for q in out:
        if (q[0], q[1]) not in seen:
            seen.add((q[0], q[1]))
            uniq.append(q)
    return uniq


def search_news(queries_cfg, fetcher, start, end, margin_days, keywords=None, log=print, settings=None):
    """반환: (후보 목록, 로그 목록). 로그는 검색어마다 {query, lang, status, items, kept, note}."""
    ns = (queries_cfg or {}).get("news_search") or {}
    if not ns.get("enabled", False):
        return [], []
    cap = int(ns.get("max_per_query", 20))
    skip = [d.lower() for d in ns.get("exclude_domains") or []]
    cands, logs, seen = [], [], set()
    for q, lang, topics in build_queries(queries_cfg):
        url = (ns.get("endpoint") or BING_NEWS).format(q=quote_plus(q), mkt=MARKETS.get(lang, "en-US"))
        f = fetcher.get(url)
        lg = {"id": f"search:{q}", "query": q, "lang": lang, "method": "news_search", "status": f.status if f else None,
              "items": 0, "kept": 0, "note": "", "url_host": "www.bing.com"}
        logs.append(lg)
        if not f or not f.ok:
            lg["note"] = f.error if f and f.error else f"HTTP {f.status if f else '-'}"
            continue
        items, failed = _parse_rss(f.content)
        lg.update(parse_failed=failed, remaining="unknown" if failed else 0,
                  next_page=None, filtered=0, rejected=[], batches=0)
        if failed:
            lg["note"] = "RSS 파싱 실패"
        import feedparser
        visited = {url}
        while not failed:
            links = feedparser.parse(f.content).feed.get("links", [])
            href = next((link.get("href") for link in links if link.get("rel") == "next"), None)
            if not href:
                break
            page = urljoin(url, href)
            lg["next_page"] = page
            if (urlsplit(page)[:2] != urlsplit(url)[:2] or page in visited
                    or len(visited) >= int(ns.get("max_pages", 5))):
                lg.update(remaining="unknown", note="다음 페이지 미확인")
                break
            visited.add(page)
            f = fetcher.get(page)
            if not f or not f.ok:
                lg.update(remaining="unknown", note="다음 페이지 조회 실패")
                break
            more, failed = _parse_rss(f.content)
            if failed:
                lg.update(parse_failed=True, remaining="unknown", note="다음 페이지 파싱 실패")
                break
            items.extend(more)
            lg["next_page"] = None
            url = page
        if len(items) >= 50 and len(visited) == 1 and not lg["next_page"]:
            # RSS가 다음 쪽을 주지 않는 경우 동일 기업·언어의 기간을 나누어 보완한다.
            # 공급자가 검색 연산자를 보장하지 않으므로 잔여 범위는 보수적으로 남긴다.
            lg.update(remaining="unknown", note="검색 공급자 응답 상한", partitions=[])
            mid = start + (end - start) / 2
            for left, right in ((start, mid), (mid, end)):
                query = f"{q} after:{(left - timedelta(days=1)).date()} before:{(right + timedelta(days=1)).date()}"
                endpoint = ns.get("endpoint") or BING_NEWS
                part = fetcher.get(endpoint.format(q=quote_plus(query), mkt=MARKETS.get(lang, "en-US")))
                more, broken = _parse_rss(part.content) if part and part.ok else ([], True)
                lg["partitions"].append({"query": query, "lang": lang, "items": len(more), "failed": broken})
                items.extend(more)
        lg["pages"] = len(visited)
        lg["items"] = len(items)
        for index, it in enumerate(items):
            lg["batches"] = index // max(1, cap) + 1
            src = unwrap(it["url"])
            if not re.match(r"^https?://", src) or src in seen:
                continue
            host = (urlsplit(src).hostname or "").lower()
            if any(host == d or host.endswith("." + d) for d in skip):     # 재게시·투자 정보·개인 블로그 플랫폼
                continue
            if not _in_scan_range(it["date_hint"], start, end, margin_days):
                continue
            source = settings.source_for_url(src) if settings else None
            official = source and source.get("source_type") == "company_official"
            if settings and not official:
                from .build import official_type
                official = official_type(settings, host) == "company_official"
            if not official and not title_passes(it.get("title_hint"), filter_keywords(keywords, True)):
                lg["rejected"].append({"url": src, "title": it.get("title_hint"),
                                       "query": q, "reason": "title_filter"})
                continue
            seen.add(src)
            cands.append({"url": src, "date_hint": it["date_hint"], "at_hint": it["at_hint"],
                          "discovery": {"route": "registry", "agent": "script", "source_id": "news_search", "query": q},   # 수집 계약(스키마) 그대로: 스크립트 경로
                          "topic_hints": topics, "track": "A"})
            lg["kept"] += 1
        lg["filtered"] = len(items) - lg["kept"]

    log(f"  D1 검색어 순회: 검색어 {len(logs)}개, 후보 {len(cands)}건")
    return cands, logs
