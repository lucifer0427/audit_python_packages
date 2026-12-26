"""稽核 API 路由
本模組定義所有與資安稽核相關的 API 端點，包括執行稽核、
列出報告、下載報告以及清理歷史紀錄。
"""

import asyncio
import json
import logging
import platform as std_platform
import secrets
from datetime import datetime

from fastapi import APIRouter, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

from app.config import settings
from app.services.audit_service import AuditService
from app.services.job_manager import JobManager
from app.services.llm_client import create_llm_client
from app.services.osv_client import OSVClient
from app.services.pypi_client import PyPIClient
from app.services.python_versions import PythonVersionService, parse_python_versions
from app.services.translator import TranslatorService

logger = logging.getLogger(__name__)

# 定義 API 路由前綴為 /api，並將此路由歸類在 "audit" 標籤下
router = APIRouter(prefix="/api", tags=["audit"])


async def _validate_upload_and_params(
    file: UploadFile,
    python_version: str,
    python_versions: str,
    platform_var: str,
) -> tuple[bytes, str, list[str], str]:
    if not file.filename:
        raise HTTPException(status_code=400, detail="未提供檔案")

    try:
        parsed_versions = parse_python_versions(python_version=python_version, python_versions=python_versions)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    max_file_size = 1 * 1024 * 1024  # 1MB
    content = await file.read(max_file_size + 1)
    if len(content) > max_file_size:
        raise HTTPException(status_code=413, detail="檔案過大，上限為 1MB")
    if not content:
        raise HTTPException(status_code=400, detail="檔案內容為空")

    resolved_platform = platform_var or f"manylinux_2_17_{std_platform.machine()}"
    return content, file.filename, parsed_versions, resolved_platform


def _build_audit_service(request: Request) -> AuditService:
    """根據 AGENTS.md，每次請求在 router 層實例化 Service，僅沿用 app.state 的連線/快取。"""
    http_client = request.app.state.http_client
    osv_cache = getattr(request.app.state, "osv_cache", None)
    pypi_cache = getattr(request.app.state, "pypi_cache", None)

    osv_client_inst = OSVClient(http_client, cache=osv_cache)
    pypi_client_inst = PyPIClient(http_client, cache=pypi_cache)
    llm_client_inst = create_llm_client(
        settings.TRANSLATION_MODE,
        api_key=settings.GEMINI_API_KEY if settings.TRANSLATION_MODE == "gemini" else settings.OPENAI_API_KEY,
        model=settings.GEMINI_MODEL if settings.TRANSLATION_MODE == "gemini" else settings.OPENAI_MODEL,
    )
    translator_inst = TranslatorService(llm_client_inst)
    return AuditService(osv_client=osv_client_inst, pypi_client=pypi_client_inst, translator=translator_inst)


def _get_job_manager(request: Request) -> JobManager:
    manager = getattr(request.app.state, "job_manager", None)
    if manager is None:
        manager = JobManager()
        request.app.state.job_manager = manager
    return manager


@router.get("/meta/python-versions")
async def get_python_versions(request: Request):
    """取得可用 Python 版本清單（同步 endoflife.date，離線時自動 fallback）。"""
    http_client = request.app.state.http_client
    meta_cache = getattr(request.app.state, "meta_cache", None)
    service = PythonVersionService(http_client, cache=meta_cache)
    return await service.get_available_versions()


@router.post("/audit")
async def run_audit(
    request: Request,
    file: UploadFile,
    python_version: str = Form(default=""),
    python_versions: str = Form(default=""),
    platform_var: str = Form(default="", alias="platform"),
    force_refresh: bool = Form(default=False),
):
    """
    上傳 requirements.txt 執行同步資安稽核（支援單版本或多版本矩陣，向下相容）。
    """
    content, filename, parsed_versions, resolved_platform = await _validate_upload_and_params(
        file, python_version, python_versions, platform_var
    )

    logger.info(
        "收到同步稽核請求: %s (%d bytes, versions=%s, platform=%s, force_refresh=%s)",
        filename,
        len(content),
        parsed_versions or ["default"],
        resolved_platform,
        force_refresh,
    )

    try:
        audit_service = _build_audit_service(request)
        if len(parsed_versions) >= 2:
            result = await audit_service.run_matrix_audit_flow(
                content, filename, parsed_versions, resolved_platform, force_refresh=force_refresh
            )
        else:
            single_ver = parsed_versions[0] if parsed_versions else ""
            result = await audit_service.run_audit_flow(
                content, filename, single_ver, resolved_platform, force_refresh=force_refresh
            )
        return JSONResponse(content=result)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        logger.exception("稽核過程發生未預期錯誤: %s", e)
        raise HTTPException(status_code=500, detail="伺服器內部錯誤") from e


@router.post("/audit/jobs", status_code=202)
async def create_audit_job(
    request: Request,
    file: UploadFile,
    python_version: str = Form(default=""),
    python_versions: str = Form(default=""),
    platform_var: str = Form(default="", alias="platform"),
    force_refresh: bool = Form(default=False),
):
    """
    建立非同步背景稽核任務，立即回傳 job_id 與 SSE 事件端點 URL。
    """
    content, filename, parsed_versions, resolved_platform = await _validate_upload_and_params(
        file, python_version, python_versions, platform_var
    )
    job_manager = _get_job_manager(request)
    audit_service = _build_audit_service(request)
    job = await job_manager.create_job()

    logger.info(
        "建立背景稽核任務: job_id=%s, file=%s (%d bytes, versions=%s, platform=%s)",
        job.job_id,
        filename,
        len(content),
        parsed_versions or ["default"],
        resolved_platform,
    )

    async def _progress(percent: int, message: str) -> None:
        await job_manager.update_progress(job.job_id, percent, message)

    async def _runner() -> None:
        try:
            await job_manager.update_progress(job.job_id, 2, "🚀 背景稽核任務已啟動...")
            if len(parsed_versions) >= 2:
                result = await audit_service.run_matrix_audit_flow(
                    content,
                    filename,
                    parsed_versions,
                    resolved_platform,
                    force_refresh=force_refresh,
                    progress_cb=_progress,
                )
            else:
                single_ver = parsed_versions[0] if parsed_versions else ""
                result = await audit_service.run_audit_flow(
                    content,
                    filename,
                    single_ver,
                    resolved_platform,
                    force_refresh=force_refresh,
                    progress_cb=_progress,
                )
            await job_manager.complete_job(job.job_id, result)
        except ValueError as e:
            await job_manager.fail_job(job.job_id, str(e))
        except asyncio.CancelledError:
            await job_manager.fail_job(job.job_id, "任務已取消")
            raise
        except Exception as e:
            logger.exception("背景稽核任務失敗 [job_id=%s]: %s", job.job_id, e)
            await job_manager.fail_job(job.job_id, "伺服器內部錯誤")

    task = asyncio.create_task(_runner())
    job_manager.register_task(job.job_id, task)

    return {
        "job_id": job.job_id,
        "status": job.status,
        "status_url": f"/api/audit/jobs/{job.job_id}",
        "events_url": f"/api/audit/jobs/{job.job_id}/events",
    }


@router.get("/audit/jobs/{job_id}")
async def get_audit_job_status(request: Request, job_id: str):
    """查詢背景稽核任務目前狀態（輪詢 fallback 用）。"""
    job_manager = _get_job_manager(request)
    job = job_manager.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="找不到指定的稽核任務")
    return job.snapshot()


@router.get("/audit/jobs/{job_id}/events")
async def stream_audit_job_events(request: Request, job_id: str):
    """透過 Server-Sent Events (SSE) 串流背景稽核任務即時進度。"""
    job_manager = _get_job_manager(request)
    if job_manager.get_job(job_id) is None:
        raise HTTPException(status_code=404, detail="找不到指定的稽核任務")

    async def _event_stream():
        async for event in job_manager.subscribe(job_id):
            if await request.is_disconnected():
                break
            if event is None:
                yield ": keepalive\n\n"
            else:
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/reports")
async def list_reports():
    """
    列出所有已生成的稽核報告
    掃描 reports 目錄下的所有 .md 檔案，並按時間倒序排列。
    """
    reports_dir = settings.REPORTS_DIR
    if not reports_dir.exists():
        return {"reports": []}

    # 取得所有 markdown 報告並進行排序 (排除 resolved_ 前綴的相依性檔案)
    files = sorted([f for f in reports_dir.glob("*.md") if not f.name.startswith("resolved_")], reverse=True)
    return {
        "reports": [
            {
                "filename": f.name,
                "size": f.stat().st_size,
                "created": datetime.fromtimestamp(f.stat().st_mtime).isoformat(timespec="seconds"),
                "download_url": f"/api/reports/{f.name}",
                "html_download_url": f"/api/reports/{f.with_suffix('.html').name}"
                if f.with_suffix(".html").exists()
                else None,
                # 檢查對應的 PDF 檔案是否存在，若存在則提供下載連結
                "pdf_download_url": f"/api/reports/{f.with_suffix('.pdf').name}"
                if f.with_suffix(".pdf").exists()
                else None,
                # 檢查對應的解析後 requirements.txt 是否存在
                "resolved_url": f"/api/reports/resolved_{f.name.replace('.md', '.txt')}"
                if (reports_dir / f"resolved_{f.name.replace('.md', '.txt')}").exists()
                else None,
            }
            for f in files
        ]
    }


@router.get("/reports/{filename}")
async def download_report(filename: str):
    """
    下載指定稽核報告 (Markdown 或 PDF)
    """
    # --- 安全性檢查：先防止路徑穿越攻擊 (Path Traversal) ---
    # 確保請求的檔案路徑確實位於 REPORTS_DIR 之下，防止使用 ../ 存取系統敏感檔案
    filepath = (settings.REPORTS_DIR / filename).resolve()
    if not filepath.is_relative_to(settings.REPORTS_DIR.resolve()):
        raise HTTPException(status_code=403, detail="禁止存取")

    # 檢查檔案是否存在且確實為檔案
    if not filepath.exists() or not filepath.is_file():
        raise HTTPException(status_code=404, detail="報告不存在")

    # 根據副檔名設定適當的 MIME 類型
    media_type = (
        "application/pdf"
        if filename.endswith(".pdf")
        else "text/html"
        if filename.endswith(".html")
        else "text/markdown"
    )

    return FileResponse(
        path=str(filepath),
        filename=filename,
        media_type=media_type,
    )


@router.delete("/reports")
async def clear_reports(x_api_key: str | None = Header(default=None, alias="X-API-Key")):
    """
    清空所有歷史報告 (刪除 .md, .pdf, .html 與 .txt 檔案)

    若環境變數 ADMIN_API_KEY 有設定，必須於 Header 提供相符的 X-API-Key。
    """
    if settings.ADMIN_API_KEY:
        if not x_api_key or not secrets.compare_digest(x_api_key, settings.ADMIN_API_KEY):
            raise HTTPException(status_code=401, detail="需要有效的管理員 API Key (X-API-Key)")
    else:
        logger.warning("ADMIN_API_KEY 未設定，DELETE /api/reports 目前處於未受保護狀態")

    reports_dir = settings.REPORTS_DIR
    if not reports_dir.exists():
        return {"message": "無報告可清空"}

    count = 0
    # 遍歷並刪除符合條件的報告檔案
    for f in reports_dir.glob("*"):
        if f.is_file() and f.suffix in [".md", ".pdf", ".html", ".txt"]:
            f.unlink()
            count += 1

    return {"message": f"已清空 {count} 個檔案"}
