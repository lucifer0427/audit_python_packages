const dropZone = document.getElementById('dropZone');
const fileInput = document.getElementById('fileInput');
const fileSelected = document.getElementById('fileSelected');
const fileName = document.getElementById('fileName');
const fileSize = document.getElementById('fileSize');
const fileRemove = document.getElementById('fileRemove');
const submitBtn = document.getElementById('submitBtn');
const statusBar = document.getElementById('statusBar');
const statusText = document.getElementById('statusText');
const resultCard = document.getElementById('resultCard');
const resultIcon = document.getElementById('resultIcon');
const resultTitle = document.getElementById('resultTitle');
const resultStats = document.getElementById('resultStats');
const downloadBtn = document.getElementById('downloadBtn');
const downloadHtmlBtn = document.getElementById('downloadHtmlBtn');
const downloadPdfBtn = document.getElementById('downloadPdfBtn');
const downloadReqBtn = document.getElementById('downloadReqBtn');
const viewBtn = document.getElementById('viewBtn');
const clearHistoryBtn = document.getElementById('clearHistoryBtn');
const errorMessage = document.getElementById('errorMessage');

// Modal Elements
const modal = document.getElementById('reportModal');
const modalClose = document.getElementById('modalClose');
const modalBody = document.getElementById('modalBody');

let selectedFile = null;

// HTML entity escape — 防止 XSS
function escapeHtml(str) {
    const div = document.createElement('div');
    div.textContent = str;
    return div.innerHTML;
}

// ===== 拖拉上傳 =====
dropZone.addEventListener('click', () => fileInput.click());
dropZone.addEventListener('dragover', (e) => { e.preventDefault(); dropZone.classList.add('drag-over'); });
dropZone.addEventListener('dragleave', () => dropZone.classList.remove('drag-over'));
dropZone.addEventListener('drop', (e) => {
    e.preventDefault();
    dropZone.classList.remove('drag-over');
    if (e.dataTransfer.files.length > 0) handleFileSelect(e.dataTransfer.files[0]);
});
fileInput.addEventListener('change', (e) => {
    if (e.target.files.length > 0) handleFileSelect(e.target.files[0]);
});
fileRemove.addEventListener('click', () => {
    selectedFile = null;
    fileSelected.classList.remove('show');
    submitBtn.disabled = true;
    fileInput.value = '';
});

function handleFileSelect(file) {
    selectedFile = file;
    fileName.textContent = file.name;
    fileSize.textContent = formatBytes(file.size);
    fileSelected.classList.add('show');
    submitBtn.disabled = false;
}

function formatBytes(bytes) {
    if (bytes === 0) return '0 B';
    const k = 1024;
    const sizes = ['B', 'KB', 'MB'];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return parseFloat((bytes / Math.pow(k, i)).toFixed(1)) + ' ' + sizes[i];
}

const pythonVersionsGrid = document.getElementById('pythonVersionsGrid');
const customPythonVersions = document.getElementById('customPythonVersions');
const matrixDownloads = document.getElementById('matrixDownloads');

async function loadPythonVersions() {
    if (!pythonVersionsGrid) return;
    try {
        const resp = await fetch('/api/meta/python-versions');
        if (!resp.ok) return;
        const data = await resp.json();
        if (!Array.isArray(data.versions) || data.versions.length === 0) return;
        pythonVersionsGrid.innerHTML = data.versions.map((item) => {
            const ver = escapeHtml(item.version);
            const checked = item.version === '3.12' ? 'checked' : '';
            const badge = item.is_latest && !item.free_threaded
                ? '<span class="version-badge latest">最新</span>'
                : item.is_eol
                    ? '<span class="version-badge eol">EOL</span>'
                    : '';
            return `<label class="version-chip"><input type="checkbox" name="pyVersion" value="${ver}" ${checked}><span>${ver}</span>${badge}</label>`;
        }).join('');
    } catch {
        // 離線或請求失敗時保留頁面靜態預設選項
    }
}

function collectSelectedVersions() {
    const selected = [];
    document.querySelectorAll('input[name="pyVersion"]:checked').forEach((el) => {
        if (el.value && !selected.includes(el.value)) selected.push(el.value);
    });
    if (customPythonVersions && customPythonVersions.value.trim()) {
        customPythonVersions.value.split(',').forEach((part) => {
            const v = part.trim();
            if (v && !selected.includes(v)) selected.push(v);
        });
    }
    return selected;
}

const progressFill = document.getElementById('progressFill');

function setProgress(percent, message) {
    if (progressFill) {
        progressFill.classList.remove('indeterminate');
        progressFill.style.width = `${Math.max(0, Math.min(100, percent))}%`;
    }
    statusText.textContent = message;
}

function resetProgress() {
    if (progressFill) {
        progressFill.classList.add('indeterminate');
        progressFill.style.width = '30%';
    }
    statusText.textContent = '正在上傳檔案...';
}

function waitForJobPolling(statusUrl) {
    return new Promise((resolve, reject) => {
        const poll = async () => {
            try {
                const resp = await fetch(statusUrl);
                if (!resp.ok) {
                    reject(new Error(`查詢任務狀態失敗 (HTTP ${resp.status})`));
                    return;
                }
                const job = await resp.json();
                setProgress(job.progress || 0, job.step || '處理中...');
                if (job.status === 'completed') {
                    resolve(job.result);
                } else if (job.status === 'failed') {
                    reject(new Error(job.error || '稽核失敗'));
                } else {
                    setTimeout(poll, 1500);
                }
            } catch (err) {
                reject(err);
            }
        };
        setTimeout(poll, 800);
    });
}

function waitForJob(eventsUrl, statusUrl) {
    if (typeof EventSource === 'undefined') {
        return waitForJobPolling(statusUrl);
    }
    return new Promise((resolve, reject) => {
        let settled = false;
        const source = new EventSource(eventsUrl);

        source.onmessage = (event) => {
            try {
                const job = JSON.parse(event.data);
                setProgress(job.progress || 0, job.step || '處理中...');
                if (job.status === 'completed') {
                    settled = true;
                    source.close();
                    resolve(job.result);
                } else if (job.status === 'failed') {
                    settled = true;
                    source.close();
                    reject(new Error(job.error || '稽核失敗'));
                }
            } catch {
                // 忽略格式異常的單筆訊息
            }
        };

        source.onerror = () => {
            if (settled) return;
            settled = true;
            source.close();
            // SSE 中斷時自動降級為狀態輪詢
            waitForJobPolling(statusUrl).then(resolve).catch(reject);
        };
    });
}

// ===== 提交稽核 (非同步任務 + SSE 即時進度) =====
submitBtn.addEventListener('click', async () => {
    if (!selectedFile) return;

    submitBtn.disabled = true;
    submitBtn.classList.add('loading');
    submitBtn.querySelector('.btn-text').textContent = '稽核進行中...';
    resetProgress();
    statusBar.classList.add('show');
    resultCard.classList.remove('show');

    try {
        const formData = new FormData();
        formData.append('file', selectedFile);
        const versions = collectSelectedVersions();
        if (versions.length >= 2) {
            formData.append('python_versions', versions.join(','));
        } else {
            formData.append('python_version', versions[0] || '');
        }
        formData.append('platform', document.getElementById('platformInfo').value);
        const response = await fetch('/api/audit/jobs', { method: 'POST', body: formData });
        if (!response.ok) {
            const err = await response.json().catch(() => ({}));
            throw new Error(err.detail || `HTTP ${response.status}`);
        }
        const jobInfo = await response.json();
        const data = await waitForJob(jobInfo.events_url, jobInfo.status_url);
        showResult(data);
        loadHistory();
    } catch (err) {
        showError(err.message);
    } finally {
        submitBtn.disabled = false;
        submitBtn.classList.remove('loading');
        submitBtn.querySelector('.btn-text').textContent = '🚀 開始稽核';
        statusBar.classList.remove('show');
    }
});

function showResult(data) {
    resultCard.classList.add('show', 'success');
    resultCard.classList.remove('error');
    resultIcon.textContent = '✅';
    resultTitle.textContent = data.message || '稽核完成';
    resultStats.style.display = 'grid';
    errorMessage.style.display = 'none';
    downloadBtn.style.display = 'inline-flex';
    document.getElementById('statTotal').textContent = data.total_packages;
    document.getElementById('statSafe').textContent = data.total_packages - data.vuln_packages;
    document.getElementById('statSafe').className = 'stat-value safe';
    const vulnEl = document.getElementById('statVuln');
    vulnEl.textContent = data.vuln_packages;
    vulnEl.className = 'stat-value ' + (data.vuln_packages > 0 ? 'danger' : 'safe');
    downloadBtn.href = data.download_url;
    downloadHtmlBtn.href = data.html_download_url;
    downloadHtmlBtn.style.display = 'inline-flex';
    downloadPdfBtn.href = data.pdf_download_url;
    downloadPdfBtn.style.display = 'inline-flex';

    if (data.resolved_requirements_url) {
        downloadReqBtn.href = data.resolved_requirements_url;
        downloadReqBtn.style.display = 'inline-flex';
    } else {
        downloadReqBtn.style.display = 'none';
    }

    if (matrixDownloads) {
        const urlsMap = data.resolved_requirements_urls || {};
        const entries = Object.entries(urlsMap);
        if (entries.length >= 2) {
            matrixDownloads.innerHTML = entries.map(([ver, url]) =>
                `<a class="history-item-btn" href="${encodeURI(url)}" download>📥 Python ${escapeHtml(ver)} 鎖定檔</a>`
            ).join('');
            matrixDownloads.style.display = 'flex';
        } else {
            matrixDownloads.innerHTML = '';
            matrixDownloads.style.display = 'none';
        }
    }

    // 綁定檢視按鈕
    viewBtn.onclick = () => viewReport(data.download_url);
}

function showError(message) {
    resultCard.classList.add('show', 'error');
    resultCard.classList.remove('success');
    resultIcon.textContent = '❌';
    resultTitle.textContent = '稽核失敗';
    resultStats.style.display = 'none';
    downloadBtn.style.display = 'none';
    downloadHtmlBtn.style.display = 'none';
    downloadPdfBtn.style.display = 'none';
    downloadReqBtn.style.display = 'none';
    if (matrixDownloads) matrixDownloads.style.display = 'none';
    errorMessage.style.display = 'block';
    errorMessage.textContent = message;
}

loadPythonVersions();

// ===== 歷史報告 =====
async function loadHistory() {
    const historyList = document.getElementById('historyList');
    try {
        const response = await fetch('/api/reports');
        const data = await response.json();
        if (data.reports.length === 0) {
            historyList.innerHTML = '<li class="history-empty">尚無歷史報告</li>';
            return;
        }
        historyList.innerHTML = data.reports.map(r => `
            <li class="history-item">
                <div class="history-item-info">
                    <span class="history-item-name">${escapeHtml(r.filename)}</span>
                    <span class="history-item-meta">${escapeHtml(r.created)} · ${formatBytes(r.size)}</span>
                </div>
                                <div class="history-item-actions">
                                    <a class="history-item-btn" href="${encodeURI(r.download_url)}" download>
                                        <span class="icon">📥</span><span class="text">MD</span>
                                    </a>
                                    ${r.html_download_url ? `<a class="history-item-btn" href="${encodeURI(r.html_download_url)}" download><span class="icon">📥</span><span class="text">HTML</span></a>` : ''}
                                    ${r.pdf_download_url ? `<a class="history-item-btn" href="${encodeURI(r.pdf_download_url)}" download><span class="icon">📥</span><span class="text">PDF</span></a>` : ''}
                                    ${r.resolved_url ? `<a class="history-item-btn" href="${encodeURI(r.resolved_url)}" download><span class="icon">📥</span><span class="text">REQS</span></a>` : ''}
                                </div>

            </li>
        `).join('');
    } catch { historyList.innerHTML = '<li class="history-empty">載入失敗</li>'; }
}

if (clearHistoryBtn) {
    clearHistoryBtn.addEventListener('click', async () => {
        if (!confirm('確定要清空所有歷史報告嗎？此動作無法復原。')) return;

        try {
            let response = await fetch('/api/reports', { method: 'DELETE' });
            if (response.status === 401) {
                const apiKey = prompt('此端點受保護，請輸入管理員 API Key (X-API-Key)：');
                if (!apiKey) return;
                response = await fetch('/api/reports', {
                    method: 'DELETE',
                    headers: { 'X-API-Key': apiKey },
                });
            }
            if (!response.ok) {
                const err = await response.json().catch(() => ({}));
                throw new Error(err.detail || '清空失敗');
            }
            loadHistory();
        } catch (err) {
            alert(err.message);
        }
    });
}

// ===== 預覽報告 =====
async function viewReport(url) {
    try {
        modalBody.innerHTML = '<p style="text-align:center;color:var(--text-muted)">正在載入報告...</p>';
        modal.classList.add('show');
        
        const response = await fetch(url);
        if (!response.ok) throw new Error('無法載入報告');
        
        const markdown = await response.text();
        // 將 Markdown 轉為 HTML 並透過 DOMPurify 淨化防止 XSS
        const rendered = marked.parse(markdown);
        modalBody.innerHTML = typeof DOMPurify !== 'undefined' ? DOMPurify.sanitize(rendered) : escapeHtml(rendered);
    } catch (err) {
        modalBody.innerHTML = `<p style="color:var(--accent-red)">載入失敗: ${escapeHtml(err.message)}</p>`;
    }
}
window.viewReport = viewReport;

modalClose.addEventListener('click', () => modal.classList.remove('show'));
modal.addEventListener('click', (e) => {
    if (e.target === modal) modal.classList.remove('show');
});

loadHistory();
