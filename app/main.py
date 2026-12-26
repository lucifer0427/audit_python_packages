"""FastAPI 應用入口
本模組負責初始化 FastAPI 應用程式、設定中介軟體 (Middleware)、
管理全域資源 (如 HTTP 客戶端) 以及註冊 API 路由。
"""

import logging
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
import diskcache
import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.config import settings
from app.routers import audit
from app.services.job_manager import JobManager
from app.utils.ratelimit import InMemoryRateLimiter, RateLimitMiddleware

# 設定全域日誌格式，包含時間戳記、日誌層級、模組名稱與訊息
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    應用程式生命週期管理 (Lifespan)
    負責在伺服器啟動前初始化全域資源 (例如 HTTP 客戶端、快取實例)，
    並在伺服器關閉後正確釋放資源，避免記憶體洩漏或連線殘留。
    """
    # --- 啟動階段 (Startup) ---
    # 快取首頁 HTML 內容至全域變數，避免每次使用者訪問根路徑時都重新從磁碟讀取
    global _index_html
    template_path = Path(__file__).parent / "templates" / "upload.html"
    _index_html = template_path.read_text(encoding="utf-8").replace("{{ app_version }}", __version__)

    # 確保報告儲存目錄及其快取子目錄存在，若不存在則遞迴建立 (mkdir -p)
    settings.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    cache_dir = settings.REPORTS_DIR / ".cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    # 初始化共用 diskcache 連線與背景任務管理器（Service 層仍於每次請求實例化）
    osv_cache = await anyio.to_thread.run_sync(lambda: diskcache.Cache(cache_dir / "osv", disk=diskcache.JSONDisk))
    pypi_cache = await anyio.to_thread.run_sync(lambda: diskcache.Cache(cache_dir / "pypi", disk=diskcache.JSONDisk))
    meta_cache = await anyio.to_thread.run_sync(lambda: diskcache.Cache(cache_dir / "meta", disk=diskcache.JSONDisk))
    job_manager = JobManager()
    app.state.osv_cache = osv_cache
    app.state.pypi_cache = pypi_cache
    app.state.meta_cache = meta_cache
    app.state.job_manager = job_manager

    # 建立一個全域共用的 AsyncClient 實例並掛載到 app.state
    # 這樣可以實現連線池 (Connection Pooling)，大幅減少建立 TCP/TLS 連線的開銷
    # 設定統一的超時時間，防止外部 API (如 PyPI, OSV) 響應過慢導致伺服器執行緒被卡死
    client = httpx.AsyncClient(timeout=httpx.Timeout(settings.REQUEST_TIMEOUT))
    app.state.http_client = client

    logger.info("Python Dependency Auditor V%s 已啟動", __version__)
    logger.info("翻譯模式: %s", settings.TRANSLATION_MODE)
    logger.info("報告目錄: %s", settings.REPORTS_DIR)

    try:
        yield  # 伺服器進入運行狀態，在此處等待停止訊號
    finally:
        # --- 關閉階段 (Shutdown) ---
        await job_manager.cancel_all()
        await app.state.http_client.aclose()
        await anyio.to_thread.run_sync(osv_cache.close)
        await anyio.to_thread.run_sync(pypi_cache.close)
        await anyio.to_thread.run_sync(meta_cache.close)
        logger.info("應用程式正在關閉...")


app = FastAPI(
    title="Python Dependency Auditor",
    description="自動化 Python 套件資安稽核工具",
    version=__version__,
    lifespan=lifespan,  # 綁定生命週期管理器
)

# 設定跨來源資源共用 (CORS)
# 預設 allow_origins=["*"] 搭配 allow_credentials=False，避免違反 CORS 規範
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ALLOWED_ORIGINS,
    allow_credentials=settings.CORS_ALLOW_CREDENTIALS,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 速率限制中介軟體 (僅對 POST /api/audit 生效，上限由環境變數控制)
_rate_limiter = InMemoryRateLimiter(
    max_requests=settings.RATE_LIMIT_MAX_REQUESTS,
    window_seconds=settings.RATE_LIMIT_WINDOW_SECONDS,
)
app.add_middleware(
    RateLimitMiddleware,
    limiter=_rate_limiter,
    trust_proxy_headers=settings.TRUST_PROXY_HEADERS,
)

# 配置靜態檔案服務 (CSS, JS)
static_dir = Path(__file__).parent / "static"
static_dir.mkdir(exist_ok=True)
app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

# 註冊稽核相關的 API 路由
app.include_router(audit.router)

# 首頁 HTML 快取 (由 lifespan 初始化)
_index_html: str = ""


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse)
async def index():
    """
    首頁路由 — 回傳啟動時快取的上傳介面 HTML
    """
    return HTMLResponse(content=_index_html)
