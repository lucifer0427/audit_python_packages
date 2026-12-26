"""Pydantic 資料模型定義"""

from typing import TypedDict

from pydantic import BaseModel


class PyPIPackageData(TypedDict):
    """PyPI API 查詢結果的結構化型別"""

    version: str
    summary: str
    license: str
    source_repo: str | None
    download_url: str
    download_filename: str


class PackageInfo(BaseModel):
    """解析自 requirements.txt 的套件資訊"""

    name: str
    version: str | None = None
    version_spec: str | None = None  # 原始版本規格 (==, >=, ~= 等)


class VulnerabilityInfo(BaseModel):
    """漏洞資訊"""

    vuln_id: str
    summary: str
    severity: str | None = None
    snyk_url: str | None = None


class ResolutionResult(BaseModel):
    """單一 Python 版本的依賴解析結果（保留失敗診斷資訊）"""

    python_version: str = ""
    success: bool
    packages: list[tuple[str, str]] = []
    resolved_bytes: bytes | None = None
    error_message: str | None = None
    missing_wheels: list[str] = []


class VersionMatrixRow(BaseModel):
    """跨版本相容性矩陣的單一版本摘要列"""

    python_version: str
    success: bool
    total_packages: int = 0
    vuln_count: int = 0
    missing_wheels: list[str] = []
    error_message: str | None = None
    resolved_filename: str | None = None


class VersionDiffRow(BaseModel):
    """跨版本套件差異列（僅包含版本號不同或非全版本皆有的套件）"""

    name: str
    versions: dict[str, str]


class AuditResult(BaseModel):
    """單一套件的稽核結果"""

    index: int
    name: str
    version: str
    summary_en: str = ""  # 英文功能摘要 (原始)
    summary_zh: str = ""  # 中文功能摘要
    license_type: str = "N/A"  # 授權類型
    source_repo: str | None = None  # 原始碼倉庫
    vulnerabilities: list[VulnerabilityInfo] = []
    snyk_url: str = ""  # Snyk 稽核頁面
    snyk_status: str = "Pass"  # "Pass" / "X個漏洞"
    download_url: str = ""  # 離線下載連結
    download_filename: str = ""  # 下載檔案名稱
    compat_status: str = ""  # 三態相容標記


class AuditReport(BaseModel):
    """完整稽核報告"""

    report_date: str
    source_file: str
    total_packages: int
    vuln_count: int
    python_version: str = ""  # 使用者選擇的 Python 版本
    python_versions: list[str] = []  # 多版本矩陣清單
    platform: str = "win_amd64"  # 目標平台
    packages: list[AuditResult]
    resolved_requirements_file: str | None = None
    added_packages: list[str] = []
    removed_packages: list[str] = []
    version_matrix: list[VersionMatrixRow] = []
    version_diffs: list[VersionDiffRow] = []
