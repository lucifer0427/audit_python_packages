"""OSV (Open Source Vulnerabilities) API 客戶端
負責與 Google OSV 資料庫互動，查詢指定 PyPI 套件版本的已知漏洞資訊。
"""

import asyncio
import logging

import anyio
import diskcache
import httpx

from app.config import settings
from app.models.schemas import VulnerabilityInfo

try:
    from cvss import CVSS2, CVSS3, CVSS4
except ImportError:  # pragma: no cover - optional fallback if cvss isn't installed
    CVSS2 = CVSS3 = CVSS4 = None

logger = logging.getLogger(__name__)


class OSVClient:
    """
    OSV API 客戶端類別
    透過注入的 httpx.AsyncClient 執行非同步漏洞查詢。
    """

    def __init__(self, client: httpx.AsyncClient, cache: diskcache.Cache | None = None):
        self._client = client
        # 若外部 (lifespan) 已提供共用快取則沿用，否則自行建立（相容單元測試與獨立呼叫）
        self._cache = (
            cache
            if cache is not None
            else diskcache.Cache(settings.REPORTS_DIR / ".cache" / "osv", disk=diskcache.JSONDisk)
        )

    async def query_vulnerabilities(
        self, name: str, version: str, force_refresh: bool = False
    ) -> list[VulnerabilityInfo]:
        """
        查詢指定套件版本的已知漏洞

        本方法實作了「快取優先」策略：首先嘗試從磁碟快取讀取結果，若不存在則呼叫外部 OSV API。
        """
        cache_key = (name, version)
        if not force_refresh:
            cached = await anyio.to_thread.run_sync(lambda: cache_key in self._cache)
            if cached:
                raw = await anyio.to_thread.run_sync(lambda: self._cache[cache_key])
                return [VulnerabilityInfo(**v) for v in raw]

        payload = {
            "package": {
                "name": name,
                "ecosystem": "PyPI",
            },
            "version": version,
        }

        try:
            resp = await self._client.post(
                settings.OSV_API_URL,
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()
        except httpx.HTTPError as e:
            logger.error("OSV 查詢失敗 [%s==%s]: %s", name, version, e)
            return []

        results = [self._parse_vuln(vuln, name) for vuln in data.get("vulns", [])]
        logger.info("[%s==%s] 發現 %d 個漏洞", name, version, len(results))

        await anyio.to_thread.run_sync(
            lambda: self._cache.set(cache_key, [v.model_dump() for v in results], expire=settings.OSV_CACHE_TTL)
        )
        return results

    async def query_vulnerabilities_batch(
        self, packages: dict[str, str], force_refresh: bool = False
    ) -> dict[str, list[VulnerabilityInfo]]:
        """
        使用 OSV /v1/querybatch 批次查詢多個套件版本，僅針對命中的漏洞補查完整明細。
        """
        results: dict[str, list[VulnerabilityInfo]] = {}
        to_query: list[tuple[str, str]] = []

        for name, version in packages.items():
            cache_key = (name, version)
            if not force_refresh:
                cached = await anyio.to_thread.run_sync(lambda k=cache_key: k in self._cache)
                if cached:
                    raw = await anyio.to_thread.run_sync(lambda k=cache_key: self._cache[k])
                    if raw:
                        results[name] = [VulnerabilityInfo(**v) for v in raw]
                    continue
            to_query.append((name, version))

        if not to_query:
            return results

        # OSV querybatch 每次請求上限 1000 筆，依 200 筆分批送出
        batch_size = 200
        semaphore = asyncio.Semaphore(10)

        for i in range(0, len(to_query), batch_size):
            chunk = to_query[i : i + batch_size]
            payload = {
                "queries": [
                    {"package": {"name": name, "ecosystem": "PyPI"}, "version": version} for name, version in chunk
                ]
            }
            try:
                resp = await self._client.post(settings.OSV_BATCH_API_URL, json=payload)
                resp.raise_for_status()
                batch_data = resp.json().get("results", [])
            except httpx.HTTPError as e:
                logger.error("OSV querybatch 失敗 (%d 筆)，略過本批: %s", len(chunk), e)
                continue

            for (name, version), entry in zip(chunk, batch_data, strict=False):
                vuln_stubs = entry.get("vulns", [])
                if not vuln_stubs:
                    cache_key = (name, version)
                    await anyio.to_thread.run_sync(
                        lambda k=cache_key: self._cache.set(k, [], expire=settings.OSV_CACHE_TTL)
                    )
                    continue

                async def _fetch_detail(stub: dict, pkg_name: str = name) -> VulnerabilityInfo:
                    vuln_id = stub.get("id", "UNKNOWN")
                    # 若 stub 已含 summary / severity 則直接使用，否則向 /v1/vulns/{id} 補查
                    if stub.get("summary") or stub.get("details"):
                        return self._parse_vuln(stub, pkg_name)
                    async with semaphore:
                        detail = await self._get_vuln_detail(vuln_id, force_refresh=force_refresh)
                    return self._parse_vuln(detail or stub, pkg_name)

                pkg_vulns = await asyncio.gather(*[_fetch_detail(s) for s in vuln_stubs])
                results[name] = list(pkg_vulns)
                cache_key = (name, version)
                dumped = [v.model_dump() for v in pkg_vulns]
                await anyio.to_thread.run_sync(
                    lambda k=cache_key, d=dumped: self._cache.set(k, d, expire=settings.OSV_CACHE_TTL)
                )

        return results

    async def _get_vuln_detail(self, vuln_id: str, force_refresh: bool = False) -> dict | None:
        cache_key = ("vuln_detail", vuln_id)
        if not force_refresh:
            cached = await anyio.to_thread.run_sync(lambda: cache_key in self._cache)
            if cached:
                return await anyio.to_thread.run_sync(lambda: self._cache[cache_key])

        try:
            resp = await self._client.get(f"{settings.OSV_VULN_API_URL}/{vuln_id}")
            resp.raise_for_status()
            data = resp.json()
        except httpx.HTTPError as e:
            logger.warning("OSV 漏洞明細查詢失敗 [%s]: %s", vuln_id, e)
            return None

        await anyio.to_thread.run_sync(lambda: self._cache.set(cache_key, data, expire=settings.OSV_CACHE_TTL))
        return data

    def _parse_vuln(self, vuln: dict, pkg_name: str) -> VulnerabilityInfo:
        vuln_id = vuln.get("id", "UNKNOWN")
        summary = vuln.get("summary", vuln.get("details", "無描述"))
        severity = self._extract_severity(vuln)
        snyk_url = f"{settings.SNYK_BASE_URL}/{pkg_name}"
        return VulnerabilityInfo(
            vuln_id=vuln_id,
            summary=summary[:200] if summary else "無描述",
            severity=severity,
            snyk_url=snyk_url,
        )

    def _extract_severity(self, vuln: dict) -> str:
        """
        從 OSV 漏洞資料中提取嚴重等級
        優先尋找 CVSS 分數，其次尋找 database_specific 標記。
        """
        severity_list = vuln.get("severity", [])
        if severity_list:
            for sev in severity_list:
                score = sev.get("score")
                if score:
                    return self._cvss_to_level(score)

        db_specific = vuln.get("database_specific", {})
        if "severity" in db_specific:
            return db_specific["severity"]

        return "未知"

    def _score_to_label(self, score: float) -> str:
        if score >= 9.0:
            return "嚴重"
        if score >= 7.0:
            return "高"
        if score >= 4.0:
            return "中"
        return "低"

    def _cvss_to_level(self, score_str: str) -> str:
        """
        將 CVSS 向量或分數轉換為易讀的中文等級
        - 9.0+ : 嚴重 (Critical)
        - 7.0-8.9 : 高 (High)
        - 4.0-6.9 : 中 (Medium)
        - 0.0-3.9 : 低 (Low)
        """
        try:
            if "/" in score_str and ":" in score_str:
                if CVSS3 is not None and score_str.startswith("CVSS:3"):
                    score = float(CVSS3(score_str).scores()[0])
                    return f"{self._score_to_label(score)} ({score:.1f})"
                if CVSS4 is not None and score_str.startswith("CVSS:4"):
                    score = float(CVSS4(score_str).scores()[0])
                    return f"{self._score_to_label(score)} ({score:.1f})"
                if CVSS2 is not None and score_str.startswith("AV:"):
                    score = float(CVSS2(score_str).scores()[0])
                    return f"{self._score_to_label(score)} ({score:.1f})"
                return f"CVSS: {score_str[:50]}"

            score = float(score_str)
            return self._score_to_label(score)
        except Exception:
            return score_str[:30] if score_str else "未知"
