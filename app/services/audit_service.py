"""稽核業務邏輯服務層
本模組封裝從解析 requirements.txt 到生成最終報告（單版本與多版本矩陣）的完整工作流。
"""

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import anyio

from app.config import settings
from app.models.schemas import (
    AuditReport,
    AuditResult,
    PackageInfo,
    ResolutionResult,
    VersionDiffRow,
    VersionMatrixRow,
)
from app.services import parser, pip_audit_runner, report_generator
from app.services.osv_client import OSVClient
from app.services.pypi_client import PyPIClient
from app.services.translator import TranslatorService
from app.utils.sanitizer import sanitize_for_table

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[int, str], Awaitable[None] | None]


async def _emit_progress(progress_cb: ProgressCallback | None, percent: int, message: str) -> None:
    if progress_cb is None:
        return
    maybe_coro = progress_cb(percent, message)
    if inspect.isawaitable(maybe_coro):
        await maybe_coro


def _infer_compat_status(download_filename: str, download_url: str) -> str:
    """根據離線下載檔名/URL 標示三態相容性。"""
    target = (download_filename or download_url).lower()
    if target.endswith(".whl"):
        return "✅ 完全相容"
    if target.endswith((".tar.gz", ".zip")):
        return "⚠️ 僅原始碼 (sdist)"
    return "⚠️ 無對應 Wheel"


def _version_sort_key(version: str) -> tuple[int, int, int]:
    """排序 Python 版本：高版本優先，同版本時非 free-threaded 穩定版優先。"""
    is_ft = 1 if version.endswith("t") else 0
    parts = version.rstrip("t").split(".")
    major = int(parts[0]) if len(parts) >= 1 and parts[0].isdigit() else 0
    minor = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
    return (major, minor, -is_ft)


def _extract_download_info(pip_url: str | None, info: dict) -> tuple[str, str]:
    """優先採用 pip --report URL 並直接從實際 URL 解析檔名。"""
    if pip_url:
        parsed_name = Path(urlparse(pip_url).path).name
        filename = parsed_name if parsed_name.endswith((".whl", ".tar.gz", ".zip")) else ""
        return pip_url, filename
    return info.get("download_url", ""), info.get("download_filename", "")


class AuditService:
    """稽核服務類別：提供單版本與多 Python 版本矩陣稽核管線。"""

    def __init__(
        self,
        osv_client: OSVClient,
        pypi_client: PyPIClient,
        translator: TranslatorService,
    ):
        self.osv_client = osv_client
        self.pypi_client = pypi_client
        self.translator = translator

    def _parse_input(self, file_content: bytes) -> list[PackageInfo]:
        try:
            original_packages = parser.parse_requirements(file_content)
        except Exception as e:
            logger.error("解析 requirements 失敗: %s", e)
            raise ValueError(f"檔案解析失敗: {e}") from e
        if not original_packages:
            raise ValueError("未解析到任何套件")
        return original_packages

    async def run_audit_flow(
        self,
        file_content: bytes,
        filename: str,
        python_version: str = "",
        platform: str = "",
        force_refresh: bool = False,
        progress_cb: ProgressCallback | None = None,
    ) -> dict:
        """執行完整的單版本稽核流程工作流。"""
        await _emit_progress(progress_cb, 5, "🔍 正在解析 requirements.txt...")
        original_packages = self._parse_input(file_content)

        await _emit_progress(progress_cb, 20, "⚡ 正在補足遞迴相依套件與離線下載連結...")
        resolved_reqs_content, packages, added_packages, offline_urls = await self._resolve_dependencies(
            file_content, python_version, platform, original_packages
        )

        await _emit_progress(progress_cb, 40, f"🌐 正在查詢 {len(packages)} 個套件的 PyPI 資訊...")
        pypi_data = await self._fetch_pypi_metadata(packages, python_version, force_refresh=force_refresh)
        resolved_packages = self._resolve_versions(packages, pypi_data)

        await _emit_progress(progress_cb, 60, "🛡️ 正在執行 OSV 與 pip-audit 雙重漏洞掃描...")
        merged_vulns = await self._scan_vulnerabilities(
            resolved_packages, resolved_reqs_content, file_content, force_refresh=force_refresh
        )

        await _emit_progress(progress_cb, 78, "📝 正在翻譯套件功能摘要...")
        translations = await self._translate_summaries(packages, pypi_data)

        audit_results = self._assemble_results(
            packages, pypi_data, resolved_packages, merged_vulns, offline_urls, translations
        )

        await _emit_progress(progress_cb, 90, "📊 正在產生 Markdown / HTML / PDF 報告...")
        return await self._generate_reports(
            audit_results, filename, python_version, platform, added_packages, resolved_reqs_content
        )

    async def run_matrix_audit_flow(
        self,
        file_content: bytes,
        filename: str,
        python_versions: list[str],
        platform: str = "",
        force_refresh: bool = False,
        progress_cb: ProgressCallback | None = None,
    ) -> dict:
        """執行多 Python 版本矩陣稽核流程（分版本併發解析＋聯集去重掃描）。"""
        if not python_versions:
            raise ValueError("至少需要指定一個 Python 版本")

        await _emit_progress(progress_cb, 5, "🔍 正在解析 requirements.txt...")
        original_packages = self._parse_input(file_content)

        await _emit_progress(progress_cb, 20, f"⚡ 正在併發解析 {len(python_versions)} 個 Python 版本依賴樹...")
        per_version_res, per_version_urls, per_version_pkgs, union_packages = await self._resolve_matrix_versions(
            file_content, python_versions, platform
        )

        await _emit_progress(progress_cb, 45, f"🌐 正在查詢 {len(union_packages)} 組聯集套件的 PyPI 元數據...")
        pypi_by_pair = await self._fetch_matrix_pypi(union_packages, force_refresh=force_refresh)

        await _emit_progress(progress_cb, 65, "🛡️ 正在執行 OSV batch 與 pip-audit 漏洞掃描...")
        osv_by_pair, unique_texts, pip_audit_cache = await self._scan_matrix_vulnerabilities(
            union_packages, per_version_res, force_refresh=force_refresh
        )

        await _emit_progress(progress_cb, 82, "📝 正在翻譯套件功能摘要...")
        translations = await self._translate_union_summaries(union_packages, pypi_by_pair)

        version_matrix, version_diffs, resolved_reqs_by_version, successful_versions = self._build_matrix_summary(
            python_versions,
            per_version_res,
            per_version_urls,
            per_version_pkgs,
            unique_texts,
            osv_by_pair,
            pip_audit_cache,
        )

        # 以最高成功版本（同版號優先非 free-threaded 穩定版）作為主明細表基準
        primary_ver = max(successful_versions, key=_version_sort_key) if successful_versions else None
        audit_results = self._build_matrix_audit_results(
            primary_ver,
            original_packages,
            union_packages,
            per_version_res,
            per_version_urls,
            unique_texts,
            pypi_by_pair,
            osv_by_pair,
            pip_audit_cache,
            translations,
        )

        vuln_count = sum(1 for r in audit_results if r.vulnerabilities)
        original_names = {pkg.name.lower() for pkg in original_packages}
        added_packages = [r.name for r in audit_results if r.name.lower() not in original_names]

        report = AuditReport(
            report_date=datetime.now().isoformat(timespec="seconds"),
            source_file=filename,
            total_packages=len(audit_results),
            vuln_count=vuln_count,
            python_version=", ".join(python_versions),
            python_versions=python_versions,
            platform=platform,
            packages=audit_results,
            added_packages=added_packages,
            version_matrix=version_matrix,
            version_diffs=version_diffs,
        )

        await _emit_progress(progress_cb, 92, "📊 正在產生跨版本矩陣報告與各版本鎖定檔...")
        md_path, html_path, pdf_path, resolved_path = await anyio.to_thread.run_sync(
            report_generator.generate_report,
            report,
            resolved_reqs_by_version.get(primary_ver) if primary_ver else None,
            resolved_reqs_by_version,
        )

        resolved_urls_map = {
            row.python_version: f"/api/reports/{row.resolved_filename}"
            for row in report.version_matrix
            if row.resolved_filename
        }
        logger.info("多版本矩陣稽核完成: %s (versions=%s, primary=%s)", filename, python_versions, primary_ver)

        return {
            "message": "多版本矩陣稽核完成",
            "total_packages": len(audit_results),
            "vuln_packages": vuln_count,
            "python_versions": python_versions,
            "version_matrix": [row.model_dump() for row in report.version_matrix],
            "report_file": md_path.name,
            "download_url": f"/api/reports/{md_path.name}",
            "html_download_url": f"/api/reports/{html_path.name}",
            "pdf_download_url": f"/api/reports/{pdf_path.name}",
            "resolved_requirements_url": f"/api/reports/{resolved_path.name}" if resolved_path else None,
            "resolved_requirements_urls": resolved_urls_map,
        }

    async def _resolve_matrix_versions(
        self, file_content: bytes, python_versions: list[str], platform: str
    ) -> tuple[dict[str, ResolutionResult], dict[str, dict[str, str]], dict[str, dict[str, str]], list[PackageInfo]]:
        from app.services import dependency_resolver

        resolve_sem = asyncio.Semaphore(settings.MATRIX_RESOLVE_CONCURRENCY)

        async def _resolve_one(py_ver: str) -> tuple[str, ResolutionResult, dict[str, str]]:
            async with resolve_sem:
                res = await anyio.to_thread.run_sync(
                    dependency_resolver.resolve_dependencies_detailed, file_content, py_ver, platform
                )
                urls: dict[str, str] = {}
                if res.success and res.resolved_bytes:
                    urls = await anyio.to_thread.run_sync(
                        dependency_resolver.get_offline_download_urls, res.resolved_bytes, py_ver, platform
                    )
                return py_ver, res, urls

        version_outputs = await asyncio.gather(*[_resolve_one(v) for v in python_versions])
        per_version_res: dict[str, ResolutionResult] = {}
        per_version_urls: dict[str, dict[str, str]] = {}
        per_version_pkgs: dict[str, dict[str, str]] = {}
        union_map: dict[tuple[str, str], PackageInfo] = {}

        for py_ver, res, urls in version_outputs:
            per_version_res[py_ver] = res
            per_version_urls[py_ver] = urls
            if res.success and res.packages:
                ver_map: dict[str, str] = {}
                for name, version in res.packages:
                    ver_map[name.lower()] = version
                    union_map.setdefault((name.lower(), version), PackageInfo(name=name, version=version))
                per_version_pkgs[py_ver] = ver_map

        union_packages = sorted(union_map.values(), key=lambda p: (p.name.lower(), p.version or ""))
        return per_version_res, per_version_urls, per_version_pkgs, union_packages

    async def _fetch_matrix_pypi(
        self, union_packages: list[PackageInfo], force_refresh: bool = False
    ) -> dict[tuple[str, str], dict]:
        pypi_sem = asyncio.Semaphore(settings.PYPI_MAX_CONCURRENCY)

        async def _fetch_one(pkg: PackageInfo):
            async with pypi_sem:
                return await self.pypi_client.get_package_info(pkg.name, pkg.version, None, force_refresh=force_refresh)

        results = await asyncio.gather(*[_fetch_one(p) for p in union_packages], return_exceptions=True)
        pypi_by_pair: dict[tuple[str, str], dict] = {}
        for idx, pkg in enumerate(union_packages):
            key = (pkg.name.lower(), pkg.version or "unknown")
            if isinstance(results[idx], Exception):
                logger.error("PyPI 查詢失敗 [%s==%s]: %s", pkg.name, pkg.version, results[idx])
                pypi_by_pair[key] = {}
            else:
                pypi_by_pair[key] = results[idx]
        return pypi_by_pair

    async def _scan_matrix_vulnerabilities(
        self,
        union_packages: list[PackageInfo],
        per_version_res: dict[str, ResolutionResult],
        force_refresh: bool = False,
    ) -> tuple[dict[tuple[str, str], list], dict[str, str], dict[str, dict[str, list]]]:
        osv_batches: list[dict[str, str]] = []
        osv_batch_keys: list[dict[str, tuple[str, str]]] = []
        for pkg in union_packages:
            ver = pkg.version or "unknown"
            placed = False
            for b_dict, b_keys in zip(osv_batches, osv_batch_keys, strict=True):
                if pkg.name.lower() not in b_keys:
                    b_dict[pkg.name] = ver
                    b_keys[pkg.name.lower()] = (pkg.name.lower(), ver)
                    placed = True
                    break
            if not placed:
                osv_batches.append({pkg.name: ver})
                osv_batch_keys.append({pkg.name.lower(): (pkg.name.lower(), ver)})

        osv_sem = asyncio.Semaphore(2)

        async def _run_osv_batch(b_dict: dict[str, str], b_keys: dict[str, tuple[str, str]]) -> dict:
            async with osv_sem:
                try:
                    batch_res = await self.osv_client.query_vulnerabilities_batch(b_dict, force_refresh=force_refresh)
                except Exception as e:
                    logger.error("OSV 批次查詢失敗: %s", e)
                    return {}
                return {b_keys[name.lower()]: vulns for name, vulns in batch_res.items() if name.lower() in b_keys}

        osv_outputs = await asyncio.gather(
            *[_run_osv_batch(bd, bk) for bd, bk in zip(osv_batches, osv_batch_keys, strict=True)]
        )
        osv_by_pair: dict[tuple[str, str], list] = {}
        for part in osv_outputs:
            osv_by_pair.update(part)

        unique_texts = {
            py_ver: res.resolved_bytes.decode("utf-8", errors="replace")
            for py_ver, res in per_version_res.items()
            if res.success and res.resolved_bytes
        }
        pip_sem = asyncio.Semaphore(2)

        async def _run_pip_audit_text(text: str) -> tuple[str, dict[str, list]]:
            async with pip_sem:
                return text, await anyio.to_thread.run_sync(pip_audit_runner.run_pip_audit, text)

        pip_outputs = await asyncio.gather(*[_run_pip_audit_text(t) for t in set(unique_texts.values())])
        pip_audit_cache = dict(pip_outputs)
        return osv_by_pair, unique_texts, pip_audit_cache

    async def _translate_union_summaries(
        self, union_packages: list[PackageInfo], pypi_by_pair: dict[tuple[str, str], dict]
    ) -> dict[str, str]:
        unique_map: dict[str, str] = {}
        for pkg in union_packages:
            info = pypi_by_pair.get((pkg.name.lower(), pkg.version or "unknown"), {})
            unique_map.setdefault(pkg.name, info.get("summary", ""))
        items = [{"name": n, "summary": s} for n, s in unique_map.items()]
        return await self.translator.translate_summaries(items) if items else {}

    def _build_matrix_summary(
        self,
        python_versions: list[str],
        per_version_res: dict[str, ResolutionResult],
        per_version_urls: dict[str, dict[str, str]],
        per_version_pkgs: dict[str, dict[str, str]],
        unique_texts: dict[str, str],
        osv_by_pair: dict[tuple[str, str], list],
        pip_audit_cache: dict[str, dict[str, list]],
    ) -> tuple[list[VersionMatrixRow], list[VersionDiffRow], dict[str, bytes], list[str]]:
        version_matrix: list[VersionMatrixRow] = []
        resolved_reqs_by_version: dict[str, bytes] = {}
        all_pkg_names: dict[str, str] = {}

        for py_ver in python_versions:
            res = per_version_res[py_ver]
            if not res.success:
                version_matrix.append(
                    VersionMatrixRow(
                        python_version=py_ver,
                        success=False,
                        error_message=res.error_message or "解析失敗",
                    )
                )
                continue

            urls = per_version_urls[py_ver]
            pip_res = pip_audit_cache.get(unique_texts.get(py_ver, ""), {})
            vuln_pkg_count = 0
            missing_wheels: list[str] = []

            for name, ver in res.packages:
                all_pkg_names.setdefault(name.lower(), name)
                pair_vulns = self._merge_vulnerabilities(
                    {name: osv_by_pair.get((name.lower(), ver), [])},
                    {name: pip_res.get(name.lower(), [])},
                )
                if pair_vulns.get(name.lower()):
                    vuln_pkg_count += 1
                pip_url = urls.get(name.lower(), "")
                if not pip_url or not urlparse(pip_url).path.lower().endswith(".whl"):
                    missing_wheels.append(name)

            if res.resolved_bytes:
                resolved_reqs_by_version[py_ver] = res.resolved_bytes

            version_matrix.append(
                VersionMatrixRow(
                    python_version=py_ver,
                    success=True,
                    total_packages=len(res.packages),
                    vuln_count=vuln_pkg_count,
                    missing_wheels=missing_wheels,
                )
            )

        successful_versions = [v for v in python_versions if v in per_version_pkgs]
        version_diffs: list[VersionDiffRow] = []
        if len(successful_versions) >= 2:
            for name_lower, display_name in sorted(all_pkg_names.items()):
                ver_by_py = {py_ver: per_version_pkgs[py_ver].get(name_lower, "—") for py_ver in successful_versions}
                if len(set(ver_by_py.values())) > 1:
                    version_diffs.append(VersionDiffRow(name=display_name, versions=ver_by_py))

        return version_matrix, version_diffs, resolved_reqs_by_version, successful_versions

    def _build_matrix_audit_results(
        self,
        primary_ver: str | None,
        original_packages: list[PackageInfo],
        union_packages: list[PackageInfo],
        per_version_res: dict[str, ResolutionResult],
        per_version_urls: dict[str, dict[str, str]],
        unique_texts: dict[str, str],
        pypi_by_pair: dict[tuple[str, str], dict],
        osv_by_pair: dict[tuple[str, str], list],
        pip_audit_cache: dict[str, dict[str, list]],
        translations: dict[str, str],
    ) -> list[AuditResult]:
        primary_urls = per_version_urls.get(primary_ver, {}) if primary_ver else {}
        primary_pip_res = pip_audit_cache.get(unique_texts.get(primary_ver, ""), {}) if primary_ver else {}

        if primary_ver:
            ordered_pairs = list(per_version_res[primary_ver].packages)
            existing = {n.lower() for n, _ in ordered_pairs}
            for pkg in union_packages:
                if pkg.name.lower() not in existing:
                    ordered_pairs.append((pkg.name, pkg.version or "unknown"))
        else:
            ordered_pairs = [(p.name, p.version or "unknown") for p in original_packages]

        audit_results: list[AuditResult] = []
        seen_names: set[str] = set()
        for idx, (name, ver) in enumerate(ordered_pairs, 1):
            if name.lower() in seen_names:
                continue
            seen_names.add(name.lower())
            info = pypi_by_pair.get((name.lower(), ver), {})
            pkg_vulns = self._merge_vulnerabilities(
                {name: osv_by_pair.get((name.lower(), ver), [])},
                {name: primary_pip_res.get(name.lower(), [])},
            ).get(name.lower(), [])
            download_url, download_filename = _extract_download_info(primary_urls.get(name.lower()), info)
            audit_results.append(
                AuditResult(
                    index=idx,
                    name=name,
                    version=ver,
                    summary_en=info.get("summary", ""),
                    summary_zh=sanitize_for_table(translations.get(name, "Python 套件。")),
                    license_type=info.get("license", "N/A"),
                    source_repo=info.get("source_repo"),
                    vulnerabilities=pkg_vulns,
                    snyk_url=f"{settings.SNYK_BASE_URL}/{name}",
                    snyk_status=f"{len(pkg_vulns)} 個漏洞" if pkg_vulns else "Pass",
                    download_url=download_url,
                    download_filename=download_filename,
                    compat_status=_infer_compat_status(download_filename, download_url),
                )
            )
        return audit_results

    async def _resolve_dependencies(
        self, file_content: bytes, python_version: str, platform: str, original_packages: list
    ) -> tuple[bytes | None, list, list, dict]:
        from app.services import dependency_resolver

        resolved_reqs_content, resolved_pkgs_list = await anyio.to_thread.run_sync(
            dependency_resolver.resolve_dependencies, file_content, python_version, platform
        )
        offline_urls = await anyio.to_thread.run_sync(
            dependency_resolver.get_offline_download_urls, resolved_reqs_content, python_version, platform
        )

        original_names = {pkg.name.lower() for pkg in original_packages}
        added_packages = [name for name, _version in resolved_pkgs_list if name.lower() not in original_names]
        if resolved_pkgs_list:
            packages = [PackageInfo(name=n, version=v) for n, v in resolved_pkgs_list]
            logger.info("已將相依套件補足，目前總數: %d, 新增: %d", len(packages), len(added_packages))
        else:
            packages = original_packages
        return resolved_reqs_content, packages, added_packages, offline_urls

    async def _fetch_pypi_metadata(
        self, packages: list, python_version: str, force_refresh: bool = False
    ) -> dict[str, dict]:
        semaphore = asyncio.Semaphore(settings.PYPI_MAX_CONCURRENCY)

        async def _fetch_one(pkg: PackageInfo):
            async with semaphore:
                return await self.pypi_client.get_package_info(
                    pkg.name, pkg.version, python_version or None, force_refresh=force_refresh
                )

        pypi_results = await asyncio.gather(*[_fetch_one(pkg) for pkg in packages], return_exceptions=True)
        pypi_data: dict[str, dict] = {}
        for idx, pkg in enumerate(packages):
            if isinstance(pypi_results[idx], Exception):
                logger.error("PyPI 查詢失敗 [%s]: %s", pkg.name, pypi_results[idx])
                pypi_data[pkg.name] = {}
            else:
                pypi_data[pkg.name] = pypi_results[idx]
        return pypi_data

    async def _scan_vulnerabilities(
        self,
        resolved_packages: dict,
        resolved_reqs_content: bytes | None,
        file_content: bytes,
        force_refresh: bool = False,
    ) -> dict[str, list]:
        try:
            osv_results = await self.osv_client.query_vulnerabilities_batch(
                resolved_packages, force_refresh=force_refresh
            )
        except Exception as e:
            logger.error("OSV 批次查詢失敗: %s", e)
            osv_results = {}

        audit_text = (
            resolved_reqs_content.decode("utf-8", errors="replace")
            if resolved_reqs_content is not None
            else file_content.decode("utf-8", errors="replace")
        )
        pip_audit_results = await anyio.to_thread.run_sync(pip_audit_runner.run_pip_audit, audit_text)
        return self._merge_vulnerabilities(osv_results, pip_audit_results)

    async def _translate_summaries(self, packages: list, pypi_data: dict) -> dict:
        items = [{"name": pkg.name, "summary": pypi_data.get(pkg.name, {}).get("summary", "")} for pkg in packages]
        return await self.translator.translate_summaries(items)

    def _assemble_results(
        self,
        packages: list,
        pypi_data: dict,
        resolved_packages: dict,
        merged_vulns: dict,
        offline_urls: dict,
        translations: dict,
    ) -> list:
        audit_results = []
        for idx, pkg in enumerate(packages, 1):
            info = pypi_data.get(pkg.name, {})
            version = resolved_packages.get(pkg.name, pkg.version or "unknown")
            pkg_vulns = merged_vulns.get(pkg.name.lower(), [])
            download_url, download_filename = _extract_download_info(offline_urls.get(pkg.name.lower()), info)
            audit_results.append(
                AuditResult(
                    index=idx,
                    name=pkg.name,
                    version=version,
                    summary_en=info.get("summary", ""),
                    summary_zh=sanitize_for_table(translations.get(pkg.name, "Python 套件。")),
                    license_type=info.get("license", "N/A"),
                    source_repo=info.get("source_repo"),
                    vulnerabilities=pkg_vulns,
                    snyk_url=f"{settings.SNYK_BASE_URL}/{pkg.name}",
                    snyk_status=f"{len(pkg_vulns)} 個漏洞" if pkg_vulns else "Pass",
                    download_url=download_url,
                    download_filename=download_filename,
                    compat_status=_infer_compat_status(download_filename, download_url),
                )
            )
        return audit_results

    async def _generate_reports(
        self,
        audit_results: list,
        filename: str,
        python_version: str,
        platform: str,
        added_packages: list,
        resolved_reqs_content: bytes | None,
    ) -> dict:
        vuln_count = sum(1 for r in audit_results if r.vulnerabilities)
        report = AuditReport(
            report_date=datetime.now().isoformat(timespec="seconds"),
            source_file=filename,
            total_packages=len(audit_results),
            vuln_count=vuln_count,
            python_version=python_version or "未指定",
            platform=platform,
            packages=audit_results,
            added_packages=added_packages,
        )
        md_path, html_path, pdf_path, resolved_path = await anyio.to_thread.run_sync(
            report_generator.generate_report,
            report,
            resolved_reqs_content if resolved_reqs_content is not None else None,
        )
        logger.info("稽核完成: %s, 發現 %d 個風險套件", filename, vuln_count)
        return {
            "message": "稽核完成",
            "total_packages": len(audit_results),
            "vuln_packages": vuln_count,
            "report_file": md_path.name,
            "download_url": f"/api/reports/{md_path.name}",
            "html_download_url": f"/api/reports/{html_path.name}",
            "pdf_download_url": f"/api/reports/{pdf_path.name}",
            "resolved_requirements_url": f"/api/reports/{resolved_path.name}" if resolved_path else None,
        }

    def _resolve_versions(self, packages: list[PackageInfo], pypi_data: dict[str, dict]) -> dict[str, str]:
        return {
            pkg.name: pkg.version if pkg.version else pypi_data.get(pkg.name, {}).get("version", "unknown")
            for pkg in packages
        }

    def _merge_vulnerabilities(
        self, osv_results: dict[str, list], pip_audit_results: dict[str, list]
    ) -> dict[str, list]:
        merged: dict[str, list] = {name.lower(): list(vulns) for name, vulns in osv_results.items()}
        for name, vulns in pip_audit_results.items():
            key = name.lower()
            if key not in merged:
                merged[key] = list(vulns)
            else:
                existing_ids = {v.vuln_id for v in merged[key]}
                for v in vulns:
                    if v.vuln_id not in existing_ids:
                        merged[key].append(v)
        return merged
