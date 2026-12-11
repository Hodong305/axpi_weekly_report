"""D1 고정 목록 순회 ① 발행처 피드: sources.yaml의 발행처 목록에서 후보 URL을 모은다(② 검색어 순회는 search.py)."""
import re
from datetime import date, timedelta
from urllib.parse import urljoin, urlsplit

from lxml import etree, html as lxml_html

from .extract import decode_html, parse_html, parse_when

CRAWL_METHODS = {"rss", "sitemap", "list_html"}


def url_allowed(src, url):
    inc = src.get("include_url_patterns") or []
    exc = src.get("exclude_url_patterns") or []
    if inc and not any(re.search(p, url) for p in inc):
        return False
    return not any(re.search(p, url) for p in exc)


def filter_keywords(keywords, mode):
    """발행처의 keyword_filter 값 → title_passes에 넘길 {include, exclude}.
    - true: 넓은 필터(collection.registry_keywords의 include: 반도체·로봇·칩… 전반). 회사 뉴스룸의 소비자·인사 글을 거른다
    - manufacturing: 제조 현장 필터(registry_keywords.manufacturing: 팹·공장·수율·계측…). 제목과 피드 요약을 함께 본다.
      반도체·로봇 전반을 다루는 업계 매체에서 설계·소비자 로봇 기사를 열기 전에 거른다(2026-12-04, W49 SemiEngineering 22건 중 제조 0~3건)
    제외어(exclude)는 두 방식이 같다."""
    if not mode or not keywords:
        return None
    if mode == "manufacturing":
        return {"include": keywords.get("manufacturing") or keywords.get("include") or [], "exclude": keywords.get("exclude") or []}
    return {"include": keywords.get("include") or [], "exclude": keywords.get("exclude") or []}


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
        summ = " ".join(re.sub(r"<[^>]+>", " ", e.get("summary") or "").split())[:500]     # 열기 전 거르기용(2026-12-04)
        out.append({"url": link.strip(), "date_hint": d, "at_hint": at, "title_hint": (e.get("title") or "").strip(),
                    "summary_hint": summ})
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


def _list_date(text, today=None):
    """목록 항목 글에서 날짜를 찾는다. 없으면 None.
    YYYY-MM-DD·YYYY.MM.DD, 그리고 연도 없는 MM-DD HH:MM(디일렉 목록 등, 2026-12-05)은 오늘 기준 가장 가까운 과거 날짜로 본다."""
    m = re.search(r"(20\d{2})[.-](\d{1,2})[.-](\d{1,2})", text or "")
    if m:
        try:
            return date(int(m[1]), int(m[2]), int(m[3])).isoformat()
        except ValueError:
            return None
    m = re.search(r"(?<![\d.-])(\d{1,2})[.-](\d{1,2})\s+\d{1,2}:\d{2}", text or "")
    if not m:
        return None
    from datetime import datetime
    from .ref import KST
    today = today or datetime.now(KST).date()
    try:
        d = date(today.year, int(m[1]), int(m[2]))
    except ValueError:
        return None
    if d > today:
        try:
            d = date(today.year - 1, d.month, d.day)
        except ValueError:
            return None
    return d.isoformat()


def _parse_list(raw, content_type, base, selector, item_selector=None, date_selector=None):
    """목록 페이지의 링크. item_selector가 있으면 항목마다 링크(selector)와 날짜(date_selector)를 함께 읽는다(2026-12-03, 쪽 넘기기 멈춤 판단용)."""
    doc = parse_html(decode_html(raw, content_type))
    from lxml.cssselect import CSSSelector
    out = []

    def add(a, d):
        href = a.get("href")
        if href and not href.startswith(("#", "javascript:", "mailto:")):
            out.append({"url": urljoin(base, href.strip()), "date_hint": d, "at_hint": None,
                        "title_hint": " ".join(a.text_content().split())})

    if item_selector:
        link, dsel = CSSSelector(selector), CSSSelector(date_selector) if date_selector else None
        for item in CSSSelector(item_selector)(doc):
            links = link(item)
            if not links:
                continue
            dnodes = dsel(item) if dsel else []
            add(links[0], _list_date(" ".join(n.text_content() for n in dnodes) if dnodes else None))
        return out, False
    for a in CSSSelector(selector)(doc):
        add(a, None)
    return out, False


def _parse(src, f, fetcher):
    if src["method"] == "rss":
        return _parse_rss(f.content)
    if src["method"] == "sitemap":
        return _parse_sitemap(f.content, fetcher)
    return _parse_list(f.content, f.content_type, f.final_url, src["list_selector"],
                       src.get("list_item_selector"), src.get("list_date_selector"))


def _reaches_start(items, start, margin_days):
    """이 쪽에 기간 시작(여유일 포함)보다 앞선 날짜가 있으면 참: 기간 시작까지 덮었으니 더 넘길 필요가 없다."""
    ds = [it["date_hint"] for it in items if it.get("date_hint")]
    return bool(ds) and min(ds) < (start - timedelta(days=margin_days)).date().isoformat()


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
        log["parse_failed"] = True
        log["note"] = "형식 오류"
    pages, last = 1, items
    if src.get("page_url"):
        for n in range(2, int(src.get("max_pages") or 5) + 1):
            if _reaches_start(last, start, margin_days):
                break
            g = fetcher.get(src["page_url"].replace("{page}", str(n)))
            if not g or not g.ok:
                log["page_failed"] = n
                log["note"] = f"{n}쪽 조회 실패"
                break
            more, broken = _parse(src, g, fetcher)
            if broken:
                log["parse_failed"] = True
                log["note"] = f"{n}쪽 형식 오류"
                break
            known = {it["url"] for it in items}
            more = [it for it in more if it["url"] not in known]
            if not more:          # 쪽 번호를 무시하고 같은 쪽을 돌려주는 사이트
                break
            items, last = items + more, more
            pages = n
        if pages > 1:
            log["note"] = (log["note"] + f" {pages}쪽").strip()
    # 기간 시작을 덮었는지(2026-12-03): 피드·목록이 최근 항목만 담아 기간 앞부분을 놓치면 리포트 맨 위에 알린다
    dated = [it["date_hint"] for it in items if it.get("date_hint")]
    log["oldest"] = min(dated) if dated else None
    log["covers_start"] = _reaches_start(items, start, margin_days) if dated else None
    log["items"] = len(items)
    kw = filter_keywords(keywords, src.get("keyword_filter"))
    max_items = src.get("max_items") or max_items      # 발행처별 상한(2026-12-05, 전체기사 목록을 넘기는 매체)
    log["capped"] = False
    seen, kept, filtered = set(), [], 0
    for it in items:
        if it["url"] in seen or not url_allowed(src, it["url"]):
            continue
        if not _in_scan_range(it["date_hint"], start, end, margin_days):
            continue
        text = it.get("title_hint") or ""
        if src.get("keyword_filter") == "manufacturing" and it.get("summary_hint"):
            text = f"{text} {it['summary_hint']}"
        official = src.get("source_type") == "company_official" and bool(
            set(src.get("topics", [])) & {"T1_CHIPMAKER", "T2_EQUIPMENT"})
        if not official and not title_passes(text, kw):
            log.setdefault("rejected", []).append({"url": it["url"], "title": text,
                                                   "source": src["id"], "reason": "title_filter"})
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
            # 상한에 걸리면 기간 안 항목이 남았을 수 있다: 순회 미충족으로 보고 재조사·LLM 우선 확인 대상으로 넘긴다
            log["note"] = (log["note"] + f" 상한 {max_items}건 도달").strip()
            log["capped"] = True
            break
    log["kept"] = len(kept)
    log["filtered"] = filtered
    if filtered:
        log["note"] = (log["note"] + f" 제목 필터 {filtered}건 제외").strip()
    return kept, log
