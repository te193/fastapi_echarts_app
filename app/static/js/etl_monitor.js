(function () {
  "use strict";
  const byId = id => document.getElementById(id);
  const escape = value => window.kanbanApp.escapeHtml(String(value ?? ""));
  const select = byId("runSelect");
  const refresh = byId("refreshRun");
  const message = byId("runMessage");
  const labels = {success: "已完成", failed: "失败", blocked: "被阻塞", skipped: "未执行", reused: "已复用",
    running: "运行中", pending: "等待中", stale: "心跳中断", warning: "有警告", unknown: "待确认"};
  const notices = {skipped: "已跳过", sending: "发送中", sent: "已发送", failed: "发送失败",
    unknown: "送达待确认", inherited: "原批次已处理"};
  const number = n => n.toLocaleString("zh-CN");
  const time = iso => iso ? iso.slice(11, 19) : "—";
  const dayTime = iso => iso ? iso.slice(0, 19).replace("T", " ") : "—";
  const duration = value => {
    if (value == null) return "—";
    if (value > 0 && value < 1) return "< 1 秒";
    const s = Math.round(value);
    const h = Math.floor(s / 3600);
    const m = Math.floor(s % 3600 / 60);
    return (h ? h + " 时 " : "") + (m || h ? m + " 分 " : "") + (s % 60 + " 秒");
  };
  function badge(key, caption) {
    return '<span class="etl-badge" data-status="' + escape(key) + '">' + escape(caption || labels[key]) + '</span>';
  }
  const requested = new URL(window.location.href).searchParams.get("run_stamp") || "";
  let stamp = /^\d{8}_\d{6}$/.test(requested) ? requested : "";
  let requestSeq = 0;
  let timer;
  let lastHistory = "";
  function showOverview(run) {
    const total = run.timeline.length;
    const done = run.timeline.filter(s => ["success", "reused"].includes(s.status)).length;
    const headline = run.recovery_check ? "续跑校验中" : labels[run.status];
    const status = ["failed", "stale"].includes(run.status) ? run.issues[0]?.step : null;
    byId("runMetrics").innerHTML = [
      ["本批状态", badge(run.status, headline), status || (run.resumed_from ? "续跑自 " + run.resumed_from : run.run_stamp)],
      ["累计耗时", escape(duration(run.seconds)), time(run.started_at) + " 开始" + (run.finished_at ? " · " + time(run.finished_at) + " 结束" : "")],
      ["已完成步骤", done + '<small> / ' + total + '</small>', run.timeline.filter(s => s.status === "blocked").length + " 个步骤被阻塞"],
      ["快照日期", escape(run.snapshot_date || "—"), "业务日 " + (run.biz_date || "—")]
    ].map(([title, value, hint]) => '<div><span>' + title + '</span><strong>' + value + '</strong><span>' +
      escape(hint) + '</span></div>').join("");
    const problems = byId("runProblems");
    problems.innerHTML = run.issues.map(issue =>
      '<div class="etl-issue"><b>' + escape(issue.step) + '</b><span>' + escape(issue.reason) + '</span></div>'
    ).join("");
    if (run.issues.length && run.status === "failed") {
      const resume = run.can_validate ? "已保存校验记录，续跑前需重新核对输入。" : "没有可验证的续跑记录，需重新执行。";
      problems.innerHTML += '<p>' + escape(resume) + '</p>';
    }
    if (run.recovery_check) problems.innerHTML += '<p>已重新预检，正在核对原批次数据版本及指纹。</p>';
  }
  function showDisk(disk) {
    const panel = byId("diskCapacity");
    panel.hidden = !disk;
    if (!disk) return;
    const [tone, label] = ({
      ok: ["success", "充足"], warning: ["warning", "空间预警"],
      blocked: ["failed", "低于启动要求"], unknown: ["unknown", "暂时无法测量"]
    })[disk.state] || ["unknown", "待确认"];
    const value = n => n == null ? "—" : number(n);
    const free = disk.free_gib == null ? "—" : value(disk.free_gib) + " GiB";
    const ratio = disk.total_gib > 0 ? Math.round(100 * disk.free_gib / disk.total_gib) : null;
    const low = disk.minimum_gib == null ? "未记录" : value(disk.minimum_gib) + " GiB";
    panel.dataset.status = tone;
    byId("diskHeadline").innerHTML = '<b>数据库磁盘</b>' + badge(tone, label);
    byId("diskFree").textContent = free;
    byId("diskTotal").textContent = ratio == null ? "" : "共 " + value(disk.total_gib) + " GiB · 剩余 " + ratio + "%";
    byId("diskMinimum").textContent = low;
    byId("diskLimits").textContent = disk.warning_gib == null || disk.startup_gib == null ?
      "空间阈值配置待检查" : "低于 " + value(disk.warning_gib) + " GiB 预警，低于 " + value(disk.startup_gib) + " GiB 暂停启动";
    showDiskTrend(disk, value);
  }
  function showDiskTrend(disk, value) {
    const days = disk.trend || [];
    const lows = days.map(d => d.minimum_gib);
    const recorded = lows.filter(v => v != null);
    const floor = recorded.length ? Math.min(...recorded) : 0;
    const span = Math.max(...recorded, floor) - floor;
    // Use equal calendar spacing. Leave breaks for days without a measurement.
    const y = n => span ? 23 - 20 * (n - floor) / span : 13;
    const path = lows.map((n, i) => n == null ? "" :
      (lows[i - 1] == null ? "M" : "L") + (i + 0.5) + " " + y(n)).join(" ");
    const delta = lows.length === 7 && lows[0] != null && lows[6] != null ? lows[6] - lows[0] : null;
    byId("diskChange").textContent = delta == null ? "" :
      "较首日 " + (delta > 0 ? "+" : "") + value(Number(delta.toFixed(2))) + " GiB";
    const line = '<svg aria-hidden="true" viewBox="0 0 7 26" preserveAspectRatio="none">' +
      '<path d="' + path + '" vector-effect="non-scaling-stroke"/></svg>';
    byId("diskTrend").innerHTML = line + days.map(({day, minimum_gib: n}) => {
      const status = n == null ? "unknown" : n < disk.startup_gib ? "failed" : n < disk.warning_gib ? "warning" : "running";
      const caption = day + (n == null ? " 无采样记录" : " 最低剩余 " + value(n) + " GiB");
      const dot = n == null ? "" : '<i style="top:' + y(n) + 'px"></i>';
      return '<div data-status="' + status + '" title="' + escape(caption) + '" aria-label="' + escape(caption) + '">' +
        '<strong>' + value(n) + '</strong><b>' + (n == null ? "—" : Math.round(n)) + '</b>' +
        '<span>' + dot + '</span><small>' + escape(day.slice(5).replace("-", "/")) + '</small></div>';
    }).join("");
  }
  function describe(step) {
    if (step.blocked_by?.length) return "等待 " + step.blocked_by.join("、");
    if (step.status === "reused" && !step.progress) return "已核验原批次";
    const progress = step.progress;
    if (!progress || (step.key === "source_preflight" && step.status !== "running")) return step.attempts > 1 ? "共检查 " + step.attempts + " 次" : "";
    const rows = progress.rows == null ? "" : " · " + number(progress.rows) + " 行";
    const partial = progress.total > 0 && progress.done != null ? " · " + number(progress.done) + " / " + number(progress.total) : "";
    return progress.label + rows + partial;
  }
  function showSteps(run) {
    byId("elapsedNote").textContent = run.heartbeat ? "最后心跳 " + time(run.heartbeat) : "未记录心跳";
    const windowSeconds = Math.max(run.seconds || 0, 1);
    const start = Date.parse(run.started_at);
    byId("runSteps").innerHTML = '<div class="etl-step etl-label"><span>步骤</span><span>状态</span><span>时间轴</span><span>本次耗时</span><span>近期平均</span></div>' +
      run.timeline.map((step, i) => {
        const offset = step.started_at ? Math.max(0, Math.min(100, 100 * (Date.parse(step.started_at) - start) / (windowSeconds * 1000))) : 0;
        const width = Math.min(100 - offset, 100 * (step.seconds || 0) / windowSeconds);
        const note = describe(step);
        const bar = step.seconds > 0 ? '<i style="left:' + offset + '%;width:' + width + '%"></i>' : "";
        return '<div class="etl-step" data-status="' + escape(step.status) + '"><div class="etl-job"><span>' +
          String(i + 1).padStart(2, "0") + '</span><div><b>' + escape(step.name) + '</b>' +
          (note ? '<small>' + escape(note) + '</small>' : "") + '</div></div>' + badge(step.status) +
          '<div class="etl-track" title="' + escape(time(step.started_at)) + '">' + bar + '</div><strong>' +
          escape(duration(step.seconds)) + '</strong><span class="etl-avg" title="取前 ' + step.samples + ' 次成功记录">' +
          escape(duration(step.avg)) + '</span></div>';
      }).join("");
  }
  function showQueryTimes(run) {
    const panel = byId("queryTimes");
    const rows = run.query_timings || [];
    panel.hidden = !rows.length;
    if (!rows.length) return;
    if (panel.dataset.stamp !== run.run_stamp) panel.open = false;
    panel.dataset.stamp = run.run_stamp;
    const elapsed = ms => ms < 1000 ? (ms === 0 ? "< 1 毫秒" : ms + " 毫秒") :
      (ms < 60000 ? (ms / 1000).toFixed(2) + " 秒" : duration(ms / 1000));
    const running = rows.filter(item => item.status === "running");
    const failed = rows.filter(item => item.status === "failed");
    const slowest = rows.reduce((a, b) => a.ms >= b.ms ? a : b);
    const main = running[0] || failed[0] || slowest;
    const summary = running.length ? running.length + " 条执行中" :
      (failed.length ? failed.length + " 条执行失败" : "最耗时");
    byId("queryHighlight").textContent = summary + " · " + main.label + " · " + elapsed(main.ms);
    byId("queryRows").innerHTML = rows.map(item =>
      '<tr><td><b>' + escape(item.label) + '</b><small>' + escape(time(item.started_at)) +
      ' · ' + escape(item.side) + ' · ' + escape(item.operation) + '</small></td><td>' +
      badge(item.status) + '</td><td>' + escape(elapsed(item.ms)) + '</td></tr>'
    ).join("");
  }
  function showSources(run) {
    const count = run.checks.filter(s => s.status === "success").length;
    byId("sourceCount").textContent = run.checks.length ? count + " / " + run.checks.length + " 就绪" : "无记录";
    byId("runSources").innerHTML = run.checks.map(item => {
      const caption = item.periods ? item.periods + " 周期" : item.rows != null ? number(item.rows) + " 行" : labels[item.status];
      return '<div class="etl-source" data-status="' + item.status + '"><div><b>' + escape(item.name) +
        '</b><span>' + escape(item.date || "") + '</span></div>' + badge(item.status, caption) +
        '<code>' + escape(item.table) + '</code>' + (item.note ? '<small>' + escape(item.note) + '</small>' : "") + '</div>';
    }).join("") || '<p class="etl-hint">本批未提供预检明细。</p>';
    if (run.checks.length && !run.checks.some(check => check.key === "regular_sales_role_source")) {
      const note = document.createElement("p");
      note.className = "etl-omission";
      note.textContent = "本批预检未包含补货销售角色。";
      byId("runSources").append(note);
    }
    byId("runNotifications").innerHTML = run.notifications.map(n => {
      const text = {success: "完成通知", failed: "失败提醒", waiting: "等待上游"}[n.status];
      const tone = {sent: "success", sending: "running", failed: "failed"}[n.state] || "skipped";
      return '<div class="etl-notice"><span>' + escape(n.stage + " · " + text + (n.manual ? "（手动）" : "")) + '</span>' + badge(tone, notices[n.state]) + '</div>';
    }).join("") || '<p class="etl-hint">本批暂无通知记录。</p>';
  }
  function showHistory(data) {
    const key = data.history.map(r => r.run_stamp + r.status).join();
    if (key !== lastHistory) {
      select.innerHTML = '<option value="">最新批次</option>' + data.history.map(r => '<option value="' +
        r.run_stamp + '">' + dayTime(r.started_at) + ' · ' + labels[r.status] + '</option>').join("");
      lastHistory = key;
    }
    select.value = stamp;
    const bars = byId("historyBars");
    const selectionChanged = bars.dataset.selected !== data.run.run_stamp;
    bars.dataset.selected = data.run.run_stamp;
    const rows = data.history.slice(0, 12).reverse();
    const maxTime = Math.max(1, ...rows.map(r => r.seconds || 0));
    byId("historyBars").innerHTML = rows.map(r => {
      const tooltip = dayTime(r.started_at) + " · " + labels[r.status] + " · " + duration(r.seconds);
      return '<button type="button" data-run="' + r.run_stamp + '" data-status="' + r.status +
        '" aria-label="' + escape(tooltip) + '" title="' + escape(tooltip) + '" aria-pressed="' +
        (data.run.run_stamp === r.run_stamp) + '"><i style="height:' + Math.max(3, (r.seconds || 0) / maxTime * 54) +
        'px"></i><span>' + escape(r.started_at.slice(5, 10).replace("-", "/")) + '</span></button>';
    }).join("");
    if (selectionChanged) {
      const selected = bars.querySelector('[aria-pressed="true"]');
      if (selected) bars.scrollLeft += selected.getBoundingClientRect().right - bars.getBoundingClientRect().right;
    }
  }
  async function load() {
    const seq = ++requestSeq;
    clearTimeout(timer);
    refresh.disabled = true;
    try {
      const data = await window.kanbanApp.apiGet("/api/etl-monitor", {run_stamp: stamp}, {timeoutMs: 10000});
      if (seq !== requestSeq) return;
      message.hidden = !!data.run;
      byId("runView").hidden = !data.run;
      if (!data.run) {
        message.textContent = "暂无正式运行记录。流程验证不会计入统计。";
        return;
      }
      const run = data.run;
      showOverview(run);
      showDisk(data.disk);
      showSteps(run);
      showQueryTimes(run);
      showSources(run);
      showHistory(data);
      byId("runVersion").textContent = "看板版本 " + data.release.slice(0, 8) +
        (run.release ? "  ·  本批 ETL 版本 " + run.release.slice(0, 8) : "  ·  本批未记录代码版本");
      byId("refreshStatus").textContent = time(data.observed_at) + " 更新 · 每 15 秒刷新";
    } catch (err) {
      if (seq !== requestSeq) return;
      message.hidden = false;
      message.textContent = err.status === 404 ? "未找到该批次，已切回最新批次。" : "暂时无法读取运行记录，正在等待下一次刷新。";
      if (err.status === 404) {
        stamp = "";
        select.value = "";
        history.replaceState(null, "", location.pathname);
      }
    } finally {
      if (seq === requestSeq) {
        refresh.disabled = false;
        if (!document.hidden) timer = setTimeout(load, 15000);
      }
    }
  }
  function choose(value) {
    stamp = value;
    history.replaceState(null, "", location.pathname + (stamp ? "?run_stamp=" + stamp : ""));
    load();
  }
  select.addEventListener("change", () => choose(select.value));
  refresh.addEventListener("click", load);
  byId("historyBars").addEventListener("click", event => {
    const item = event.target.closest("button[data-run]");
    if (item) choose(item.dataset.run);
  });
  document.addEventListener("visibilitychange", () => {
    clearTimeout(timer);
    if (!document.hidden) load();
  });
  load();
})();
