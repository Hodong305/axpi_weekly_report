"""주간 실행기(설계서 9.13): 실패한 탐색 작업만 다시, 재조사 1회, 종료 코드 매핑, 주차 잠금, 패키지 고정, 발행 1회."""
import contextlib
import io
import json
import os

import pytest

from collector import cli as ccli
from collector import discovery
from collector.candidates import load_candidate_files
from collector.ref import weekly_window
from runner import core, providers
from tests.test_collector import WEEK, make_settings, site  # noqa: F401


class FakeProvider:
    kind = "command"
    calls = []
    truncate_once = set()

    def __init__(self, agent, base):
        self.agent, self.base = agent, base

    def search(self, prompt_text, prompt_file):
        name = os.path.basename(str(prompt_file))
        key = f"{self.agent}-{name}"
        FakeProvider.calls.append(key)
        if key in FakeProvider.truncate_once:
            FakeProvider.truncate_once.discard(key)
            return '{"candidates": [{"url": "'                     # 잘린 답 → 실패 → 그 작업만 다시
        if name == "T2.txt" and self.agent == "claude":
            return json.dumps({"candidates": [{"url": f"{self.base}/news/a1", "topic_hints": ["T2"], "found_via": "fleet AI"}],
                               "searched": ["fleet AI"]})
        searches = [line.strip()[2:] for line in prompt_text.splitlines() if line.strip().startswith("- ")]
        if name.endswith("T1.txt"):
            candidates = [{"url": f"{self.base}/news/ko"}] if name.startswith("resurvey-") else []
            return json.dumps({"candidates": candidates, "searched": ["TestChip newsroom", *searches],
                               "coverage": [{"company": "TestChip", "checked": ["newsroom"]}]})
        if name == "supplement.txt":
            return json.dumps({"candidates": [], "searched": [{"for_doc": "x", "checked": ["newsroom"]}]})
        return json.dumps({"candidates": [], "searched": [f"{name} 검색어", *searches]})


class FakeInternal:
    def __init__(self, codes, on_call=None):
        self.codes, self.calls, self.on_call = list(codes), [], on_call

    def __call__(self, argv):
        self.calls.append(argv)
        if self.on_call:
            self.on_call(len(self.calls))
        return self.codes.pop(0), "internal log"


def make_call(internal):
    def call(argv):
        if argv[0] == "collector":
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                try:
                    rc = ccli.main(argv[1:])
                except SystemExit as e:
                    rc = e.code if isinstance(e.code, int) else 1
                    print(e.code)
            return rc, buf.getvalue()
        return internal(argv)
    return call


def runner(tmp, base, internal, local=None, monkeypatch=None):
    import yaml
    make_settings(tmp, base)
    config = tmp / "config.yaml"
    cfg = yaml.safe_load(config.read_text())
    cfg["thresholds"]["intake_min"] = 2
    config.write_text(yaml.safe_dump(cfg, allow_unicode=True))
    queries = tmp / "queries.yaml"
    q = yaml.safe_load(queries.read_text())
    q["competitors"] = [{"name": "TestChip"}]
    queries.write_text(yaml.safe_dump(q, allow_unicode=True))
    if monkeypatch is not None:
        monkeypatch.setattr(providers, "build", lambda agent, conf, run=None: FakeProvider(agent, base))
    loc = {"mode": "external_full", "profile": "external", "max_attempts": 2, **(local or {})}
    return core.Runner(tmp, WEEK, local=loc, out=lambda *a: None, call=make_call(internal), force=True, data_root=tmp)


def test_search_attempts_preserve_candidates_and_isolate_scope(tmp_path):
    r = runner(tmp_path, "https://example.com", FakeInternal([]))
    prompt = r.work / "prompts" / "T2.txt"
    prompt.parent.mkdir(parents=True)
    prompt.write_text("first scope", encoding="utf-8")
    dest = r.st.candidates_dir(r.week) / "gpt-T2.json"

    def answer(*names):
        return json.dumps({"candidates": [{"url": f"https://example.com/{name}"} for name in names]})

    for response in (answer("a", "b"), answer("b", "c"), '{"candidates": ['):
        r.save_search_attempt(dest, prompt, response)
    candidates, logs = load_candidate_files(dest.parent)
    assert [item["url"].rsplit("/", 1)[1] for item in candidates] == ["a", "b", "c"]
    assert len(logs) == 1
    assert discovery.task_status(logs[0])[0] == "failed"
    originals = sorted((dest.parent / "attempts").rglob("*.txt"))
    assert [file.read_text(encoding="utf-8") for file in originals] == [
        answer("a", "b"), answer("b", "c"), '{"candidates": [',
    ]

    prompt.write_text("new scope", encoding="utf-8")
    scopes = discovery.candidate_scopes(r.st, r.week, *weekly_window(r.week))
    candidates, logs = load_candidate_files(dest.parent, scopes)
    assert candidates == []
    assert discovery.task_status(logs[0])[0] == "stale"
    r.save_search_attempt(dest, prompt, answer("d"))
    candidates, logs = load_candidate_files(dest.parent)
    assert [item["url"] for item in candidates] == ["https://example.com/d"]
    assert discovery.task_status(logs[0])[0] == "complete"
    assert len(list((dest.parent / "attempts").rglob("*.txt"))) == 4

    other = core.Runner(tmp_path, "2026-W52", local=r.local)
    other_dest = other.st.candidates_dir(other.week) / dest.name
    other.save_search_attempt(other_dest, prompt, answer("e"))
    candidates, _ = load_candidate_files(other_dest.parent)
    assert [item["url"] for item in candidates] == ["https://example.com/e"]


def test_all_manual_waits_for_search_and_releases_lock(site):
    base, tmp = site
    r = runner(tmp, base, FakeInternal([]))
    assert r.weekly() == core.EXIT["wait_search"]
    st = json.loads(r.state_path.read_text(encoding="utf-8"))
    assert st["status"] == "wait_search" and "gpt-T1" in st["waiting"] and len(st["tasks"]) == 15
    assert (tmp / "work" / WEEK / "registry-status.json").exists()            # 순회 상태를 프롬프트보다 먼저 남김
    assert not (r.work / "runner.lock").exists()


def test_full_week_retries_failed_only_then_waits_for_editor_and_finishes(site, monkeypatch):
    base, tmp = site
    FakeProvider.calls, FakeProvider.truncate_once = [], {"gpt-T3.txt"}
    internal = FakeInternal([4, 0])
    r = runner(tmp, base, internal, monkeypatch=monkeypatch)
    assert r.weekly() == core.EXIT["wait_editor"]
    assert FakeProvider.calls.count("gpt-T3.txt") == 2 and FakeProvider.calls.count("gpt-T1.txt") == 1
    st = r.state
    assert st["tasks"]["gpt-T3"]["attempts"] == 2 and st["tasks"]["gpt-T3"]["status"] == "searched_zero"
    assert "resurvey-prompt" in st["steps"] and any(k.endswith("resurvey-T1") for k in st["tasks"])   # complete 미달 → 재조사 1회
    assert st["package"]["revision"] >= 2 and internal.calls[0][1] == "run" and "--profile" in internal.calls[0]
    # 편집자가 답한 뒤 다시 실행하면 resume으로 이어 가고 탐색은 다시 하지 않는다
    (tmp / "review").mkdir(exist_ok=True)
    (tmp / "review" / f"{WEEK}-state.json").write_text('{"stage": "R2"}', encoding="utf-8")
    n = len(FakeProvider.calls)
    r2 = core.Runner(tmp, WEEK, local=r.local, out=lambda *a: None, call=make_call(internal), force=True, data_root=tmp)
    assert r2.weekly() == core.EXIT["done"] and internal.calls[1][1] == "resume" and len(FakeProvider.calls) == n
    assert r2.state["status"] == "done"


def test_package_change_outside_runner_stops(site, monkeypatch):
    base, tmp = site
    internal = FakeInternal([4, 0])
    r = runner(tmp, base, internal, monkeypatch=monkeypatch)
    assert r.weekly() == core.EXIT["wait_editor"]
    mf = r.manifest_path(r.state["package"]["revision"])
    mf.write_text(mf.read_text(encoding="utf-8").replace('"issue_week"', '"issue_week" ', 1), encoding="utf-8")
    r2 = core.Runner(tmp, WEEK, local=r.local, out=lambda *a: None, call=make_call(internal), force=True, data_root=tmp)
    assert r2.weekly() == core.EXIT["stopped"] and "바뀌었습니다" in r2.state["waiting"]
    assert r2.weekly(repin=True) == core.EXIT["done"]


def test_supplement_exit_runs_one_loop(site, monkeypatch):
    base, tmp = site

    def write_targets(n):
        if n == 1:          # 사내 S2X가 보강 대상을 남기고 5로 멈춘 상황
            write_wait_state(tmp, "S2X")
            p = tmp / "work" / WEEK / "manual" / "supplement.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps({"targets": [{"doc_id": "x", "url": f"{base}/news/ko", "links": []}]}), encoding="utf-8")
    internal = FakeInternal([5, 4], on_call=write_targets)
    r = runner(tmp, base, internal, monkeypatch=monkeypatch)
    assert r.weekly() == core.EXIT["wait_editor"]
    assert r.state["supplement_loops"] == 1 and "supplement" in r.state["steps"]
    assert [c[1] for c in internal.calls] == ["run", "resume"]
    assert (tmp / "work" / WEEK / "candidates" / "gpt-supplement.json").exists()


def test_lock_blocks_second_runner(site):
    base, tmp = site
    r = runner(tmp, base, FakeInternal([]))
    r.work.mkdir(parents=True, exist_ok=True)
    (r.work / "runner.lock").write_text(f"{os.getpid()} now\n")
    assert r.weekly() == core.EXIT["locked"]
    (r.work / "runner.lock").write_text("999999999 old\n")          # 죽은 PID의 잠금은 넘어간다
    assert r.weekly() == core.EXIT["wait_search"]


def test_publish_only_after_final_approval_and_once(site, monkeypatch):
    base, tmp = site
    r = runner(tmp, base, FakeInternal([]), local={"publish": {"enabled": True, "to_addrs": ["team@company.example"]}})
    assert r.publish() == core.EXIT["wait_editor"]                    # 최종 발송 확인 전
    (tmp / "review").mkdir(exist_ok=True)
    (tmp / "review" / f"{WEEK}-state.json").write_text('{"stage": "DONE"}', encoding="utf-8")
    d = tmp / "out_internal" / WEEK
    d.mkdir(parents=True)
    (d / "newsletter.eml").write_bytes(b"Subject: W49\r\nFrom: a@example.com\r\nContent-Type: text/html; charset=utf-8\r\n\r\n<p>x</p>\r\n")
    sent = []
    import runner.publish as pub
    monkeypatch.setattr(pub, "load_config", lambda p: {"from_addr": "me@example.com", "username": "me", "password_env": "X"})
    monkeypatch.setattr(pub, "get_password", lambda cfg, env=None: "pw")

    class SMTP:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def login(self, *a):
            pass

        def send_message(self, msg, to_addrs=None):
            sent.append((msg["To"], to_addrs))
    monkeypatch.setattr(pub, "_connect", lambda cfg: SMTP())
    assert r.publish() == core.EXIT["done"] and sent == [("team@company.example", ["team@company.example"])]
    assert json.loads((d / "published.json").read_text(encoding="utf-8"))["recipients"] == 1
    assert r.publish() == core.EXIT["done"] and len(sent) == 1        # 두 번 보내지 않음
    r.local["publish"]["enabled"] = False
    (d / "published.json").unlink()
    assert r.publish() == core.EXIT["done"] and not (d / "published.json").exists() and len(sent) == 1


def test_mixed_weeks_refused(site):
    base, tmp = site
    r = runner(tmp, base, FakeInternal([]))
    r.save()
    with pytest.raises(core.Stop):
        core.Runner(tmp, WEEK, weeks=2, local={}, out=lambda *a: None, data_root=tmp)


def write_wait_state(tmp, stage, **fields):
    path = tmp / "review" / f"{WEEK}-state.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(dict(issue_week=WEEK, profile="external", stage=stage, **fields)))


@pytest.mark.parametrize("case", ["ok", "mismatch", "repeat", "approval"])
def test_media_wait(site, monkeypatch, case):
    base, tmp = site

    def wait(n):
        if n != 1:
            return
        rev = r.state["package"]["revision"]
        write_wait_state(tmp, "S6M", media=dict(status="waiting", docs=["x"], revision=rev))
        path = r.work / "manual" / "media-docs.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(dict(week=WEEK, doc_ids=["other" if case == "mismatch" else "x"])))
        if case == "approval":
            monkeypatch.setattr(core.discovery, "gate", lambda *a: (False, None, None, ["missing"]))

    internal = FakeInternal([5, 5 if case == "repeat" else 4], on_call=wait)
    r = runner(tmp, base, internal, monkeypatch=monkeypatch)
    expected = {"ok": "wait_editor", "approval": "wait_approval"}.get(case, "stopped")
    assert r.weekly() == core.EXIT[expected]
    assert r.state["supplement_loops"] == 0
    assert not (r.work / "prompts" / "supplement.txt").exists()
    assert ("media" in r.state["steps"]) == (case in ("ok", "repeat"))
    assert [c[1] for c in internal.calls] == (["run", "resume"] if case in ("ok", "repeat") else ["run"])


def test_all_searches_timeout_once_then_recover(site, monkeypatch):
    base, tmp = site
    r = runner(tmp, base, FakeInternal([4]), monkeypatch=monkeypatch)
    calls = {}
    search = FakeProvider.search

    def flaky(self, prompt, path):
        key = (self.agent, path.name)
        calls[key] = calls.get(key, 0) + 1
        if calls[key] == 1 and not path.name.startswith("resurvey-"):
            raise providers.TemporaryProviderError("timeout")
        return search(self, prompt, path)

    monkeypatch.setattr(FakeProvider, "search", flaky)
    assert r.weekly() == core.EXIT["wait_editor"]
    assert sum(n == 2 for n in calls.values()) == 15


def test_permanent_provider_isolated_and_limited_review(site, monkeypatch):
    base, tmp = site
    internal = FakeInternal([])
    r = runner(tmp, base, internal, monkeypatch=monkeypatch)
    calls = []
    search = FakeProvider.search

    def denied(self, prompt, path):
        calls.append(self.agent)
        if self.agent == "claude":
            raise providers.ProviderError("authentication failure")
        return search(self, prompt, path)

    monkeypatch.setattr(FakeProvider, "search", denied)
    assert r.weekly() == core.EXIT["wait_approval"]
    assert calls.count("claude") == 1 and {"gemini", "gpt"} <= set(calls)
    review = json.loads(next(r.work.glob("limited-review-r*.json")).read_text())
    assert review["status"] == "review_only" and review["blocking"]
    assert review["complete"] and all(set(row) == {"doc_id", "title", "source_url"} for row in review["complete"])
    assert not r.state["package"] and not internal.calls and not r.package_dir().exists()


@pytest.mark.parametrize(("stderr", "temporary"), [("HTTP 429", True), ("HTTP 401", False), ("bad config", False)])
def test_provider_classifies_command_failure(stderr, temporary):
    import subprocess
    p = providers.Command("gpt", ["fake"], run=lambda *a, **kw: subprocess.CompletedProcess([], 1, "", stderr))
    with pytest.raises(providers.ProviderError) as exc:
        p.search("prompt", "file")
    assert isinstance(exc.value, providers.TemporaryProviderError) == temporary
