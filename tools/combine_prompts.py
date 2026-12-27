"""GPT·Gemini 앱에 한 번에 넣을 통합 탐색 프롬프트를 만들고, 받은 통합 답을 주제별 후보 파일로 나눈다.

`python -m collector prompt`가 만든 T1~T4·B 프롬프트를 수정 없이 그대로 이어 붙이고,
출력 형식만 "주제 코드별 JSON 객체 하나"로 바꾸는 머리말·꼬리말을 덧붙인다.
답의 첫 키 "agent"에 모델이 스스로 서비스 이름을 적게 해서, 사용자가 표시하지 않아도 GPT·Gemini 답을 구분한다.

  python tools/combine_prompts.py combine --issue-week 2026-W48 [--resurvey | --topup]
      → work/2026-W48/prompts/ALL.txt (재조사면 ALL-resurvey.txt, 추가 조사면 ALL-topup.txt)
  python tools/combine_prompts.py split --issue-week 2026-W48 ANSWER.txt [이어받은 답.txt ...] [--agent gpt|gemini] [--resurvey]
      → work/2026-W48/candidates/gpt-T1.json … gpt-B.json (답에 있는 주제만)
      답이 잘렸으면 종료 코드 2로 끝난다. 앱에 "잘렸으니 이어서 계속 출력해줘"라고 요청해 받은 답을
      파일 뒤에 차례로 덧붙여 다시 실행한다. 받은 원문은 candidates/raw/에 함께 남긴다.

종료 코드: 0 저장 완료, 2 답이 잘림(이어받기 필요), 3 모델 구분 불가(--agent 필요), 1 그 밖의 오류.
"""
import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOPICS = ["T1", "T2", "T3", "T4", "B"]
RESURVEY_TOPICS = ["T1", "T2", "T3", "T4", "B"]

HEADER = """아래에 탐색 과제 {n}개({codes})가 이어서 나온다. 과제마다 웹 검색을 따로 충분히 수행하라.
과제마다 적힌 [출력] 형식 대신, 맨 끝의 [통합 출력] 형식으로 모든 과제의 결과를 한 번에 출력한다.
과제마다 "searched"에는 그 과제의 [검색어 묶음] 각 줄과 [우선 확인 발행처] 이름을 괄호 앞까지 글자 그대로 한 항목씩 적는다(자동 검사 대상, 과제별 [searched 기록 규칙]).
한 과제의 결과가 많다고 다른 과제를 건너뛰지 마라. 찾은 것이 없는 과제도 빈 배열로 반드시 포함한다.
"""

FOOTER = """
==================== [통합 출력] ====================
다른 설명 없이 아래 형식의 JSON 객체 하나만 출력한다.
첫 키 "agent"에는 너를 제공하는 서비스와 모델 이름을 그대로 적는다(예: "ChatGPT GPT-5", "Google Gemini 2.5 Pro").
나머지 키는 과제 코드이고, 값은 각 과제의 [출력] 형식과 같은 객체다. 각 후보의 topic_hints·track은 해당 과제에 적힌 대로 쓴다.
T1 과제의 선택 키 "coverage"(경쟁사별 확인 결과)는 따로 빼지 말고 "T1" 객체 안에 둔다.
출력이 길어 중간에 끊기면, "이어서 계속 출력해줘"라는 요청을 받았을 때 끊긴 바로 다음 글자부터 이어서 출력한다(앞부분 반복 금지).
{example}
"""


class Truncated(Exception):
    pass


def _paths(week):
    work = ROOT / "work" / week
    return work / "prompts", work / "candidates"


def _prefix(resurvey, topup=False):
    """프롬프트·후보 파일 이름 앞부분: 정규 '', 재조사 'resurvey-', 추가 조사 'topup-'(2026-12-13)."""
    return "resurvey-" if resurvey else "topup-" if topup else ""


def combine(week, resurvey, topup=False):
    pdir, _ = _paths(week)
    pre = _prefix(resurvey, topup)
    codes = RESURVEY_TOPICS if resurvey else TOPICS
    parts = [HEADER.format(n=len(codes), codes=", ".join(codes))]
    for c in codes:
        f = pdir / f"{pre}{c}.txt"
        if not f.exists():
            sys.exit(f"프롬프트 파일이 없습니다: {f} — 먼저 python -m collector prompt --issue-week {week}"
                     + (" --resurvey" if resurvey else " --topup 시각" if topup else "") + " 를 실행하세요")
        parts.append(f"\n==================== [과제 {c}] ====================\n{f.read_text(encoding='utf-8').strip()}\n")
    example = '{"agent":"서비스와 모델 이름",' + ",".join(f'"{c}":{{"candidates":[...]}}' for c in codes) + "}"
    parts.append(FOOTER.format(example=example))
    out = pdir / f"ALL{'-' + pre[:-1] if pre else ''}.txt"
    out.write_text("".join(parts), encoding="utf-8")
    print(out)


def _strip_fences(text):
    return re.sub(r"^\s*```[a-zA-Z]*\s*$", "", text, flags=re.M).strip()


def join_parts(texts):
    """잘린 답과 이어받은 답을 하나로 잇는다. 각 조각의 코드 펜스는 지운다."""
    return "".join(_strip_fences(t) for t in texts)


# 글 칸 안에 이스케이프하지 않은 큰따옴표가 들어오는 경우(예: Gemini가 found_via에 검색어를 "따옴표"째 넣음)를 고친다.
# 칸 값은 다음 키(또는 객체 끝) 바로 앞의 따옴표에서 끝난다고 보고, 그 사이의 따옴표만 이스케이프한다. URL·숫자 칸은 건드리지 않는다.
TEXT_KEYS = ("title", "publisher", "found_via", "note")
_NEXT = r'(?="\s*(?:,\s*"(?:url|title|publisher|published_date_hint|topic_hints|track|found_via|note)"\s*:|\}))'
_FIELD = re.compile(r'("(?:' + "|".join(TEXT_KEYS) + r')"\s*:\s*")(.*?)' + _NEXT, re.S)


def repair_quotes(body):
    """반환: (고친 글, 고친 칸 수)."""
    n = 0

    def fix(m):
        nonlocal n
        inner = m.group(2)
        fixed = re.sub(r'(?<!\\)"', r'\\"', inner)
        if fixed != inner:
            n += 1
        return m.group(1) + fixed
    return _FIELD.sub(fix, body), n


def parse_answer(text):
    """반환: 통합 답 객체. 끝이 잘렸으면 Truncated. 글 칸의 이스케이프 안 된 따옴표는 한 번 고쳐서 다시 읽는다."""
    start = text.find("{")
    if start < 0:
        raise ValueError("JSON 객체를 찾지 못했습니다")
    body = text[start:]
    try:
        obj, _ = json.JSONDecoder().raw_decode(body)
        return obj
    except json.JSONDecodeError as e:
        if body.count("{") > body.count("}") or body.count("[") > body.count("]") or e.pos >= len(body.rstrip()) - 1:
            raise Truncated(f"답이 {len(body):,}자에서 끊겼습니다") from e
        fixed, n = repair_quotes(body)
        if n:
            try:
                obj, _ = json.JSONDecoder().raw_decode(fixed)
                print(f"알림: 글 칸 {n}곳의 이스케이프 안 된 따옴표를 고쳐 읽었습니다(원문은 raw/에 그대로 보관).")
                return obj
            except json.JSONDecodeError:
                pass
        raise ValueError(f"JSON 형식 오류: {e}") from e


def detect_agent(text, obj=None):
    """답의 agent 표식(없으면 앞부분 글)으로 gpt·gemini를 가린다. 모르면 None."""
    label = obj.get("agent") if isinstance(obj, dict) else None
    if not isinstance(label, str):
        m = re.search(r'"agent"\s*:\s*"([^"]*)"', text)
        label = m.group(1) if m else ""
    s = label.lower()
    is_gem = any(k in s for k in ("gemini", "google", "bard"))
    is_gpt = any(k in s for k in ("gpt", "chatgpt", "openai"))
    if is_gem != is_gpt:
        return "gemini" if is_gem else "gpt"
    return None


def split(week, answer_paths, agent, resurvey, topup=False):
    pre = _prefix(resurvey, topup)
    _, cdir = _paths(week)
    texts = [Path(p).read_text(encoding="utf-8") for p in answer_paths]
    text = join_parts(texts)
    try:
        obj = parse_answer(text)
    except Truncated as e:
        guess = detect_agent(text) or agent or "어느 모델"
        print(f"답이 잘렸습니다: {e}. {guess} 앱에 \"잘렸으니 이어서 계속 출력해줘\"라고 요청해 받은 답을 추가로 주세요.")
        sys.exit(2)
    except ValueError as e:
        sys.exit(f"읽을 수 없습니다: {e}")
    found_agent = detect_agent(text, obj)
    if agent and found_agent and agent != found_agent:
        print(f"주의: --agent {agent}로 지정했지만 답의 표식은 {found_agent}입니다. 지정한 값을 씁니다.")
    agent = agent or found_agent
    if not agent:
        print(f"답의 agent 표식({obj.get('agent')!r})으로 GPT·Gemini를 가릴 수 없습니다. --agent gpt|gemini로 지정하세요.")
        sys.exit(3)

    codes = RESURVEY_TOPICS if resurvey else TOPICS
    plan = []
    for c in codes:
        val = obj.get(c)
        if val is None:
            print(f"  {c}: 답에 없음(건너뜀)")
            continue
        if isinstance(val, list):
            val = {"candidates": val}
        dest = cdir / f"{agent}-{pre}{c}.json"
        if dest.exists():
            sys.exit(f"이미 있습니다: {dest} — 덮어쓰지 않습니다")
        plan.append((c, val, dest))
    if not plan:
        sys.exit("주제 코드 키(T1~T4, B)가 있는 결과가 없습니다")

    cdir.mkdir(parents=True, exist_ok=True)
    raw = cdir / "raw"
    raw.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    for i, t in enumerate(texts, 1):
        (raw / f"{agent}{'-' + pre[:-1] if pre else ''}-{stamp}-part{i}.txt").write_text(t, encoding="utf-8")
    print(f"모델: {agent} (표식 {obj.get('agent')!r})")
    for c, val, dest in plan:
        dest.write_text(json.dumps(val, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"  {c}: {len(val.get('candidates', []))}건 → {dest.name}")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("combine")
    p.add_argument("--issue-week", required=True)
    p.add_argument("--resurvey", action="store_true")
    p.add_argument("--topup", action="store_true", help="추가 조사 프롬프트(topup-*.txt)를 묶는다")
    p = sub.add_parser("split")
    p.add_argument("--issue-week", required=True)
    p.add_argument("--agent", choices=["gpt", "gemini"], help="답의 표식으로 가릴 수 없을 때만 지정")
    p.add_argument("answers", nargs="+", help="받은 답 파일. 이어받은 답이 있으면 순서대로 덧붙인다")
    p.add_argument("--resurvey", action="store_true")
    p.add_argument("--topup", action="store_true", help="추가 조사 답을 {agent}-topup-{T}.json으로 나눈다")
    a = ap.parse_args()
    if a.cmd == "combine":
        combine(a.issue_week, a.resurvey, a.topup)
    else:
        split(a.issue_week, a.answers, a.agent, a.resurvey, a.topup)


if __name__ == "__main__":
    main()
