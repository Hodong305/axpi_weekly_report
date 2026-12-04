"""D1 고정 목록 순회 ② 검색어(설계서 4.3, 2026-12-03 추가, 2026-12-04 D3에서 D1로 묶음): queries.yaml의 news_search 검색어로 뉴스 검색 RSS를 돌려 후보 URL을 모은다.

LLM 탐색(D2)은 모델·사람 손에 따라 주마다 양이 크게 흔들리고(W49: GPT 30, Gemini 3, Claude 0),
레지스트리 피드(D1)는 최근 항목만 담아 기간을 덮지 못하는 매체가 많다. 이 경로는 같은 검색어를 매주 같은 방식으로 돌려
경쟁사·분야별 소식을 일정하게 모은다. 후보 URL만 모으고 본문·날짜·제목 판정은 레코드 만들기(build_record)가 그대로 한다.

검색 엔진은 Bing 뉴스 RSS(`format=rss`)다. 결과 링크의 `url=` 매개변수에 원문 주소가 들어 있어 별도 해석 없이 원문을 연다.
"""
import re
from datetime import timedelta
from urllib.parse import parse_qs, quote_plus, urlsplit

from .registry import _parse_rss, _in_scan_range, filter_keywords, title_passes

BING_NEWS = "https://www.bing.com/news/search?q={q}&format=rss&setmkt={mkt}&qft=interval%3d%229%22&count=50"   # interval 9 = 지난 한 달
MARKETS = {"ko": "ko-KR", "en": "en-US", "ja": "ja-JP", "zh": "zh-CN"}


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


def search_news(queries_cfg, fetcher, start, end, margin_days, keywords=None, log=print):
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
        items, _ = _parse_rss(f.content)
        lg["items"] = len(items)
        for it in items:
            src = unwrap(it["url"])
            if not re.match(r"^https?://", src) or src in seen:
                continue
            host = (urlsplit(src).hostname or "").lower()
            if any(host == d or host.endswith("." + d) for d in skip):     # 재게시·투자 정보·개인 블로그 플랫폼
                continue
            if not _in_scan_range(it["date_hint"], start, end, margin_days):
                continue
            if not title_passes(it.get("title_hint"), filter_keywords(keywords, True)):
                continue
            seen.add(src)
            cands.append({"url": src, "date_hint": it["date_hint"], "at_hint": it["at_hint"],
                          "discovery": {"route": "registry", "agent": "script", "source_id": "news_search", "query": q},   # 수집 계약(스키마) 그대로: 스크립트 경로
                          "topic_hints": topics, "track": "A"})
            lg["kept"] += 1
            if lg["kept"] >= cap:
                break
    log(f"  D1 검색어 순회: 검색어 {len(logs)}개, 후보 {len(cands)}건")
    return cands, logs
