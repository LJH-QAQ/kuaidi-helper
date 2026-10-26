/* 快递取件助手 — 前端交互逻辑 */
const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => document.querySelectorAll(sel);

let currentImageFile = null;

// ═══════════════════════════════════════════════════════════════
// Toast 提示
// ═══════════════════════════════════════════════════════════════

function toast(msg, type = "success") {
    const t = document.createElement("div");
    t.className = `toast ${type}`;
    t.textContent = msg;
    document.body.appendChild(t);
    requestAnimationFrame(() => t.classList.add("show"));
    setTimeout(() => {
        t.classList.remove("show");
        setTimeout(() => t.remove(), 300);
    }, 2200);
}

// ═══════════════════════════════════════════════════════════════
// Tab 切换
// ═══════════════════════════════════════════════════════════════

$$(".tab").forEach((tab) => {
    tab.addEventListener("click", () => {
        $$(".tab").forEach((t) => t.classList.remove("active"));
        $$(".tab-pane").forEach((p) => p.classList.remove("active"));
        tab.classList.add("active");
        $(`#tab-${tab.dataset.tab}`).classList.add("active");
    });
});

// ═══════════════════════════════════════════════════════════════
// 入口一：图片识别
// ═══════════════════════════════════════════════════════════════

const uploadArea = $("#upload-area");
const imageInput = $("#image-input");
const imagePreview = $("#image-preview");
const btnRecognize = $("#btn-recognize");
const btnSaveImage = $("#btn-save-image");
const btnResetImage = $("#btn-reset-image");
const imageResult = $("#image-result");

uploadArea.addEventListener("click", () => imageInput.click());

// 拖拽支持
uploadArea.addEventListener("dragover", (e) => {
    e.preventDefault();
    uploadArea.classList.add("dragging");
});
uploadArea.addEventListener("dragleave", () => uploadArea.classList.remove("dragging"));
uploadArea.addEventListener("drop", (e) => {
    e.preventDefault();
    uploadArea.classList.remove("dragging");
    if (e.dataTransfer.files.length) handleImageFile(e.dataTransfer.files[0]);
});

imageInput.addEventListener("change", (e) => {
    if (e.target.files.length) handleImageFile(e.target.files[0]);
});

function handleImageFile(file) {
    if (!file.type.startsWith("image/")) {
        toast("请上传图片文件", "error");
        return;
    }
    currentImageFile = file;
    const url = URL.createObjectURL(file);
    imagePreview.src = url;
    imagePreview.classList.remove("hidden");
    btnRecognize.disabled = false;
    btnSaveImage.classList.add("hidden");
    btnResetImage.classList.remove("hidden");
    imageResult.classList.add("hidden");
}

btnResetImage.addEventListener("click", (e) => {
    e.stopPropagation();
    currentImageFile = null;
    imageInput.value = "";
    imagePreview.src = "";
    imagePreview.classList.add("hidden");
    btnRecognize.disabled = true;
    btnSaveImage.classList.add("hidden");
    btnResetImage.classList.add("hidden");
    imageResult.classList.add("hidden");
});

btnRecognize.addEventListener("click", async () => {
    if (!currentImageFile) return;
    btnRecognize.classList.add("loading");

    const fd = new FormData();
    fd.append("file", currentImageFile);

    try {
        const res = await fetch("/api/recognize-image", { method: "POST", body: fd });
        const json = await res.json();
        if (json.success) {
            renderParsedResult(json.data.parsed, json.data.missing_fields, "image");
            btnSaveImage.classList.remove("hidden");
            toast("识别成功！");
        } else {
            toast(json.message, "error");
        }
    } catch (e) {
        toast("识别失败：" + e.message, "error");
    } finally {
        btnRecognize.classList.remove("loading");
    }
});

btnSaveImage.addEventListener("click", async () => {
    if (!currentImageFile) return;
    btnSaveImage.classList.add("loading");

    const fd = new FormData();
    fd.append("file", currentImageFile);
    fd.append("save", "true");

    try {
        const res = await fetch("/api/recognize-image", { method: "POST", body: fd });
        const json = await res.json();
        if (json.success) {
            toast("✅ 已入库", "success");
            btnResetImage.click();
            btnRecognize.disabled = true;
            btnSaveImage.classList.add("hidden");
            refreshPackages();
        } else {
            toast(json.message, "error");
        }
    } catch (e) {
        toast("保存失败：" + e.message, "error");
    } finally {
        btnSaveImage.classList.remove("loading");
    }
});

// ═══════════════════════════════════════════════════════════════
// 入口二：AI 短信解析
// ═══════════════════════════════════════════════════════════════

const smsInput = $("#sms-input");
const btnParseSms = $("#btn-parse-sms");
const btnSaveSms = $("#btn-save-sms");
const smsResult = $("#sms-result");

// 粘贴事件：粘贴后自动解析，更方便
smsInput.addEventListener("paste", (e) => {
    setTimeout(() => {
        if (smsInput.value.trim().length > 10) btnParseSms.click();
    }, 100);
});

btnParseSms.addEventListener("click", async () => {
    const text = smsInput.value.trim();
    if (!text) {
        toast("请先粘贴短信", "error");
        return;
    }
    btnParseSms.classList.add("loading");

    const fd = new FormData();
    fd.append("text", text);

    try {
        const res = await fetch("/api/parse-sms", { method: "POST", body: fd });
        const json = await res.json();
        if (json.success) {
            renderParsedResult(json.data.parsed, json.data.missing_fields, "ai-sms");
            btnSaveSms.classList.remove("hidden");
            toast("解析成功！");
        } else {
            toast(json.message, "error");
        }
    } catch (e) {
        toast("解析失败：" + e.message, "error");
    } finally {
        btnParseSms.classList.remove("loading");
    }
});

btnSaveSms.addEventListener("click", async () => {
    const text = smsInput.value.trim();
    if (!text) return;
    btnSaveSms.classList.add("loading");

    const fd = new FormData();
    fd.append("text", text);

    try {
        const res = await fetch("/api/save-sms", { method: "POST", body: fd });
        const json = await res.json();
        if (json.success) {
            toast("✅ 已入库", "success");
            smsInput.value = "";
            btnSaveSms.classList.add("hidden");
            smsResult.classList.add("hidden");
            refreshPackages();
        } else {
            toast(json.message, "error");
        }
    } catch (e) {
        toast("保存失败：" + e.message, "error");
    } finally {
        btnSaveSms.classList.remove("loading");
    }
});

// ═══════════════════════════════════════════════════════════════
// 渲染解析预览（共享给图片识别和短信解析）
// ═══════════════════════════════════════════════════════════════

function renderParsedResult(parsed, missing, target) {
    const container = target === "image" ? imageResult : smsResult;
    const labels = {
        tracking_number: "快递编号",
        station: "快递驿站",
        recipient: "收件人",
        pickup_code: "取件码",
        deadline: "取件时限",
    };

    let html = "<h4>📝 解析结果预览</h4>";
    for (const [key, label] of Object.entries(labels)) {
        const value = parsed[key] || "未提及";
        html += `
            <div class="field-row">
                <span class="field-label">${label}</span>
                <span class="field-value">${value}</span>
            </div>
        `;
    }
    if (missing && missing.length) {
        html += `<div class="missing-tag">⚠️ 缺少必需字段：<strong>${missing.join("、")}</strong>，请手动补全</div>`;
    }

    container.innerHTML = html;
    container.classList.remove("hidden");
}

// ═══════════════════════════════════════════════════════════════
// 入口三：手动填写
// ═══════════════════════════════════════════════════════════════

const manualStation = $("#manual-station");
const manualCode = $("#manual-code");
const btnManualSave = $("#btn-manual-save");

btnManualSave.addEventListener("click", async () => {
    const station = manualStation.value.trim();
    const pickup_code = manualCode.value.trim();
    if (!station || !pickup_code) {
        toast("驿站和取件码是必填项", "error");
        return;
    }

    btnManualSave.classList.add("loading");
    const data = {
        tracking_number: $("#manual-tracking").value.trim() || null,
        station,
        pickup_code,
        recipient: $("#manual-recipient").value.trim() || null,
        deadline: $("#manual-deadline").value.trim() || null,
    };

    const arrivalStr = $("#manual-arrival").value;
    if (arrivalStr) data.arrival_time = new Date(arrivalStr).toISOString();

    try {
        const res = await fetch("/api/manual-create", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(data),
        });
        const json = await res.json();
        if (json.success) {
            toast("✅ 已保存", "success");
            // 清空表单
            document.querySelectorAll("#tab-manual input").forEach((i) => (i.value = ""));
            refreshPackages();
        } else {
            toast(json.message, "error");
        }
    } catch (e) {
        toast("保存失败：" + e.message, "error");
    } finally {
        btnManualSave.classList.remove("loading");
    }
});

// ═══════════════════════════════════════════════════════════════
// 包裹列表渲染 + 操作
// ═══════════════════════════════════════════════════════════════

const sourceLabel = {
    image: { text: "📸 图片识别", cls: "source-image" },
    ai_sms: { text: "🤖 AI 解析", cls: "source-ai_sms" },
    manual: { text: "✍️ 手动录入", cls: "source-manual" },
};

async function refreshPackages() {
    try {
        const res = await fetch("/api/packages/grouped?status=pending");
        const json = await res.json();
        const groups = json.data.groups || {};
        renderPackages(groups);
    } catch (e) {
        console.error("刷新失败：", e);
    }
}

function renderPackages(groups) {
    const list = $("#packages-list");
    const groupKeys = Object.keys(groups);

    if (groupKeys.length === 0) {
        list.innerHTML = '<div class="empty">暂无待取件包裹 🎉</div>';
        return;
    }

    let html = "";
    for (const station of groupKeys) {
        const packages = groups[station];
        html += `
            <div class="station-group">
                <div class="station-header">
                    <span class="station-name">📍 ${station}</span>
                    <span class="station-count">共 ${packages.length} 件</span>
                </div>
        `;
        for (const pkg of packages) {
            const src = sourceLabel[pkg.source] || { text: pkg.source, cls: "source-manual" };
            const missing = pkg.pickup_code === "未提及" || pkg.station === "未提及";
            html += `
                <div class="package-card ${missing ? "missing-warning" : ""}" data-id="${pkg.id}">
                    <div class="package-top">
                        <div class="package-code">${pkg.pickup_code}</div>
                        <div class="package-actions">
                            <button class="btn btn-complete" onclick="markComplete(${pkg.id})">已取件</button>
                            <button class="btn btn-danger" onclick="deletePackage(${pkg.id})">删除</button>
                        </div>
                    </div>
                    <div class="package-info">
                        ${pkg.tracking_number !== "未提及" ? `<span>编号 <strong>${pkg.tracking_number}</strong></span>` : ""}
                        ${pkg.recipient !== "未提及" ? `<span>收件 <strong>${pkg.recipient}</strong></span>` : ""}
                        ${pkg.deadline !== "未提及" ? `<span>时限 <strong>${pkg.deadline}</strong></span>` : ""}
                    </div>
                    <span class="package-source ${src.cls}">${src.text}</span>
                </div>
            `;
        }
        html += "</div>";
    }
    list.innerHTML = html;
    $("#section-pending-count").textContent = groupKeys.reduce((sum, g) => sum + groups[g].length, 0);
}

// 标记已取件
async function markComplete(id) {
    try {
        const res = await fetch(`/api/packages/${id}/complete`, { method: "POST" });
        const json = await res.json();
        if (json.success) {
            toast("✅ 已取件");
            refreshPackages();
        } else {
            toast(json.message, "error");
        }
    } catch (e) {
        toast("操作失败", "error");
    }
}

// 删除
async function deletePackage(id) {
    if (!confirm("确定要删除这条记录吗？")) return;
    try {
        const res = await fetch(`/api/packages/${id}`, { method: "DELETE" });
        const json = await res.json();
        if (json.success) {
            toast("已删除");
            refreshPackages();
        } else {
            toast(json.message, "error");
        }
    } catch (e) {
        toast("删除失败", "error");
    }
}

// ═══════════════════════════════════════════════════════════════
// 启动：加载统计 + 列表
// ═══════════════════════════════════════════════════════════════

document.addEventListener("DOMContentLoaded", () => {
    // 从 Jinja 模板直接注入的变量里取
    const pendingCount = parseInt($("#pending-count")?.textContent || "0");
    const completedCount = parseInt($("#completed-count")?.textContent || "0");
    $("#section-completed-count").textContent = completedCount;

    refreshPackages();
});
