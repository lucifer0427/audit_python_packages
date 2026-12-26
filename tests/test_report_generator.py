from unittest.mock import MagicMock, patch

from app.models.schemas import AuditReport, AuditResult
from app.services.report_generator import generate_report


def test_generate_report(tmp_path):
    with patch("app.services.report_generator.settings") as mock_settings:
        mock_settings.REPORTS_DIR = tmp_path
        with patch("app.services.report_generator.HTML") as mock_html:
            report = AuditReport(
                report_date="2023-10-27 12:00:00",
                source_file="req.txt",
                total_packages=1,
                vuln_count=0,
                packages=[
                    AuditResult(index=1, name="requests", version="2.31.0", summary_en="HTTP", summary_zh="HTTP")
                ],
                added_packages=["urllib3"],
            )
            md, html, pdf, reqs = generate_report(report, b"requests==2.31.0\nurllib3==2.0.0")

    assert md.exists()
    assert md.name.endswith(".md")
    assert html.exists()
    assert pdf.name.endswith(".pdf")
    assert reqs is not None
    assert reqs.exists()
    assert "urllib3" in md.read_text("utf-8")
    assert "V1.2.0" in md.read_text("utf-8")
    html_text = html.read_text("utf-8")
    assert "<html" in html_text
    assert "<style>" in html_text
    assert "cdnjs.cloudflare.com" not in html_text
    mock_html.assert_called_once()


def test_generate_report_collision(tmp_path):
    with patch("app.services.report_generator.settings") as mock_settings:
        mock_settings.REPORTS_DIR = tmp_path
        with (
            patch("app.services.report_generator.HTML"),
            patch("app.services.report_generator.datetime") as mock_datetime,
        ):
            # Fix timestamp to force collision
            fixed_now = MagicMock()
            fixed_now.strftime.return_value = "20230101_120000"
            mock_datetime.now.return_value = fixed_now

            report = AuditReport(
                report_date="2023-10-27 12:00:00",
                source_file="req.txt",
                total_packages=1,
                vuln_count=0,
                packages=[],
                added_packages=[],
            )

            # Create first report
            md1, _, _, _ = generate_report(report)
            assert md1.name == "20230101_120000_security_audit_report.md"

            # Create second report with same timestamp
            md2, _, _, _ = generate_report(report)
            assert md2.name == "20230101_120000_security_audit_report_1.md"
            assert md1.exists()
            assert md2.exists()


def test_generate_matrix_report(tmp_path):
    from app.models.schemas import VersionDiffRow, VersionMatrixRow

    with patch("app.services.report_generator.settings") as mock_settings:
        mock_settings.REPORTS_DIR = tmp_path
        with patch("app.services.report_generator.HTML"):
            report = AuditReport(
                report_date="2026-12-25 12:00:00",
                source_file="req.txt",
                total_packages=2,
                vuln_count=0,
                python_version="3.11, 3.14",
                python_versions=["3.11", "3.14"],
                platform="win_amd64",
                packages=[
                    AuditResult(
                        index=1,
                        name="requests",
                        version="2.31.0",
                        summary_zh="HTTP",
                        download_url="https://example.com/requests-2.31.0-py3-none-any.whl",
                        download_filename="requests-2.31.0-py3-none-any.whl",
                        compat_status="✅ 完全相容",
                    )
                ],
                version_matrix=[
                    VersionMatrixRow(python_version="3.11", success=True, total_packages=2, vuln_count=0),
                    VersionMatrixRow(python_version="3.14", success=False, error_message="pkg requires <3.14"),
                ],
                version_diffs=[
                    VersionDiffRow(name="tomli", versions={"3.10": "2.0.1", "3.11": "—"}),
                ],
            )
            md, html, _, _ = generate_report(report, b"requests==2.31.0", {"3.11": b"requests==2.31.0"})

    md_text = md.read_text("utf-8")
    assert "跨版本相容性矩陣" in md_text
    assert "跨版本套件差異" in md_text
    assert "pkg requires &lt;3.14" in md_text
    assert "&amp;lt;" not in md_text
    assert "resolved_py311_" in md_text
    assert report.version_matrix[0].resolved_filename is not None
    assert (tmp_path / report.version_matrix[0].resolved_filename).exists()
    assert html.exists()


def test_report_single_escaping(tmp_path):
    with patch("app.services.report_generator.settings") as mock_settings:
        mock_settings.REPORTS_DIR = tmp_path
        with patch("app.services.report_generator.HTML"):
            report = AuditReport(
                report_date="2026-12-26 12:00:00",
                source_file='req & "test".txt',
                total_packages=1,
                vuln_count=0,
                python_version="3.12",
                platform="win_amd64",
                packages=[
                    AuditResult(
                        index=1,
                        name="pkg",
                        version="1.0.0",
                        summary_zh="Line1\nLine2 & <tag>",
                        license_type="MIT & BSD",
                    )
                ],
            )
            md, _, _, _ = generate_report(report)

    md_text = md.read_text("utf-8")
    assert "&amp;amp;" not in md_text
    assert "&amp;lt;" not in md_text
    assert "&amp;quot;" not in md_text
    assert "Line1 Line2 &amp; &lt;tag&gt;" in md_text
    assert "MIT &amp; BSD" in md_text
