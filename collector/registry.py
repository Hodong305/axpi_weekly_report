"""D1 레지스트리 순회: sources.yaml의 발행처 목록에서 후보 URL을 모은다."""
import re
from datetime import timedelta
from urllib.parse import urljoin, urlsplit

from lxml import etree, html as lxml_html

from .extract import decode_html, parse_when

CRAWL_METHODS = {"rss", "sitemap", "list_html"}


def url_allowed(src, url):
    inc = src.get("include_url_patterns") or []
    exc = src.get("exclude_url_patterns") or []
    if inc and not any(re.search(p, url) for p in inc):
        return False
    return not any(re.search(p, url) for p in exc)


def title_passes(title, kw):
    """제목 키워드 필터(4.2, 2026-12-03): 제외어가 있으면 버리고, 포함어 목록이 있으면 하나라도 있어야 남긴다.
    제목을 모르면(빈칸) 남긴다. 대소문자는 무시한다. 분야 적합성 판정은 여전히 사내 1단계가 한다."""
    if not kw or not title:
        return True
    t = title.lower()
    if any(x.lower() in t for x in kw.get("exclude") or []):
        return False
    inc = kw.get("include") or []
    return not inc or any(x.lower() in t for x in inc)


def _in_scan_range(date_str, start, end, margin_days):
    """피드 날짜는 힌트다. 여유일을 두고 명백히 범위 밖인 항목만 건너뛴다. 날짜가 없으면 후보로 둔다."""
    if not date_str:
        return True
    d = date_str[:10]
    return (start - timedelta(days=margin_days)).date().isoformat() <= d < (end + timedelta(days=margin_days)).date().isoformat()


def _parse_rss(raw):
    import feedparser
    feed = feedparser.parse(raw)
    out = []
    for e in feed.entries:
        link = e.get("link")
        if not link:
            continue
        when = e.get("published") or e.get("updated") or e.get("dc_date")
        at, d = parse_when(when) if when else (None, None)
        out.append({"url": link.strip(), "date_hint": d, "at_hint": at, "title_hint": (e.get("title") or "").strip()})
    return out, bool(feed.bozo) and not feed.entries


def _parse_sitemap(raw, fetcher, depth=0):
    out = []
    try:
        root = etree.fromstring(raw)
    except etree.XMLSyntaxError:
        return out, True
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    if root.tag.endswith("sitemapindex") and depth == 0:
        for loc in root.findall("s:sitemap/s:loc", ns)[-3:]:  # 최근 하위 사이트맵 3개만
            sub = fetcher.get(loc.text.strip())
            if sub and sub.ok:
                items, _ = _parse_sitemap(sub.content, fetcher, depth + 1)
                out.extend(items)
        return out, False
    for u in root.findall("s:url", ns):
        loc = u.find("s:loc", ns)
        lm = u.find("s:lastmod", ns)
        if loc is None or not (loc.text or "").strip():
            continue
        at, d = parse_when(lm.text) if lm is not None and lm.text else (None, None)
        nt = u.find("{http://www.google.com/schemas/sitemap-news/0.9}news/{http://www.google.com/schemas/sitemap-news/0.9}title")
        out.append({"url": loc.text.strip(), "date_hint": d, "at_hint": at,
                    "title_hint": (nt.text or "").strip() if nt is not None else ""})
    return out, False


def _parse_list(raw, content_type, base, selector):
    doc = lxml_html.fromstring(decode_html(raw, content_type))
    from lxml.cssselect import CSSSelector
    out = []
    for a in CSSSelector(selector)(doc):
        href = a.get("href")
        if href and not href.startswith(("#", "javascript:", "mailto:")):
            out.append({"url": urljoin(base, href.strip()), "date_hint": None, "at_hint": None,
                        "title_hint": " ".join(a.text_content().split())})
    return out, False


def _parse(src, f, fetcher):
    if src["method"] == "rss":
        return _parse_rss(f.content)
    if src["method"] == "sitemap":
        return _parse_sitemap(f.content, fetcher)
    return _parse_list(f.content, f.content_type, f.final_url, src["list_selector"])


def _older_than_window(items, start, margin_days):
    """이 쪽의 날짜가 있는 항목이 모두 기간 시작보다 앞서면 참(더 넘길 필요 없음)."""
    ds = [it["date_hint"] for it in items if it.get("date_hint")]
    return bool(ds) and max(ds) < (start - timedelta(days=margin_days)).date().isoformat()


def crawl_source(src, fetcher, start, end, margin_days, max_items, keywords=None):
    """반환: (후보 목록, 로그 dict).
    page_url(`{page}` 자리 표시, 2부터)이 있으면 피드·목록 다음 쪽을 max_pages까지 넘긴다. 날짜가 있는 쪽은 모두 기간보다 앞서면 멈춘다.
    피드가 최근 항목만 담아 수집 기간을 덮지 못하는 매체(디일렉·SemiEngineering 등)를 위해서다(W49: 50건 중 0건).
    keyword_filter: true인 발행처는 제목 키워드 필터(collection.registry_keywords)를 거친다."""
    url = src.get("feed_url") or src.get("list_url")
    log = {"id": src["id"], "method": src["method"], "status": None, "items": 0, "kept": 0, "note": "",
           "url_host": urlsplit(url).hostname if url else None}      # 네트워크 차단 진단(리포트)용
    if src["method"] not in CRAWL_METHODS:
        log["status"] = "skip"
        return [], log
    if src["method"] == "list_html" and not src.get("list_selector"):
        log["note"] = "list_selector 없음"
        return [], log
    f = fetcher.get(url)
    log["status"] = f.status if f else None
    if not f or not f.ok:
        log["note"] = (f.error if f and f.error else f"HTTP {f.status if f else '-'}")
        return [], log
    items, broken = _parse(src, f, fetcher)
    if broken:
        log["note"] = "형식 오류"
    pages, last = 1, items
    if src.get("page_url"):
        for n in range(2, int(src.get("max_pages") or 5) + 1):
            if _older_than_window(last, start, margin_days):
                break
            g = fetcher.get(src["page_url"].replace("{page}", str(n)))
            if not g or not g.ok:
                break
            more, _ = _parse(src, g, fetcher)
            if not more:
                break
            items, last = items + more, more
            pages = n
        if pages > 1:
            log["note"] = (log["note"] + f" {pages}쪽").strip()
    log["items"] = len(items)
    kw = keywords if src.get("keyword_filter") else None
    seen, kept, filtered = set(), [], 0
    for it in items:
        if it["url"] in seen or not url_allowed(src, it["url"]):
            continue
        if not _in_scan_range(it["date_hint"], start, end, margin_days):
            continue
        if not title_passes(it.get("title_hint"), kw):
            filtered += 1
            seen.add(it["url"])
            continue
        seen.add(it["url"])
        kept.append({
            "url": it["url"], "date_hint": it["date_hint"], "at_hint": it["at_hint"],
            "discovery": {"route": "registry", "agent": "script", "source_id": src["id"], "query": None},
            "topic_hints": list(src.get("topics", [])), "track": src.get("track", "A"),
        })
        if len(kept) >= max_items:
            log["note"] = (log["note"] + f" 상한 {max_items}건 도달").strip()
            break
    log["kept"] = len(kept)
    log["filtered"] = filtered
    if filtered:
        log["note"] = (log["note"] + f" 제목 필터 {filtered}건 제외").strip()
    return kept, log
