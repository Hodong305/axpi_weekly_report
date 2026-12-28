"""핵심 기사 대표 이미지 보완(설계서 9.8, 2026-12-28): 한국어판 이미지 바꿔 끼우기와 확인 알림.

모델은 이미지 파일을 보지 않으므로 그림 속 글자가 어느 언어인지 알 수 없다. 자료가 한국어·영어가 아니면 알림을 내고,
사람·에이전트가 그림을 열어 본 뒤 필요하면 글자를 한국어로 옮긴 그림을 work/{주차}/manual/images/에 둔다."""
from .review import article_labels
from .draft import find_candidate, image_candidates

DIR = "images"
EXTS = (".png", ".jpg", ".jpeg")
LANG = {"ja": "일본어", "jp": "일본어", "zh": "중국어", "de": "독일어", "fr": "프랑스어"}
LOCALIZED_NOTE = "한국어로 옮김"


def images_dir(data_root, week):
    return data_root / "work" / week / "manual" / DIR


def localized_name(media_ref):
    """한국어판 파일 이름(확장자 앞): url1_…#M3 → url1_…-M3-ko"""
    return media_ref.replace("#", "-") + "-ko"


def localized_file(data_root, week, media_ref):
    """한국어판 이미지 파일 경로. 없으면 None."""
    for ext in EXTS:
        p = images_dir(data_root, week) / (localized_name(media_ref) + ext)
        if p.is_file():
            return p
    return None


def foreign_language(rec):
    """자료 언어가 한국어·영어가 아니면 그 이름, 알 수 없으면 '언어 미확인', 한국어·영어면 None."""
    code = (rec.get("language") or "").lower().split("-")[0]
    if code in ("ko", "en"):
        return None
    return LANG.get(code, code) if code else "언어 미확인"


def notices(draft, events, records, cfg, data_root, week):
    """이미지 없는 핵심 기사와, 그림 속 글자를 확인해야 할 외국어 자료의 이미지. 발송은 막지 않는다."""
    by_id = {e["event_id"]: e for e in events}
    out = []
    for lab, i in article_labels(draft).items():
        a = draft["articles"][i]
        ev = by_id.get(a["event_id"])
        if a["slot"] != "core" or ev is None:
            continue
        cands = image_candidates(ev, records, cfg)
        img = a.get("image")
        if not img:
            out.append(f"{lab} · 대표 이미지 없음: " + (f"후보 {len(cands)}장을 열어 보고 쓸 것이 있는지 확인하세요(예시 사진은 설명에 '참고용 예시 사진'을 밝힙니다)"
                                                  if cands else "원문에서 받은 후보가 없습니다. 원문 페이지에 사진이 있는지 확인하세요"))
            continue
        cand = find_candidate(cands, img["media_ref"])
        lang = foreign_language(records[cand["doc_id"]]) if cand else None
        if lang and localized_file(data_root, week, img["media_ref"]) is None:
            out.append(f"{lab} · 이미지 언어 확인({lang} 자료): 그림에 한국어·영어가 아닌 글자가 있으면 한국어로 옮긴 그림을 "
                       f"{images_dir(data_root, week).relative_to(data_root)}/{localized_name(img['media_ref'])}.png로 저장하세요. 자동으로 바꿔 싣습니다")
    return out
