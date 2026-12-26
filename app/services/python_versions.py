"""Python 版本清單查詢與驗證服務

支援從 endoflife.date API 動態同步最新與未 EOL 的 Python 版本，
並具備 diskcache 7 天快取與離線設定檔 Fallback 機制。
"""

import logging
import re
from datetime import date

import anyio
import diskcache
import httpx

from app.config import settings

logger = logging.getLogger(__name__)

PYTHON_VERSION_RE = re.compile(r"^3\.\d{1,2}t?$")


def validate_python_version(version: str) -> bool:
    """驗證 Python 版本字串格式（支援如 3.12、3.13t、3.15、3.16t）。"""
    return bool(PYTHON_VERSION_RE.match(version.strip()))


def parse_python_versions(python_version: str = "", python_versions: str = "") -> list[str]:
    """解析單選或多選 Python 版本欄位並驗證格式，保留順序並去除重複。"""
    raw_items: list[str] = []
    if python_versions and python_versions.strip():
        raw_items.extend(part.strip() for part in python_versions.split(",") if part.strip())
    elif python_version and python_version.strip():
        raw_items.extend(part.strip() for part in python_version.split(",") if part.strip())

    seen: set[str] = set()
    parsed: list[str] = []
    for item in raw_items:
        if not validate_python_version(item):
            raise ValueError(f"無效的 Python 版本格式：{item}（允許格式例如 3.12、3.13t、3.15）")
        if item not in seen:
            seen.add(item)
            parsed.append(item)
    return parsed


def _version_tuple(version: str) -> tuple[int, int]:
    clean = version.rstrip("t")
    parts = clean.split(".")
    return (int(parts[0]), int(parts[1]))


class PythonVersionService:
    """動態 Python 版本清單服務（DI 注入 httpx.AsyncClient 與可選 cache）。"""

    def __init__(self, client: httpx.AsyncClient, cache: diskcache.Cache | None = None):
        self._client = client
        self._cache = (
            cache
            if cache is not None
            else diskcache.Cache(settings.REPORTS_DIR / ".cache" / "meta", disk=diskcache.JSONDisk)
        )

    def _fallback_versions(self) -> list[dict]:
        items: list[dict] = []
        for idx, ver in enumerate(settings.SUPPORTED_PYTHON_VERSIONS):
            items.append(
                {
                    "version": ver,
                    "label": f"Python {ver[:-1]} (Free-threading)" if ver.endswith("t") else f"Python {ver}",
                    "is_eol": False,
                    "eol": None,
                    "is_latest": idx == 0 or (idx == 1 and settings.SUPPORTED_PYTHON_VERSIONS[0].endswith("t")),
                    "free_threaded": ver.endswith("t"),
                }
            )
        return items

    async def get_available_versions(self) -> dict:
        """取得可用 Python 版本清單（快取優先，失敗時 fallback 到設定檔）。"""
        cache_key = "python_eol_versions"
        cached = await anyio.to_thread.run_sync(lambda: cache_key in self._cache)
        if cached:
            data = await anyio.to_thread.run_sync(lambda: self._cache[cache_key])
            return {"source": "cache", "versions": data}

        try:
            resp = await self._client.get(settings.PYTHON_EOL_API_URL, timeout=10.0)
            resp.raise_for_status()
            cycles = resp.json()
            parsed = self._parse_eol_cycles(cycles)
            if parsed:
                await anyio.to_thread.run_sync(
                    lambda: self._cache.set(cache_key, parsed, expire=settings.PYTHON_EOL_CACHE_TTL)
                )
                return {"source": "endoflife.date", "versions": parsed}
        except Exception as e:
            logger.warning("取得 endoflife.date Python 版本清單失敗，改用離線清單: %s", e)

        return {"source": "fallback", "versions": self._fallback_versions()}

    def _parse_eol_cycles(self, cycles: list[dict]) -> list[dict]:
        """解析 endoflife.date 回傳格式，保留 Python 3.9+ 與 3.13+ free-threading 變體。"""
        today_iso = date.today().isoformat()
        results: list[dict] = []
        valid_cycles: list[tuple[tuple[int, int], str, dict]] = []

        for entry in cycles:
            cycle = str(entry.get("cycle", "")).strip()
            if not re.match(r"^3\.\d{1,2}$", cycle):
                continue
            ver_t = _version_tuple(cycle)
            if ver_t < (3, 9):
                continue
            valid_cycles.append((ver_t, cycle, entry))

        valid_cycles.sort(key=lambda x: x[0], reverse=True)
        latest_cycle = valid_cycles[0][1] if valid_cycles else None

        for ver_t, cycle, entry in valid_cycles:
            eol_raw = entry.get("eol")
            if isinstance(eol_raw, bool):
                is_eol = eol_raw
                eol_str = None
            elif isinstance(eol_raw, str):
                eol_str = eol_raw
                is_eol = eol_raw < today_iso
            else:
                eol_str = None
                is_eol = False

            # 僅納入未 EOL 或最近剛 EOL 的主流版本（保留最多 1 個近期 EOL 供稽核參考）
            if is_eol and ver_t < (3, 10):
                continue

            if ver_t >= (3, 13) and not is_eol:
                ft_ver = f"{cycle}t"
                results.append(
                    {
                        "version": ft_ver,
                        "label": f"Python {cycle} (Free-threading)",
                        "is_eol": False,
                        "eol": eol_str,
                        "is_latest": cycle == latest_cycle,
                        "free_threaded": True,
                    }
                )

            results.append(
                {
                    "version": cycle,
                    "label": f"Python {cycle}",
                    "is_eol": is_eol,
                    "eol": eol_str,
                    "is_latest": cycle == latest_cycle,
                    "free_threaded": False,
                }
            )

        return results
