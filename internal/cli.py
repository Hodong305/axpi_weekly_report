"""python -m internal run|resume|status"""
import argparse
import sys

import json
import os
from pathlib import Path

import yaml

from . import settings as settings_mod
from .llm import Judge, LLMClient
from .pipeline import ConsoleIO, Pipeline


def build_parser():
    p = argparse.ArgumentParser(prog="python -m internal", description="사내 소식지 파이프라인(설계서 v4.6 9장)")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--data-root", default=argparse.SUPPRESS, help="review/·ledger/·out_internal/·log/ 를 둘 폴더(기본: 저장소 루트)")
    common.add_argument("--profile", choices=settings_mod.PROFILE_NAMES, default=argparse.SUPPRESS,
                        help="실행 환경. internal = 사내 PC(사내 프로세스), external = 사외 전체 진행. 생략하면 환경변수 "
                             "MTCAX_PROFILE → 이 PC에 기억한 답 → 질문(답이 없으면 사외) 순으로 정한다. resume은 시작한 환경을 따른다")
    p.add_argument("--data-root", default=None, help=argparse.SUPPRESS)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", parents=[common], help="패키지를 반입해 처음부터 진행")
    r.add_argument("--package", required=True, help="사외 package/ 폴더(intake·report·manifest)")
    r.add_argument("--issue-week", help="예: 2026-W49 (생략하면 manifest 값)")
    r.add_argument("--restart", action="store_true", help="저장된 진행 상태를 버리고 처음부터(모델 응답 저장은 유지)")
    r.add_argument("--llm-backend", choices=["http", "file"], help="모델 백엔드(기본: config.yaml의 internal.llm.backend)")
    r.add_argument("--fresh", action="store_true", help="저장된 모델 응답을 쓰지 않고 새로 호출")
    rs = sub.add_parser("resume", parents=[common], help="중단된 진행을 이어서 실행")
    rs.add_argument("--issue-week")
    rs.add_argument("--llm-backend", choices=["http", "file"], help="모델 백엔드(기본: config.yaml의 internal.llm.backend)")
    rs.add_argument("--answer", action="append", help="대기 중인 검토 요청에 줄 응답(표준입력이 터미널이 아닐 때 쓴다). 여러 번 쓰면 질문 순서대로 쓴다(상한 확인 등 이어지는 질문)")
    rs.add_argument("--fresh", action="store_true", help="저장된 모델 응답을 쓰지 않고 새로 호출")
    st = sub.add_parser("status", parents=[common], help="진행 상태 보기")
    st.add_argument("--issue-week")
    w = sub.add_parser("where", parents=[common], help="이 PC의 실행 환경(사내·사외) 보기·바꾸기")
    w.add_argument("--set", choices=settings_mod.PROFILE_NAMES, help="이 PC에 기억할 실행 환경")
    w.add_argument("--clear", action="store_true", help="기억한 답을 지워 다음 run에서 다시 묻기")
    return p


# 실행 환경(사내·사외) 정하기 — 설계서 9.12 ------------------------------------------------

LABEL = {"internal": "사내 PC — 사내 프로세스", "external": "사외 PC — 사외 전체 진행"}


def local_path(data_root):
    return Path(data_root or settings_mod.ROOT) / settings_mod.LOCAL_FILE


def remembered(data_root):
    p = local_path(data_root)
    if not p.exists():
        return None
    v = (yaml.safe_load(p.read_text(encoding="utf-8")) or {}).get("where")
    return v if v in settings_mod.PROFILE_NAMES else None


def remember(data_root, where):
    p = local_path(data_root)
    p.write_text(f"# 이 PC의 실행 환경(python -m internal where로 바꾼다). 저장소에 올리지 않는다.\nwhere: {where}\n", encoding="utf-8")


def ask_where(io):
    """이 PC가 사내 PC인지 묻는다. 1/사내 → internal, Enter/2/사외 → external. 답할 사람이 없으면(비대화형) 사외로 본다."""
    from .pipeline import NeedAnswer
    while True:
        io.write("\n".join(["━━ 실행 환경 확인 ━━ 이 PC는 사내 PC입니까?",
                             " 1) 사내 PC — 사내 프로세스(사내 모델 서버, config.yaml)",
                             " 2) 사외 PC — 사외 전체 진행(config.external.yaml) (기본, Enter)",
                             "답은 이 PC에 기억합니다. 바꾸려면 `python -m internal where --set internal|external`.",
                             "응답:"]))
        try:
            t = (io.read() or "").strip()
        except NeedAnswer:
            return None
        if t in ("1", "1)", "사내", "internal"):
            return "internal"
        if t in ("", "2", "2)", "사외", "external"):
            return "external"
        io.write(f"오류: 해석할 수 없는 응답입니다: '{t[:20]}' — 1(사내) 또는 2(사외)로 답하세요.")


def resolve_where(args, io):
    """run: --profile → 환경변수 MTCAX_PROFILE → 이 PC에 기억한 답 → 질문 → (답이 없으면) 사외. 반환: (환경, 정한 근거)"""
    if getattr(args, "profile", None):
        return args.profile, "--profile"
    env = os.environ.get("MTCAX_PROFILE", "").strip()
    if env in settings_mod.PROFILE_NAMES:
        return env, "환경변수 MTCAX_PROFILE"
    saved = remembered(args.data_root)
    if saved:
        return saved, f"이 PC에 기억한 답({settings_mod.LOCAL_FILE})"
    ans = ask_where(io)
    if ans is None:
        return "external", "답이 없어 기본값(사외)"
    remember(args.data_root, ans)
    return ans, "방금 답(이 PC에 기억함)"


def resume_where(args):
    """resume: --profile이 없으면 그 주차를 시작한 환경을 따른다(state의 profile)."""
    if getattr(args, "profile", None):
        return args.profile
    s = settings_mod.load(data_root=args.data_root)
    week = getattr(args, "issue_week", None) or Pipeline(s, None, ConsoleIO(interactive=False)).latest_unfinished()
    path = s.state_path(week) if week else None
    if path and path.exists():
        return json.loads(path.read_text(encoding="utf-8")).get("profile") or "internal"
    return "internal"


def main(argv=None, judge=None, io=None):
    args = build_parser().parse_args(argv)
    if args.cmd == "where":
        if args.clear:
            local_path(args.data_root).unlink(missing_ok=True)
            print("기억한 실행 환경을 지웠습니다. 다음 run에서 다시 묻습니다.")
        elif args.set:
            remember(args.data_root, args.set)
            print(f"이 PC의 실행 환경: {LABEL[args.set]}")
        else:
            env = os.environ.get("MTCAX_PROFILE", "").strip()
            saved = remembered(args.data_root)
            cur = env if env in settings_mod.PROFILE_NAMES else saved
            print(f"이 PC의 실행 환경: {LABEL[cur]}" + (" (환경변수 MTCAX_PROFILE)" if cur == env and env else "")
                  if cur else "아직 정하지 않았습니다. 다음 run에서 묻습니다(답이 없으면 사외).")
        return 0
    io = io or ConsoleIO(getattr(args, "answer", None))
    where = None
    if args.cmd == "run":
        where, why = resolve_where(args, io)
        io.write(f"실행 환경: {LABEL[where]} ({why})")
    elif args.cmd == "resume":
        where = resume_where(args)
    s = settings_mod.load(data_root=args.data_root, profile=where)
    if args.cmd == "status":
        rows = Pipeline(s, None, io or ConsoleIO()).statuses()
        rows = [r for r in rows if not args.issue_week or r[0] == args.issue_week]
        if not rows:
            print("진행 상태가 없습니다.")
        for week, stage, itype, at in rows:
            print(f"{week}  단계 {stage}  {itype or '-'}  {at}")
        return 0
    backend = getattr(args, "llm_backend", None) or s.llm_cfg.get("backend", "http")
    if judge is None:
        if backend == "file":
            from .filellm import FileClient
            judge = Judge(FileClient())
        else:
            judge = Judge(LLMClient.from_config(s.llm_cfg))
    pipe = Pipeline(s, judge, io, fresh=args.fresh)
    if args.cmd == "run":
        return pipe.start(args.package, args.issue_week, args.restart)
    return pipe.resume(args.issue_week)


if __name__ == "__main__":
    sys.exit(main())
