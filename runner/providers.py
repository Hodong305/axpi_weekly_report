"""탐색 제공자: 프롬프트 한 개를 웹 검색 LLM에 넣고 답(텍스트)을 돌려준다.

- manual   사람이 앱에 붙여 넣는다(기본). 실행기는 대기 목록을 남기고 멈춘다.
- command  명령줄 에이전트(Claude Code·Codex·Gemini CLI 등)를 비대화형으로 실행한다. 프롬프트는 표준입력으로 넣고
           표준출력을 답으로 쓴다. 명령 목록에 "{prompt_file}"이 있으면 그 자리에 프롬프트 파일 경로를 넣고 표준입력은 비운다.
           API 키 등은 각 도구가 자기 환경변수·로그인으로 읽는다(runner.local.yaml에 키를 쓰지 않는다).
"""
import re
import subprocess


class ProviderError(Exception):
    pass


class TemporaryProviderError(ProviderError):
    """다음 시도에서 회복될 수 있는 오류."""


class Manual:
    kind = "manual"

    def __init__(self, agent):
        self.agent = agent

    def search(self, prompt_text, prompt_file):
        return None          # 사람이 답을 저장할 때까지 대기


class Command:
    kind = "command"

    def __init__(self, agent, cmd, timeout=1800, run=subprocess.run):
        if not cmd or not isinstance(cmd, list):
            raise ProviderError(f"{agent}: command는 명령과 인자의 목록이어야 합니다")
        self.agent, self.cmd, self.timeout, self._run = agent, [str(c) for c in cmd], timeout, run

    def search(self, prompt_text, prompt_file):
        uses_file = any("{prompt_file}" in c for c in self.cmd)
        argv = [c.replace("{prompt_file}", str(prompt_file)) for c in self.cmd]
        try:
            p = self._run(argv, input=None if uses_file else prompt_text, capture_output=True, text=True,
                          timeout=self.timeout, encoding="utf-8")
        except subprocess.TimeoutExpired as e:
            raise TemporaryProviderError(f"{self.agent}: 탐색 시간 초과") from e
        except OSError as e:
            raise ProviderError(f"{self.agent}: 실행 실패({type(e).__name__})")
        if p.returncode != 0:
            error = p.stderr or ""
            # 알 수 없는 오류는 자동 반복하지 않는다. stderr 원문에는 자격 증명이 있을 수 있다.
            if not re.search(r"\b(401|403|unauthorized|forbidden)\b|invalid api key", error, re.I) and (
                    p.returncode == 75 or re.search(r"\b(408|429|502|503|504)\b|timed? out|temporarily unavailable", error, re.I)):
                raise TemporaryProviderError(f"{self.agent}: 일시적 제공자 오류 (종료 코드 {p.returncode})")
            raise ProviderError(f"{self.agent}: 인증·설정 또는 명령 오류 (종료 코드 {p.returncode})")
        if not (p.stdout or "").strip():
            raise TemporaryProviderError(f"{self.agent}: 빈 답")
        return p.stdout


def build(agent, conf, run=subprocess.run):
    conf = conf or {}
    kind = conf.get("kind", "manual")
    if kind == "manual":
        return Manual(agent)
    if kind == "command":
        return Command(agent, conf.get("command"), conf.get("timeout_sec", 1800), run)
    raise ProviderError(f"{agent}: 알 수 없는 제공자 종류 {kind}")
