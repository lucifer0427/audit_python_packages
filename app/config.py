"""應用程式設定模組"""

from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """應用程式設定，從環境變數載入"""

    # === 路徑設定 ===
    BASE_DIR: Path = Path(__file__).resolve().parent.parent
    REPORTS_DIR: Path = Path(__file__).resolve().parent.parent / "reports"

    # === 外部 API ===
    PYPI_BASE_URL: str = "https://pypi.org/pypi"
    OSV_API_URL: str = "https://api.osv.dev/v1/query"
    OSV_BATCH_API_URL: str = "https://api.osv.dev/v1/querybatch"
    OSV_VULN_API_URL: str = "https://api.osv.dev/v1/vulns"
    SNYK_BASE_URL: str = "https://security.snyk.io/package/pip"

    # === 快取與併發設定 ===
    OSV_CACHE_TTL: int = 43200  # 12 小時
    PYPI_CACHE_TTL: int = 86400  # 24 小時
    PYTHON_EOL_CACHE_TTL: int = 604800  # 7 天
    PYPI_MAX_CONCURRENCY: int = 15
    MATRIX_RESOLVE_CONCURRENCY: int = 3

    # === Python 版本設定 ===
    PYTHON_EOL_API_URL: str = "https://endoflife.date/api/python.json"
    SUPPORTED_PYTHON_VERSIONS: list[str] = ["3.14t", "3.14", "3.13t", "3.13", "3.12", "3.11", "3.10"]

    # === 網路與安全設定 ===
    REQUEST_TIMEOUT: int = 30
    MAX_RETRIES: int = 3
    ALLOWED_ORIGINS: list[str] = ["*"]
    CORS_ALLOW_CREDENTIALS: bool = False
    RATE_LIMIT_MAX_REQUESTS: int = 5
    RATE_LIMIT_WINDOW_SECONDS: int = 60
    TRUST_PROXY_HEADERS: bool = False
    ADMIN_API_KEY: str | None = None

    # === LLM 翻譯設定 ===
    TRANSLATION_MODE: Literal["builtin", "openai", "gemini"] = "builtin"
    OPENAI_API_KEY: str | None = None
    OPENAI_MODEL: str = "gpt-4o-mini"
    GEMINI_API_KEY: str | None = None
    GEMINI_MODEL: str = "gemini-2.0-flash"

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8"}


settings = Settings()
