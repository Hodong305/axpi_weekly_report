"""사외 수집 실행: D1·D2 후보 → pass1 → pass2 → 병합 → 파일 생성 (설계서 4.3, 7.1)."""
import copy
import time
import gzip
import hashlib
import json
from datetime import datetime
from pathlib import Path

import yaml
from urllib.parse import urlsplit

from . import __version__
from .build import build_record, doc_key, failed_record, official_type, sort_attempts, sorted_discovery
from .candidates import SUPPLEMENT_FILE, load_candidate_files, load_manual_urls, load_missed, load_supplement_links
from . import discovery
from .extract import normalize_record_links, plausible_date
from .fetch import Fetched, Fetcher, now_kst
from .ref import KST, is_missed, weekly_window
from .registry import crawl_source
from .search import search_news
from . import media as media_mod
from .report import write_report
from .settings import TOPIC_CODES, file_name
from .validate import check, dir_lookup, summarize

STATUS_RANK = {"complete": 0, "drop": 1, "partial": 2}
TEMP_FAIL = {"FETCH_FAILED", "ACCESS_BLOCKED"}


# 후보 묶기 -----------------------------------------------------------------

def group_candidates(cands, log):
    groups = {}
    for c in cands:
        try:
            _, did = doc_key(c["url"])
        except ValueError as e:
            log.append({"url": c["url"], "error": str(e)})
            continue
        g = groups.setdefault(did, {"url": c["url"], "discovery": [], "topic_hints": [], "tracks": [],
                                    "date_hint": None, "at_hint": None, "only_resurvey": True, "prompt_topics": set()})
        g["discovery"].append(c["discovery"])
        g["topic_hints"] += [t for t in c["topic_hints"] if t not in g["topic_hints"]]
        g["tracks"].append(c["track"])
        g["date_hint"] = g["date_hint"] or c.get("date_hint")
        g["at_hint"] = g["at_hint"] or c.get("at_hint")
        g["only_resurvey"] = g["only_resurvey"] and c.get("resurvey", False)
        if c.get("prompt_topic"):
            g["prompt_topics"].add(c["prompt_topic"])
        # 대표 후보 URL: 사전순으로 가장 앞선 것(입력 순서와 무관하게 결정)
        if c["url"] < g["url"]:
            g["url"] = c["url"]
    return groups


def merge_same_doc(a, b):
    """같은 doc_id 레코드 둘을 합친다. 상태가 더 좋은 쪽의 본문을 쓰고 이력·발견 경로는 합친다."""
    better, other = (a, b) if (STATUS_RANK[a["status"]], -a["body"]["utf8_bytes"]) <= (STATUS_RANK[b["status"]], -b["body"]["utf8_bytes"]) else (b, a)
    out = copy.deepcopy(better)
    out["discovery"] = sorted_discovery(a["discovery"] + b["discovery"])
    out["attempts"] = sort_attempts(a["attempts"] + b["attempts"])
    out["topic_hints"] = [t for t in TOPIC_CODES if t in set(a["topic_hints"]) | set(b["topic_hints"])]
    if "A" in (a["track"], b["track"]):
        out["track"] = "A"
    return out


def _put(records, rec, meta, gmeta):
    did = rec["doc_id"]
    records[did] = merge_same_doc(records[did], rec) if did in records else rec
    m = meta.setdefault(did, {"only_resurvey": True, "prompt_topics": set()})
    m["only_resurvey"] = m["only_resurvey"] and gmeta["only_resurvey"]
    m["prompt_topics"] |= gmeta["prompt_topics"]


def load_overrides(path):
    p = Path(path)
    if not p.exists():
        return {}
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    return {k: (v or {}) for k, v in data.items()}


def manual_fetched(manual_dir, did, url):
    for ext, ctype in ((".html", "text/html"), (".htm", "text/html"), (".pdf", "application/pdf")):
        p = Path(manual_dir) / f"{did}{ext}"
        if p.exists():
            return Fetched(url, url, 200, ctype, p.read_bytes(), None, now_kst(), agent="manual"), p.name
    return None, None


# 실행 ---------------------------------------------------------------------

def next_revision(out_dir, issue_week):
    revs = [0]
    for p in Path(out_dir).glob(f"mtc-ax-{issue_week.replace('-', '')}-merged-r*.json"):
        try:
            revs.append(int(p.stem.rsplit("-r", 1)[1]))
        except ValueError:
            pass
    return max(revs) + 1


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


MEDIA_DOCS_FILE = "media-docs.json"


def load_media_docs(path):
    """work/{주차}/manual/media-docs.json: 사내 편성 뒤 핵심 기사 자료의 doc_id 목록(9.8, 2026-12-07). 정책 대상이 아닌 발행처(언론 등)라도
    이 목록의 자료에서는 대표 이미지 후보를 받는다(핵심 기사 제목·요약과 맞는 것만 사내에서 고른다)."""
    p = Path(path)
    if not p.is_file():
        return set()
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return set()
    return set(d.get("doc_ids") if isinstance(d, dict) else d or [])


def _media_ok(rec, cfg, targets):
    return rec["status"] == "complete" and (rec["source_type"] in cfg["collection"]["media_source_types"] or rec["doc_id"] in targets)


def _media_cands(media_cands, rec, f, cfg, override=None, targets=()):
    """complete이고 이미지 정책 대상인 새 본문에서 이미지 후보를 뽑아 둔다.
    HTML은 og:image·본문 <img>, PDF는 원본 PDF 쪽에서 그림 영역을 잘라 낸다(MarkItDown 본문 변환은 그림을 버리므로).
    overrides.yaml의 media_pages: [쪽, …]가 있으면 그 쪽 전체를 먼저 후보로 넣는다."""
    if not _media_ok(rec, cfg, targets):
        return
    if f.is_pdf:
        try:
            media_cands[rec["doc_id"]] = media_mod.pdf_candidates(f.content, f.final_url or rec["source_url"], cfg,
                                                                  (override or {}).get("media_pages"))
        except Exception as e:      # 그림 추출 실패는 본문 판정에 영향을 주지 않는다
            rec["attempts"] = sort_attempts(rec["attempts"] + [{"pass": 1, "agent": "script", "at": now_kst(), "url": rec["source_url"],
                                                                "http_status": None, "observation": f"PDF 그림 추출 실패: {type(e).__name__}"}])
    else:
        media_cands[rec["doc_id"]] = media_mod.extract_candidates(f.content, f.final_url, cfg)


def run(settings, issue_week, weeks=1, force=False, log=print, skip_registry=False, preliminary=False):
    cfg = settings.c
    start, end = weekly_window(issue_week, weeks)
    now = datetime.now(KST)
    if preliminary and not start <= now < end:
        raise SystemExit("선수집은 수집 기간 안에서만 가능합니다")
    if now < end and not (force or preliminary):
        raise SystemExit(f"수집 기간이 아직 끝나지 않았습니다: {end.isoformat()} 이후 실행하세요.")
    out_dir, work = settings.out_dir(issue_week), settings.work_dir(issue_week)
    out_dir.mkdir(parents=True, exist_ok=True)
    (work / "candidates").mkdir(parents=True, exist_ok=True)
    (work / "manual").mkdir(parents=True, exist_ok=True)
    revision = next_revision(out_dir, issue_week)
    prev = {}
    if revision > 1:
        prevdoc = load_json(out_dir / file_name(issue_week, "merged", revision - 1))
        if prevdoc.get("window_weeks") != weeks:
            raise SystemExit(f"이전 revision의 window_weeks={prevdoc.get('window_weeks')}와 다릅니다. 같은 주차는 같은 기간으로만 재실행합니다.")
        prev = {r["doc_id"]: normalize_record_links(r) for r in prevdoc["records"]}
    log(f"[{issue_week}] 기간 {start.isoformat()} ~ {end.isoformat()} ({weeks}주), revision r{revision}")

    fetcher = Fetcher(cfg)
    stats = {"registry": [], "llm_files": [], "bad_urls": [], "future": [], "browser": fetcher.browser_available()}
    try:
        # D1 고정 목록 순회 ① 발행처 피드(sources.yaml)
        cands = []
        if not skip_registry:
            for src in settings.sources:
                items, slog = crawl_source(src, fetcher, start, end, cfg["collection"]["feed_date_margin_days"],
                                           cfg["collection"]["max_items_per_source"], cfg["collection"].get("registry_keywords"))
                stats["registry"].append(slog)
                cands += items
                if slog["status"] != "skip":
                    log(f"  D1 피드 {src['id']}: {slog['kept']}/{slog['items']} {slog['note']}")
            # D1 고정 목록 순회 ② 검색어(queries.yaml news_search): 같은 검색어를 매주 같은 방식으로(2026-12-04 D3 → D1)
            items, slogs = search_news(settings.queries, fetcher, start, end, cfg["collection"]["feed_date_margin_days"],
                                       cfg["collection"].get("registry_keywords"), log, settings=settings)
            stats["search"] = slogs
            cands += items
        # D2 LLM 후보, 수동 URL
        scopes = discovery.candidate_scopes(settings, issue_week, start, end)
        llm, stats["llm_files"] = load_candidate_files(work / "candidates", scopes)
        sup = load_supplement_links(work / "manual" / SUPPLEMENT_FILE)       # 보강 수집(9.12): 보강 대상 자료의 본문 속 링크
        from .competitors import find_company
        clues = cfg["collection"].get("registry_keywords", {}).get("manufacturing", [])
        for route in [*stats["registry"], *stats.get("search", [])]:
            for rejected in route.get("rejected", []):
                title = rejected.get("title") or ""
                if not (find_company(settings.queries.get("competitors", []), title)
                        or any(word.casefold() in title.casefold() for word in clues)):
                    continue
                rejected["rechecked"] = True
                cands.append({"url": rejected["url"], "track": "A", "topic_hints": [],
                              "discovery": {"route": "registry", "agent": "script",
                                            "source_id": rejected.get("source", "news_search"),
                                            "query": rejected.get("query")}})
        missed = load_missed(work / "manual" / "missed.yaml")          # 지난주 놓친 소식(4.6, 2026-12-28)
        cands += llm + load_manual_urls(work / "manual" / "urls.txt") + sup + missed
        log(f"  후보 {len(cands)}건 (레지스트리 {len(cands) - len(llm) - len(sup)}, LLM {len(llm)}, 보강 링크 {len(sup)})")
        groups = group_candidates(cands, stats["bad_urls"])
        overrides = load_overrides(work / "manual" / "overrides.yaml")
        media_targets = load_media_docs(work / "manual" / MEDIA_DOCS_FILE)
        # 이미 받은 이미지는 다음 수집에서도 남긴다(2026-12-13). 사내는 media-docs.json을 '아직 이미지가 없는 핵심 자료'로 다시 쓰므로,
        # 이전 revision에서 이미지를 받은 자료가 목록에서 빠져도 대상으로 본다(W51 추가 수집에서 핵심 기사 이미지 후보가 사라졌다)
        media_targets |= {pid for pid, r in prev.items() if r.get("media")}
        window = (start, end)
        alias_to_prev = {}
        for r in prev.values():
            for a in r["attempts"]:
                try:
                    alias_to_prev[doc_key(a["url"])[1]] = r["doc_id"]
                except ValueError:
                    pass

        # pass1
        records, meta = {}, {}
        media_cands = {}      # doc_id → 이미지 후보(내려받기 전). 이번 실행에서 새로 받은 본문에서만 만든다
        def did_in_targets(pid):
            return pid in media_targets

        refresh = revision > 1 and (discovery.load(settings, issue_week, revision - 1) or {}).get("preliminary")
        missed_ids = {d for d, g in groups.items() if is_missed(g)}

        def _newly_official(pid):
            if refresh or (prev[pid]["status"] == "drop" and "OUT_OF_WINDOW" not in prev[pid]["reason_codes"]):
                return True
            # 이전 revision에서 other였지만 지금 공식 도메인(collection.official_domains)이면 다시 조회해 이미지 후보를 받는다(2026-12-06)
            p = prev[pid]
            if pid in missed_ids and p["status"] == "drop" and p["reason_codes"] == ["OUT_OF_WINDOW"]:
                return True        # 기간 밖으로 뺐던 자료를 놓친 소식으로 싣기로 했다(4.6)
            if (pid in media_targets or did_in_targets(pid)) and not p.get("media"):
                return True        # 핵심 기사 대상 자료인데 이미지를 받은 적이 없으면 다시 조회한다(2026-12-07)
            if p["status"] == "complete" and not p["body"].get("lead_ids"):
                return True        # 이전 수집기 결함으로 첫 문단 없이 complete가 된 기록은 다시 읽는다(W51 레이아웃 표)
            return p.get("source_type") == "other" and official_type(settings, urlsplit(p["source_url"]).hostname) == "company_official"

        def _reuse(did):
            pid = did if did in prev else alias_to_prev.get(did)
            recheck = bool(pid) and (bool(overrides.get(did) or overrides.get(pid)) or _newly_official(pid)
                                     or (prev[pid].get("published_date") and not plausible_date(prev[pid]["published_date"])))
            return bool(pid) and prev[pid]["status"] in ("complete", "drop") and not recheck
        todo = [groups[d]["url"] for d in sorted(groups) if not _reuse(d)]
        log(f"  pass1 조회 {len(todo)}건(이전 revision 재사용 {len(groups) - len(todo)}건)")
        saved = {d: manual_fetched(work / "manual", d, groups[d]["url"]) for d in sorted(missed_ids)}      # 저장해 둔 페이지가 있으면 그것을 읽는다
        todo = [u for u in todo if u not in {groups[d]["url"] for d, (sf, _) in saved.items() if sf}]
        got = fetcher.prefetch(todo, int(cfg["collection"].get("fetch_workers", 6)), log)
        for did in sorted(groups):
            g = groups[did]
            pid = did if did in prev else alias_to_prev.get(did)
            # 7.1-4 예외(v4.7): 담당자가 overrides.yaml로 값을 확인했거나, 이전 기록의 발행일이 말이 안 되는 값(1970-01-01 등)이면
            # 이전 complete·drop을 그대로 가져오지 않고 다시 조회해 판정한다(보정이 반영될 기회를 막지 않는다)
            recheck = bool(pid) and (bool(overrides.get(did) or overrides.get(pid)) or _newly_official(pid)
                                     or (prev[pid].get("published_date") and not plausible_date(prev[pid]["published_date"])))
            if pid and prev[pid]["status"] in ("complete", "drop") and not recheck:
                rec = copy.deepcopy(prev[pid])
                rec["discovery"] = sorted_discovery(rec["discovery"] + g["discovery"])
                _put(records, rec, meta, g)
                continue
            f, mfile = saved.get(did, (None, None))
            if f is None:
                f = got[g["url"]] if g["url"] in got else fetcher.get(g["url"])
            if f is None:
                rec = failed_record(g, 1, "조회 실패(응답 없음)", now_kst())
                _put(records, rec, meta, g)
                continue
            rec, where = build_record(g, f, 1, settings, window, overrides.get(did), manual_file=mfile)
            if where == "FUTURE":
                stats["future"].append(rec["source_url"])
                continue
            if rec["doc_id"] in overrides and rec["doc_id"] != did:
                rec, where = build_record(g, f, 1, settings, window, overrides.get(rec["doc_id"]), manual_file=mfile)
            _put(records, rec, meta, g)
            _media_cands(media_cands, rec, f, cfg, overrides.get(rec["doc_id"]), media_targets)
        for r in records.values():
            if is_missed(r) and r["status"] != "complete":
                log(f"  ⚠ 지난주 놓친 소식을 받지 못했습니다({', '.join(r['reason_codes'])}): {r['source_url']} → 브라우저로 저장해 manual/{r['doc_id']}.html로 두고 다시 실행하세요")
        pass1 = copy.deepcopy(records)
        log(f"  pass1: {summarize(list(pass1.values()))}")

        # pass2: 남은 partial만. 브라우저 재시도는 전체 시간 상한(pass2_budget_sec)을 넘기면 멈춘다(2026-12-03)
        touched = {}
        budget = float(cfg["collection"].get("pass2_budget_sec", 600))
        t0, over = time.monotonic(), 0
        for did in sorted(records):
            rec = records[did]
            if rec["status"] != "partial":
                continue
            if time.monotonic() - t0 > budget:
                over += 1
                continue
            g = {"url": rec["source_url"], "discovery": rec["discovery"], "topic_hints": rec["topic_hints"],
                 "tracks": [rec["track"]], "date_hint": rec["published_date"], "at_hint": rec["published_at"]}
            f, mfile = manual_fetched(work / "manual", did, rec["source_url"])
            codes = set(rec["reason_codes"])
            if f is None and any(a.get("http_status") == 429 or "Retry-After" in a.get("observation", "")
                                 for a in rec["attempts"]):
                continue
            if f is None and rec["body"].get("extractor") and "pdf" in rec["body"]["extractor"].lower():
                f = fetcher.get(rec["source_url"])
            if f is None and "FETCH_FAILED" in codes:
                f = fetcher.get(rec["source_url"])
                if f is not None and f.status is None:      # 응답 없음(시간 초과·봇 차단으로 연결을 끊는 사이트): 브라우저로 한 번 더
                    f = fetcher.render(rec["source_url"]) or f
            if f is None and codes & {"ACCESS_BLOCKED", "BODY_MISSING", "BODY_TRUNCATED", "TABLE_MISSING"}:
                f = fetcher.render(rec["source_url"])
            if f is None:
                continue
            new, where = build_record(g, f, 2, settings, window, overrides.get(did), manual_file=mfile)
            if where == "FUTURE":
                continue
            new["attempts"] = sort_attempts(rec["attempts"] + new["attempts"])
            _media_cands(media_cands, new, f, cfg, overrides.get(new["doc_id"]), media_targets)
            replace = new["status"] in ("complete", "drop") or new["body"]["utf8_bytes"] > rec["body"]["utf8_bytes"]
            if replace:
                if new["doc_id"] != did:
                    records.pop(did)
                    meta[new["doc_id"]] = meta.pop(did)
                    records[new["doc_id"]] = merge_same_doc(records[new["doc_id"]], new) if new["doc_id"] in records else new
                    touched[new["doc_id"]] = records[new["doc_id"]]
                else:
                    records[did] = new
                    touched[did] = new
            else:
                rec["attempts"] = new["attempts"]
                touched[did] = rec
        stats["pass2_over_budget"] = over
        stats["skipped_hosts"] = dict(getattr(fetcher, "skipped", {}) or {})
        if over:
            log(f"  pass2: 시간 상한 {int(budget)}초를 넘겨 {over}건은 재시도하지 않음")
        stats["browser_error"] = getattr(fetcher, "browser_error", None)
        if stats["browser_error"]:
            stats["browser"] = False
        log(f"  pass2: 재시도 {len(touched)}건, 브라우저 {'사용' if stats['browser'] else '미설치'}"
            + (f" (실행 실패: {stats['browser_error']})" if stats["browser_error"] else ""))

        # 별칭 통합: 발행처와 본문 해시가 같으면 하나로
        by_hash = {}
        for did, r in records.items():
            if r["body"]["sha256"] and not set(r["reason_codes"]) & {"ACCESS_BLOCKED", "PAYWALL", "FETCH_FAILED"}:
                by_hash.setdefault((r["publisher"], r["body"]["sha256"]), []).append(did)
        for dids in by_hash.values():
            if len(dids) < 2:
                continue
            dids.sort(key=lambda d: (not records[d]["source_url"].startswith("https"), len(records[d]["normalized_url"]), records[d]["normalized_url"]))
            rep = dids[0]
            for d in dids[1:]:
                alias = records.pop(d)
                if d in media_cands and rep not in media_cands:
                    media_cands[rep] = media_cands[d]
                for a in alias["attempts"]:
                    a["observation"] = "별칭 URL: " + a["observation"]
                records[rep] = merge_same_doc(records[rep], alias)
                m = meta.pop(d, {"only_resurvey": True, "prompt_topics": set()})
                meta[rep]["only_resurvey"] = meta[rep]["only_resurvey"] and m["only_resurvey"]
                meta[rep]["prompt_topics"] |= m["prompt_topics"]
                touched.pop(d, None)

        # 이전 revision과 병합 (7.1-4, 7.1-5)
        for pid, p in prev.items():
            if pid not in records:
                records[pid] = copy.deepcopy(p)
                meta.setdefault(pid, {"only_resurvey": False, "prompt_topics": set()})
                continue
            n = records[pid]
            lost_quality = (n["status"] == "partial" and set(n["reason_codes"]) <=
                            TEMP_FAIL | {"BODY_TRUNCATED", "BODY_MISSING", "TABLE_MISSING"})
            shorter = (n["status"] == "complete" and n["body"]["utf8_bytes"] < p["body"]["utf8_bytes"]
                       and n["published_date"] == p["published_date"])
            if p["status"] == "complete" and (lost_quality or shorter) and not overrides.get(pid):
                keep = copy.deepcopy(p)
                keep["attempts"] = sort_attempts(p["attempts"] + n["attempts"])
                keep["change_note"] = f"r{revision - 1} 유효 본문 보존 · 재조회 본문 부족"
                keep["discovery"] = sorted_discovery(p["discovery"] + n["discovery"])
                records[pid] = keep
            elif p["status"] == "complete" and n["status"] == "complete" and p["body"]["sha256"] != n["body"]["sha256"]:
                n["change_note"] = f"r{revision - 1} 대비 본문 변경(이전 sha256 {p['body']['sha256'][:12]})"
            # 발행일 불일치 → MERGE_CONFLICT. 단 이전 값이 말이 안 되는 날짜였거나 담당자가 overrides.yaml로 확인한 문서는 새 값을 따른다(v4.7)
            if (p.get("published_date") and n.get("published_date") and p["published_date"] != n["published_date"]
                    and records[pid]["status"] == "complete" and plausible_date(p["published_date"]) and not overrides.get(pid)):
                c = records[pid]
                c["status"], c["reason_codes"] = "partial", ["MERGE_CONFLICT"]
                c["body"]["extent"] = "partial"
            records[pid]["attempts"] = sort_attempts(p["attempts"] + records[pid]["attempts"])
        # 이미지 내려받기(4.4): 이번에 새로 받은 complete 레코드만. 이전 revision에서 가져온 레코드는 다시 받지 않는다
        media_dir = out_dir / "media"
        n_media = 0
        for did, r in records.items():
            r.setdefault("media", [])
            if not _media_ok(r, cfg, media_targets):
                r["media"] = []
                continue
            pv = prev.get(did)
            if (pv and pv["status"] == "complete" and pv["body"]["sha256"] == r["body"]["sha256"]
                    and (pv.get("media") or did not in media_targets)       # 대상인데 이미지가 없었으면 새로 받는다
                    and pv.get("source_type") == r["source_type"]          # 공식 도메인으로 새로 분류된 자료는 새로 받는다
                    and not (overrides.get(did) or {}).get("media_pages")):
                # 같은 본문이면 이전 revision의 이미지를 그대로 쓴다(파일은 out/{주차}/media/에 이미 있다)
                r["media"] = [m for m in pv.get("media", []) if (out_dir / m["file"]).is_file()]
            elif did in media_cands:
                items, fails = media_mod.download(fetcher, media_cands[did], did, media_dir, cfg)
                r["media"] = items
                n_media += len(items)
                for url, status, why in fails:
                    r["attempts"] = sort_attempts(r["attempts"] + [{"pass": 1, "agent": "script", "at": now_kst(), "url": url,
                                                                    "http_status": status, "observation": f"이미지 제외: {why}"}])
            else:
                r["media"] = [m for m in r["media"] if (out_dir / m["file"]).is_file()]
        log(f"  이미지: {n_media}장 새로 받음")
    finally:
        fetcher.close()

    # 재조사 기록
    resurvey = build_resurvey(records, meta, stats["llm_files"])

    base = {"schema_version": "4.6", "revision": revision, "issue_week": issue_week, "window_weeks": weeks,
            "window_start": start.isoformat(), "window_end_exclusive": end.isoformat(),
            "generated_at": now_kst(),
            "generator": {"name": "mtcax-collector", "version": __version__,
                          "registry_version": str(settings.source_meta.get("registry_version", "unknown")),
                          "config_version": str(cfg.get("config_version", "unknown"))}}

    def make(phase, recs, with_resurvey=False):
        recs = [recs[k] for k in sorted(recs)]
        d = dict(base, phase=phase, summary=summarize(recs))
        if with_resurvey and resurvey:
            d["resurvey"] = resurvey
        d["records"] = recs
        return d

    docs = {"pass1": make("pass1", pass1), "pass2": make("pass2", touched),
            "merged": make("merged", records, True),
            "intake": make("intake", {k: v for k, v in records.items() if v["status"] == "complete"}, True)}
    lead_min = cfg["extraction"]["lead_min_chars"]
    all_errors = {}
    for phase, d in docs.items():
        errs, warns = check(d, lead_min, cfg["thresholds"]["intake_min"] if phase == "intake" else None, dir_lookup(out_dir))
        all_errors[phase] = (errs, warns)
        path = out_dir / file_name(issue_week, phase, revision)
        path.write_text(json.dumps(d, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    # 탐색 완료 검사(4.5.1): 모델 × 주제 작업별 상태와 재조사 필요·완료. package·send가 같은 revision의 결과를 확인한다
    stats["discovery"] = discovery.evaluate(settings, issue_week, docs["merged"], stats, work / "candidates")
    stats["discovery"]["search"] = stats.get("search", [])
    stats["discovery"]["registry_rejections"] = [entry for row in stats["registry"]
                                                    for entry in row.get("rejected", [])]
    if preliminary:
        stats["discovery"].update(preliminary=True, ok=False)
    discovery.write(settings, issue_week, revision, stats["discovery"])
    write_registry_status(settings, issue_week, stats)
    report_path = write_report(settings, docs, stats, meta, all_errors, out_dir / file_name(issue_week, "report", revision, "md"))
    log(f"  merged: {docs['merged']['summary']}")
    if not stats["discovery"]["ok"]:
        for ln in discovery.blocking_lines(stats["discovery"]):
            log("  ⚠ " + ln)
    log(f"  리포트: {report_path}")
    bad = {k: v[0] for k, v in all_errors.items() if v[0]}
    if bad:
        log("  검증 실패: " + json.dumps(bad, ensure_ascii=False)[:2000])
    return docs, all_errors



def build_resurvey(records, meta, llm_logs):
    rs_logs = [l for l in llm_logs if l["resurvey"]]
    if not rs_logs:
        return None
    complete = [d for d, r in records.items() if r["status"] == "complete"]
    new = [d for d in complete if meta.get(d, {}).get("only_resurvey")]
    before, after = len(complete) - len(new), len(complete)
    topics = []
    for short, code in (("T1", "T1_CHIPMAKER"), ("T2", "T2_EQUIPMENT"), ("T3", "T3_SOLUTION"), ("T4", "T4_PHYSICAL_AI"), ("B", "B")):
        logs = [l for l in rs_logs if l["topic"] == short]
        if not logs:
            topics.append({"topic": code, "method": "재조사 프롬프트 미실행", "result": "미실행"})
            continue
        agents = ", ".join(sorted({l["agent"] for l in logs}))
        n_c = sum(l["valid"] for l in logs)
        n_new = sum(1 for d in new if short in meta[d]["prompt_topics"])
        topics.append({"topic": code, "method": f"재조사 프롬프트({agents}) 후보 {n_c}건 조회",
                       "result": f"신규 complete {n_new}건"})
    report = f"{before}건 → {after}건. 재조사로 {after - before}건 추가."
    return {"before_count": before, "after_count": after, "topics_checked": topics, "report": report}


REGISTRY_STATUS = "registry-status.json"


def write_registry_status(settings, issue_week, stats):
    """D1 고정 순회 결과(4.5.1). 다음 prompt가 실패·기간 미충족 채널을 LLM 우선 확인 대상으로 넘기는 데 쓴다."""
    rows = []
    pubs = {s["id"]: s.get("publisher") for s in settings.sources}
    for g in stats.get("registry") or []:
        if g.get("status") == "skip":
            continue
        ok = g.get("status") == 200 and g.get("covers_start") is not False and not g.get("capped")
        rows.append({"id": g["id"], "publisher": pubs.get(g["id"]), "status": g.get("status"), "items": g.get("items"),
                     "kept": g.get("kept"), "oldest": g.get("oldest"), "covers_start": g.get("covers_start"),
                     "note": g.get("note"), "capped": bool(g.get("capped")), "ok": ok})
    p = settings.work_dir(issue_week) / REGISTRY_STATUS
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"issue_week": issue_week, "generated_at": now_kst(), "sources": rows}, ensure_ascii=False, indent=1)
                 + "\n", encoding="utf-8")
    return p


def crawl_registry(settings, issue_week, weeks=1, log=print):
    """D1 피드 순회만 해서 registry-status.json을 남긴다(prompt 전에 실행: 실패·미충족 채널을 프롬프트에 넣는다)."""
    cfg = settings.c
    start, end = weekly_window(issue_week, weeks)
    fetcher = Fetcher(cfg)
    stats = {"registry": []}
    try:
        for src in settings.sources:
            _, slog = crawl_source(src, fetcher, start, end, cfg["collection"]["feed_date_margin_days"],
                                   cfg["collection"]["max_items_per_source"], cfg["collection"].get("registry_keywords"))
            stats["registry"].append(slog)
            if slog["status"] != "skip":
                log(f"  D1 피드 {src['id']}: {slog['kept']}/{slog['items']} {slog['note']}")
    finally:
        fetcher.close()
    return write_registry_status(settings, issue_week, stats)


def package(settings, issue_week, approve_reason=None, approved_by=None):
    out_dir = settings.out_dir(issue_week)
    rev = next_revision(out_dir, issue_week) - 1
    if rev < 1:
        raise SystemExit("먼저 run을 실행하세요.")
    # 탐색 완료 검사(4.5.1): 필수 작업이 끝나지 않았으면 멈춘다. 운영자 승인(사유) 기록이 있으면 진행하고 manifest에 남긴다
    result = discovery.load(settings, issue_week, rev)
    if result and result.get("preliminary"):
        raise SystemExit("선수집 결과는 최종 수집 후 패키징하세요")
    if approve_reason:
        if result is None or not result["ok"]:
            discovery.record_approval(settings, issue_week, rev, approve_reason, approved_by, result)
    passed, dresult, approval, why = discovery.gate(settings, issue_week, rev)
    if not passed:
        raise SystemExit("탐색 완료 검사를 통과하지 못해 패키징하지 않습니다:\n" + "\n".join(why)
                         + "\n빠진 탐색을 채운 뒤 run을 다시 실행하세요. 그래도 진행해야 하면 "
                         "`package --approve-incomplete \"사유\"`로 운영자 승인을 기록합니다.")
    intake = out_dir / file_name(issue_week, "intake", rev)
    report = out_dir / file_name(issue_week, "report", rev, "md")
    doc = load_json(intake)
    errs, warns = check(doc, settings.c["extraction"]["lead_min_chars"], settings.c["thresholds"]["intake_min"], dir_lookup(out_dir))
    if errs:
        raise SystemExit("intake 검증 실패로 패키징하지 않습니다:\n" + "\n".join(errs[:30]))
    pkg = out_dir / "package"
    pkg.mkdir(exist_ok=True)
    gz = pkg / (intake.name + ".gz")
    with open(intake, "rb") as fi, gzip.GzipFile(gz, "wb", mtime=0) as fo:
        fo.write(fi.read())
    raw = pkg / intake.name        # 같은 내용의 원본(압축을 받지 못하는 메일 환경 대비, 설계서 4.7)
    raw.write_bytes(intake.read_bytes())
    rep = pkg / report.name
    rep.write_bytes(report.read_bytes())
    zpath = pkg / file_name(issue_week, "media", rev, "zip")
    media_files = sorted({m["file"] for r in doc["records"] for m in r["media"]})
    if media_files:      # 이미지가 있을 때만 묶음을 만든다(압축 없이 묶음: 이미지는 이미 압축돼 있다)
        media_mod.write_zip(zpath, [(n, (out_dir / n).read_bytes()) for n in media_files])
    elif zpath.exists():
        zpath.unlink()
    files = []
    for p in (gz, raw, rep) + ((zpath,) if media_files else ()):
        b = p.read_bytes()
        files.append({"name": p.name, "bytes": len(b), "sha256": hashlib.sha256(b).hexdigest()})
    manifest = {"schema_version": "4.6", "issue_week": issue_week, "revision": rev,
                "window_weeks": doc["window_weeks"], "summary": doc["summary"], "files": files,
                "warnings": warns, "generated_at": now_kst(),
                "discovery": {"revision": rev, "ok": bool(dresult and dresult["ok"]), "missing": (dresult or {}).get("missing"),
                              "resurvey": {k: (dresult or {}).get("resurvey", {}).get(k) for k in ("needed", "done", "missing_topics")},
                              "approval": approval, "supplement": (dresult or {}).get("supplement"),
                              "dropouts": (dresult or {}).get("dropouts") or []}}
    mf = pkg / file_name(issue_week, "manifest", rev)
    mf.write_text(json.dumps(manifest, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return [gz, raw, rep, mf] + ([zpath] if media_files else []), warns
