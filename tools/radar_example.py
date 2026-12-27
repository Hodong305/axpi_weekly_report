"""누적 경쟁사 레이더 예시(설명용 가상 이력)를 실제 렌더러로 그려 HTML과 PNG로 저장한다(2026-12-07).

  python tools/radar_example.py [--out out_internal/radar-example]

회사·건수·단계는 가정이다(회사별 진척 흐름 SCENARIO + seed 고정이라 매번 같은 그림, 18주 약 130건). 본문 표와 '전체 보기' 별첨을 나란히 그리고, 좁은 창에서도 칸 밖으로 나가는 기둥이 없는지
(기둥 묶음이 칸 안에 있는지) 확인한 뒤 저장한다. PNG는 chromium(playwright)이 있을 때만 만든다."""
import argparse
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from internal import render  # noqa: E402

WEEK = "2027-W12"
COMPANIES = [("당사", "당사(삼성전자)", True), ("SK hynix", "SK하이닉스", False), ("TSMC", "TSMC", False), ("Micron", "Micron", False),
             ("Intel (Foundry)", "Intel Foundry", False), ("GlobalFoundries", "GlobalFoundries", False), ("Rapidus", "Rapidus", False),
             ("UMC", "UMC", False), ("Kioxia", "Kioxia", False), ("CXMT", "CXMT", False), ("SMIC", "SMIC", False)]
THIS_WEEK = [("TSMC", "process", "scaled"), ("당사", "defect", "scaled"), ("SK hynix", "logistics", "scaled"),
             ("Micron", "metrology", "deployed"), ("Intel (Foundry)", "test", "scaled")]
# 회사별·영역별 진척 흐름: 계획(L) → 실증(P) → 적용(D) → 확대(S). 글자 하나가 소식 한 건이다(같은 과제가 단계를 올리며 다시 보도된 것으로 본다).
# 이번 주 칸(THIS_WEEK)의 마지막 단계는 이번 주 기사로 나오므로 이력에서는 뺀다.
SCENARIO = {
    "당사": {"defect": "LPPPDDDS", "process": "LLPPPDD", "logistics": "LPPD", "maintenance": "LLPP", "metrology": "PPD", "fabwide": "LLL", "test": "LP"},
    "SK hynix": {"logistics": "LPPDDS", "defect": "LLPPDD", "process": "LLLPPD", "fabwide": "LLL", "maintenance": "LP"},
    "TSMC": {"process": "PDDDSSS", "fabwide": "DDDS", "metrology": "PPDD", "defect": "PDD", "logistics": "DS"},
    "Micron": {"process": "LLPPD", "metrology": "LPPPD", "defect": "LPP", "maintenance": "L"},
    "Intel (Foundry)": {"defect": "LLLLP", "test": "PDDS", "process": "LLP"},
    "GlobalFoundries": {"maintenance": "PDDSS", "process": "LL", "logistics": "P"},
    "UMC": {"defect": "PDD", "process": "LL"},
    "Rapidus": {"fabwide": "LLLLL", "process": "LP"},
    "Kioxia": {"metrology": "LPP", "test": "LL"},
    "SMIC": {"process": "LL"},
    "CXMT": {"fabwide": "LL", "defect": "L"},
}
CODE = {"L": "plan", "P": "pilot", "D": "deployed", "S": "scaled"}


def history(seed=7):
    """지난 18주(2026-W48 ~ 2027-W11)의 가상 이력. SCENARIO의 소식을 주차에 흩뿌리고, 재보도(같은 사건·같은 단계) 몇 건을 더한다."""
    rnd = random.Random(seed)
    weeks = [f"2026-W{w}" for w in range(48, 53)] + [f"2027-W{w:02d}" for w in range(1, 12)]
    names = {r: (c, own) for r, c, own in COMPANIES}
    now = {(r, a, st) for r, a, st in THIS_WEEK}
    out = []
    for row, areas in SCENARIO.items():
        for area, flow in areas.items():
            for k, ch in enumerate(flow):
                stage = CODE[ch]
                if (row, area, stage) in now and k == len(flow) - 1:
                    continue
                out.append({"issue_week": rnd.choice(weeks), "event_key": f"EX-{row[:3]}-{area}-{k}", "row": row, "company": names[row][0],
                            "own": names[row][1], "area": area, "stage": stage, "num": f"{rnd.randint(1, 9):02d}"})
    for e in rnd.sample(out, 6):                      # 재보도: 같은 사건·같은 단계는 건수에 들어가지 않는다
        out.append({**e, "issue_week": rnd.choice(weeks)})
    return out


def build():
    th = render.load_themes()["S6"]
    names = {r: (c, own) for r, c, own in COMPANIES}
    items = [{"num": f"{i:02d}", "row": row, "company": names[row][0], "own": names[row][1], "chipmaker": True, "area": area, "stage": stage,
              "ekey": f"EX-now-{i}"} for i, (row, area, stage) in enumerate(THIS_WEEK, 1)]
    cum = render.radar_cumulate(history(), items, WEEK)
    weeks = cum["weeks"]
    main, full = render.radar_cumulative(cum, th, "#efefef")
    sub = (f'<div style="font-size:12.5px;color:#777777;margin:4px 0 8px 0;line-height:1.5;">{render.radar_sub_text(cum)}</div>')
    head = lambda t: f'<div style="border-top:6px solid #111111;padding-top:8px;font-size:15px;font-weight:900;">{t}</div>'
    legend = render.radar_legend_html()
    col = lambda title, note, body: (f'<td valign="top" style="padding-right:28px;"><div style="font-size:13px;font-weight:900;margin-bottom:4px;">{title}</div>'
                                      f'<div style="font-size:11.5px;color:#666;margin-bottom:12px;line-height:1.5;">{note}</div>'
                                      f'<div style="width:620px;padding:0 0 10px 0;">{body}</div></td>')
    page = ('<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>경쟁사 레이더 누적 예시</title></head>'
            "<body style=\"margin:0;background:#ffffff;font-family:'Pretendard','Apple SD Gothic Neo','Malgun Gothic','Noto Sans KR',sans-serif;color:#111111;\">"
            '<div style="padding:24px 28px;">'
            f'<div style="font-size:20px;font-weight:900;">경쟁사 레이더 · 누적 예시 ({WEEK} 호, 지난 {weeks}주간 가상 이력)</div>'
            '<div style="font-size:12.5px;color:#b00000;margin:6px 0 18px 0;">※ 설명용 가상 데이터입니다. 실제 소식지 렌더러로 그렸고, 회사·건수·단계는 가정입니다.</div>'
            '<table role="presentation" cellpadding="0" cellspacing="0"><tr>'
            + col("① 이번 주 소식지 본문", "당사 + 이번 주 기사가 있는 경쟁사만. 붉은 테 = 이번 주에 더해진 소식, 번호를 누르면 기사로 이동",
                  head("경쟁사 레이더") + sub + legend + main)
            + col("② 맨 아래 '전체 보기' 별첨", "본문의 '전체 보기 ▼'로 이동. 이번 주 소식이 없는 경쟁사까지 모든 이력, 맨 아래 경쟁사 합계",
                  head("경쟁사 레이더 · 전체 보기") + sub + legend + full)
            + '</tr></table></div></body></html>')
    return page


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "out_internal" / "radar-example"))
    a = ap.parse_args()
    out = Path(a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    page = build()
    html_path = out / "경쟁사레이더-누적예시.html"
    html_path.write_text(page, encoding="utf-8")
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            br = p.chromium.launch()
            pg = br.new_page(viewport={"width": 1400, "height": 900}, device_scale_factor=2)
            pg.goto(html_path.as_uri())
            bad = pg.evaluate("""(w)=>{let m=1e9; document.querySelectorAll('table[width="'+w+'"]').forEach(t=>{const a=t.getBoundingClientRect(), b=t.parentElement.getBoundingClientRect(); m=Math.min(m,a.left-b.left,b.right-a.right)}); return m}""",
                              str(render.RADAR_BARS_W))
            if bad < -0.5:
                raise SystemExit(f"기둥이 칸 밖으로 나갑니다({bad}px)")
            pg.screenshot(path=str(out / "경쟁사레이더-누적예시.png"), full_page=True)
            br.close()
        print("저장:", out / "경쟁사레이더-누적예시.png")
    except ImportError:
        print("playwright가 없어 PNG는 만들지 않았습니다")
    print("저장:", html_path)


if __name__ == "__main__":
    main()
