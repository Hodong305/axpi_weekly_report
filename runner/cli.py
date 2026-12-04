"""python -m runner weekly|publish|status (설계서 9.13)"""
import argparse
import json

from collector.cli import _week, default_issue_week
from collector.mailer import MailError
from collector.settings import ROOT

from .core import EXIT, Runner, Stop


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m runner", description="주간 실행기: 수집→탐색→패키징→사내 단계를 상태와 함께 이어 간다")
    ap.add_argument("--root", default=str(ROOT), help="저장소 루트")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--issue-week", type=_week, default=None, help="발행 주차. 기본: 가장 최근에 끝난 기간")
        p.add_argument("--weeks", type=int, choices=[1, 2], default=1, help="2는 지난주 발행을 건너뛴 경우에만")

    w = sub.add_parser("weekly", help="월요일 실행: 1부 전체와 사내 단계를 검토 요청(편집자 응답)까지. 다시 실행하면 이어 간다")
    common(w)
    w.add_argument("--approve-incomplete", metavar="사유", help="탐색 완료 검사 미통과로 진행(운영자 승인 기록)")
    w.add_argument("--repin", action="store_true", help="실행기 밖에서 바뀐 패키지 revision을 다시 고정")
    w.add_argument("--force", action="store_true", help="기간 종료 전 수집(시험용)")
    p = sub.add_parser("publish", help="화요일 07시 발행: 최종 발송 확인을 거친 발송본을 한 번만 보낸다")
    common(p)
    p.add_argument("--resend", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    s = sub.add_parser("status", help="실행기 상태 보기")
    common(s)
    a = ap.parse_args(argv)
    week = a.issue_week or default_issue_week()
    try:
        r = Runner(a.root, week, a.weeks, force=getattr(a, "force", False))
    except Stop as e:
        print(f"[중단] {e.message}")
        return EXIT[e.status]
    if a.cmd == "weekly":
        return r.weekly(a.approve_incomplete, a.repin)
    if a.cmd == "publish":
        try:
            return r.publish(a.resend, a.dry_run)
        except MailError as e:
            print(f"[발행 실패] {e}")
            return EXIT["stopped"]
    st = r.state
    print(f"{week} · 상태 {st.get('status')} · 패키지 {st.get('package')}")
    if st.get("waiting"):
        print("대기:", st["waiting"])
    for k, t in sorted(st.get("tasks", {}).items()):
        print(f"  {k}: {t.get('status')} (시도 {t.get('attempts', 0)}) {t.get('reason') or ''}")
    if st.get("internal"):
        print("사내:", json.dumps({k: v for k, v in st["internal"].items() if k != "tail"}, ensure_ascii=False))
    return 0
