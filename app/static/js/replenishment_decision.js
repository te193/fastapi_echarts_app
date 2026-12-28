// Trace the saved decision. Never substitute the country tab's sales or recalculate an order.
(function () {
  "use strict";
  const esc = value => window.kanbanApp.escapeHtml(String(value ?? ""));
  const known = v => typeof v === "number" && Number.isFinite(v);
  const num = (v, max = 2, min = 0) => known(v)
    ? (v === 0 ? 0 : v).toLocaleString("zh-CN", {minimumFractionDigits: min, maximumFractionDigits: max}) : "—";
  const rate = v => num(v, 4, 4);
  const cash = v => known(v) ? "¥" + num(v, 2, 2) : "未计价";
  const percent = v => known(v) ? (v < .15 && v >= .14995 ? "&lt;15%" : num(100 * v, 2) + "%") : "—";
  const monthName = m => /^\d{4}-\d{2}$/.test(m) ? Number(m.slice(-2)) + "月" : esc(m);
  const roles = {101: "明星", 102: "潜力", 103: "瘦狗", 104: "问题"};
  const join = entries => entries.filter(Boolean).join(" · ");
  const line = (label, value, extra = "") => `<div class="rd-stat"><small>${label}</small><b>${value}</b>${extra ? `<span>${extra}</span>` : ""}</div>`;
  const hint = (s, alert = false) => s ? `<div class="rd-hint${alert ? " is-warn" : ""}">${s}</div>` : "";
  const badge = (text, kind = "") => `<span class="rd-badge ${kind}">${text}</span>`;
  function stage(index, title, aside, body) {
    return `<section class="rd-step"><div class="rd-index">0${index}</div><div class="rd-stage">
      <div class="rd-heading"><h3>${title}</h3><span>${aside}</span></div>${body}</div></section>`;
  }
  function lacksEvidence(d) {
    return !d?.periods?.[90] || Object.values(d.periods).some(p => p.passed == null)
      || (d.recent_months || []).some(m => m.passed == null);
  }

  function isTrial(row) {
    return !row.regular_rule_version && !!(row.trial_advice || row.trial_fixed_replenish_qty > 0 ||
      /^新品/.test(row.replenish_block_reason || ""));
  }

  function stocked(row) {
    // The display layer is based on available FBA units. Use the original ETL level
    // at the boundary, as API days may have been rounded to 90.00.
    if (row.original_level) return row.original_level === "库存充足";
    return row.level_sort === 4 || row.level_sort === 8 || row.arrival_inventory_support_days > 90;
  }

  // One explanation for both the grid and the drawer. Keep these strings plain
  // until rendered, including text from the upstream purchase advice.
  function decision(row) {
    const d = row.regular_detail;
    const a = row.trial_advice;
    const trial = isTrial(row);
    const block = row.replenish_block_reason || "";
    const route = row.regular_route;
    const result = (label, reason, kind = "stop") => ({label, reason, kind});
    if (row.replenish_qty > 0) {
      if (trial) return result("302 · 试销", "", "trial");
      return route ? result(route === "B" ? "B · 历史优秀" : "C · 近期稳定", "", route === "B" ? "b" : "c") : null;
    }
    if (row.moq_status === "below_minimum")
      return result("未达起订量", `测算 ${num(row.calculated_replenish_qty)} 件，未达到 ${num(row.supplier_moq)} 件起订量。`, "moq");
    if (row.level_sort === 12 || block === "禁补店铺") return result("禁补店铺", "该店铺已禁补，本链接不生成采购量。");
    if (block.includes("清货") || block.includes("清仓")) return result("清货禁补", block);
    if (row.level_sort === 11 || row.level_sort === 13 || block.includes("被跟卖") ||
        block.includes("合并至主链接") || (row.asin_merge_target && (d?.merged || row.asin_merge_status === "是") &&
          row.asin_merge_target.toLowerCase() !== `${row.store}/${row.msku}`.toLowerCase())) {
      return result(row.level_sort === 13 ? "无承接店铺" : "非承接链接",
        join([block || row.asin_merge_reason || row.level, row.asin_merge_target && "承接链接 " + row.asin_merge_target]));
    }
    if (trial && block === "新品期无有效采购建议") {
      if (!a || a.valid_qty) return result("试销无有效建议", block);
      if (a.purchase_status === "processing") return result("试销采购处理中", a.reason || block);
      if (a.prerequisite_met === 0) return result(/未满|尚无完整/.test(a.reason || "") ? "试销观察期未满" : "试销条件未达标", a.reason || block);
      return result("试销无有效建议", a.reason || block);
    }
    if (row.regular_rule_version && !route) {
      const missing = row.level_sort === 10 || (row.level_sort !== 14 && lacksEvidence(d));
      return result(missing ? "数据缺失" : "销售角色未达标",
        row.regular_reason || (missing ? "缺少销售周期或月度记录，无法核实补货资格。" : "本轮未通过常规补货资格检查。"));
    }
    if (route && !known(row.daily_sales))
      return result(row.level_sort === 15 || /合格月/.test(row.regular_reason || "") ? "合格月不足" : "数据缺失", row.regular_reason || "未取得补货日销。");
    if (block && !["产品组补货目标链接", "跟卖不补货回退原链接", "同ASIN库存充足不补货", "新品到货后库存超过90天"].includes(block))
      return result("查看限制原因", block);
    if (row.daily_sales === 0) return result("日销为 0", "快照补货日销为 0，本轮没有新增需求。");
    if (stocked(row)) return result("到货库存充足", "预计到货时库存仍可支撑超过 90 天，本轮不新增采购。", "stock");
    return result("查看未补原因", row.regular_reason || block || "快照未记录具体拦截原因，无法确认本轮未补的原因。");
  }

  function brief(row, info) {
    if (!info.reason) return "";
    const periods = row.regular_detail?.periods || {};
    if (info.label === "数据缺失") {
      const span = Object.keys(periods).find(n => periods[n].passed == null && known(periods[n].observed_days));
      if (span) return `近 ${span} 天仅有 ${num(periods[span].observed_days)} 天记录`;
    }
    if (info.label === "销售角色未达标") {
      const span = [180, 365].find(n => periods[n]?.passed === false);
      if (span) return `近 ${span} 天角色未达标`;
    }
    if (info.kind === "stock" && known(row.arrival_inventory_support_days))
      return row.arrival_inventory_support_days === 90 ? "到货可售超过 90 天" : `到货可售 ${num(row.arrival_inventory_support_days)} 天`;
    if (info.kind === "moq" && row.moq_shortfall_qty > 0)
      return `差 ${num(row.moq_shortfall_qty)} 件达起订量`;
    if (row.level_sort === 11 && row.asin_merge_target) return "转至 " + row.asin_merge_target;
    return info.reason;
  }

  function trialStage(row) {
    const a = row.trial_advice;
    const title = "新品采购资格";
    if (!a) return stage(1, title, "302 试销", hint("未取得对应业务日的上游采购明细，仅展示已保存的补货快照。"));
    const statuses = {not_eligible:"未达条件", not_ordered:"尚未下单", processing:"采购处理中"};
    const conflict = (a.valid_qty && row.replenish_block_reason === "新品期无有效采购建议") ||
      (row.trial_fixed_replenish_qty > 0 && a.valid_qty !== row.trial_fixed_replenish_qty);
    const checks = line("试销阶段", esc(a.stage_name || "未记录")) +
      line("首次可售日", esc(a.first_sellable_date || "未记录")) +
      line("采购状态", esc(statuses[a.purchase_status] || a.purchase_status || "未记录")) +
      line("上游建议", known(a.recommended_purchase_qty) ? num(a.recommended_purchase_qty) + " 件" : "无建议");
    return stage(1, title, "上游业务日 " + esc(a.biz_date),
      `<div class="rd-facts rd-stock">${checks}</div>` +
      (conflict ? hint("同日上游建议与补货快照不一致，请人工复核。这里保留快照的执行量。", true) : "") +
      `<div class="rd-result">${esc(a.reason || "上游未提供原因")}</div>` +
      '<div class="rd-foot">试销由上游判断采购资格，不走 B / C 销售角色筛选。首批和第二阶段分别需有效的 100 件、200 件建议，且尚未下单。</div>');
  }

  function verdict(row, d, trial) {
    const route = row.regular_route;
    const positive = row.replenish_qty > 0;
    const suspended = positive && row.sales_status === "停售中";
    const missing = !route && lacksEvidence(d);
    const phase = trial ? "302 试销" : route === "B" ? "历史优秀" : route === "C" ? "近期稳定" :
      row.level_sort === 14 ? "销售角色未达标" : missing ? "数据缺失" : "未通过资格";
    const action = suspended ? "停售理论量" : positive ? "建议补货" : "本轮不补";
    const basis = !known(row.daily_sales) ? "补货日销"
      : trial ? "试销有货日销" : d.down ? "采用平滑日销" : known(d.history_daily) ? "采用历史均值" : "补货日销";
    const summary = `<div class="rd-summary">
      <div class="rd-route"><div class="rd-mark">${trial ? "试" : route === "C" || route === "B" ? route : "–"}</div>
      <div><small>${route ? "路径 " + esc(route) : trial ? "独立策略" : "常规补货"}</small><b>${phase}</b></div></div>
      ${line(basis, known(row.daily_sales) ? rate(row.daily_sales) + "<em> 件/天</em>" : "—")}
      ${line(action, `${num(row.replenish_qty)}<em> 件</em>`)}
      ${line(suspended ? "含头程理论货值" : "含头程货值", cash(row.cost))}</div>`;
    const meta = join([
      d.merged ? `跟卖组 ${num(d.member_count)} 条链接` : d.merged === false ? "单链接" : "",
      row.asin_merge_target && `承接 ${esc(row.asin_merge_target)}`,
      d.biz_date && `销售截至 ${esc(d.biz_date)}`,
      row.cur_date && `库存快照 ${esc(row.cur_date)}`
    ]);
    const reasons = [];
    if (suspended) reasons.push("承接链接停售，数量与货值仅供复核，未计入在售建议。");
    if (positive && row.moq_status === "unconfigured") reasons.push("供应商未配置起订量，按箱规取整后放行。");
    if (positive && row.cost == null) reasons.push("采购价、头程费或快照金额缺失，货值未计入汇总。");
    if (!positive) {
      const why = decision(row);
      reasons.push(`<b>本轮未补 · ${esc(why.label)}</b>　${esc(why.reason)}`);
    }
    return summary + `<div class="rd-meta">${meta}</div>` + hint(reasons.join(" "), true);
  }

  function roleTile(name, entry, monthly = false) {
    const pass = entry.passed;
    const label = pass == null ? "缺记录" : pass ? "通过" : "未通过";
    const status = pass == null ? "" : pass ? "ok" : "fail";
    const type = roles[entry.tag] || "";
    const metric = (label, low) => low && pass === false ? `<strong>${label}</strong>` : label;
    const figures = join([
      known(entry.qty) && `${num(entry.qty)} 件`,
      known(entry.natural_daily) && metric(`日销 ${num(entry.natural_daily, 3)}`, entry.natural_daily < 1),
      known(entry.margin) ? metric(`毛利率 ${percent(entry.margin)}`, entry.margin < .15) : known(entry.natural_daily) && "毛利率缺失"
    ]);
    const denominator = monthly ? entry.days : Number(name.match(/\d+/)?.[0]);
    const coverage = known(entry.observed_days) && entry.observed_days < denominator ? `已报 ${entry.observed_days}/${denominator} 天` : "";
    return `<div class="rd-check ${status}"><div><b>${name}</b>${badge(join([type, label]),status)}</div>
      <p>${figures || (entry.source ? esc(entry.source) + " · 未保存分项指标" : "无有效销售指标")}</p>${coverage ? `<small>${coverage}</small>` : ""}</div>`;
  }
  function roleStage(row, d) {
    const periods = d.periods || {};
    const recent = d.recent_months || [];
    if (!periods[90]) {
      return stage(1, "销售角色与路径", "周期指标未保存",
        hint(esc(row.regular_reason || "此快照没有保存销售角色明细，无法展示各周期指标。"), true));
    }
    const span = n => periods[n] ? roleTile("近 " + n + " 天", periods[n]) : "";
    const source = [...new Set(Object.values(periods).map(p => p.source).filter(Boolean))].join("、");
    let cards = "";
    if (recent.length) {
      cards = `<div class="rd-row rd-first">${span(90)}<div class="rd-follow">近 90 天达标，逐月复核最近 3 个完整月。<br>11、12 月参与角色判断，不计入补货日销。</div></div>
        <div class="rd-row">${recent.map(m => roleTile(esc(m.month), m, true)).join("")}</div>`;
      if (periods[180]) cards += `<div class="rd-branch">逐月未全部达标，转入历史复筛</div><div class="rd-row">${span(180)}${span(365)}</div>`;
    } else {
      cards = `<div class="rd-row">${span(90)}${span(180)}${span(365)}</div>`;
    }
    const reason = row.regular_route === "B" ? (recent.length ? "逐月不稳定，" : periods[90].passed === false ? "近 90 天未达标，" : "") + "半年和全年均达标，走路径 B"
      : row.regular_route === "C" ? "近 90 天和最近 3 个月均达标，走路径 C"
      : esc(row.regular_reason || "缺资格判断依据");
    return stage(1,"销售角色与路径",`${esc(source)}${source ? " · " : ""}日销 ≥ 1 件，订单毛利率 ≥ 15%`,
      cards + `<div class="rd-result">${reason}</div>`);
  }

  function monthProof(m, chosen, route) {
    const ok = known(m.daily);
    const why = chosen ? "入选" : !ok ? esc(m.reason || "未达标")
      : route === "B" ? "合格，未入选" : "合格";
    const ratio = n => known(n) && m.days > 0 ? `${n}/${m.days} 天 · ${percent(n/m.days)}` : "—";
    const stockUnknown = known(m.days) && known(m.stock_observed_days) ? m.days-m.stock_observed_days : 0;
    const eligible = [
      ["自然日销",known(m.qty) ? `${num(m.qty)} 件 ÷ ${m.days} 天` : "—",`${num(m.natural_daily,3)} 件/天`, m.natural_daily >= 1],
      ["订单毛利率","门槛 ≥ 15%",percent(m.margin),m.margin >= .15],
      ["有货率","门槛 ≥ 90%",ratio(m.live_days),m.live_days >= m.days*.9],
      ["排名覆盖率","门槛 ≥ 80%",ratio(m.rank_days),m.rank_days >= m.days*.8]
    ];
    let text = "";
    if (ok && known(m.retained_qty) && known(m.retained_days)) {
      text = `去掉断货和缺记录日后，最高、最低各去 ${num(m.trim_each)} 天。剩余 ${num(m.retained_qty)} 件 ÷ ${m.retained_days} 天 = <b>${rate(m.daily)} 件/天</b>。`;
    } else if (!ok) {
      text = "该月不进入历史日销计算。";
    }
    return `<div class="rd-month-head"><b>${esc(m.month)} 复核</b>${badge(why, chosen ? "ok" : ok ? "" : "fail")}
      <span>主站排名中位数 ${num(m.rank_median,1)}</span></div>
      <div class="rd-facts">${eligible.map(([label, desc, value, pass])=>`<div class="${pass ? "" : "below"}"><small>${label}</small><b>${value}</b><small>${desc}</small></div>`).join("")}</div>
      <div class="rd-math">${text}${stockUnknown > 0 ? ` 有 ${stockUnknown} 天缺少销量或库存记录。` : ""}${m.observed_days < m.days ? ` 销售已报 ${m.observed_days}/${m.days} 天。` : ""}</div>`;
  }

  function monthStage(row, d) {
    const list = d.months || [];
    const chosen = d.selected_months || [];
    const used = new Set(chosen.map(m=>m.month));
    const isB = row.regular_route === "B";
    const best = Math.max(.01,...list.map(m=>m.natural_daily || 0));
    const years = new Set(list.map(m=>m.month.slice(0,4)));
    const bars = list.map((m,i)=>{
      const kind = used.has(m.month) ? "picked" : known(m.daily) ? "reserve" : "out";
      const state = kind === "picked" ? "入选" : kind === "reserve" ? "合格未选" : esc(m.reason || "不合格");
      const name = years.size > 1 ? esc(m.month.slice(2).replace("-","/")) : monthName(m.month);
      return `<button type="button" class="rd-month ${kind}" data-month-index="${i}" aria-expanded="false" aria-controls="rdMonthProof"
        aria-label="${esc(m.month)} ${state}，查看月度指标" title="${esc(m.month)} · ${state} · 点击查看">
        <span>${num(m.natural_daily,2,2)}</span><i style="--value:${known(m.natural_daily) ? Math.max(2, m.natural_daily/best*100) : 0}%"></i>
        <b>${name}</b></button>`;
    }).join("");
    const missed = list.filter(m=>known(m.daily) && !used.has(m.month));
    const label = isB ? "按主站排名中位数选前 3，排名相同优先近期，至少要 2 个月。" : "全部合格月等权计算。";
    const skipped = isB && missed.length && chosen.length ? ` ${missed.map(m=>`${monthName(m.month)}（${num(m.rank_median)}）`).join("、")}排名靠后，未入选。` : "";
    const criteria = `<div class="rd-caption">近一年完整月跳过 11、12 月。角色达标、有货率 ≥ 90%、排名覆盖 ≥ 80%。${label}</div>`;
    const chart = bars ? `<div class="rd-chart-head"><span>${years.size === 1 ? esc(list[0].month.slice(0,4))+" 年 · " : ""}自然日销（件/天） · 点击月份看明细</span>
      <div><i class="picked"></i>入选<i class="reserve"></i>合格未选<i class="out"></i>不合格</div></div>
      <div class="rd-months">${bars}</div><div id="rdMonthProof" class="rd-proof" hidden></div>` : "";
    const rows = chosen.map(m=>{
      const original = list.find(o=>o.month===m.month);
      return `<div><span>${monthName(m.month)}${known(original?.rank_median) ? " · 排名 "+num(original.rank_median,1) : ""}</span><b>${rate(m.daily)}</b></div>`;
    }).join("");
    const selected = rows ? `<div class="rd-picks"><span>去极值后<br>入选日销</span>${rows}</div>` : "";
    const sub = join([d.main_site && esc(d.main_site)+"主站", known(d.qualified_months) && `${d.qualified_months} 个合格月`, `选入 ${chosen.length} 个`]);
    return stage(2,"筛选历史月份",sub,criteria+chart+selected+(skipped? `<div class="rd-foot">${skipped}</div>`:"")+
      (!chosen.length ? hint(esc(row.regular_reason),true) : ""));
  }

  function dailyStage(row,d) {
    const used = d.selected_months || [];
    const eq = used.length ? `(${used.map(m => rate(m.daily)).join(" + ")}) ÷ ${used.length}` : "";
    const range = (d.smooth_window || []).map(s=>s.map(esc).join(" 至 ")).join("、");
    const capped = d.take_min === true;
    const apply = known(row.daily_sales);
    const picked = apply && capped && d.down === true;
    const h = d.smooth_live_days;
    const smoothed = known(h) && known(d.smooth_qty) && h > 0 ? `${num(d.smooth_qty)} 件 ÷ ${Math.max(45,h)} 天` : h === 0 ? "无可确认的有货日" : "缺有货天数或销量";
    const reason = !apply ? esc(row.regular_reason) : d.take_min == null ? "此快照未保存取值条件" : !capped ? "合格月等权平均，未触发取小"
      : { "历史取小": "路径 B，历史均值与平滑日销取小", "下降取小": "最近 3 个连续合格月日销下降，末月低于均值，取小", "单月取小": "仅 1 个合格月，与平滑日销取小" }[d.rule] || "历史均值与平滑日销取小";
    const average = `<div class="rd-option ${apply && !picked ? "chosen":""}">
      <div>历史均值${apply && !picked ? badge("✓ 已采用","ok") : ""}</div>
      <b>${rate(d.history_daily)} <em>件/天</em></b><small>${eq}</small></div>`;
    const smooth = `<div class="rd-option ${picked ? "chosen":""}">
      <div>非旺季 90 天平滑日销${picked ? badge("✓ 已采用","ok") : d.take_min === false ? badge("不参与") : ""}</div>
      <b>${rate(d.smooth_daily)} <em>件/天</em></b><small>${smoothed}${h>0 && h<45 ? "（分母保底 45 天）" : ""}</small></div>`;
    const days = join([range, known(h) && `有货 ${h} 天`,
      known(d.smooth_observed_days) && known(h) && `断货 ${d.smooth_observed_days-h} 天`,
      known(d.smooth_missing_days) && `缺记录 ${d.smooth_missing_days} 天`]);
    return stage(3,"确定补货日销",reason,`<div class="rd-compare">${average}${smooth}</div>`+
      (days ? `<div class="rd-foot">平滑窗口　${days}</div>`:""));
  }

  function quantityStage(row,d,trial) {
    const stock = row.decision_stock_qty;
    const days = row.arrival_inventory_support_days;
    const lead = row.effective_purchase_lead_days;
    const need = row.lead_adjusted_replenish_need_qty;
    const pack = row.max_cg_box_pcs;
    const price = row.max_cg_price;
    const freight = row.max_cg_transport_costs;
    const calc = row.calculated_replenish_qty;
    const qty = row.replenish_qty;
    // The API rounds days for display. Preserve the ETL classification at the 90-day boundary.
    const sufficient = stocked(row);
    const group = d.merged || row.asin_merge_status === "是";
    const blocked = [11,12,13].includes(row.level_sort) || (group && (!row.asin_merge_target || row.asin_merge_target.toLowerCase() !== `${row.store}/${row.msku}`.toLowerCase()));
    const ok = known(days) && !sufficient && !blocked && row.daily_sales>0;
    const action = blocked ? esc(row.replenish_block_reason || row.asin_merge_reason || row.level || "无承接资格") : !known(days) ? "无有效支撑天数" :
      sufficient ? "到货可售超过 90 天，本轮不补" : "到货可售 ≤ 90 天，达到库存触发线";
    const cells = line(group ? "合并综合库存" : "综合库存",`${num(stock)} 件`,row.decision_stock_source === "arrival_balance" ? "由交期数据还原" : `可支撑 ${num(row.support_days)} 天`)+
      line("采购交期",`${num(lead)} 天`,`预计消耗 ${num(row.lead_time_demand_qty)} 件`)+
      line("到货可售",`${num(days)} 天`,`剩余 ${num(row.arrival_inventory_qty)} 件`)+
      (trial ? (row.trial_fixed_replenish_qty > 0 ? line("试销定量",`${num(row.trial_fixed_replenish_qty)} 件`,`补后可售 ${num(row.trial_post_support_days)} 天`) :
        line("可执行补货量", "0 件", "未形成试销定量")) :
        line("120 天需求缺口",`${num(need)} 件`,"120 × 日销 − 到货剩余"));
    const fields = [["FBA 可用",row.available_total],["FBA 在途",row.stock_up_num],["本地库存",row.local_quantity],
      ["海外仓可用",row.oversea_valid_quantity],["海外仓在途",row.oversea_shipping_quantity]];
    const parts = group || !known(stock) || !fields.every(f=>known(f[1])) || Math.abs(fields.reduce((sum,p)=>sum+p[1],0)-stock)>.03
      ? "" : `<details class="rd-sum"><summary>查看 5 项库存</summary>${fields.map(f=>`${f[0]} ${num(f[1])}`).join(" + ")} = ${num(stock)} 件</details>`;
    let formula = "";
    if (ok && calc > 0) {
      const packText = trial ? `试销建议固定 ${num(row.trial_fixed_replenish_qty)} 件` :
        pack > 0 ? `缺口 ${num(need)} 件 ÷ 每箱 ${num(pack)} 件，四舍五入取 ${num(calc/pack)} 箱（至少 1 箱）` : "未配置箱规，按件取整，最低 50 件";
      const moqText = row.supplier_moq > 0 ? `起订量 ${num(row.supplier_moq)} 件${row.moq_status === "below_minimum" ? "，差 "+num(row.moq_shortfall_qty)+" 件" : "，已满足"}` : "未配置起订量";
      const math = qty > 0 && known(price) && known(freight) && known(row.cost)
        ? `<div><span>含头程货值</span><span>${num(qty)} 件 ×（采购价 ¥${num(price,4,2)} + 头程 ¥${num(freight,4,2)}）</span><b>${cash(row.cost)}</b></div>` : "";
      formula = `<div class="rd-breakdown"><div><span>${trial?"试销定量":"整箱测算"}</span><span>${packText}</span><b>${num(calc)} 件</b></div>
        <div><span>起订量判断</span><span>${moqText}</span><b>${num(qty)} 件</b></div>${math}</div>`;
    }
    const context = known(row.preview_support_days) ? `<div class="rd-caption">当前可售 ${num(row.preview_support_days)} 天，按 FBA 可用库存分层。采购判断看综合库存扣除交期需求后的支撑天数。</div>` : "";
    return stage(trial ? 2 : 4, trial ? "试销补货测算" : "库存与补货量",action,`${context}<div class="rd-facts rd-stock">${cells}</div>${parts}${formula}<div class="rd-foot">日销、天数及货值按原始精度计算，页面显示值已四舍五入。</div>`);
  }
  function render(area,row) {
    const d=row.regular_detail || {};
    const trial = isTrial(row);
    const route=row.regular_route;
    area.className="rd-view " + (trial ? "rd-trial" : route==="C" ? "rd-c" : route==="B" ? "rd-b" : "rd-stop");
    let content = verdict(row,d,trial);
    if (trial) {
      content += trialStage(row) + quantityStage(row,d,true) +
        hint("试销补货日销取首次可售日起最近最多 30 天的有货销售记录，分母至少取观察天数的一半（向上取整）。上游采购资格另按试销阶段判断。");
    } else if (!row.regular_rule_version) {
      const why = decision(row);
      content = hint(`<b>本轮未补 · ${esc(why.label)}</b>　${esc(why.reason)}`, true) +
        stage(1, "历史快照", esc(row.cur_date), '<div class="rd-facts rd-stock">' +
          line("当期分层", esc(row.original_level || row.level)) + line("补货日销", rate(row.daily_sales)) +
          line("到货可售天数", num(row.arrival_inventory_support_days)) + line("可执行量", "0 件") +
          '</div>' + hint("未保存常规补货路径，无法追溯当时的销售角色筛选。"));
    } else {
      content += roleStage(row,d);
      if (route && (d.months?.length || d.selected_months?.length || known(d.qualified_months))) content += monthStage(row,d);
      if (known(d.history_daily)) content += dailyStage(row,d);
      if (row.daily_sales>0) content += quantityStage(row,d,false);
    }
    area.innerHTML=content;
    area.onclick=function(event){
      const button=event.target.closest("button[data-month-index]");
      if (!button) return;
      const m=d.months[Number(button.dataset.monthIndex)];
      const proof=area.querySelector("#rdMonthProof");
      const opening=button.getAttribute("aria-expanded")!=="true";
      area.querySelectorAll("[data-month-index]").forEach(b=>b.setAttribute("aria-expanded","false"));
      button.setAttribute("aria-expanded",String(opening));
      proof.hidden=!opening;
      if(opening) proof.innerHTML=monthProof(m,(d.selected_months||[]).some(v=>v.month===m.month),route);
    };
  }
  window.replenishmentDecision = {render, lacksEvidence, decision, brief};
}());
