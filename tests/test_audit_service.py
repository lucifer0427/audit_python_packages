from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.models.schemas import PackageInfo
from app.services.audit_service import AuditService


@pytest.fixture
def mock_osv_client():
    client = MagicMock()
    client.query_vulnerabilities = AsyncMock(return_value=[])
    client.query_vulnerabilities_batch = AsyncMock(return_value={})
    return client


@pytest.fixture
def mock_pypi_client():
    client = MagicMock()
    client.get_package_info = AsyncMock(
        return_value={
            "version": "1.0.0",
            "summary": "Test summary",
            "license": "MIT",
            "source_repo": "https://github.com/test/test",
            "download_url": "http://test.com/dl",
            "download_filename": "test.whl",
        }
    )
    return client


@pytest.fixture
def mock_translator():
    service = MagicMock()
    service.translate_summaries = AsyncMock(return_value={"test-pkg": "測試摘要"})
    return service


@pytest.fixture
def audit_service(mock_osv_client, mock_pypi_client, mock_translator):
    return AuditService(mock_osv_client, mock_pypi_client, mock_translator)


@pytest.mark.asyncio
async def test_run_audit_flow_success(audit_service, mock_osv_client, mock_pypi_client, mock_translator):
    with (
        patch("app.services.parser.parse_requirements") as mock_parse,
        patch("app.services.dependency_resolver.resolve_dependencies") as mock_resolve,
        patch("app.services.dependency_resolver.get_offline_download_urls") as mock_get_urls,
        patch("app.services.pip_audit_runner.run_pip_audit") as mock_pip_audit,
        patch("app.services.report_generator.generate_report") as mock_gen_report,
    ):
        mock_parse.return_value = [PackageInfo(name="test-pkg", version="1.0.0")]
        mock_resolve.return_value = (b"test-pkg==1.0.0", [("test-pkg", "1.0.0")])
        mock_get_urls.return_value = {"test-pkg": "https://files.pythonhosted.org/pkg/test_pkg-1.0.0-py3-none-any.whl"}
        mock_pip_audit.return_value = {}
        mock_gen_report.return_value = (
            MagicMock(name="md"),
            MagicMock(name="html"),
            MagicMock(name="pdf"),
            MagicMock(name="res"),
        )

        events: list[tuple[int, str]] = []

        async def on_progress(pct: int, msg: str) -> None:
            events.append((pct, msg))

        result = await audit_service.run_audit_flow(
            b"test-pkg==1.0.0", "requirements.txt", force_refresh=True, progress_cb=on_progress
        )

        assert result["message"] == "稽核完成"
        assert result["total_packages"] == 1
        assert "report_file" in result
        assert [p for p, _ in events] == sorted(p for p, _ in events)
        assert events[0][0] == 5
        assert events[-1][0] == 90
        mock_osv_client.query_vulnerabilities_batch.assert_awaited_once_with({"test-pkg": "1.0.0"}, force_refresh=True)
        args, _ = mock_gen_report.call_args
        assert args[0].packages[0].download_filename == "test_pkg-1.0.0-py3-none-any.whl"


@pytest.mark.asyncio
async def test_run_audit_flow_parse_error(audit_service):
    with (
        patch("app.services.parser.parse_requirements", side_effect=Exception("Parse Error")),
        pytest.raises(ValueError, match="檔案解析失敗"),
    ):
        await audit_service.run_audit_flow(b"invalid", "reqs.txt")


@pytest.mark.asyncio
async def test_run_audit_flow_no_packages(audit_service):
    with (
        patch("app.services.parser.parse_requirements", return_value=[]),
        pytest.raises(ValueError, match="未解析到任何套件"),
    ):
        await audit_service.run_audit_flow(b"", "reqs.txt")


@pytest.mark.asyncio
async def test_run_audit_flow_with_vulns(audit_service, mock_osv_client, mock_pypi_client, mock_translator):
    from app.models.schemas import VulnerabilityInfo

    with (
        patch("app.services.parser.parse_requirements") as mock_parse,
        patch("app.services.dependency_resolver.resolve_dependencies") as mock_resolve,
        patch("app.services.dependency_resolver.get_offline_download_urls") as mock_get_urls,
        patch("app.services.pip_audit_runner.run_pip_audit") as mock_pip_audit,
        patch("app.services.report_generator.generate_report") as mock_gen_report,
    ):
        mock_parse.return_value = [PackageInfo(name="test-pkg", version="1.0.0")]
        mock_resolve.return_value = (b"test-pkg==1.0.0", [("test-pkg", "1.0.0")])
        mock_get_urls.return_value = {}

        # Mock OSV batch vuln
        mock_osv_client.query_vulnerabilities_batch.return_value = {
            "test-pkg": [VulnerabilityInfo(vuln_id="OSV-1", summary="OSV Vuln", severity="High", snyk_url="url")]
        }
        # Mock pip-audit vuln
        mock_pip_audit.return_value = {
            "test-pkg": [VulnerabilityInfo(vuln_id="PIP-1", summary="Pip Vuln", severity=None, snyk_url=None)]
        }

        mock_gen_report.return_value = (
            MagicMock(name="md"),
            MagicMock(name="html"),
            MagicMock(name="pdf"),
            MagicMock(name="res"),
        )

        result = await audit_service.run_audit_flow(b"test-pkg==1.0.0", "requirements.txt")

        assert result["vuln_packages"] == 1
        args, _ = mock_gen_report.call_args
        report = args[0]
        assert report.vuln_count == 1
        assert len(report.packages[0].vulnerabilities) == 2


def test_resolve_versions():
    # Need a real AuditService instance but we can call private methods
    service = AuditService(MagicMock(), MagicMock(), MagicMock())
    pkgs = [PackageInfo(name="p1", version="1.0"), PackageInfo(name="p2", version=None)]
    pypi_data = {"p2": {"version": "2.0"}}

    resolved = service._resolve_versions(pkgs, pypi_data)
    assert resolved["p1"] == "1.0"
    assert resolved["p2"] == "2.0"


def test_merge_vulnerabilities():
    service = AuditService(MagicMock(), MagicMock(), MagicMock())
    from app.models.schemas import VulnerabilityInfo

    osv = {"pkg1": [VulnerabilityInfo(vuln_id="V1", summary="S1", severity="H", snyk_url="U1")]}
    pip = {
        "pkg1": [
            VulnerabilityInfo(vuln_id="V1", summary="S1", severity=None, snyk_url=None),  # Duplicate
            VulnerabilityInfo(vuln_id="V2", summary="S2", severity=None, snyk_url=None),  # New
        ],
        "pkg2": [VulnerabilityInfo(vuln_id="V3", summary="S3", severity=None, snyk_url=None)],
    }

    merged = service._merge_vulnerabilities(osv, pip)
    assert len(merged["pkg1"]) == 2
    assert len(merged["pkg2"]) == 1
    assert {v.vuln_id for v in merged["pkg1"]} == {"V1", "V2"}


@pytest.mark.asyncio
async def test_run_matrix_audit_flow(audit_service, mock_osv_client, mock_pypi_client, mock_translator):
    from app.models.schemas import ResolutionResult

    def mock_resolve_detailed(content, py_ver, platform=""):
        if py_ver == "3.10":
            return ResolutionResult(
                python_version="3.10",
                success=True,
                packages=[("requests", "2.31.0"), ("tomli", "2.0.1")],
                resolved_bytes=b"requests==2.31.0\ntomli==2.0.1",
            )
        if py_ver == "3.12":
            return ResolutionResult(
                python_version="3.12",
                success=True,
                packages=[("requests", "2.31.0")],
                resolved_bytes=b"requests==2.31.0",
            )
        return ResolutionResult(
            python_version=py_ver,
            success=False,
            resolved_bytes=content,
            error_message="pkg requires <3.15",
        )

    def mock_urls(content, py_ver, platform=""):
        if py_ver == "3.10":
            return {
                "requests": "https://files.pythonhosted.org/requests-2.31.0-py3-none-any.whl",
                "tomli": "https://files.pythonhosted.org/tomli-2.0.1.tar.gz",
            }
        return {"requests": "https://files.pythonhosted.org/requests-2.31.0-py3-none-any.whl"}

    def fake_gen_report(report, resolved_reqs=None, resolved_reqs_by_version=None):
        for row in report.version_matrix:
            if row.success:
                row.resolved_filename = f"resolved_py{row.python_version.replace('.', '')}_test.txt"
        md_mock = MagicMock()
        md_mock.name = "matrix.md"
        html_mock = MagicMock()
        html_mock.name = "matrix.html"
        pdf_mock = MagicMock()
        pdf_mock.name = "matrix.pdf"
        res_mock = MagicMock()
        res_mock.name = "resolved.txt"
        return md_mock, html_mock, pdf_mock, res_mock

    with (
        patch("app.services.parser.parse_requirements", return_value=[PackageInfo(name="requests", version="2.31.0")]),
        patch("app.services.dependency_resolver.resolve_dependencies_detailed", side_effect=mock_resolve_detailed),
        patch("app.services.dependency_resolver.get_offline_download_urls", side_effect=mock_urls),
        patch("app.services.pip_audit_runner.run_pip_audit", return_value={}),
        patch("app.services.report_generator.generate_report", side_effect=fake_gen_report) as mock_gen,
    ):
        result = await audit_service.run_matrix_audit_flow(
            b"requests==2.31.0", "reqs.txt", ["3.10", "3.12", "3.15"], platform="win_amd64"
        )

    assert result["message"] == "多版本矩陣稽核完成"
    assert len(result["version_matrix"]) == 3
    assert result["version_matrix"][0]["missing_wheels"] == ["tomli"]
    assert result["version_matrix"][2]["success"] is False
    assert "requires <3.15" in result["version_matrix"][2]["error_message"]
    assert "3.10" in result["resolved_requirements_urls"]
    assert "3.12" in result["resolved_requirements_urls"]

    # Union deduplication: requests==2.31.0 + tomli==2.0.1 queried only ONCE each
    assert mock_pypi_client.get_package_info.await_count == 2
    assert mock_osv_client.query_vulnerabilities_batch.await_count == 1
    assert mock_translator.translate_summaries.await_count == 1

    # Diff table includes tomli (missing in 3.12), excludes identical requests
    report = mock_gen.call_args[0][0]
    assert [d.name for d in report.version_diffs] == ["tomli"]
    assert report.version_diffs[0].versions == {"3.10": "2.0.1", "3.12": "—"}
    # Primary version should be the newest stable version (3.12), not the first input (3.10)
    primary_reqs = mock_gen.call_args[0][1]
    assert primary_reqs == b"requests==2.31.0"
