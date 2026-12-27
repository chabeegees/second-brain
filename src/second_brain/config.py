"""설정. 환경변수가 먼저고, 없으면 데이터 폴더의 .env, 그것도 없으면 기본값."""

import os
from dataclasses import dataclass, field, fields
from pathlib import Path


@dataclass(frozen=True)
class Limits:
    title: int = 200
    summary: int = 500
    body: int = 50_000
    keywords: int = 5
    keyword: int = 40
    label: int = 40  # 페이지 종류, 연결 이름, 속성 이름
    props: int = 30
    props_bytes: int = 4_000
    links: int = 20
    query: int = 500
    results: int = 20
    pending_proposals: int = 50
    reads_per_minute: int = 60
    writes_per_minute: int = 20
    request_bytes: int = 256_000


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    host: str = "127.0.0.1"
    port: int = 8787
    timezone: str = "Asia/Seoul"
    age_recipient: str = ""
    backup_keep: int = 14
    # 제목, keywords, 요약, 본문
    weights: tuple[float, float, float, float] = (4.0, 3.0, 2.0, 1.0)
    # 그대로 맞은 점수를 1로 볼 때 나머지 방법의 비중
    stem_weight: float = 0.1
    prefix_weight: float = 0.5
    synonym_weight: float = 0.75
    limits: Limits = field(default_factory=Limits)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "brain.db"

    @property
    def backup_dir(self) -> Path:
        return self.data_dir / "backups"


def _read_env_file(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    pairs = (line.split("=", 1) for line in path.read_text("utf8").splitlines()
             if "=" in line and not line.lstrip().startswith("#"))
    return {k.strip(): v.strip().strip("\"'") for k, v in pairs}


def load() -> Settings:
    default = Path.home() / ".local/share/second-brain"
    data_dir = Path(os.environ.get("SB_DATA_DIR") or default).expanduser()
    env = {**_read_env_file(data_dir / ".env"), **os.environ}
    limits = Limits(**{f.name: int(env[key]) for f in fields(Limits)
                       if (key := f"SB_LIMIT_{f.name.upper()}") in env})
    given = {name: cast(env[key]) for name, key, cast in (
        ("host", "SB_HOST", str), ("port", "SB_PORT", int), ("timezone", "SB_TIMEZONE", str),
        ("age_recipient", "SB_AGE_RECIPIENT", str), ("backup_keep", "SB_BACKUP_KEEP", int),
        ("weights", "SB_WEIGHTS", _weights), ("stem_weight", "SB_STEM_WEIGHT", float),
        ("prefix_weight", "SB_PREFIX_WEIGHT", float), ("synonym_weight", "SB_SYNONYM_WEIGHT", float),
    ) if key in env}
    return Settings(data_dir=data_dir, limits=limits, **given)


def _weights(text: str) -> tuple[float, float, float, float]:
    a, b, c, d = (float(x) for x in text.split(","))
    return a, b, c, d
