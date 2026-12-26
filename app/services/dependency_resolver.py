"""相依性解析服務
本模組提供解析 requirements.txt 並補足所有遞迴相依套件的功能。
"""

import hashlib
import json
import logging
import subprocess
import sys
import tempfile
from pathlib import Path

import diskcache

from app.config import settings
from app.models.schemas import ResolutionResult

logger = logging.getLogger(__name__)

_CACHE_TTL = 3600  # 1 hour TTL for cached resolutions

# pip wheel 平台標籤對應至 uv --python-platform target triple
_UV_PLATFORM_MAP: dict[str, str] = {
    "win_amd64": "x86_64-pc-windows-msvc",
    "win32": "i686-pc-windows-msvc",
    "win_arm64": "aarch64-pc-windows-msvc",
    "manylinux2014_x86_64": "x86_64-unknown-linux-gnu",
    "manylinux_2_17_x86_64": "x86_64-unknown-linux-gnu",
    "linux_x86_64": "x86_64-unknown-linux-gnu",
    "manylinux2014_aarch64": "aarch64-unknown-linux-gnu",
    "manylinux_2_17_aarch64": "aarch64-unknown-linux-gnu",
    "linux_aarch64": "aarch64-unknown-linux-gnu",
    "macosx_11_0_arm64": "aarch64-apple-darwin",
    "macosx_14_0_arm64": "aarch64-apple-darwin",
    "macosx_10_9_x86_64": "x86_64-apple-darwin",
    "macosx_13_0_x86_64": "x86_64-apple-darwin",
}


class _CacheProxy:
    """Proxy that re-creates diskcache.Cache when settings.REPORTS_DIR changes."""

    def __init__(self):
        self._impl: diskcache.Cache | None = None
        self._path: Path | None = None

    def _ensure(self) -> diskcache.Cache:
        path = settings.REPORTS_DIR / ".cache" / "dependency_resolver"
        if self._impl is None or self._path != path:
            self._impl = diskcache.Cache(path, disk=diskcache.JSONDisk)
            self._path = path
        return self._impl

    def __contains__(self, key: str) -> bool:
        return key in self._ensure()

    def __getitem__(self, key: str):
        return self._ensure()[key]

    def set(self, key: str, value, expire: int | None = None) -> None:
        self._ensure().set(key, value, expire=expire)

    def clear(self) -> None:
        self._ensure().clear()


_cache = _CacheProxy()


def _make_cache_key(requirements_content: bytes, python_version: str, platform: str = "") -> str:
    """Generate a deterministic cache key from the inputs."""
    raw = requirements_content.decode("utf-8", errors="replace") + "|" + python_version + "|" + platform
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _map_uv_platform(platform: str) -> str | None:
    if not platform:
        return None
    return _UV_PLATFORM_MAP.get(platform.lower())


def resolve_dependencies_detailed(
    requirements_content: bytes, python_version: str = "", platform: str = ""
) -> ResolutionResult:
    """
    解析 requirements.txt 並補足遞迴相依套件，回傳包含錯誤診斷資訊的結構化結果。
    """
    cache_key = _make_cache_key(requirements_content, python_version, platform)
    if cache_key in _cache:
        cached = _cache[cache_key]
        logger.info("相依性解析命中快取 (key=%s...)", cache_key[:8])
        return ResolutionResult(
            python_version=python_version,
            success=True,
            packages=[(n, v) for n, v in cached[1]],
            resolved_bytes=cached[0].encode("utf-8"),
        )

    with tempfile.TemporaryDirectory() as tmpdir:
        req_file = Path(tmpdir) / "requirements.txt"
        req_file.write_bytes(requirements_content)

        resolved_file = Path(tmpdir) / "resolved.txt"

        cmd = ["uv", "pip", "compile", str(req_file), "-o", str(resolved_file)]
        if python_version:
            cmd.extend(["--python-version", python_version])
        uv_platform = _map_uv_platform(platform)
        if uv_platform:
            cmd.extend(["--python-platform", uv_platform])

        try:
            logger.info("執行相依性解析 (using uv, py=%s, platform=%s)...", python_version, uv_platform or "default")
            subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=120)
        except subprocess.TimeoutExpired:
            msg = "uv 解析超時 (120s)"
            logger.error(msg)
            return ResolutionResult(
                python_version=python_version,
                success=False,
                resolved_bytes=requirements_content,
                error_message=msg,
            )
        except subprocess.CalledProcessError as e:
            stderr = (e.stderr or "").strip()
            msg = stderr[:400] if stderr else f"uv 結束代碼 {e.returncode}"
            logger.error("uv 解析失敗 [py=%s]: %s", python_version, msg)
            return ResolutionResult(
                python_version=python_version,
                success=False,
                resolved_bytes=requirements_content,
                error_message=msg,
            )

        if not resolved_file.exists():
            msg = "uv 未生成解析檔案"
            logger.error(msg)
            return ResolutionResult(
                python_version=python_version,
                success=False,
                resolved_bytes=requirements_content,
                error_message=msg,
            )

        resolved_packages: list[tuple[str, str]] = []
        for line in resolved_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "==" in line:
                name, version = line.split("==", 1)
                if ";" in version:
                    version = version.split(";", 1)[0].strip()
                resolved_packages.append((name.strip(), version.strip()))

        resolved_packages.sort(key=lambda x: x[0].lower())

        if not resolved_packages:
            msg = "uv 未解析出有效套件清單"
            logger.warning("%s，回傳原內容", msg)
            return ResolutionResult(
                python_version=python_version,
                success=False,
                resolved_bytes=requirements_content,
                error_message=msg,
            )

        new_reqs_lines = [f"{name}=={version}" for name, version in resolved_packages]
        new_reqs_content = "\n".join(new_reqs_lines).encode("utf-8")

        logger.info("相依性解析完成 [py=%s]，共解析出 %d 個套件", python_version, len(resolved_packages))
        _cache.set(cache_key, (new_reqs_content.decode("utf-8"), resolved_packages), expire=_CACHE_TTL)
        return ResolutionResult(
            python_version=python_version,
            success=True,
            packages=resolved_packages,
            resolved_bytes=new_reqs_content,
        )


def resolve_dependencies(
    requirements_content: bytes, python_version: str = "", platform: str = ""
) -> tuple[bytes, list[tuple[str, str]]]:
    """
    向下相容介面：回傳 (resolved_bytes, [(name, version), ...])。
    """
    result = resolve_dependencies_detailed(requirements_content, python_version, platform)
    return result.resolved_bytes or requirements_content, result.packages


def get_offline_download_urls(
    requirements_content: bytes, python_version: str = "", platform: str = "win_amd64"
) -> dict[str, str]:
    """
    利用 pip --report 功能獲取指定平台與版本的精準下載連結

    支援 free-threading (t 字尾) ABI 拆解。

    Returns:
        dict: {package_name: download_url, ...}
    """
    cache_key = _make_cache_key(requirements_content, python_version, platform) + "_urls"
    if cache_key in _cache:
        cached = _cache[cache_key]
        logger.info("下載 URL 查詢命中快取 (key=%s...)", cache_key[:8])
        return cached

    with tempfile.TemporaryDirectory() as tmpdir:
        req_file = Path(tmpdir) / "requirements.txt"
        req_file.write_bytes(requirements_content)

        report_file = Path(tmpdir) / "report.json"

        def _build_cmd(only_binary: bool) -> list[str]:
            cmd = [
                sys.executable,
                "-m",
                "pip",
                "install",
                "--dry-run",
                "--report",
                str(report_file),
            ]
            if only_binary:
                cmd.extend(["--only-binary", ":all:"])
            cmd.extend(["-r", str(req_file)])

            if platform:
                cmd.extend(["--platform", platform])
            if python_version:
                if python_version.endswith("t"):
                    ver_num = python_version[:-1]
                    parts = ver_num.split(".")
                    cmd.extend(["--python-version", ver_num])
                    if len(parts) >= 2:
                        cmd.extend(["--implementation", "cp", "--abi", f"cp{parts[0]}{parts[1]}t"])
                else:
                    cmd.extend(["--python-version", python_version])
            return cmd

        cmd = _build_cmd(only_binary=True)
        try:
            logger.info("執行 pip report 以獲取下載連結 (platform=%s, py=%s)...", platform, python_version)
            subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=120)
        except subprocess.TimeoutExpired:
            logger.error("pip report 執行超時 (120s)")
            return {}
        except subprocess.CalledProcessError as e:
            logger.warning("pip report (--only-binary :all:) 失敗，改以允許 sdist 重試: %s", (e.stderr or "")[:300])
            fallback_cmd = _build_cmd(only_binary=False)
            try:
                subprocess.run(fallback_cmd, capture_output=True, text=True, check=True, timeout=120)
            except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as fallback_err:
                logger.error("pip report fallback 仍失敗: %s", fallback_err)
                return {}

        if not report_file.exists():
            logger.error("pip 未生成 report.json")
            return {}

        try:
            with open(report_file, encoding="utf-8") as f:
                report_data = json.load(f)

            download_urls = {}
            for install in report_data.get("install", []):
                name = install.get("metadata", {}).get("name")
                url = install.get("download_info", {}).get("url")
                if name and url:
                    download_urls[name.lower()] = url

            _cache.set(cache_key, download_urls, expire=_CACHE_TTL)
            return download_urls
        except (OSError, json.JSONDecodeError) as e:
            logger.error("解析 report.json 失敗: %s", e)
            return {}


def clear_cache():
    """Clear the dependency resolver cache."""
    _cache.clear()
    logger.info("相依性解析快取已清除")
