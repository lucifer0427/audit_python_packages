# 🔒 Python Dependency Auditor V1.2

![Aesthetics](https://img.shields.io/badge/UI-Professional_Light-blue?style=for-the-badge)
![Architecture](https://img.shields.io/badge/Architecture-Dependency_Injection-green?style=for-the-badge)
![Coverage](https://img.shields.io/badge/Coverage-95%25-brightgreen?style=for-the-badge)
![Report](https://img.shields.io/badge/Report-MD_%7C_HTML_%7C_PDF-orange?style=for-the-badge)
![LLM](https://img.shields.io/badge/AI-Gemini_/_GPT-purple?style=for-the-badge)
![Ruff](https://img.shields.io/badge/Code_Style-Ruff-passing?style=for-the-badge)

自動化 Python 套件資安稽核工具。專為企業與離線內網環境設計，上傳 `requirements.txt` 後自動展開遞迴相依套件，支援**多 Python 版本矩陣稽核**與 **SSE 即時進度串流**，結合 OSV 與 `pip-audit` 雙重漏洞掃描、授權比對、精準離線 `.whl` 下載連結與繁體中文 Markdown / 離線 HTML / PDF 報告。

## ✨ 功能特色

- 🐍 **多 Python 版本矩陣與動態版本清單** — 同步 `endoflife.date`（快取 7 天＋離線 fallback），支援勾選多版本與自訂新版本（如 `3.15`、`3.16t`）、`uv --python-platform`、Stable ABI（`abi3`）與 free-threading `t` ABI 拆解，並輸出跨版本相容性矩陣與差異表。
- 📡 **非同步背景任務與 SSE 即時進度** — 前端呼叫 `POST /api/audit/jobs` 後透過 SSE（`EventSource`）即時更新真實進度條，並內建輪詢 fallback；同時保留同步 `POST /api/audit` 向下相容。
- 🎯 **精準離線下載連結** — 導入 `pip install --dry-run --report`（單套件無 binary wheel 時自動 fallback，避免整批連結遺失），支援 Windows / manylinux / macOS 多平台。
- 🛡️ **雙重漏洞掃描與 CVSS 中文等級** — OSV `/v1/querybatch`（搭配明細補查與 TTL 快取）＋ `pip-audit --no-deps --disable-pip` 合併去重，並以 `cvss` 換算中文風險等級與分數。
- 🏛️ **相依性注入與安全防護** — 嚴守 `AGENTS.md`（Service 每次請求實例化，共用 HTTP / `diskcache` / `JobManager` 由 `lifespan` 管理）；`JSONDisk` 避開 pickle RCE、Path Traversal 防護、`ADMIN_API_KEY` 保護刪除端點、DOMPurify 淨化預覽、全站離線化（`app/static/vendor/`）與嚴格 `self`-only CSP。
- 📑 **離線多格式報告** — 同時產出 Markdown、內嵌 CSS 離線 HTML 與 Noto Sans CJK TC 橫向 A4 PDF，以及各版本獨立鎖定檔。
- 🧠 **三層翻譯 Fallback** — 內建 Top 100+ 字典 → LLM（OpenAI / Gemini，含 timeout、JSON 型別驗證與併發上限）→ 規則式詞彙替換。
- 🐳 **多階段非 root Docker ＋ CI** — `python:3.12-slim` 多階段非 root 建置、Healthcheck、Nginx 分流限流與 SSE 無緩衝代理，搭配 GitHub Actions CI（Ruff、pytest + coverage、Bandit、`pip-audit`）。

## 🚀 快速開始

### 1. 環境設定

```bash
cp .env.example .env
```

依需求編輯 `.env`（正式環境強烈建議設定 `ADMIN_API_KEY`）：

```ini
TRANSLATION_MODE=builtin   # builtin / openai / gemini
REPORTS_DIR=/app/reports
ADMIN_API_KEY=change-me-in-production
```

### 2. 啟動服務

```bash
# Docker 部署（建議）
docker compose up -d --build

# 開發模式（需啟用 venv）
source .venv/bin/activate
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

> [!NOTE]
> `JobManager` 為記憶體型任務追蹤器，目前僅建議以**單 worker**（預設 `--workers 1`）運行；若需多 worker / 多副本水平擴展，請先將任務狀態改接外部儲存（如 Redis）。

## ⚙️ 主要環境變數

| 變數 | 預設值 | 說明 |
| :--- | :--- | :--- |
| `REPORTS_DIR` | `<repo>/reports` | 報告與 `.cache` 儲存目錄（Docker 設為 `/app/reports`） |
| `TRANSLATION_MODE` | `builtin` | 翻譯模式：`builtin` / `openai` / `gemini` |
| `OPENAI_API_KEY` / `OPENAI_MODEL` | `-` / `gpt-4o-mini` | OpenAI 設定 |
| `GEMINI_API_KEY` / `GEMINI_MODEL` | `-` / `gemini-2.0-flash` | Gemini 設定 |
| `OSV_CACHE_TTL` / `PYPI_CACHE_TTL` | `43200` / `86400` | OSV（12h）與 PyPI（24h）快取 TTL（秒） |
| `PYTHON_EOL_CACHE_TTL` | `604800` | `endoflife.date` 版本清單快取 TTL（7 天） |
| `PYPI_MAX_CONCURRENCY` | `15` | PyPI 同時查詢上限 |
| `MATRIX_RESOLVE_CONCURRENCY` | `3` | 多版本矩陣併發解析上限 |
| `RATE_LIMIT_MAX_REQUESTS` / `WINDOW_SECONDS` | `5` / `60` | 稽核觸發端點限流 |
| `TRUST_PROXY_HEADERS` | `false` | 信任 Nginx 傳入的 `X-Real-IP` / `X-Forwarded-For`（Compose 設 `true`） |
| `CORS_ALLOW_CREDENTIALS` | `false` | CORS credentials 開關 |
| `ADMIN_API_KEY` | `-` | 若設定，`DELETE /api/reports` 須帶入 `X-API-Key` |
| `REQUEST_TIMEOUT` | `30` | 外部 API（含 LLM）請求逾時秒數 |

## 🔌 API 端點摘要

- `GET /`：網頁上傳介面（全離線本地靜態資源）
- `GET /health`：健康檢查（回傳 `{"status": "ok"}`）
- `GET /api/meta/python-versions`：取得動態 Python 版本清單（`endoflife.date` + fallback）
- `POST /api/audit/jobs`：建立非同步稽核任務（HTTP `202`，支援單版本與多版本矩陣）
- `GET /api/audit/jobs/{job_id}`：查詢背景任務狀態（輪詢 fallback）
- `GET /api/audit/jobs/{job_id}/events`：SSE 即時進度串流（`text/event-stream`）
- `POST /api/audit`：同步稽核端點（向下相容）
- `GET /api/reports`：取得歷史報告清單
- `GET /api/reports/{filename}`：下載報告或鎖定檔（Path Traversal 防護）
- `DELETE /api/reports`：清空歷史報告（設定 `ADMIN_API_KEY` 時須驗證 `X-API-Key`）

## 🧪 開發與驗證指令

```bash
pytest tests/ -v                                  # 全部測試
coverage run -m pytest tests/ && coverage report  # 覆蓋率報告（門檻 >= 70%）
ruff check .                                      # lint
ruff format . --check                             # format check
bandit -r app/ -ll                                # 安全靜態掃描
pip-audit -r requirements.txt                     # 依賴漏洞掃描（CI 目前暫時忽略未修補間接依賴 CVE-2026-137940）
```

---
## 📄 License
MIT © 2026
