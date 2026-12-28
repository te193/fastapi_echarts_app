// File downloads, retry and live row progress. No access to mutable page filters.
window.createReplenishmentExport = function (elements, onRetry, onStale) {
  "use strict";
  var exportDismissTimer;

  function dismissExportNotice() {
    clearTimeout(exportDismissTimer);
    elements.exportNotice.hidden = true;
    var link = elements.exportDownload;
    if (link.hasAttribute("href")) {
      var url = link.href;
      link.removeAttribute("href");
      // A just-started download may still be consuming the object URL.
      setTimeout(function () { URL.revokeObjectURL(url); }, 30000);
    }
    elements.exportRetry.onclick = null;
  }

  function showExportNotice(status, title, detail) {
    elements.exportNotice.dataset.state = status;
    elements.exportNotice.hidden = false;
    elements.exportNoticeTitle.textContent = title;
    elements.exportNoticeDetail.textContent = detail;
    elements.exportDownload.hidden = status !== "success";
    elements.exportRetry.hidden = status !== "error";
  }

  function setExportButton(status, label, percent, rows) {
    var button = elements.exportReplenishmentBtn;
    var busy = status === "waiting" || status === "writing";
    button.disabled = busy || status === "done" || button.dataset.listLoading === "true";
    button.dataset.state = status;
    button.setAttribute("aria-busy", String(busy));
    button.style.setProperty("--export-progress", (percent || 0) + "%");
    var count = Number.isInteger(rows) ? " " + rows.toLocaleString("zh-CN") + " 行" : "";
    if (elements.exportLabel.textContent === label + count) return;
    elements.exportLabel.textContent = label;
    if (count) {
      var detail = document.createElement("small");
      detail.textContent = count;
      elements.exportLabel.appendChild(detail);
    }
  }

  function showExportProgress(info) {
    var rows = info.rows, total = info.total;
    if (info.stage === "writing" && Number.isInteger(total) && total > 0 &&
        Number.isInteger(rows) && rows >= 0 && rows < total) {
      var percent = Math.floor(rows * 100 / total);
      setExportButton("writing", "导出中 " + percent + "%", percent, rows);
    } else if (info.stage === "packing" || (info.stage === "writing" && rows === total)) {
      setExportButton("waiting", "正在打包", 0, total);
    } else if (info.stage === "preparing") {
      setExportButton("waiting", "正在整理分表…");
    } else {
      setExportButton("waiting", info.stage === "querying" ? "正在查询数据…" : "正在生成明细…");
    }
  }

  function watchExportProgress(headers) {
    var observer = new AbortController();
    var timer = setTimeout(poll, 600);
    async function poll() {
      var info;
      try {
        var result = await fetch("/api/replenishment/export/progress", {
          cache: "no-store", headers: headers, signal: observer.signal
        });
        if (result.ok) info = await result.json();
      } catch (ignore) {
        // Progress is optional. A failed poll must not interrupt the file request.
      }
      if (observer.signal.aborted) return;
      showExportProgress(info || {});
      timer = setTimeout(poll, 800);
    }
    return function () {
      clearTimeout(timer);
      observer.abort();
    };
  }

  async function exportErrorMessage(response) {
    var fallback = "服务器返回 " + response.status + "，请稍后重试。";
    var type = response.headers.get("Content-Type") || "";
    try {
      var detail;
      if (type.includes("json")) {
        var data = await response.json();
        detail = data.detail || data.message;
        if (Array.isArray(detail)) detail = detail.map(function (item) { return item.msg; }).join("，");
      } else if (type.includes("text/plain")) {
        detail = await response.text();
      }
      if (typeof detail === "string" && detail.trim()) return detail.trim().slice(0, 180);
    } catch (ignore) {}
    return fallback;
  }

  async function requestReplenishmentExport(params) {
    if (elements.exportReplenishmentBtn.disabled) return;
    dismissExportNotice();
    setExportButton("waiting", "正在查询数据…");
    var controller = new AbortController();
    var timeout = setTimeout(function () { controller.abort(); }, 300000);
    var stopProgress;
    var failure = "请检查网络连接后重试。";
    try {
      var id = Array.from(crypto.getRandomValues(new Uint8Array(16)), function (byte) {
        return byte.toString(16).padStart(2, "0");
      }).join("");
      var headers = {"X-Export-Id": id};
      stopProgress = watchExportProgress(headers);
      var response = await fetch("/api/replenishment/export?" + params.toString(), {
        cache: "no-store", headers: headers, signal: controller.signal
      });
      stopProgress();
      if (!response.ok) {
        failure = await exportErrorMessage(response);
        if (response.status === 409 && failure.includes("重新发布")) onStale();
        throw new Error("Export HTTP " + response.status);
      }
      setExportButton("waiting", "正在接收文件…");
      var file = await response.blob();
      if (!file.size || !file.type.includes("spreadsheetml.sheet")) {
        failure = "未收到有效的 Excel 文件，请重试。";
        throw new Error("Invalid export response");
      }
      var disposition = response.headers.get("Content-Disposition") || "";
      var match = disposition.match(/filename\*=UTF-8''([^;]+)/i);
      var link = elements.exportDownload;
      link.download = match ? decodeURIComponent(match[1]) : "replenishment.xlsx";
      link.href = URL.createObjectURL(file);
      link.click();
      var count = response.headers.get("X-Export-Rows");
      setExportButton("done", "✓ 已导出", 100, /^\d+$/.test(count) ? Number(count) : null);
      showExportNotice("success", "已发起下载", link.download);
      exportDismissTimer = setTimeout(dismissExportNotice, 2000);
      setTimeout(function () { setExportButton("idle", "导出明细"); }, 2000);
    } catch (error) {
      if (controller.signal.aborted) failure = "等待超过 5 分钟，请稍后重试或缩小筛选范围。";
      setExportButton("failed", "导出失败，点击重试");
      showExportNotice("error", "补货明细导出失败", failure);
      elements.exportRetry.onclick = onRetry;
    } finally {
      if (stopProgress) stopProgress();
      clearTimeout(timeout);
    }
  }

  elements.exportNoticeClose.addEventListener("click", dismissExportNotice);
  return requestReplenishmentExport;
};
