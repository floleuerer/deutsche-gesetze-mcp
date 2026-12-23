from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuration for the Deutsche Gesetze MCP server and updater."""

    db_path: Path = Path("data/laws.db")

    # Sync / update settings
    toc_url: str = "https://www.gesetze-im-internet.de/gii-toc.xml"
    sync_laws: list[str] | None = None
    sync_on_startup: bool = False
    auto_update_interval_hours: float = 0.0
    max_concurrency: int = 4
    request_timeout_seconds: float = 30.0
    user_agent: str = "deutsche-gesetze-mcp/0.2 (+https://github.com/floleuerer/deutsche-gesetze-mcp)"

    # Server settings
    transport: Literal["streamable-http", "stdio"] = "streamable-http"
    host: str = "0.0.0.0"
    port: int = 8001
    debug: bool = False

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
