"""명령행: python -m collector <명령> (설계서 4.3, AGENTS.md)."""
import argparse
import sys
from datetime import datetime, timedelta

from .candidates import candidate_filename, registry_status, render_prompt, zero_complete_companies
from .discovery import record_prompt
from .ref import KST, weekly_window
from .settings import PROMPT_TOPICS, WEEK_RE, load_settings


def default_issue_week(now=None):
    """가장 최근에 끝난 수집 기간(발행 주 월요일 00:00 KST 종료)에 대응하는 발행 주차."""
    from .ref import WINDOW_END_WEEKDAY
    now = now or datetime.now(KST)
    d = now.date()
    last_end = d - timedelta(days=(d.isoweekday() - WINDOW_END_WEEKDAY) % 7)
    y, w, _ = last_end.isocalendar()
    return f"{y}-W{w:02d}"


def _week(s):
    if not WEEK_RE.match(s):
        raise argparse.ArgumentTypeError("YYYY-Www 형식 (예: 2026-W49)")
    return s


def _send(st, week, a):
    from .mailer import MailError, send
    try:
        send(st, week, a.mail_config, dry_run=a.dry_run, resend=a.resend)
    except MailError as e:
        print(f"발송 실패: {e}")
        return 1
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m collector", description="MTC AX/PI 위클리 사외 수집기")
    ap.add_argument("--root", help="저장소 루트(기본: 이 패키지의 상위 폴더)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def week_args(p):
        p.add_argument("--issue-week", type=_week, default=None, help="발송 주차. 기본: 가장 최근에 끝난 기간")
        p.add_argument("--weeks", type=int, choices=[1, 2], default=1,
                       help="2는 사용자가 요청한 경우에만: 지난주 발행을 건너뛰었을 때 14일 수집")

    p = sub.add_parser("window", help="수집 기간 확인"); week_args(p)
    p = sub.add_parser("prompt", help="LLM 후보 탐색 프롬프트 생성"); week_args(p)
    p.add_argument("--topic", choices=PROMPT_TOPICS + ["all"], default="all")
    p.add_argument("--resurvey", action="store_true", help="재조사용 프롬프트")
    p.add_argument("--topup", metavar="SINCE",
                   help="추가 조사 프롬프트: 수집을 마친 뒤 새로 공개된 자료만(예: 2026-12-12 또는 2026-12-11T18:00). 결과는 {agent}-topup-{T}.json")
    p.add_argument("--supplement", action="store_true",
                   help="보강 탐색 프롬프트(사외 전체 진행에서 분야를 정하지 못한 자료의 1차 출처 찾기, 설계서 9.12)")
    p.add_argument("--no-registry", action="store_true",
                   help="순회 결과가 없어도 먼저 순회하지 않는다(시험용. 순회 대상 발행처가 모두 '직접 확인'으로 넘어간다)")
    p = sub.add_parser("registry", help="D1 피드 순회만 해서 순회 상태(work/{주차}/registry-status.json)를 남긴다(prompt 전에)"); week_args(p)
    p = sub.add_parser("run", help="수집 실행(pass1→pass2→병합→검증→리포트)"); week_args(p)
    p.add_argument("--force", action="store_true", help="기간 종료 전 실행(시험용)")
    p.add_argument("--preliminary", action="store_true", help="기간 종료 전 임시 수집")
    p.add_argument("--skip-registry", action="store_true", help="레지스트리 순회 생략(시험용)")
    def mail_args(p):
        p.add_argument("--mail-config", help="메일 설정 파일(기본: 저장소 루트의 mail.local.yaml)")
        p.add_argument("--resend", action="store_true", help="이미 보낸 revision을 다시 보냄(사용자가 요청할 때만)")
        p.add_argument("--dry-run", action="store_true", help="메일을 만들어 크기·첨부만 출력하고 보내지 않음")

    p = sub.add_parser("package", help="사내 발송 파일 생성(--send: 사내 메일로 발송)"); week_args(p); mail_args(p)
    p.add_argument("--send", action="store_true", help="패키징 뒤 바로 사내 메일로 발송")
    p.add_argument("--approve-incomplete", metavar="사유",
                   help="탐색 완료 검사를 통과하지 못했지만 진행한다(운영자 승인, 사유 필수. package/approval-r{n}.json에 남는다)")
    p.add_argument("--approved-by", help="승인한 사람(기본: 로그인 사용자)")
    p = sub.add_parser("send", help="package/의 네 파일을 사내 메일로 발송"); week_args(p); mail_args(p)
    p = sub.add_parser("validate", help="JSON 파일 검증(K1~K11)")
    p.add_argument("files", nargs="+")
    p = sub.add_parser("check-sources", help="sources.yaml 발행처 접속 점검")
    p.add_argument("--id", action="append", help="특정 id만")

    a = ap.parse_args(argv)
    st = load_settings(a.root)
    week = getattr(a, "issue_week", None) or default_issue_week()

    if a.cmd == "window":
        s, e = weekly_window(week, a.weeks)
        print(f"issue_week {week}  window {s.isoformat()} ~ {e.isoformat()} ({a.weeks}주)")
        return 0

    if a.cmd == "prompt":
        s, e = weekly_window(week, a.weeks)
        d = st.work_dir(week) / "prompts"
        (st.candidates_dir(week)).mkdir(parents=True, exist_ok=True)
        d.mkdir(parents=True, exist_ok=True)
        if a.supplement:
            from .candidates import SUPPLEMENT_FILE, load_supplement, render_supplement_prompt
            targets = load_supplement(st.work_dir(week) / "manual" / SUPPLEMENT_FILE)
            if not targets:
                print(f"보강 대상이 없습니다({st.work_dir(week) / 'manual' / SUPPLEMENT_FILE}).")
                return 0
            text = render_supplement_prompt(st, targets, s, e)
            (d / "supplement.txt").write_text(text + "\n", encoding="utf-8")
            record_prompt(st, week, "supplement.txt", text, "supplement", None, s, e, a.weeks)
            print(d / "supplement.txt")
            print(f"   → 결과 저장: {st.candidates_dir(week) / 'claude-supplement.json'} (gpt·gemini는 파일명 앞부분만 바꿈)")
            return 0
        topics = PROMPT_TOPICS if a.topic == "all" else [a.topic]
        if a.topup:
            # 추가 조사(2026-12-13): 이번 주 수집 뒤 발행 전까지 비어 있는 기간만 세 모델로 다시 찾는다. 탐색 완료 검사와 별개다
            from datetime import datetime as _dt
            since = _dt.fromisoformat(a.topup)
            since = since if since.tzinfo else since.replace(tzinfo=s.tzinfo)
            if not s <= since < e:
                print(f"--topup 시각은 이번 주 기간({s.isoformat()} ~ {e.isoformat()}) 안이어야 합니다.")
                return 2
            status = registry_status(st, week)
            for t in topics:
                text = render_prompt(st, t, s, e, status=status, topup_since=since)
                name = f"topup-{t}.txt"
                (d / name).write_text(text + "\n", encoding="utf-8")
                record_prompt(st, week, name, text, "topup", t, since, e, a.weeks)
                print(f"{d / name}")
                print(f"   → 결과 저장: {st.candidates_dir(week) / candidate_filename('claude', t, topup=True)} "
                      f"(gpt·gemini는 파일명 앞부분만 바꿈)")
            return 0
        # 재조사 T1: 최신 수집 결과에서 complete가 0건인 경쟁사를 맨 앞에 나열한다(결과가 없으면 전체 목록 그대로)
        priority = zero_complete_companies(st, week) if a.resurvey else None
        # 순회 결과를 먼저 남긴다(4.5.1): 실패·기간 미충족 채널을 LLM 우선 확인 대상으로 넘기기 위해
        status = registry_status(st, week)
        if status is None and not a.no_registry:
            from .pipeline import crawl_registry
            print("D1 피드 순회 결과가 없어 먼저 순회합니다(registry-status.json)…")
            crawl_registry(st, week, a.weeks)
            status = registry_status(st, week)
        for t in topics:
            text = render_prompt(st, t, s, e, a.resurvey, priority if t == "T1" else None, status)
            if a.resurvey:
                from .discovery import recovery_prompt
                text += recovery_prompt(st, week, t)
            name = f"{'resurvey-' if a.resurvey else ''}{t}.txt"
            (d / name).write_text(text + "\n", encoding="utf-8")
            record_prompt(st, week, name, text, "resurvey" if a.resurvey else "regular", t, s, e, a.weeks)
            print(f"{d / name}")
            print(f"   → 결과 저장: {st.candidates_dir(week) / candidate_filename('claude', t, a.resurvey)} "
                  f"(gpt·gemini는 파일명 앞부분만 바꿈)")
        return 0

    if a.cmd == "registry":
        from .pipeline import crawl_registry
        print(crawl_registry(st, week, a.weeks))
        return 0

    if a.cmd == "run":
        from .pipeline import run
        docs, errors = run(st, week, a.weeks, a.force, skip_registry=a.skip_registry, preliminary=a.preliminary)
        return 1 if any(v[0] for v in errors.values()) else 0

    if a.cmd == "package":
        from .pipeline import package
        import getpass
        files, warns = package(st, week, a.approve_incomplete, a.approved_by or getpass.getuser())
        for f in files:
            print(f)
        for w in warns:
            print("⚠", w)
        if a.send:   # 패키징은 이미 끝났으므로 발송이 실패해도 패키징 결과는 남고 종료 코드만 1이 된다
            return _send(st, week, a)
        return 0

    if a.cmd == "send":
        return _send(st, week, a)

    if a.cmd == "validate":
        from .validate import check_file
        rc = 0
        for f in a.files:
            errs, warns = check_file(f, st.c["extraction"]["lead_min_chars"], st.c["thresholds"]["intake_min"])
            print(f"{f}: {'통과' if not errs else '실패'}")
            for x in errs:
                print("  ❌", x)
            for x in warns:
                print("  ⚠", x)
            rc |= bool(errs)
        return rc

    if a.cmd == "check-sources":
        from .fetch import Fetcher
        from .registry import crawl_source
        f = Fetcher(st.c)
        s, e = weekly_window(default_issue_week(), 1)
        print("| id | 방식 | HTTP | 항목 | 최근 기간 채택 | 비고 |")
        print("|---|---|---|---|---|---|")
        for src in st.sources:
            if a.id and src["id"] not in a.id:
                continue
            _, log = crawl_source(src, f, s, e, 30, 1000)
            print(f"| {src['id']} | {src['method']} | {log['status']} | {log['items']} | {log['kept']} | {log['note']} |")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())

