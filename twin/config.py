"""Configuration loaded from environment variables (and an optional .env)."""

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class Config:
    api_id: int
    api_hash: str
    llm_base_url: str
    llm_api_key: str
    llm_model: str
    tz: ZoneInfo
    data_dir: Path
    session: str = ""
    database_url: str = ""
    llm_fallback_model: str = ""


def read_env_file(path: Path) -> None:
    """Put KEY=VALUE lines into os.environ; real env vars take precedence."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def load() -> Config:
    """Build the config, exiting with a readable message if something is missing."""
    read_env_file(Path(".env"))
    required = ("TG_API_ID", "TG_API_HASH", "LLM_BASE_URL", "LLM_MODEL")
    missing = [k for k in required if not os.environ.get(k)]
    if missing:
        raise SystemExit(f".env mein ye values missing hain: {', '.join(missing)}")
    if "DYNO" in os.environ:  # Heroku's disk is wiped on every restart
        lost = [k for k in ("TG_SESSION",) if not os.environ.get(k)]
        if not (os.environ.get("MONGODB_URI") or os.environ.get("DATABASE_URL")):
            lost.append("MONGODB_URI")
        if lost:
            raise SystemExit(f"Heroku config vars missing hain: {', '.join(lost)}")
    return Config(
        api_id=int(os.environ["TG_API_ID"]),
        api_hash=os.environ["TG_API_HASH"],
        llm_base_url=os.environ["LLM_BASE_URL"].rstrip("/"),
        llm_api_key=os.environ.get("LLM_API_KEY", ""),
        llm_model=os.environ["LLM_MODEL"],
        tz=ZoneInfo(os.environ.get("TIMEZONE", "Asia/Kolkata")),
        data_dir=Path(os.environ.get("DATA_DIR", "data")),
        session=os.environ.get("TG_SESSION", ""),
        database_url=os.environ.get("MONGODB_URI") or os.environ.get("DATABASE_URL", ""),
        llm_fallback_model=os.environ.get("LLM_FALLBACK_MODEL", ""),
    )
