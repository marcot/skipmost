"""Configurazione letta dalle variabili d'ambiente."""

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Config:
    data_dir: Path = Path("data")
    google_client_id: str = ""
    google_client_secret: str = ""
    llm_base_url: str = "http://host.docker.internal:11434/v1"
    llm_api_key: str = ""
    llm_model: str = "auto"
    llm_chunk_chars: int = 40000
    summary_lang: str = "it"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "skipmost.db"


def load() -> Config:
    e = os.environ
    return Config(
        data_dir=Path(e.get("DATA_DIR") or "data"),
        google_client_id=e.get("GOOGLE_CLIENT_ID", "").strip(),
        google_client_secret=e.get("GOOGLE_CLIENT_SECRET", "").strip(),
        llm_base_url=(e.get("LLM_BASE_URL") or Config.llm_base_url).strip().rstrip("/"),
        llm_api_key=e.get("LLM_API_KEY", "").strip(),
        llm_model=(e.get("LLM_MODEL") or "auto").strip(),
        llm_chunk_chars=max(4000, int(e.get("LLM_CHUNK_CHARS") or 40000)),
        summary_lang=(e.get("SUMMARY_LANG") or "it").strip(),
    )
