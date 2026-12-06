from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    DATA_DIR: Path = Path(r"C:\lostfound-data")
    PORT: int = 8443
    APK_HTTP_PORT: int = 8880
    LAN_URL: str = ""
    WAN_HOST: str = ""
    PUBLIC_IP: str = ""
    JWT_SECRET: str = "dev-insecure-change-me"
    ACCESS_TTL_MIN: int = 15
    REFRESH_TTL_DAYS: int = 30
    ADMIN_ALLOWED_CIDRS: str = (
        "127.0.0.1/32,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"
    )
    WORKER_TOKEN: str = "dev-worker-token-change-me"
    MAX_FRAME_MB: int = 15
    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-3.5-flash-lite"
    AI_PROVIDER_MODE: str = "auto_ollama_first"
    OLLAMA_BASE_URL: str = "http://127.0.0.1:11434"
    OLLAMA_TEXT_MODEL: str = "gemma4:12b"
    OLLAMA_VISION_MODEL: str = "gemma4:12b"
    OLLAMA_KEEP_ALIVE: str = "60m"
    OLLAMA_TIMEOUT_SEC: int = 45
    COLMAP_BIN: str = ""
    COLMAP_GPU: Literal["auto", "on", "off"] = "auto"
    OPENMVS_DIR: str = ""

    @property
    def db_path(self) -> Path:
        return self.DATA_DIR / "db" / "lostfound.db"

    @property
    def items_dir(self) -> Path:
        return self.DATA_DIR / "items"

    @property
    def certs_dir(self) -> Path:
        return self.DATA_DIR / "certs"

    @property
    def hf_home(self) -> Path:
        return self.DATA_DIR / "models" / "hf"

    @property
    def admin_cidrs(self) -> list[str]:
        return [c.strip() for c in self.ADMIN_ALLOWED_CIDRS.split(",") if c.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
