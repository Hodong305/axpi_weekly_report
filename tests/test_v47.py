"""v4.7 요약층과 작성 수준(설계서 9.6·9.8): 한 줄 핵심(deck)·요점 4개(points)·숫자의 의미(why)·브리핑·숫자로 보는 이번 주·MTC AX Insight·중언부언 지양,
B6(브리핑 리포트)·S4(매거진) 후보 레이아웃과 이전 시안(B4·B5·E·S·S2·S3)."""
import copy

import pytest
import re
from pathlib import Path

import yaml

from internal import checks, draft as draftmod, render, review as rv, settings as settings_mod
from internal.glossary import gloss_fields

ROOT = Path(__file__).resolve().parent.parent
CFG = settings_mod.load().internal
SAMPLE = ROOT / "docs" / "samples" / "sample-draft-v4.7.yaml"
CORE_BODY = "지금까지 결함 원인 분석은 엔지니어가"


def sample():
    return yaml.safe_load(SAMPLE.read_text(encoding="utf-8"))


def bare():
    """레이더 입력(chipmaker·area·stage·company)을 뺀 견본. 견본 원고에는 레이더 예시 값이 들어 있다."""
    d = sample()
    for a in d["articles"]:
        for k in ("chipmaker", "area", "stage", "company"):
            a.pop(k, None)
    return d


def ctx(theme):
    return {"issue_week": "2026-W48", "period": "2026-11-15 ~ 2026-11-21", "period_short": "11.15 ~ 11.21", "issue_type": "정규호",
            "counts": {"pass_docs": 14, "published": 8}, "events": [], "status_rows": [], "corrections": [], "note": "",
            "newsletter_name": CFG["newsletter_name"], "newsletter_tagline": CFG["newsletter_tagline"], "newsletter_team": CFG["newsletter_team"],
            "newsletter_publisher": CFG["newsletter_publisher"], "newsletter_schedule": CFG["newsletter_schedule"],
            "theme": theme, "issue_no": 1, "n_docs": 39, "read_chars_per_min": 500}


def build(theme, d=None):
    return render.build_all(d or sample(), ctx(theme))


# 설정·견본 ---------------------------------------------------------------------------

def test_config_v47_keys():
    assert CFG["newsletter_theme"] == "S6"
    assert (CFG["deck_chars"], CFG["point_chars"], CFG["figure_why_chars"], CFG["watch_chars"]) == (120, 180, 80, 160)
    assert CFG["core_chars"] == [400, 640] and CFG["brief_chars"] == [90, 150] and CFG["summary_chars"] == [140, 300]
    assert CFG["more_line_chars"] == 120 and CFG["punch_chars"] == 320 and CFG["issue_body_max"] == 11000 and CFG["article_title_max"] == 50
    th = render.load_themes()
    for t in ("B6", "S4"):
        assert th[t]["gloss_top"] is True and th[t]["numbers_panel"] is True and th[t]["show_body"] is True
    assert th["B5"]["show_body"] is False


def test_sample_draft_passes_length_checks_and_uses_four_full_sentence_points():
    d = sample()
    assert checks.length_violations(d, CFG, "정규호") == []
    assert checks.body_total(d) <= CFG["issue_body_max"]
    for a in d["articles"]:
        if a["slot"] == "core":
            assert list(a["points"]) == ["what", "how_much", "why", "scope"]
            for v in a["points"].values():
                assert v.rstrip().endswith("다.") and len(v) >= 60        # 명사형 조각이 아닌 완결 문장
            assert all(k.get("why") for k in a["key_figures"])
        else:
            assert len(re.findall(r"다\.", a["body"])) >= 2            # 단신은 2문장(무슨 일 + 왜 볼 만한지)


# 후보 레이아웃 B6 · S4 ----------------------------------------------------------------

def test_b6_sections_in_reading_order_and_static():
    out = build("B6")
    h, t = out["html_preview"], out["text"]
    render.verify_static(h)
    order = ["이번 주 헤드라인", "한 줄 요약", "이번 주 브리핑", "이번 주 가장 놀라운 숫자", "숫자로 보는 이번 주", "이번 주 핵심",
             ">단신<", "더 볼 거리", "이번 호 용어 사전"]
    pos = [h.index(order[0])]
    for x in order[1:]:
        pos.append(h.index(x, pos[-1] + 1))
    assert pos == sorted(pos)
    for lab in ("무슨 일", "얼마나", "왜 중요", "어디까지"):
        assert f">{lab}</span>" in h
    assert CORE_BODY in h and "MTC AX Insight" in h and "●" not in h
    # 중언부언 지양: 구역 건수 목록·섹션 부연 설명·성숙도 꼬리표·꼬리말·팀 이름 중복 줄이 없다
    for gone in ("이번 호 구성", "무엇을 잰 숫자이고 왜 중요한지", "원문을 보지 않아도", "바쁘면 여기까지만", "싣지는 않았지만",
                 "현장 실증·적용 · 운영사 발표", "이 메일을 받는 이유", "만드는 방식", "링크가 없는 이유", "주간 소식지</td>"):
        assert gone not in h, gone
    assert "💡 MTC AX Insight" in h and "MTC가 볼 것" not in h and "이 메일을 받는 이유" not in t and "회신해 주세요" not in t
    # 받은편지함 미리 보기 글(숨김)은 총론 첫 문장
    assert 'display:none;max-height:0' in h and "이번 주에는 경쟁 칩메이커 두 곳이" in h
    # 텍스트본도 같은 순서, 숫자 구역 포함
    assert "꼬리표:" not in t and "[30초 브리핑]" not in t
    assert t.index("[이번 주 브리핑]") < t.index("[숫자로 보는 이번 주]") < t.index("[이번 주 핵심]")
    assert re.search(r"- 99% 임무 성공률\(≠ 이상 검출률\) \(기사 \d{2}\) — 로봇이 멈추지 않고", t)   # 번호는 칩메이커 먼저 정렬한 뒤(2026-12-07)


def test_b6_briefs_are_two_column_grid():
    h = build("B6")["html_preview"]
    assert h.count('<td width="50%" valign="top" style="padding:6px;">') == 4     # 단신 4건 → 2행 × 2칸


def test_s6_number_tiles_equal_height_in_row():
    """S6 숫자 타일(2026-12-11): 회색 바탕·노란 띠를 칸(td) 자체에 입혀 같은 행의 좌우 타일 높이가 같다.
    간격은 cellspacing, 홀수일 때 빈 칸에는 바탕을 칠하지 않는다. 안쪽 표에 바탕을 두면 내용이 적은 쪽이 짧아진다."""
    h = build("S6")["html_preview"]
    render.verify_static(h)
    sec = h[h.index("숫자로 보는 이번 주</div>"):h.index("이번 주 핵심</div>")]
    tiles = re.findall(r'<td width="50%" valign="top" bgcolor="#f4f4f4" style="background:#f4f4f4;border-top:4px solid #ffd60a;padding:12px 14px;">', sec)
    assert tiles and 'cellspacing="12"' in sec
    assert 'style="background:#f4f4f4;border-top:4px solid' not in sec.replace('bgcolor="#f4f4f4" style="background:#f4f4f4;border-top', "")
    # 홀수 개: 마지막 빈 칸은 바탕 없이 둔다(회색 빈 상자가 생기지 않게)
    tpl = (Path(render.__file__).parent / "templates" / "newsletter-s6.html").read_text(encoding="utf-8")
    loop = tpl[tpl.index("<!--LOOP number_rows-->"):tpl.index("<!--END number_rows-->") + len("<!--END number_rows-->")]
    items = [{"value": v, "label": "라벨", "why": "", "num": "01", "topic_name": "칩메이커"} for v in ("1%", "2%", "3%")]
    out = render.fill(loop, {"number_rows": render.pairs(items), "accent": "#ffd60a"})
    assert out.count('bgcolor="#f4f4f4"') == 3 and out.count('<td width="50%" style="padding:0;">&nbsp;</td>') == 1


def test_s4_number_tiles_and_core_cards():
    h = build("S4")["html_preview"]
    render.verify_static(h)
    assert h.count("border-top:4px solid #ffd60a") == 7                          # 숫자 타일 7개(핵심 6 + 단신 1)
    assert re.search(r"기사 \d{2} · Physical AI", h) and ">왜 중요</span>" in h and CORE_BODY in h
    assert "모았습니다" not in h and "MTC AX Insight →" in h
    for gone in ("이번 호 ▸", "주간 소식지</div>", "현장 실증·적용", "무엇을 잰 숫자이고", "이 메일을 받는 이유"):
        assert gone not in h, gone
    assert h.count(CFG["newsletter_tagline"].replace("\n", " ")) == 1                                   # 부제는 한 번만


def test_jargon_is_explained_at_first_appearance_at_the_top():
    """B6·S4: '서브팹'은 맨 위 한 줄 요약에서 처음 풀이하고, 아래에서는 되풀이하지 않는다. 제목에는 쉬운 수식어가 있다."""
    tip = 'title="클린룸 아래층의 배관·전력·가스 설비 공간"'
    for th in ("B6", "S4"):
        h = build(th)["html_preview"]
        first = h.index(tip)                                          # B6·S4는 툴팁(마우스를 올리면 풀이)
        assert first < h.index("이번 주 브리핑") and h.count(tip) == 1 and "(클린룸 아래층의" not in h
        assert h[first:first + 140].endswith("서브팹</span>") or ">서브팹</span>" in h[first:first + 140]
        assert ">클린룸 아래층의 배관·전력·가스 설비 공간<" in h          # 용어 사전에는 그대로 실린다
    assert "클린룸 아래 설비층 ‘서브팹’" in sample()["articles"][1]["title"]
    # 이전 시안(B4)은 맨 위에서 풀이하지 않고 본문 첫 등장에서 풀이한다
    h4 = build("B4")["html_preview"]
    assert h4.index("(클린룸 아래층의") > h4.index("이번 주 핵심")


def test_long_values_get_smaller_type():
    assert render.value_size("99%") == 23 and render.value_size("90,000+") == 23 and render.value_size("수 시간 → 수 분") < 23


# 이전 시안 ---------------------------------------------------------------------------

def test_previous_drafts_still_render():
    for th in ("A", "B", "C", "B3", "B4", "B5", "E", "S", "S2", "S3"):
        h = build(th)["html_preview"]
        render.verify_static(h)
        assert "결함은 에이전트가 쫓고" in h
    assert CORE_BODY not in build("B5")["html_preview"]                             # B5는 핵심 본문을 싣지 않는다


# 검사·작성 --------------------------------------------------------------------------

def test_deck_points_and_figure_why_length_and_url_checks():
    d = sample()
    a = d["articles"][0]
    a["deck"] = "가" * 125
    a["points"]["why"] = "나" * 185
    a["key_figures"][0]["why"] = "다" * 85
    msgs = [m for _, m in checks.length_violations(d, CFG, "정규호")]
    assert any(m.startswith("한 줄 핵심 125자") for m in msgs) and any(m.startswith("요점(why) 185자") for m in msgs)
    assert any("의미 85자" in m for m in msgs)
    d2 = sample()
    d2["articles"][0]["points"]["what"] = "자세한 내용은 example.com 참고"
    d2["articles"][4]["figure"]["why"] = "example.com 참고"
    warns = checks.autofix(d2, {})
    assert "example.com" not in d2["articles"][0]["points"]["what"] + d2["articles"][4]["figure"]["why"]
    assert len([w for w in warns if w["kind"] == "URL"]) == 2


def test_points_without_why_still_work():
    d = sample()
    del d["articles"][0]["points"]["why"]
    h = build("B6", d)["html_preview"]
    assert h.count(">왜 중요</span>") == 3                                            # 나머지 핵심 세 건에만


def test_fallback_deck_when_model_omits_summary_layer():
    body = "삼성전자가 결함 원인 분석 에이전트를 팹에 적용했다. 적용 범위는 비공개다."
    assert draftmod.fallback_deck(body, CFG) == "삼성전자가 결함 원인 분석 에이전트를 팹에 적용했다."
    assert len(draftmod.fallback_deck("가" * 150 + "다. 둘째 문장.", CFG)) == CFG["deck_chars"]


def test_review2_shows_deck_and_points():
    d = sample()
    d["articles"][0]["title_alternatives"] = ["대안 a", "대안 b"]
    text = rv.render_review2("2026-W48", d, [], CFG)
    assert "      ▶ 삼성전자가 결함 원인 분석 AI 에이전트(Defect Agent)에" in text and "      · 왜 중요: 결함 원인 분석은" in text and "      · 어디까지: 회사 발표 기준이다." in text


def test_gloss_field_order():
    d = copy.deepcopy(sample())
    plain = [k for k, _ in gloss_fields(d)]
    assert plain[:5] == [("articles", 0, "point_what"), ("articles", 0, "point_how_much"), ("articles", 0, "point_why"),
                         ("articles", 0, "point_scope"), ("articles", 0, "body")]
    top = [k for k, _ in gloss_fields(d, top=True)]
    assert top[:3] == [("summary",), ("articles", 0, "deck"), ("articles", 1, "deck")]


def test_prompt_requires_fuller_writing():
    steps = (ROOT / "prompts" / "internal-steps.md").read_text(encoding="utf-8")
    for must in ("points{what, how_much, why, scope}", "why(왜 중요)", "4~6문장", "단신은 2문장", "쉬운 수식어", "key_figures[{value, label, why}]"):
        assert must in steps, must


def test_insight_prompt_and_doc_definition():
    steps = (ROOT / "prompts" / "internal-steps.md").read_text(encoding="utf-8")
    doc = (ROOT / "docs" / "MTC-AX-Unified-Design-v4.7.md").read_text(encoding="utf-8")
    assert "MTC AX Insight" in steps and "새로운 시각" in steps and "발전 방향" in steps and "STEP s6_insight_review START" in steps
    assert "MTC AX Insight(v4.7)" in doc and "중언부언 지양" in doc and "MTC가 볼 것" not in steps


def test_tooltip_mode_wraps_only_the_term_and_inline_mode_unchanged():
    from internal.render import to_html
    segs = [("우리 ", None), ("RCA", "근본 원인 분석"), ("를 본다", None)]
    assert to_html(segs) == '우리 RCA<span style="color:#7a8597;font-size:12.5px;">(근본 원인 분석)</span>를 본다'
    assert to_html(segs, "tooltip") == ('우리 <span title="근본 원인 분석" style="border-bottom:1px dotted #8a94a6;cursor:help;">RCA</span>를 본다')
    assert render.load_themes()["B6"]["gloss_mode"] == render.load_themes()["S4"]["gloss_mode"] == "tooltip"
    assert "gloss_mode" not in render.load_themes()["B4"]                # 이전 시안은 괄호 풀이 그대로
    t = build("S4")["text"]
    assert "서브팹(클린룸 아래층의 배관·전력·가스 설비 공간)" in t           # 텍스트본·마우스 없는 환경 대비


# S6 레이아웃: 경쟁사 레이더 · 숫자 섹션 맨 앞의 가장 놀라운 숫자 -----------------------------------------

def _radar_draft():
    d = bare()
    core = [a for a in d["articles"] if a["slot"] == "core"]
    core[0].update(area="defect", stage="deployed", company="삼성 표시 이름")       # 표시 이름을 바꿔도
    core[1].update(area="maintenance", stage="scaled")
    return d, core


def test_s6_radar_no_quiet_list_when_rows_exist():
    """2026-12-03: 칩메이커 소식이 있는 주에는 소식 없는 경쟁사를 나열하지 않는다(0건 주에만 한 줄 문구)."""
    d, core = _radar_draft()
    c = ctx("S6")
    c["events"] = [{"event_id": core[0]["event_id"], "competitor": "SK hynix", "subject": "x", "primary_topic": "T1_CHIPMAKER", "ledger": None},
                   {"event_id": core[1]["event_id"], "competitor": "", "subject": "GlobalFoundries", "primary_topic": "T4_PHYSICAL_AI", "ledger": None}]
    c["competitors"] = ["SK hynix", "TSMC"]
    out = render.build_all(d, c)
    h, t = out["html_preview"], out["text"]
    assert "경쟁사 레이더" in h and "삼성 표시 이름" in h and "팹 지도" not in h
    assert "제조 AI 소식 없음" not in h and "제조 AI 소식 없음" not in t and "TSMC" not in t.split("[경쟁사 레이더]")[1].split("\n\n")[0]
    assert render.RADAR_EMPTY_TEXT not in h
    assert "GlobalFoundries" not in t.split("[경쟁사 레이더]")[1].split("\n\n")[0]   # 칩메이커가 아닌 사건은 레이더에 없다


def test_s6_punch_heads_numbers_section_and_is_not_repeated():
    d = bare()
    out = build("S6", d)
    h, t = out["html_preview"], out["text"]
    big = d["punch"]["big"]
    assert h.index("숫자로 보는 이번 주") < h.index(d["punch"]["label"])
    sec = t.split("[숫자로 보는 이번 주]")[1].split("[이번 주 핵심]")[0]
    assert sec.lstrip().startswith(d["punch"]["label"]) and sec.count(f"- {big} ") == 0
    assert "[이번 주 가장 놀라운 숫자]" not in t
    assert "경쟁사 레이더" in h and render.RADAR_EMPTY_TEXT not in h                    # 섹션은 싣되 '소식 없음' 행은 없다(2026-12-07)


def test_radar_columns_base_set_plus_this_weeks_new_area():
    d, core = _radar_draft()
    core[1].update(area="환경·안전")                      # 기본 열에 없는 새 영역(글 그대로)
    c = ctx("S6")
    c["events"] = [{"event_id": core[0]["event_id"], "competitor": "SK hynix", "subject": "x", "primary_topic": "T1_CHIPMAKER", "ledger": None},
                   {"event_id": core[1]["event_id"], "competitor": "TSMC", "subject": "y", "primary_topic": "T1_CHIPMAKER", "ledger": None}]
    h = render.build_all(d, c)["html_preview"]
    radar = h[h.index("경쟁사 레이더"):h.index("숫자로 보는 이번 주")]
    heads = ["공정 최적화", "검사·계측", "결함·수율", "팹 물류", "설비 보전·", "테스트·", "환경·안전", "팹 전체"]
    pos = [radar.index(x) for x in heads]
    assert pos == sorted(pos)                                  # 기본 열 순서 그대로, 새 영역은 팹 전체 바로 앞
    core[1].update(area="maintenance")
    h2 = render.build_all(d, c)["html_preview"]
    assert "환경·안전" not in h2 and "설비 보전·" in h2       # 새 영역이 없는 주에는 기본 열만


def test_radar_rows_only_this_weeks_companies_and_columns_fixed_seven():
    """본문 레이더 행은 당사와 그 주에 소식이 있는 경쟁사만, 열은 기본 7개 고정(소식이 없는 열도 빈 칸으로). 이력이 없으면 '전체 보기'도 없다."""
    d, core = _radar_draft()
    c = ctx("S6")
    c["events"] = [{"event_id": core[0]["event_id"], "competitor": "SK hynix", "subject": "x", "primary_topic": "T1_CHIPMAKER", "ledger": None}]
    core[1].pop("area"), core[1].pop("stage")                  # 경쟁사 기사 1건만, 영역도 하나(결함·수율)만
    c["competitors"] = ["SK hynix", "TSMC", "Micron"]
    h = render.build_all(d, c)["html_preview"]
    radar = h[h.index("경쟁사 레이더"):h.index("숫자로 보는 이번 주")]
    table = radar[radar.index("회사</td>"):]
    assert "삼성 표시 이름" in table and "TSMC" not in table and "Micron" not in table   # 소식 없는 경쟁사는 행이 아니다
    for head in ("공정 최적화", "검사·계측", "결함·수율", "팹 물류", "설비 보전·", "테스트·", "팹 전체"):
        assert head in table, head                              # 소식이 한 영역뿐이어도 기본 7열은 모두 싣는다
    assert "전체 보기" not in h and 'name="radar-all"' not in h  # 이번 주 소식 없는 경쟁사 이력이 없으면 별첨도 없다


def test_sample_draft_shows_radar_own_company_first():
    """견본 원고에는 레이더 예시 값이 있어 견본 소식지에도 경쟁사 레이더 섹션이 나온다(형식 확인용)."""
    c = ctx("S6")
    c["competitors"] = ["SK hynix", "TSMC", "GlobalFoundries"]
    out = render.build_all(sample(), c)
    h, t = out["html_preview"], out["text"]
    radar = h[h.index("경쟁사 레이더"):h.index("숫자로 보는 이번 주")]
    for co in ("삼성전자", "GlobalFoundries", "메모리 경쟁사 K", "파운드리 경쟁사 T", "칩메이커 C"):
        assert co in radar, co
    assert "장비사 A" not in radar                                    # 칩메이커가 아닌 기사는 행이 아니다
    assert "제조 AI 소식 없음" not in radar


def test_radar_own_company_row_first_shaded_and_joint_split():
    """당사(9.8, 2026-12-03): 삼성 기사는 '당사(삼성전자)'로 맨 첫 행에 고정하고 옅은 회색 음영. 공동 주체는 회사마다 한 행."""
    d, core = _radar_draft()
    c = ctx("S6")
    c["own_company"] = {"name": "Samsung Electronics", "display": "당사(삼성전자)", "aliases": ["삼성전자", "삼성"]}
    c["own_row_shade"] = "#efefef"
    core[0].update(company="SK하이닉스", chipmaker=True)
    core[1].update(company="삼성전자·TSMC", chipmaker=True)
    h, t = (lambda o: (o["html_preview"], o["text"]))(render.build_all(d, c))
    radar = h[h.index("경쟁사 레이더"):h.index("숫자로 보는 이번 주")]
    table = radar[radar.index("회사</td>"):]
    assert table.index("당사(삼성전자)") < table.index("SK하이닉스") < table.index("TSMC")
    row = table[table.rindex("<tr>", 0, table.index("당사(삼성전자)")):table.index("</tr>", table.index("당사(삼성전자)"))]
    assert "background:#efefef" in row and "background:#efefef" not in table[table.index("SK하이닉스"):]
    sec = t.split("[경쟁사 레이더]")[1]
    assert sec.index("당사(삼성전자)") < sec.index("SK하이닉스")
    c["own_row_shade"] = ""
    h2 = render.build_all(d, c)["html_preview"]
    assert "#efefef" not in h2 and "당사(삼성전자)" in h2          # 음영은 설정으로 뺄 수 있다
    assert render.own_display("Samsung", c["own_company"]) is None and render.own_display("삼성", c["own_company"]) == "당사(삼성전자)"


def test_radar_empty_week_keeps_section_header_and_one_line_without_listing_companies():
    """2026-12-03 확정: 칩메이커 소식이 0건인 주도 레이더 섹션(제목·머리줄 7열·범례)을 싣고, 행 자리에 한 줄만 적는다.
    경쟁사 이름은 나열하지 않는다."""
    c = ctx("S6")
    c["competitors"] = ["SK hynix", "TSMC", "Micron"]
    out = render.build_all(bare(), c)
    h, t = out["html_preview"], out["text"]
    radar = h[h.index("경쟁사 레이더"):h.index("숫자로 보는 이번 주")]
    assert render.RADAR_EMPTY_TEXT == "이번 주 소식지 내에 경쟁사 칩메이커의 제조 AX관련 소식 없음"
    assert render.RADAR_EMPTY_TEXT not in radar                                    # '소식 없음' 행 삭제(2026-12-07)
    for head in ("공정 최적화", "검사·계측", "결함·수율", "팹 물류", "설비 보전·", "테스트·", "팹 전체"):
        assert head in radar, head
    assert "제조 AI 소식 없음" not in radar and "SK hynix" not in radar and "TSMC" not in radar
    sec = t.split("[경쟁사 레이더]")[1].split("[")[0]
    assert render.RADAR_EMPTY_TEXT in sec and "SK hynix" not in sec
    b3 = render.build_all(bare(), ctx("B3"))
    assert "경쟁사 레이더" not in b3["html_preview"] and "[경쟁사 레이더]" not in b3["text"]     # 레이더를 쓰지 않는 테마는 그대로


def test_writing_prompts_end_with_humanizer_review_and_examples_follow_it():
    from internal.prompts import load_steps
    steps = load_steps()
    for st in ("s6_article", "s6_more", "s6_header", "s6_summary"):
        body = steps[st]
        assert "[마지막 검토: AI 글투 걷어내기(humanizer)]" in body, st
        assert body.index("마지막 검토") < body.rindex("JSON 객체로 반환하라"), st   # 반환 지시 바로 앞
    for st in ("s2_fit", "s6_glossary", "s6_image_caption"):            # 판정·풀이·캡션 단계에는 넣지 않는다
        assert "마지막 검토" not in steps.get(st, ""), st
    art = steps["s6_article"]
    examples = [ln for ln in art.splitlines() if "예:" in ln and "마지막 검토" not in ln]
    assert not any("뜻이다." in ln for ln in examples)                   # 예시가 맺음말 버릇을 가르치지 않는다
    assert "결함 검출 → 유형 분류" not in art


def _cum_ctx(history):
    d, core = _radar_draft()
    c = ctx("S6")
    c["own_company"] = {"name": "Samsung Electronics", "display": "당사(삼성전자)", "aliases": ["삼성전자", "삼성"]}
    c["own_row_shade"] = "#efefef"
    c["events"] = [{"event_id": core[0]["event_id"], "competitor": "SK hynix", "subject": "x", "primary_topic": "T1_CHIPMAKER",
                    "ledger": {"verdict": "SAME_WITH_CHANGE", "key": "EVT-2026W45-03"}},
                   {"event_id": core[1]["event_id"], "competitor": "", "subject": "삼성전자", "primary_topic": "T1_CHIPMAKER", "ledger": None}]
    core[0].update(company="SK하이닉스", area="logistics", stage="deployed", chipmaker=True)
    core[1].update(company="삼성전자", area="defect", stage="deployed", chipmaker=True)
    c["radar_history"] = history
    return d, c


HIST = [{"issue_week": "2026-W45", "event_key": "EVT-2026W45-03", "row": "SK hynix", "company": "SK하이닉스", "own": False, "area": "logistics", "stage": "pilot", "num": "02"},
        {"issue_week": "2026-W46", "event_key": "EVT-2026W46-01", "row": "TSMC", "company": "TSMC", "own": False, "area": "process", "stage": "scaled", "num": "01"},
        {"issue_week": "2026-W47", "event_key": "EVT-2026W47-05", "row": "당사", "company": "당사(삼성전자)", "own": True, "area": "defect", "stage": "pilot", "num": "03"},
        {"issue_week": "2026-W47", "event_key": "EVT-2026W47-05", "row": "당사", "company": "당사(삼성전자)", "own": True, "area": "defect", "stage": "pilot", "num": "03"}]


def test_s6_is_default_and_cumulative_radar_stacks_stage_columns():
    """누적 레이더(9.8, 2026-12-06): S6 기본. 칸마다 단계 기둥(소식 하나 = 사각형 하나), 이번 주 기사는 해당 단계 맨 위 사각형에 붉은 테와
    기사 번호 배지(누르면 기사로). 같은 사건·회사·영역·단계는 한 번만 센다. 범례는 표 위, '지난 N주간 누적'."""
    th = render.load_themes()
    assert CFG["newsletter_theme"] == "S6" and th["S6"]["radar_style"] == "cumulative"
    d, c = _cum_ctx(HIST)
    out = render.build_all(d, c)
    h = out["html_preview"]
    radar = h[h.index('name="radar"'):h.index("숫자로 보는 이번 주")]
    assert "지난 4주간 누적 · 중복 제거한 소식 5건" in radar               # W45~W48, W47 중복 1건은 빼고 이번 주 2건 포함
    assert radar.index("계획") < radar.index("이번 주 소식 (번호") < radar.index("회사</td>")   # 범례는 표 위
    assert radar.index("당사(삼성전자)") < radar.index("SK하이닉스")         # 당사 맨 위
    assert len(re.findall(r'<a href="#art-\d{2}"', radar)) >= 2 and "border:2px solid #e0201b" in radar
    assert "TSMC" not in radar.split("전체 보기")[0].split("경쟁사 합계")[0]   # 이번 주 소식 없는 경쟁사는 본문 행이 아니다
    assert '<a href="#radar-all"' in radar and "전체 보기 ▼" in radar
    full = h[h.index('name="radar-all"'):h.index("이번 호 용어 사전") if "이번 호 용어 사전" in h else len(h)]
    assert "이번 주 소식 없는 경쟁사" not in full and "TSMC" in full and '<a href="#radar"' in full and "opacity" not in full
    assert h.index('name="radar-all"') > h.index("더 볼 거리") if "더 볼 거리" in h else True
    assert "<style" not in out["html_eml"]
    render.verify_static(out["html_eml"])                                 # 문서 안 링크(#radar·#radar-all)만 더해졌다
    assert "지난 4주간 누적" in out["text"]
    ents = out["radar_entries"]
    assert {(e["row"], e["area"], e["stage"], e["event_key"]) for e in ents} == {
        ("SK hynix", "logistics", "deployed", "EVT-2026W45-03"), ("당사", "defect", "deployed", core_id(d, 1))}


def core_id(d, k):
    return [a for a in d["articles"] if a["slot"] == "core"][k]["event_id"]


def test_cumulative_radar_counts_rereport_once_and_is_idempotent(tmp_path):
    """재보도(같은 사건·회사·영역·단계)는 건수를 늘리지 않고 이번 주 표시만 한다. 같은 호를 다시 저장해도 대장이 같다."""
    from internal import radar as rd
    d, c = _cum_ctx(HIST + [{"issue_week": "2026-W46", "event_key": "EVT-2026W45-03", "row": "SK hynix", "company": "SK하이닉스", "own": False,
                              "area": "logistics", "stage": "deployed", "num": "04"}])
    out = render.build_all(d, c)
    assert "중복 제거한 소식 5건" in out["html_preview"]                   # SK 적용(이번 주)은 W46에 이미 센 재보도라 늘지 않는다
    sk = render.radar_cumulate(c["radar_history"], [x for x in render.overview_items(d, {i: f"{n:02d}" for n, i in enumerate(
        [i for i, a in enumerate(d["articles"]) if a["slot"] == "core"], 1)}, {e["event_id"]: e for e in c["events"]}, c["own_company"])],
        "2026-W48")
    row = next(r for r in sk["rows"] if r["row"] == "SK hynix")
    assert row["cells"]["logistics"]["counts"] == [0, 1, 1, 0] and row["cells"]["logistics"]["hits"] == {"deployed": ["01"]}
    p = tmp_path / "radar.jsonl"
    rd.save_history(p, "2026-W48", out["radar_entries"])
    rd.save_history(p, "2026-W48", out["radar_entries"])
    assert len(rd.load_history(p)) == 2
    cum = render.radar_cumulate(rd.load_history(p), [], "2026-W49")
    assert cum["weeks"] == 2 and cum["total"] == 2 and not any(r["now"] for r in cum["rows"])


def test_radar_sample_input_uses_valid_codes_and_doc_has_criteria():
    sample_in = yaml.safe_load((ROOT / "docs" / "samples" / "radar-2026-W48.yaml").read_text(encoding="utf-8"))
    assert sample_in and all(v["stage"] in render.STAGES and v["area"] in render.AREA_NAME for v in sample_in.values())
    doc = (ROOT / "docs" / "MTC-AX-Unified-Design-v4.7.md").read_text(encoding="utf-8")
    for must in ("설계 의도(왜 이렇게 만들었나)", "영역 판정 기준", "단계 판정 기준", "한 기사는 한 칸", "W48 판정 예"):
        assert must in doc, must


def test_s6_briefing_numbers_jump_to_articles_and_source_links_follow_setting():
    d = sample()
    rep = {a["event_id"]: a["evidence_ids"][0].split("/")[0] for a in d["articles"]}
    c = ctx("S6")
    c["doc_urls"] = {doc: f"https://example.org/{doc}" for doc in rep.values()}
    c["source_links"] = True
    out = render.build_all(d, c)
    h, t = out["html_preview"], out["text"]
    n = len([a for a in d["articles"] if a["slot"] in ("core", "brief")])
    for k in range(1, n + 1):                                                 # 브리핑 번호마다 같은 번호의 기사 자리가 있다
        assert f'href="#art-{k:02d}"' in h and f'id="art-{k:02d}"' in h and f'name="art-{k:02d}"' in h
    assert h.count('class="src"') >= n                                       # 출처 문구 자체가 원문 링크(2026-12-07)
    assert any(l.startswith("  원문 · https://example.org/") for l in t.splitlines())
    c["source_links"] = False                                                 # 끄면 원문 링크가 없다(기사 이동 링크는 남는다)
    h2 = render.build_all(d, c)["html_preview"]
    assert 'class="src"' not in h2 and "https://example.org" not in h2 and 'href="#art-01"' in h2
    with pytest.raises(ValueError):                                          # 허용한 모양 밖의 링크는 여전히 막는다
        render.verify_static('<a href="https://evil.example">x</a>', allow_source_links=True)
    with pytest.raises(ValueError):
        render.verify_static('<a href="https://example.org" class="src">x</a>', allow_source_links=False)


def test_s6_masthead_brief_chip_and_return_to_briefing():
    d = sample()
    h = build("S6", d)["html_preview"]
    render.verify_static(h)
    # 머리띠: 이름(끝 두 단어 강조) · 두 줄 부제 · 오른쪽 주차와 발행 주기 / 노란 띠: 발행 팀 · 기간(끝 날짜는 월-일)
    assert '글로벌 FAB 제조 AX <span style="color:#ffd60a;">Weekly News</span>' in h
    assert "반도체 제조 분야 글로벌 AX 기술 동향 및<br>주요 산업 이슈 공유를 통한 AX Insight 제공" in h
    assert "매주 화요일 07시 발행" in h and "메모리 제조기술센터 · MTC AX/PI팀 발행" in h and "2026-11-15 ~ 11-21" in h
    assert "ISSUE" not in h and "브리핑 3" not in h
    assert render.period_compact("2026-12-27 ~ 2027-01-02") == "2026-12-27 ~ 2027-01-02"     # 해가 바뀌면 연도를 남긴다
    # 기사마다 출처 아래 RETURN → 브리핑 맨 위
    n = len([a for a in d["articles"] if a["slot"] in ("core", "brief")])
    assert 'id="briefing"' in h and '<a name="top" id="top"></a>' in h and h.count('href="#top"') == n and h.count("&#9650; RETURN") == n
    # 단신도 제목 위에 분야 카드(핵심과 같은 검정 바탕·노랑 글자)
    chip = 'background:#111111;color:#ffd60a;font-size:11.5px;font-weight:900;letter-spacing:0.5px;padding:3px 8px;">'
    assert h.count(chip) == sum(len(render.card_codes(x)) for x in d["articles"])
    assert "· 출처 · " not in h.split(">단신</span>", 1)[1]                       # 단신 출처 줄 앞의 분야 이름은 카드로 옮겼다
    txt = build("S6", d)["text"]
    assert "및 주요 산업 이슈" in txt                                           # 텍스트본은 부제를 한 줄로


def test_newsletter_html_file_name_follows_setting():
    assert CFG["newsletter_file_name"] == render.HTML_NAME_DEFAULT == "[{week}] 글로벌 FAB 제조 AX Weekly News"
    assert render.html_file_name("2026-W48", CFG["newsletter_file_name"]) == "[W48] 글로벌 FAB 제조 AX Weekly News.html"
    assert render.html_file_name("2026-W49", "MTC AX/PI팀 뉴스_{week}") == "MTC AX／PI팀 뉴스_W49.html"   # '/'는 전각으로


def test_s6_sub_topic_cards_beside_primary():
    """보조 분야 카드(9.8, 2026-12-03): sub_topics가 있으면 주 분야 카드 옆에 함께, 고정 순서·중복 제거."""
    d = sample()
    a = d["articles"][0]
    a["sub_topics"] = ["T4_PHYSICAL_AI", "T2_EQUIPMENT"]
    h = build("S6", d)["html_preview"]
    render.verify_static(h)
    chip = 'background:#111111;color:#ffd60a;font-size:11.5px;font-weight:900;letter-spacing:0.5px;padding:3px 8px;">'
    n = len([x for x in d["articles"] if x["slot"] in ("core", "brief")])
    assert h.count(chip) == sum(len(render.card_codes(x)) for x in d["articles"])
    seg = h.split('id="art-01"', 1)[1].split("</table>", 1)[0]
    main = render.B3_NAME[render.LABEL_CODE[a["tags"][0]]]
    assert seg.index(chip + main) < seg.index(chip + "설비사") < seg.index(chip + "Physical AI")


def test_clean_sub_topics_drops_primary_unknown_and_orders():
    assert draftmod.clean_sub_topics(["T4_PHYSICAL_AI", "T1_CHIPMAKER", "T2_EQUIPMENT", "X"], "T1_CHIPMAKER") == ["T2_EQUIPMENT", "T4_PHYSICAL_AI"]
    assert draftmod.clean_sub_topics(None, "T1_CHIPMAKER") == []
    assert "sub_topics" in draftmod.ARTICLE_SCHEMA["properties"] and "sub_topics" in draftmod.CORE_ARTICLE_SCHEMA["properties"]


def test_title_company_first_check():
    """회사 이름 맨 앞(9.6, 2026-12-03): 첫 어절이 주체·경쟁사 이름(줄임·별칭 포함)이어야 한다."""
    f = checks.title_company_issue
    assert f("삼성 DS, 팹 ‘로보틱스팀’ 신설", {"subject": "삼성전자 DS부문"}) is None
    assert f("SK하이닉스·삼성, 팹 로봇 안전표준", {"subject": "삼성전자·SK하이닉스"}) is None
    assert f("‘SK hynix’, 결함 분석 AI", {"subject": "SK하이닉스"}) is None             # 별칭
    assert f("TSMC, 반송 AI", {"subject": "대만 파운드리", "competitor": "TSMC"}) is None
    assert f("AGIBOT 로봇, JCET 칩 테스트 라인서 시운전", {"subject": "AGIBOT·JCET"}) is None
    msg = f("팹 로봇 약 100대→1만대 전망…삼성·SK하이닉스", {"subject": "삼성전자·SK하이닉스"})
    assert msg and "'팹'" in msg


def test_equipment_card_rule():
    """설비사 카드(9.8, 2026-12-03): 주체가 설비사이고 주 분야가 다르면 설비사 카드를 함께 붙인다. 표시명은 '설비사'."""
    cfg = settings_mod.load().config["internal"]
    f = draftmod.equipment_card
    assert f({"subject": "ASML"}, "T4_PHYSICAL_AI", [], cfg) == ["T2_EQUIPMENT"]
    assert f({"subject": "삼성전자·Lam Research"}, "T1_CHIPMAKER", ["T4_PHYSICAL_AI"], cfg) == ["T2_EQUIPMENT", "T4_PHYSICAL_AI"]
    assert f({"subject": "ASML"}, "T2_EQUIPMENT", [], cfg) == []                 # 주 분야가 설비사면 그대로
    assert f({"subject": "AGIBOT·JCET"}, "T4_PHYSICAL_AI", [], cfg) == []          # 설비사 아님
    assert not draftmod.is_equipment_maker("ASMPT", cfg) and draftmod.is_equipment_maker("asm", cfg)
    assert draftmod.TOPIC_LABEL["T2_EQUIPMENT"] == "설비사"
    html = render.topic_cards({"tags": ["Physical AI"], "sub_topics": ["T2_EQUIPMENT"]}, "#ffd400", "#111111")
    assert ">설비사</span>" in html and "장비사" not in html
    assert render.topic_cards({"tags": ["장비사"]}, "#ffd400", "#111111").count(">설비사</span>") == 1   # 예전 원고 표기도 읽는다


def test_title_company_fallback_prefix():
    """회사 이름 맨 앞 폴백(9.6): 재생성 뒤에도 어기면 '기업 이름, 제목'으로 고친다. 기사 글에 나온 한글 표기를 고른다."""
    a = {"title": "팹 로봇 1만 대 시대 온다", "deck": "삼성전자가 로봇 계획을 밝혔다.", "body": ""}
    assert checks.fix_title_company(a, {"subject": "Samsung Electronics"}) == "삼성전자, 팹 로봇 1만 대 시대 온다"
    assert checks.title_company_issue(a["title"], {"subject": "Samsung Electronics"}) is None
    b = {"title": "ASML, 노광 장비 고장 예측", "body": ""}
    assert checks.fix_title_company(b, {"subject": "ASML"}) is None and b["title"] == "ASML, 노광 장비 고장 예측"
    c = {"title": "서브팹 점검 9만 건", "body": "로봇개가 점검했다."}
    assert checks.fix_title_company(c, {"subject": "GlobalFoundries"}) == "GlobalFoundries, 서브팹 점검 9만 건"


def test_publisher_domain_becomes_name():
    """출처 발행처 빈칸 재발 방지(9.8, 2026-12-03): 도메인뿐인 발행처는 이름으로 바꾸고, 그래도 비면 경고한다."""
    f = draftmod.publisher_name
    assert f("arxiv.org") == "arXiv" and f("www.zeiss.com") == "ZEISS" and f("https://export.arxiv.org/") == "arXiv"
    assert f("blog.siemens.com") == "Siemens" and f("kla.com") == "KLA" and f("example.co.kr") == "Example"
    assert f("전자신문") == "전자신문" and f("Applied Materials") == "Applied Materials"
    rec = {"publisher": "arxiv.org", "source_type": "research_lab", "title": "ADClaw", "published_date": "2026-11-26", "language": "en"}
    c = draftmod.format_credit(rec)
    assert c.startswith("arXiv, 「ADClaw」") and not checks.credit_blank_publisher(c)
    assert not checks.credit_blank_publisher("arxiv.org, 「ADClaw」, 2026-11-26 (영문)")     # 렌더 안전망이 이름으로 바꾼다
    assert draftmod.fix_credit_publisher("arxiv.org, 「ADClaw」, 2026-11-26 (영문)") == "arXiv, 「ADClaw」, 2026-11-26 (영문)"
    assert not checks.credit_blank_publisher("머니투데이, 「삼성 로봇」, 2026-11-26")


def test_punch_tile_dedupe_ignores_qualifiers():
    """가장 놀라운 숫자와 같은 값의 타일은 수식어(약·이상·~ 등)가 달라도 한 번만(9.8, 2026-12-03)."""
    assert render.same_number("약 100배", "100배") and render.same_number("50,000", "50000") and render.same_number("1만대 이상", "1만대")
    assert not render.same_number("1만대", "100배") and not render.same_number("", "")


def test_glossary_quality_rules():
    """용어 사전 품질(9.8, 2026-12-03): 동어 반복 풀이는 다시 쓰게 하고, 회사·제품·행사 이름은 싣지 않는다."""
    assert draftmod.gloss_tautology("CT", "자동 검사에 쓰는 CT 분석") and not draftmod.gloss_tautology("CT", "컴퓨터 단층 촬영")
    assert not draftmod.gloss_tautology("PM", "설비 예방정비(PMS 아님)")
    assert "kind" in draftmod.GLOSSARY_SCHEMA["properties"]
    from internal import s7
    cfg = settings_mod.load().config["internal"]
    d = {"articles": [{"event_id": "E1", "company": ""}]}
    words = s7.glossary_name_words(d, {"E1": {"subject": "AGIBOT·JCET", "competitor": ""}}, cfg)
    assert {"AGIBOT", "JCET", "ZEISS", "삼성전자", "SK하이닉스"} <= words

    class J:
        batching = False
        def __init__(self, resp): self.resp = resp
        def source(self, rec, ids): return ""
        def phrase(self, k): return ""
        def ask(self, step, user, schema, validate):
            assert not [e for e in validate(self.resp) if "근거" not in e]
            return self.resp
    rec = {"doc_id": "d1"}
    r = draftmod.gen_glossary(J({"term": "CES", "meaning": "미국 전시회", "kind": "name", "evidence_ids": ["d1/P1"]}), "CES", [(rec, ["d1/P1"])], {"d1": {"doc_id": "d1", "blocks": [{"id": "P1"}]}})
    assert r == {"term": "CES", "meaning": "", "source": "name"}


def test_ranking_md_lists_scores_and_unscored_by_reason():
    """편성 점검표(9.5, 2026-12-03): 점수 순위·지표·결과와 점수 없이 빠진 자료(사유별)."""
    from internal import select as sel
    evs = [{"event_id": "E1", "slot": "core", "subject": "삼성전자", "primary_topic": "T1_CHIPMAKER", "title_draft": "삼성 로봇팀",
            "score": {"total": 73, "tiers": {"mtc_area": 30, "mtc_target": 15, "evidence_level": 8, "specificity": 10, "weekly_change": 10}},
            "note": "", "cap_reasons": [], "flags": []},
           {"event_id": "E2", "slot": "out", "subject": "x", "rep_doc_id": "d2", "title_draft": "", "score": None, "note": "NO_AI_OPS", "flags": []}]
    md = sel.ranking_md(evs, {"d2": {"publisher": "NVIDIA Blog", "title": "GeForce NOW"}}, {"core_min_score": 80, "brief_min_score": 55})
    assert "| 1 | 73 | 30·15·8·10·10 | 핵심 | 칩메이커 | 삼성전자 | 삼성 로봇팀 |" in md
    assert "**NO_AI_OPS** 1건" in md and "NVIDIA Blog · GeForce NOW" in md


def test_cumulative_radar_row_key_uses_competitor_aliases():
    """공동 주체 기사(삼성전자·SK하이닉스)의 SK하이닉스도 경쟁사 목록 이름(SK hynix) 행에 쌓인다(주마다 표기가 달라도 한 행)."""
    comps = [{"name": "SK hynix", "aliases": ["SK하이닉스", "하이닉스"]}]
    assert render.radar_row_key("SK하이닉스", {}, comps, 2) == "SK hynix"
    assert render.radar_row_key("Rapidus", {"competitor": "Rapidus"}, comps, 1) == "Rapidus"
    assert render.radar_row_key("새 회사", {}, comps, 2) == "새 회사"
    d, c = _cum_ctx(HIST)
    c["competitor_list"] = comps
    core = [a for a in d["articles"] if a["slot"] == "core"]
    core[1].update(company="삼성전자·SK하이닉스")
    h = render.build_all(d, c)["html_preview"]
    radar = h[h.index('name="radar"'):h.index("전체 보기 ▼")]
    assert radar.count(">SK하이닉스</td>") == 1


def test_s6_layout_rules_pass_and_catch_violations():
    """S6 레이아웃 규칙 점검(9.8, 2026-12-07): 정상 발송본은 통과하고, 규칙을 어긴 HTML은 규칙별로 잡는다."""
    d = sample()
    rep = {a["event_id"]: a["evidence_ids"][0].split("/")[0] for a in d["articles"]}
    c = ctx("S6")
    c["doc_urls"] = {doc: f"https://example.org/{doc}" for doc in rep.values()}
    for m in d.get("more") or []:
        c["doc_urls"].setdefault(m.get("ref") or "", "https://example.org/more")
        for e in m.get("evidence_ids") or []:
            c["doc_urls"].setdefault(e.split("/")[0], "https://example.org/more")
    c["source_links"] = True
    from internal import glossary as _gl
    c["glossary_full"] = _gl.load_full(ROOT / "glossary.yaml")
    c["glossary_full"].update({"RCA": "Root Cause Analysis", "서브팹": "Sub Fab", "가상 계측": "Virtual Metrology"})      # 시험 원고의 용어
    out = render.build_all(d, c)
    assert out["layout"] == [], out["layout"]
    h = out["html_preview"]
    arts = render.order_articles(copy.deepcopy(d))
    codes = [render.LABEL_CODE.get(a["tags"][0]) for a in arts["articles"] if a["slot"] == "core"]
    assert "T1" not in codes or codes[0] == "T1"                                 # 칩메이커 먼저
    assert '<span style="color:#ffd60a;">2026-</span>' in h and "제" + "3호" not in h
    broken = (h.replace('<a name="top" id="top"></a>', "").replace('href="#top"', 'href="#briefing"', 1)
              .replace('<span style="color:#ffd60a;">Weekly News</span>', "Weekly News"))
    rules = {p["rule"] for p in render.layout_check(arts, c, broken)}
    assert {"목차 앵커", "RETURN", "마스트헤드"} <= rules


def test_s6_punch_box_has_article_number_and_topic():
    """가장 놀라운 숫자 상자에도 숫자 타일처럼 '기사 NN · 분류'를 단다(2026-12-07)."""
    d = sample()
    out = render.build_all(d, ctx("S6"))
    h = out["html_preview"]
    sec = h[h.index("숫자로 보는 이번 주"):]
    box = sec[:sec.index(d["punch"]["twist"]) + 400]
    assert re.search(r"기사 \d{2} · ", box)


def test_cumulative_radar_total_matches_shown_rows_and_is_email_safe():
    """합계 줄은 그 표에 보이는 경쟁사 행의 합(본문은 위 행만, 전체 보기는 모두). 기둥·배지·범례 상자는 표 칸(td)이라
    Outlook처럼 span·div 상자를 무시하는 메일에서도 보인다(2026-12-07, W50 발행본 범례가 글씨만 보이던 문제)."""
    import re as _re
    d, c = _cum_ctx(HIST)
    h = render.build_all(d, c)["html_eml"]
    main = h[h.index('name="radar"'):h.index("전체 보기 ▼")]
    full = h[h.index('name="radar-all"'):]
    assert "당사 제외 · 위 경쟁사" in main and "당사 제외 · 전체 경쟁사" in full
    th = render.load_themes()["S6"]
    cum = render.radar_cumulate(HIST, [], "2026-W48")
    tsmc = next(r for r in cum["rows"] if r["row"] == "TSMC")
    only_tsmc = render.radar_table_html(cum, th, [tsmc])
    assert render.radar_bars(tsmc["cells"]["process"]["counts"], small=True) in only_tsmc      # 합계 = 보이는 TSMC 행 그대로
    legend = render.radar_legend_html()
    assert 'display:inline-block' not in legend and legend.count('bgcolor=') >= 5               # 색 상자는 표 칸
    bars = render.radar_bars([1, 2, 0, 1], {"pilot": ["03"]})
    assert "<div" not in bars and "<span" not in bars and bars.count('height="1" bgcolor="#111111"') == 4   # x축은 단계마다 1px 선 4개(이어진 한 줄이 아님, 2026-12-07)
    assert bars.count(f'<td width="{render.RADAR_GAP}" height="1"') == 3               # 단계 사이 틈은 비어 있다
    assert f'width="{render.RADAR_COL}"' in bars and 'href="#art-03"' in bars
    assert render.radar_bars([3, 0, 0, 0], small=True).startswith(render.radar_bars([1, 0, 0, 0])[:150])   # 합계 줄도 같은 폭·정렬


def test_tooltip_shows_full_name_and_meaning_while_body_parenthesis_stays_short():
    """툴팁(title)에는 '원래 이름 · 풀이'가 뜨고, 본문 첫 등장 괄호·텍스트본 풀이는 짧은 뜻 그대로다(2026-12-07)."""
    d = sample()
    for a in d["articles"]:
        if a["slot"] == "core":
            a["body"] = a["body"] + " AMHS 연계도 있다."
            break
    c = ctx("S6")
    c["glossary_full"] = {"AMHS": "Automated Material Handling System", "RCA": "Root Cause Analysis", "서브팹": "Sub Fab", "가상 계측": "Virtual Metrology"}
    h = render.build_all(d, c)["html_preview"]
    assert 'title="Automated Material Handling System · ' in h
    assert render.TIPS == {}


def test_cumulative_radar_bars_stay_inside_cells_at_any_window_width(tmp_path):
    """창이 좁아져도 레이더 기둥(가로 축 포함)이 칸 밖으로 나가지 않는다(2026-12-07, 맨 오른쪽 열이 칸을 벗어나던 문제).
    표는 본문 폭을 따라 줄지만 RADAR_TABLE_MIN 밑으로는 줄지 않고, 감싼 상자가 스크롤한다."""
    pw = pytest.importorskip("playwright.sync_api")
    d, c = _cum_ctx(HIST)
    h = render.build_all(d, c)["html_preview"]
    assert f"min-width:{render.RADAR_TABLE_MIN}px" in h and "overflow-x:auto" in h
    assert render.RADAR_CELL_W >= render.RADAR_BARS_W + 4 + 2
    f = tmp_path / "radar.html"
    f.write_text(h, encoding="utf-8")
    js = """()=>{const out=[];document.querySelectorAll('table[width="%d"]').forEach(t=>{const td=t.parentElement; const a=t.getBoundingClientRect(), b=td.getBoundingClientRect();
           out.push(Math.min(a.left-b.left, b.right-a.right))}); return [out.length, Math.min(...out)]}""" % render.RADAR_BARS_W
    try:
        with pw.sync_playwright() as p:
            br = p.chromium.launch()
            for w in (1000, 680, 600, 500, 400):
                pg = br.new_page(viewport={"width": w, "height": 800})
                pg.goto(f.as_uri())
                n, margin = pg.evaluate(js)
                assert n > 0 and margin >= -0.5, (w, n, margin)
            br.close()
    except Exception as e:      # 브라우저가 없는 환경은 건너뛴다
        if "Executable doesn't exist" in str(e) or "playwright" in str(e).lower() and "install" in str(e).lower():
            pytest.skip("chromium 없음")
        raise


def test_radar_article_badges_stay_inside_their_stage_column_for_every_number(tmp_path):
    """기사 번호 배지(01~20)가 자기 단계 기둥 칸 안에 들어간다. 맨 오른쪽(확대) 기둥의 배지가 옆 칸으로 넘어가던 문제(2026-12-07, W50 06번):
    두 자리 배지(약 13px)가 기둥 칸(12px)보다 넓어 오른쪽으로 삐져나왔다. 기둥 칸을 14px로 넓혔다."""
    pw = pytest.importorskip("playwright.sync_api")
    assert render.RADAR_COL >= 14
    rows = "".join(f'<tr><td style="width:{render.RADAR_CELL_W}px;border:1px solid #ccc;padding:3px 2px;">'
                   + render.radar_bars([1, 1, 1, 1], {st: [f"{n:02d}"]}) + "</td></tr>"
                   for n in range(1, 21) for st in ("plan", "scaled"))
    f = tmp_path / "badges.html"
    f.write_text(f'<!doctype html><meta charset="utf-8"><table style="border-collapse:collapse">{rows}</table>', encoding="utf-8")
    js = """()=>[...document.querySelectorAll('a[href^="#art-"]')].map(l=>{const b=l.closest('td').getBoundingClientRect(); const t=l.closest('table[width="%d"]').getBoundingClientRect();
            return Math.min(b.left-t.left, t.right-b.right)})""" % render.RADAR_BARS_W
    try:
        with pw.sync_playwright() as p:
            br = p.chromium.launch()
            pg = br.new_page(viewport={"width": 600, "height": 800})
            pg.goto(f.as_uri())
            margins = pg.evaluate(js)
            br.close()
    except Exception as e:
        if "Executable doesn't exist" in str(e):
            pytest.skip("chromium 없음")
        raise
    assert len(margins) == 40 and min(margins) >= -0.5, min(margins)


def test_s6_without_glossary_section_keeps_tooltips_and_spaces_more_items():
    """S6: '이번 호 용어 사전' 섹션 없음(툴팁은 유지), 더 볼 거리 항목 사이 한 줄 띄움, 칩 이름 '제조 AI 솔루션'(2026-12-07)."""
    d = sample()
    c = ctx("S6")
    c["glossary_full"] = {"AMHS": "Automated Material Handling System", "RCA": "Root Cause Analysis", "서브팹": "Sub Fab", "가상 계측": "Virtual Metrology"}
    out = render.build_all(d, c)
    h, t = out["html_preview"], out["text"]
    assert "이번 호 용어 사전" not in h and "이번 호 용어 사전" not in t
    assert 'title="Automated Material Handling System · ' in h                     # 툴팁은 그대로
    assert render.LABEL_CODE["제조 AI 솔루션"] == "T3" and render.LABEL_CODE["제조 솔루션"] == "T3"     # 이전 원고도 읽는다
    assert render.B3_NAME["T3"] == "제조 AI 솔루션" and "제조 솔루션" not in h and "제조 솔루션" not in t
    gaps = re.findall(r"margin-top:(\d+)px;\">■", h)
    n_groups = len(re.findall(r"background:#ffd60a;padding:1px 5px;\">[^<]+</span></div>\s*<div style=\"font-size:14px", h))
    assert gaps and gaps.count(str(render.MORE_GAP)) == len(gaps) - n_groups and gaps[0] == str(render.MORE_FIRST_GAP)
    assert out["layout"] == [] or all(p["rule"] != "더 볼 거리 간격" and p["rule"] != "용어 사전" for p in out["layout"])
    bad = h.replace(f"margin-top:{render.MORE_GAP}px", "margin-top:5px")
    if len(gaps) > n_groups:
        arts = render.order_articles(copy.deepcopy(d))
        assert any(p["rule"] == "더 볼 거리 간격" for p in render.layout_check(arts, c, bad))


def test_radar_fixed_rows_are_always_shown_with_type_colors():
    """누적 레이더 고정 행(9.8, 2026-12-14): 정한 8곳을 그 순서로 항상 모두 보이고 '전체 보기'는 없다.
    회사 이름 칸만 메모리·파운드리 색으로 칠하고, 범례 윗줄에 구분을 둔다. 목록 밖 회사(TSMC 외 이력)는 세지 않는다."""
    fixed = CFG["radar_rows"]
    names = [c["name"] for c in CFG["competitors"]] + ["당사"]
    keys = render.radar_row_keys(fixed)
    assert len(keys) == 8 and not set(keys) - set(names)                                # 오타 없음
    d, c = _cum_ctx(HIST + [dict(HIST[1], event_key="EVT-X", row="UMC", company="UMC", stage="deployed")])
    c["radar_rows"] = fixed
    h = render.build_all(d, c)["html_eml"]
    radar = h[h.index('name="radar"'):h.index("숫자로 보는 이번 주")]
    assert "전체 보기" not in radar and 'name="radar-all"' not in h and "UMC" not in radar
    assert "지난 4주간 누적 · 중복 제거한 소식 5건" in radar                                # UMC 이력은 세지 않는다
    at = [radar.index(f">{x}</td>") for x in ["당사(삼성전자)", "SK하이닉스", "Micron", "Kioxia", "TSMC", "Intel (Foundry)", "GlobalFoundries", "Rapidus"]]
    assert at == sorted(at)
    mem, fnd = render.RADAR_TYPES["memory"][0], render.RADAR_TYPES["foundry"][0]
    assert f'bgcolor="{mem}" style' in radar and f'bgcolor="{fnd}" style' in radar
    assert radar.index("메모리</td>") < radar.index("파운드리</td>") < radar.index("계획</td>") < radar.index("회사</td>")
    assert render.radar_legend_html().count("메모리") == 0                              # 구분이 없으면 윗줄도 없다


def test_layout_check_catches_missing_fixed_radar_rows():
    """고정 행 레이더(2026-12-14)가 구 방식(이번 주 회사만 + 전체 보기)으로 그려지면 레이아웃 점검이 막는다(2026-12-21: 다른 브랜치 코드로 만들어 8행이 빠졌던 일)."""
    fixed = CFG["radar_rows"]
    d, c = _cum_ctx(HIST)
    c["radar_rows"] = fixed
    out = render.build_all(d, c)
    assert not [p for p in out["layout"] if p["rule"] == "레이더 고정 행"], out["layout"]
    h = out["html_preview"]
    assert "레이더 고정 행" in render.LAYOUT_RULES
    c_old = dict(c, radar_rows=None)                                   # 고정 행 없이 그린 구 방식
    old_html = render.build_all(d, c_old)["html_preview"]
    arts = render.order_articles(copy.deepcopy(d))
    rules = {p["rule"] for p in render.layout_check(arts, c, old_html)}
    assert "레이더 고정 행" in rules


def test_chipmaker_card_first_and_own_brief_first():
    """칩메이커 카드는 항상 맨 앞, 단신에서는 당사 칩메이커 기사가 맨 앞(9.8, 2026-12-28)."""
    robot = {"slot": "core", "tags": ["Physical AI"], "sub_topics": ["T1_CHIPMAKER"]}
    assert render.card_codes(robot)[0] == "T1" and len(render.card_codes(robot)) == 2
    own = {"slot": "brief", "tags": ["Physical AI"], "chipmaker": True, "company": "삼성전자"}
    assert render.card_codes(own)[0] == "T1"
    sol = {"slot": "brief", "tags": ["제조 AI 솔루션"]}
    d = render.order_articles({"articles": [sol, own, robot]}, {"name": "Samsung Electronics", "aliases": ["삼성전자"]})
    assert d["articles"] == [robot, own, sol]
