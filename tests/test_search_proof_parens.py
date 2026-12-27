"""searched 검사: 프롬프트가 시킨 대로 괄호 앞까지만 적은 답을 인정한다(설계서 4.5.1, 2026-12-28)."""
from collector.discovery import _search_shown


def test_text_before_parenthesis_is_enough():
    proof = " ".join(["각 설비사 뉴스룸 외 기술 블로그·고객 사례·백서", "일본어 원문", "KLA 보도자료 — 접근 실패", "디일렉"]).casefold()
    for term in ("각 설비사 뉴스룸 외 기술 블로그·고객 사례·백서(이번 기간)", "일본어 원문(TEL, SCREEN, Hitachi High-Tech), 네덜란드어·영문(ASML)",
                 "KLA 보도자료(IR)", "디일렉"):
        assert _search_shown(term, proof), term


def test_missing_search_is_still_missing():
    assert not _search_shown("Lam Research ESG 보고서", "lam research")
    assert not _search_shown("설비사 협력 발표를 고객사(칩메이커) 쪽에서 낸 원발표", "디일렉 전자신문")
