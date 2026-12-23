from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    """Configuration for the Deutsche Gesetze MCP server and updater."""

    db_path: Path = Path("data/laws.db")

    # Sync / update settings
    toc_url: str = "https://www.gesetze-im-internet.de/gii-toc.xml"
    sync_laws: Annotated[list[str] | None, NoDecode] = None
    sync_on_startup: bool = False
    auto_update_interval_hours: float = 0.0
    max_concurrency: int = 4
    request_timeout_seconds: float = 30.0
    user_agent: str = "deutsche-gesetze-mcp/0.2 (+https://github.com/floleuerer/deutsche-gesetze-mcp)"

    # Server settings
    transport: Literal["streamable-http", "stdio"] = "streamable-http"
    host: str = "0.0.0.0"
    port: int = 8001
    mcp_path: str = "/mcp"
    mcp_stateless: bool = True
    debug: bool = False

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @field_validator("sync_laws", mode="before")
    @classmethod
    def _parse_sync_laws(cls, value: Any) -> list[str] | None:
        if value is None or isinstance(value, list):
            return value
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return None
            try:
                parsed = json.loads(text)
                if isinstance(parsed, list):
                    return [str(item).strip() for item in parsed if str(item).strip()]
            except json.JSONDecodeError:
                pass
            # Fallback for unquoted bracket/comma lists (e.g. from python-dotenv quote stripping)
            trimmed = text.strip("[]")
            items = [part.strip().strip('"').strip("'") for part in trimmed.split(",")]
            cleaned = [item for item in items if item]
            return cleaned or None
        return value


settings = Settings()
