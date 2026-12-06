"""사내 파이프라인 설정과 경로. 설정값은 config.yaml의 internal·thresholds·extraction만 읽는다."""
from dataclasses import dataclass
from pathlib import Path

from collector.settings import ROOT, TOPIC_CODES, load_yaml

TOPICS = TOPIC_CODES


PROFILES = {"external": "config.external.yaml"}     # 실행 프로필 → 덮어쓰기 설정 파일(저장소 루트)
PROFILE_NAMES = ["internal", "external"]           # internal = 사내(덮어쓰기 없음), external = 사외 전체 진행
LOCAL_FILE = ".mtcax-local.yaml"                   # 이 PC의 실행 환경 기억(data_root, 저장소에 올리지 않음)


@dataclass
class Settings:
    config: dict
    data_root: Path        # review/, ledger/, out_internal/, log/ 가 놓이는 곳(기본: 저장소 루트)
    profile: str = None    # None = 사내(기본), "external" = 사외 전체 진행

    @property
    def internal(self):
        return self.config["internal"]

    @property
    def llm_cfg(self):
        return self.config["internal"]["llm"]

    @property
    def lead_min_chars(self):
        return self.config["extraction"]["lead_min_chars"]

    @property
    def intake_min(self):
        return self.config["thresholds"]["intake_min"]

    @property
    def prompts_dir(self):
        return ROOT / "prompts"

    @property
    def review_dir(self):
        return self.data_root / "review"

    @property
    def ledger_path(self):
        return self.data_root / "ledger" / "events.jsonl"

    @property
    def radar_ledger_path(self):
        """누적 경쟁사 레이더 대장(9.8, 2026-12-06): 발송한 호마다 레이더 칸(회사·영역·단계·사건 키)을 쌓는다. S8이 쓴다."""
        return self.data_root / "ledger" / "radar.jsonl"

    @property
    def glossary_path(self):
        """약어·용어 풀이 파일. 실제 운영에서는 저장소 루트의 glossary.yaml이고, data_root가 다르면 처음 쓸 때 저장소 것을 복사해 쓴다."""
        return self.data_root / "glossary.yaml"

    def ensure_glossary(self):
        import shutil
        if not self.glossary_path.exists():
            self.glossary_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / "glossary.yaml", self.glossary_path)
        return self.glossary_path

    @property
    def pilot_csv(self):
        return self.data_root / "log" / "pilot.csv"

    @property
    def edit_log_path(self):
        """편성 수정 이력(호를 넘어 쌓인다, 설계서 9.5·11장). 나중에 편성 규칙을 더 자동화할 근거로 쓴다.
        internal.edit_log_dir가 있으면 그 폴더(상대 경로는 data_root 기준, 예: 개인 기록 저장소 ../axpi-editor-log/edits)에 둔다."""
        d = self.internal.get("edit_log_dir")
        return (self.data_root / d if d else self.data_root / "log") / "selection-edits.jsonl"

    def out_dir(self, week):
        return self.data_root / "out_internal" / week

    def review_path(self, week, suffix):
        return self.review_dir / f"{week}-{suffix}"

    def state_path(self, week):
        return self.review_path(week, "state.json")

    def selection_path(self, week):
        return self.review_path(week, "selection.csv")

    def draft_path(self, week):
        return self.review_path(week, "draft.yaml")

    def review_log_path(self, week):
        return self.review_path(week, "review-log.jsonl")


def deep_merge(base, over):
    """over의 값으로 base를 덮어쓴 새 dict(중첩 dict는 키마다 합친다)."""
    out = dict(base)
    for k, v in (over or {}).items():
        out[k] = deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load(data_root=None, config_path=None, profile=None):
    """profile: None(사내 기본) 또는 PROFILES의 이름. 프로필 파일은 config.yaml 위에 덮어쓴다(설계서 9.12)."""
    cfg = load_yaml(config_path or ROOT / "config.yaml")
    if profile == "internal":
        profile = None
    if profile:
        if profile not in PROFILES:
            raise ValueError(f"알 수 없는 프로필: {profile} (가능: {', '.join(PROFILES)})")
        over = load_yaml(ROOT / PROFILES[profile])
        over.pop("profile", None)
        cfg = deep_merge(cfg, over)
    return Settings(cfg, Path(data_root) if data_root else ROOT, profile)
