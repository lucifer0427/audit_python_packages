"""Jinja2 Markdown 稽核報告生成模組"""

import logging
from datetime import datetime
from pathlib import Path

import markdown
from jinja2 import Environment, FileSystemLoader
from weasyprint import CSS, HTML

from app import __version__
from app.config import settings
from app.models.schemas import AuditReport
from app.utils.sanitizer import escape_html, sanitize_for_table, truncate

logger = logging.getLogger(__name__)

# 內嵌精簡 GitHub 風格樣式，確保 HTML 報告在純內網離線環境也能正常閱讀
_INLINE_HTML_CSS = """
body {
    box-sizing: border-box;
    min-width: 200px;
    max-width: 1120px;
    margin: 0 auto;
    padding: 40px 32px;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans CJK TC", "Microsoft JhengHei", "PingFang TC", Helvetica, Arial, sans-serif;
    font-size: 14px;
    line-height: 1.6;
    color: #1f2328;
    background-color: #ffffff;
}
h1, h2, h3 {
    margin-top: 24px;
    margin-bottom: 12px;
    font-weight: 600;
    line-height: 1.25;
    color: #1f2328;
}
h1 { font-size: 1.9em; padding-bottom: 0.3em; border-bottom: 1px solid #d1d9e0; }
h2 { font-size: 1.4em; padding-bottom: 0.25em; border-bottom: 1px solid #d1d9e0; }
h3 { font-size: 1.15em; }
p, blockquote, ul, ol, table { margin-top: 0; margin-bottom: 16px; }
blockquote {
    padding: 0 1em;
    color: #59636e;
    border-left: 0.25em solid #d1d9e0;
    margin-left: 0;
}
hr { height: 2px; border: 0; background-color: #d1d9e0; margin: 24px 0; }
a { color: #0969da; text-decoration: none; }
a:hover { text-decoration: underline; }
table { width: 100%; border-collapse: collapse; border-spacing: 0; display: block; overflow-x: auto; }
th, td { padding: 8px 12px; border: 1px solid #d1d9e0; text-align: left; vertical-align: top; }
th { font-weight: 600; background-color: #f6f8fa; }
tr:nth-child(2n) { background-color: #f6f8fa; }
code {
    padding: 0.15em 0.35em;
    font-size: 88%;
    background-color: #eff1f3;
    border-radius: 4px;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
@media print { body { padding: 0; max-width: none; } table { display: table; } }
"""

# 初始化 Jinja2 環境
_template_dir = Path(__file__).resolve().parent.parent / "templates"
_env = Environment(
    loader=FileSystemLoader(str(_template_dir)),
    keep_trailing_newline=True,
    autoescape=True,
)

# 註冊自訂 filter
_env.filters["sanitize"] = sanitize_for_table
_env.filters["truncate_text"] = truncate
_env.filters["escape_html"] = escape_html


def generate_report(
    report: AuditReport,
    resolved_reqs: bytes | None = None,
    resolved_reqs_by_version: dict[str, bytes] | None = None,
) -> tuple[Path, Path, Path, Path | None]:
    """生成 Markdown, HTML 與 PDF 稽核報告，以及更新後的 requirements.txt

    Returns:
        (markdown_filepath, html_filepath, pdf_filepath, resolved_reqs_filepath)
    """
    reports_dir = settings.REPORTS_DIR
    reports_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"{timestamp}_security_audit_report.md"

    filepath = reports_dir / filename
    counter = 1
    while filepath.exists():
        filename = f"{timestamp}_security_audit_report_{counter}.md"
        filepath = reports_dir / filename
        counter += 1

    # 先儲存各版本鎖定檔，以便將檔名填入跨版本矩陣表格
    if resolved_reqs_by_version:
        stem = filename.replace(".md", "")
        for row in report.version_matrix:
            if row.success and row.python_version in resolved_reqs_by_version:
                ver_tag = row.python_version.replace(".", "")
                ver_filename = f"resolved_py{ver_tag}_{stem}.txt"
                (reports_dir / ver_filename).write_bytes(resolved_reqs_by_version[row.python_version])
                row.resolved_filename = ver_filename

    # 1. 渲染 Markdown
    template = _env.get_template("report.md.j2")
    content = template.render(
        app_version=__version__,
        report_date=report.report_date,
        source_file=report.source_file,
        total_packages=report.total_packages,
        vuln_count=report.vuln_count,
        python_version=report.python_version,
        python_versions=report.python_versions,
        platform=report.platform,
        packages=report.packages,
        added_packages=report.added_packages,
        version_matrix=report.version_matrix,
        version_diffs=report.version_diffs,
    )

    filepath.write_text(content, encoding="utf-8")

    # 3. 轉換為離線可用的 HTML 格式 (內嵌樣式，不依賴外部 CDN)
    html_content = markdown.markdown(content, extensions=["tables", "fenced_code"])
    full_html = f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
    <meta charset="utf-8">
    <title>Security Audit Report</title>
    <style>{_INLINE_HTML_CSS}</style>
</head>
<body class="markdown-body">
    {html_content}
</body>
</html>"""
    html_filename = filename.replace(".md", ".html")
    html_filepath = reports_dir / html_filename
    html_filepath.write_text(full_html, encoding="utf-8")

    # 4. 儲存主解析後的 requirements.txt
    resolved_reqs_path = None
    if resolved_reqs:
        resolved_filename = f"resolved_{filename.replace('.md', '.txt')}"
        resolved_reqs_path = reports_dir / resolved_filename
        resolved_reqs_path.write_bytes(resolved_reqs)

    # 5. 生成 PDF 版本
    # 利用 WeasyPrint 將 HTML 內容渲染成 PDF。
    # 特別定義了 pdf_css 以確保 A4 橫向輸出 (landscape)，並配置 Noto Sans CJK TC 字型以防止中文破版。
    pdf_filename = filename.replace(".md", ".pdf")
    pdf_filepath = reports_dir / pdf_filename

    pdf_css = CSS(
        string="""
        @page { size: A4 landscape; margin: 1.5cm; }
        body { font-family: "Noto Sans CJK TC", "Microsoft JhengHei", "PingFang TC", "Helvetica Neue", Helvetica, Arial, sans-serif; font-size: 12px; color: #333; }
        h1, h2, h3 { color: #2c3e50; }
        table { width: 100%; border-collapse: collapse; margin-bottom: 20px; }
        th, td { border: 1px solid #ddd; padding: 8px; text-align: left; }
        th { background-color: #f8f9fa; font-weight: bold; }
        tr:nth-child(even) { background-color: #fbfcfd; }
        a { color: #3498db; text-decoration: none; }
        blockquote { border-left: 4px solid #ccc; margin: 0; padding-left: 10px; color: #666; }
    """
    )

    HTML(string=html_content).write_pdf(pdf_filepath, stylesheets=[pdf_css])

    logger.info(
        "報告已生成: MD=%s, HTML=%s, PDF=%s, REQS=%s",
        filepath.name,
        html_filepath.name,
        pdf_filepath.name,
        resolved_reqs_path.name if resolved_reqs_path else "None",
    )
    return filepath, html_filepath, pdf_filepath, resolved_reqs_path
