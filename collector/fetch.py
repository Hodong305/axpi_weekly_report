"""HTTP 조회와 (설치된 경우) 헤드리스 브라우저 렌더링."""
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from urllib.parse import urlsplit

import requests

from .ref import KST


def now_kst():
    return datetime.now(KST).replace(microsecond=0).isoformat()


@dataclass
class Fetched:
    requested: str
    final_url: str
    status: int | None
    content_type: str
    content: bytes
    error: str | None
    at: str
    agent: str = "script"
    history: list = field(default_factory=list)

    @property
    def ok(self):
        return self.status is not None and 200 <= self.status < 300 and not self.error

    @property
    def is_pdf(self):
        return "pdf" in self.content_type.lower() or self.content[:5] == b"%PDF-"

    def failure_code(self):
        """조회 실패를 설계서 4.4 코드로 분류. 성공이면 None."""
        if self.ok:
            return None
        if self.status in (401, 403, 429):
            return "ACCESS_BLOCKED"
        if self.status in (404, 410):
            return "BODY_MISSING"
        return "FETCH_FAILED"


class Fetcher:
    def __init__(self, cfg):
        c = cfg["collection"]
        self.timeout = c["fetch_timeout_sec"]
        self.retries = c["fetch_retries"]
        self.backoff = c["retry_backoff_sec"]
        self.delay = c["per_host_delay_sec"]
        self.max_bytes = c["max_bytes"]
        # 브라우저 실행 파일(선택, 2026-12-03): playwright 기본 브라우저가 설치되지 않은 PC에서 이미 있는 Chromium을 쓴다
        self.browser_exe = c.get("browser_executable") or os.environ.get("MTCAX_BROWSER") or ""
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": c["user_agent"],
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/pdf;q=0.9,*/*;q=0.8",
            "Accept-Language": c.get("accept_language", "ko,en;q=0.9,ja;q=0.8"),
        })
        self.browser_enabled = bool(c.get("browser_fallback", True))
        self._last = {}
        self.retry_until = {}
        self._browser = None
        self._pw = None
        self.browser_error = None
        # 응답 없는 사이트 포기(2026-12-03): 같은 호스트가 연속 host_fail_limit번 응답하지 않으면(시간 초과·연결 실패)
        # 이번 실행에서 그 호스트를 더 조회하지 않는다. 한 사이트가 수집 전체를 붙잡지 않게 한다(W49: EE Times 기사 30건 × 3회 × 30초)
        self.host_fail_limit = int(c.get("host_fail_limit", 2))
        self._fails, self._rfails = {}, {}
        self.skipped = {}         # 호스트 → 건너뛴 요청 수(리포트)

    def _wait_host(self, url):
        host = urlsplit(url).hostname or ""
        last = self._last.get(host)
        if last is not None:
            gap = time.monotonic() - last
            if gap < self.delay:
                time.sleep(self.delay - gap)
        self._last[host] = time.monotonic()

    def get(self, url):
        """재시도 포함 HTTP GET. 4xx는 재시도하지 않는다."""
        last = None
        host = urlsplit(url).hostname or ""
        until = self.retry_until.get(host)
        if until and datetime.now(KST) < until:
            return Fetched(url, url, 429, "", b"", f"Retry-After {until.isoformat()}", now_kst())
        if self._fails.get(host, 0) >= self.host_fail_limit:
            self.skipped[host] = self.skipped.get(host, 0) + 1
            return Fetched(url, url, None, "", b"", f"HostSkipped: {host}가 연속 {self.host_fail_limit}번 응답하지 않아 이번 실행에서 건너뜀",
                           now_kst())
        for i in range(self.retries):
            retry_after = 0
            self._wait_host(url)
            at = now_kst()
            try:
                r = self.session.get(url, timeout=self.timeout, allow_redirects=True, stream=True)
                body = b""
                for chunk in r.iter_content(65536):
                    body += chunk
                    if len(body) > self.max_bytes:
                        break
                hist = [h.url for h in r.history]
                last = Fetched(url, r.url, r.status_code, r.headers.get("Content-Type", ""), body, None, at, history=hist)
                self._fails[host] = 0
                if r.status_code == 429 or r.status_code >= 500:
                    from urllib3.util.retry import Retry
                    from urllib3.exceptions import InvalidHeader
                    try:
                        retry_after = Retry().get_retry_after(r) or 0
                    except InvalidHeader:
                        retry_after = 0
                    if retry_after and (retry_after > self.timeout or i + 1 == self.retries):
                        resume_at = datetime.now(KST) + timedelta(seconds=retry_after)
                        self.retry_until[host] = resume_at
                        last.error = f"HTTP {r.status_code} Retry-After {resume_at.isoformat(timespec='seconds')}"
                        return last
                if r.status_code < 500 and r.status_code != 429:
                    return last
            except requests.RequestException as e:
                last = Fetched(url, url, None, "", b"", f"{type(e).__name__}: {e}"[:300], at)
                self._fails[host] = self._fails.get(host, 0) + 1
                if self._fails[host] >= self.host_fail_limit:
                    break
            if i < self.retries - 1:
                time.sleep(max(retry_after, self.backoff * (2 ** i)))
        return last

    def prefetch(self, urls, workers=6, log=None):
        """여러 URL을 미리 받아 {url: Fetched}로 돌려준다(2026-12-03, 수집 시간 단축).
        호스트별로 묶어 한 호스트는 한 작업자가 차례로 받으므로 같은 호스트 요청 간격(per_host_delay_sec)은 그대로다."""
        from concurrent.futures import ThreadPoolExecutor
        by_host = {}
        for u in dict.fromkeys(urls):
            by_host.setdefault(urlsplit(u).hostname or "", []).append(u)
        out, done = {}, [0]
        total = sum(len(v) for v in by_host.values())

        def run(host_urls):
            for u in host_urls:
                out[u] = self.get(u)
                done[0] += 1
                if log and done[0] % 25 == 0:
                    log(f"    조회 {done[0]}/{total}")

        if workers <= 1:
            for v in by_host.values():
                run(v)
        else:
            with ThreadPoolExecutor(max_workers=workers) as ex:
                list(ex.map(run, sorted(by_host.values(), key=len, reverse=True)))
        return out

    def browser_available(self):
        if not self.browser_enabled:
            return False
        try:
            import playwright.sync_api  # noqa: F401
            return True
        except ImportError:
            return False

    def render(self, url):
        """자바스크립트 렌더링이 필요한 페이지. playwright가 없으면 None."""
        if not self.browser_available():
            return None
        from playwright.sync_api import sync_playwright
        if self._browser is None:
            self._pw = sync_playwright().start()
            try:
                try:
                    self._browser = self._pw.chromium.launch()
                except Exception:
                    if not self.browser_exe:
                        raise
                    self._browser = self._pw.chromium.launch(executable_path=self.browser_exe)
            except Exception as e:      # 브라우저가 없으면 렌더링 재시도만 건너뛰고 수집은 계속한다
                self.browser_enabled = False
                self.browser_error = f"{type(e).__name__}: {str(e).splitlines()[0]}"[:200]
                self._pw.stop()
                self._pw = None
                return None
        at = now_kst()
        host = urlsplit(url).hostname or ""
        if self._rfails.get(host, 0) >= self.host_fail_limit:
            self.skipped[host] = self.skipped.get(host, 0) + 1
            return Fetched(url, url, None, "", b"", f"HostSkipped: 브라우저에서도 {host}가 연속 {self.host_fail_limit}번 실패해 건너뜀",
                           at, agent="browser")
        page = self._browser.new_page()
        try:
            # 본문이 그려지면 읽는다. 광고·추적 스크립트가 끝나기를(networkidle) 끝까지 기다리지 않는다(2026-12-03)
            resp = page.goto(url, timeout=self.timeout * 1000, wait_until="domcontentloaded")
            try:
                page.wait_for_load_state("networkidle", timeout=5000)
            except Exception:
                pass
            html = page.content().encode("utf-8")
            status = resp.status if resp else None
            self._rfails[host] = 0
            return Fetched(url, page.url, status, "text/html; charset=utf-8", html, None, at, agent="browser")
        except Exception as e:  # playwright 오류 형식이 다양하다
            self._rfails[host] = self._rfails.get(host, 0) + 1
            return Fetched(url, url, None, "", b"", f"{type(e).__name__}: {e}"[:300], at, agent="browser")
        finally:
            page.close()

    def close(self):
        if self._browser is not None and self._pw is not None:
            self._browser.close()
            self._pw.stop()
