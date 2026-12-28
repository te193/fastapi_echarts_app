(function () {
  var app = window.kanbanApp;
  var query = new URLSearchParams(window.location.search);
  var LEVEL_ALL = "\u5168\u90e8";
  var LEVEL_URGENT = "\u7d27\u6025\u8865\u8d27";
  var LEVEL_SUGGESTED = "\u5efa\u8bae\u8865\u8d27";
  var LEVEL_PLANNED = "\u8ba1\u5212\u8865\u8d27";
  var LEVEL_SUFFICIENT = "\u5e93\u5b58\u5145\u8db3";
  var LEVEL_ZERO_SALES = "\u65e5\u9500\u4e3a0";
  var LEVEL_HISTORY_RECOVERY = "\u5386\u53f2\u515c\u5e95";
  var LEVEL_BELOW_MOQ = "\u4f4e\u4e8e\u6700\u5c0f\u8d77\u8ba2\u91cf";
  var CATEGORY_MIX_ORDER = [
    "\u95ee\u9898\u4ea7\u54c1",
    "\u7626\u72d7\u4ea7\u54c1",
    "\u6f5c\u529b\u4ea7\u54c1",
    "\u660e\u661f\u4ea7\u54c1"
  ];
  var LEVEL_HELP = {};
  LEVEL_HELP[LEVEL_URGENT] = [
    "\u5224\u5b9a\uff1a\u5e93\u5b58\u652f\u6491\u5929\u6570 <= 35 \u5929\u3002",
    "\u652f\u6491\u5929\u6570 = (\u53ef\u7528\u5e93\u5b58 + \u5728\u9014\u5e93\u5b58 + \u672c\u5730\u5e93\u5b58 + \u91c7\u8d2d\u8ba1\u5212\u6570) / \u65e5\u9500\u3002",
    "\u8865\u8d27\u6570\u91cf\u6309\u9700\u6c42\u91cf\u7ed3\u5408\u91c7\u8d2d\u7bb1\u89c4\u53d6\u6574\uff0c\u8865\u8d27\u8d27\u503c = \u8865\u8d27\u6570\u91cf * (\u91c7\u8d2d\u5355\u4ef7 + \u5934\u7a0b\u8fd0\u8d39)\u3002",
    "\u4ea7\u54c1\u5206\u7c7b\u5360\u6bd4 = \u8be5\u5206\u5c42\u5185\u5bf9\u5e94\u5206\u7c7b MSKU \u6570 / \u8be5\u5206\u5c42 MSKU \u603b\u6570\u3002"
  ];
  LEVEL_HELP[LEVEL_SUGGESTED] = [
    "\u5224\u5b9a\uff1a35 \u5929 < \u5e93\u5b58\u652f\u6491\u5929\u6570 <= 65 \u5929\u3002",
    "\u652f\u6491\u5929\u6570 = (\u53ef\u7528\u5e93\u5b58 + \u5728\u9014\u5e93\u5b58 + \u672c\u5730\u5e93\u5b58 + \u91c7\u8d2d\u8ba1\u5212\u6570) / \u65e5\u9500\u3002",
    "\u8865\u8d27\u6570\u91cf\u6309\u9700\u6c42\u91cf\u7ed3\u5408\u91c7\u8d2d\u7bb1\u89c4\u53d6\u6574\uff0c\u8865\u8d27\u8d27\u503c = \u8865\u8d27\u6570\u91cf * (\u91c7\u8d2d\u5355\u4ef7 + \u5934\u7a0b\u8fd0\u8d39)\u3002",
    "\u4ea7\u54c1\u5206\u7c7b\u5360\u6bd4 = \u8be5\u5206\u5c42\u5185\u5bf9\u5e94\u5206\u7c7b MSKU \u6570 / \u8be5\u5206\u5c42 MSKU \u603b\u6570\u3002"
  ];
  LEVEL_HELP[LEVEL_PLANNED] = [
    "\u5224\u5b9a\uff1a65 \u5929 < \u5e93\u5b58\u652f\u6491\u5929\u6570 <= 90 \u5929\u3002",
    "\u652f\u6491\u5929\u6570 = (\u53ef\u7528\u5e93\u5b58 + \u5728\u9014\u5e93\u5b58 + \u672c\u5730\u5e93\u5b58 + \u91c7\u8d2d\u8ba1\u5212\u6570) / \u65e5\u9500\u3002",
    "\u8865\u8d27\u6570\u91cf\u6309\u9700\u6c42\u91cf\u7ed3\u5408\u91c7\u8d2d\u7bb1\u89c4\u53d6\u6574\uff0c\u8865\u8d27\u8d27\u503c = \u8865\u8d27\u6570\u91cf * (\u91c7\u8d2d\u5355\u4ef7 + \u5934\u7a0b\u8fd0\u8d39)\u3002",
    "\u4ea7\u54c1\u5206\u7c7b\u5360\u6bd4 = \u8be5\u5206\u5c42\u5185\u5bf9\u5e94\u5206\u7c7b MSKU \u6570 / \u8be5\u5206\u5c42 MSKU \u603b\u6570\u3002"
  ];
  LEVEL_HELP[LEVEL_SUFFICIENT] = [
    "判断：原始补货分层不在紧急/建议/计划补货三层，且未触发日销为0或历史兜底。",
    "通常表示库存支撑天数 > 90 天，当前不进入补货计算。",
    "补货数量按 0 展示。"
  ];
  LEVEL_HELP[LEVEL_ZERO_SALES] = [
    "判断：用于计算库存支撑天数的日销 <= 0。",
    "日销为0时无法计算有效库存支撑天数，当前不进入补货计算。",
    "后续销量恢复后，会重新按库存支撑天数进入对应分层。"
  ];
  LEVEL_HELP[LEVEL_HISTORY_RECOVERY] = [
    "判断：正常补货需求数量 < 补货触发数量，且近30天可售天数 < 15，且近90天有货天数 >= 15，且近90天有货日销 > 1.5。",
    "同时要求：历史恢复需求数量 > 补货触发数量，才会进入历史兜底。",
    "白话解释：近30天可售天数太少，可能是缺货、断货或短期销量过低，直接按当前日销判断容易漏补。",
    "所以会参考近90天有货时的日销，如果历史有货表现能支撑一箱/50个以上的恢复需求，就单独放到历史兜底。",
    "用途：补充识别短期日销偏低或日销为0但历史销售能力还在的 SKU，不改变库存支撑分层结果。",
    "补货数量按恢复一箱展示：有采购箱规取一箱数量，无箱规按 50 个；补货货值 = 补货数量 * (采购单价 + 头程运费)。",
    "该层不计入需要补货 MSKU 三层合计，但补货数量和补货货值汇总会包含这批恢复数量。"
  ];
  LEVEL_HELP[LEVEL_BELOW_MOQ] = [
    "\u8ba1\u7b97\u8865\u8d27\u91cf\u4f4e\u4e8e\u9996\u9009\u4f9b\u5e94\u5546\u7684\u6700\u5c0f\u8d77\u8ba2\u91cf\u3002",
    "双路径常规补货单列计算补货量，未到起订量时建议数量、箱数和货值均为零。历史批次保留当时的明细显示规则。"
  ];
  var FLOW_HELP = [
    "\u6d41\u8f6c\u6307\u6807\u53e3\u5f84\uff1a\u6309\u5f53\u524d\u8865\u8d27\u65e5\u671f\u4e0e\u4e0a\u4e00\u4e2a\u5df2\u751f\u6210\u8865\u8d27\u7ed3\u679c\u65e5\u671f\u5bf9\u6bd4\u3002",
    "\u8f83\u4e0a\u671f = \u4eca\u5929\u8be5\u5c42 MSKU \u6570 - \u4e0a\u671f\u8be5\u5c42 MSKU \u6570\u3002",
    "\u6d41\u5165 = \u4e0a\u671f\u5728\u5176\u4ed6\u5c42\u7ea7\u6216\u65e0\u8bb0\u5f55\uff0c\u4eca\u5929\u8fdb\u5165\u8be5\u5c42\u7684 MSKU\u3002",
    "\u6d41\u51fa = \u4e0a\u671f\u5728\u8be5\u5c42\uff0c\u4eca\u5929\u8f6c\u5230\u5176\u4ed6\u5c42\u6216\u65e0\u8bb0\u5f55\u7684 MSKU\u3002",
    "\u9000\u51fa = \u4e0a\u671f\u5728\u7d27\u6025/\u5efa\u8bae/\u8ba1\u5212\u8865\u8d27\u4e09\u5c42\uff0c\u4eca\u5929\u8f6c\u5230\u5e93\u5b58\u5145\u8db3\u6216\u65e5\u9500\u4e3a0\u7684 MSKU\u3002",
    "\u65b0\u589e = \u4e0a\u671f\u5728\u5e93\u5b58\u5145\u8db3\u6216\u65e5\u9500\u4e3a0\uff0c\u4eca\u5929\u8fdb\u5165\u7d27\u6025/\u5efa\u8bae/\u8ba1\u5212\u8865\u8d27\u4e09\u5c42\u7684 MSKU\u3002"
  ];
  FLOW_HELP[4] = '退出：上期在紧急、建议、计划或提前补货，本期转到库存充足或日销为0等基础池。';
  FLOW_HELP[5] = '新增：上期在基础池，本期进入紧急、建议、计划或提前补货。';
  var DAILY_SALES_HELP = [
    "\u65e5\u9500\u53e3\u5f84\uff1a\u65b0\u54c1 = 3\u5929\u65e5\u9500 * 0.5 + 7\u5929\u65e5\u9500 * 0.5\uff1b\u8001\u54c1 = 7\u5929\u65e5\u9500 * 0.6 + 14\u5929\u65e5\u9500 * 0.2 + 30\u5929\u65e5\u9500 * 0.2\u3002",
    "\u5468\u671f\u65e5\u9500 = \u5468\u671f\u9500\u91cf / \u5468\u671f\u53ef\u552e\u5929\u6570\uff1b\u5f53\u53ef\u552e\u5929\u6570\u4e0d\u8db3\u65f6\uff0c\u4f1a\u7ed3\u540830\u5929\u65e5\u9500\u505a\u5e73\u6ed1\uff0c\u907f\u514d\u77ed\u5468\u671f\u7f3a\u8d27\u5bfc\u81f4\u65e5\u9500\u88ab\u653e\u5927\u3002",
    "\u5386\u53f290\u5929\u6709\u8d27\u65e5\u9500\u53ea\u7528\u4e8e\u8865\u8d27\u6570\u91cf\u515c\u5e95\u6807\u8bb0\uff0c\u4e0d\u53c2\u4e0e\u5e93\u5b58\u652f\u6491\u5929\u6570\u548c\u5206\u5c42\u5224\u65ad\u3002"
  ];
  var REGULAR_DAILY_HELP = [
    '常规补货按销售角色分路径，11、12 月可参与角色判断，不参与日销基数或平滑计算。',
    'C 取全部合格月的日销均值。仅一个月合格，或最近三个连续合格月日销逐月下降且末月低于均值时，与平滑日销取小。',
    'B 按主站排名选前 2 至 3 个合格月，月均值与平滑日销取小。少于 2 个月暂停常规补货。',
    '平滑日销用最近 90 个非旺季自然日的有货销量，除以有货天数与 45 中的较大值。'
  ];
  LEVEL_HELP['数据缺失'] = ['缺少判定所需的角色标签、周期记录或补货日销依据，不能据此认定销量为零。点击未补原因可查缺少的周期。'];
  LEVEL_HELP['销售角色未达标'] = ['近期稳定路径未通过，历史优秀路径的 180 天或 365 天角色也未达标。点击未补原因可查各周期销量和毛利率。'];
  LEVEL_HELP['合格月不足'] = ['已通过销售角色筛选，但用于计算补货日销的合格月不足。路径 B 至少需要 2 个月，路径 C 至少需要 1 个月。'];
  LEVEL_HELP['非承接链接'] = ['合并组在承接链接上计入建议量，此行不重复补货。'];
  LEVEL_HELP['禁补店铺'] = ['当前店铺禁止补货。'];
  LEVEL_HELP['无可承接补货店铺'] = ['当前合并组没有可承接建议的链接。'];
  LEVEL_HELP['可售紧张，暂不新增补货'] = ['原层级为库存充足，原补货量为0，FBA当前可售库存÷补货日销≤35天。', '核对到货或发货进度，不新增采购。原紧急、建议、计划、日销为0、历史兜底及MOQ规则保持原样。'];
  LEVEL_HELP['提前补货'] = ['温州中信搬厂备货：2026年12月1—5日，对已确认名单提前下一次正常补货。', '按当日库存、日销及固定的原预计下单日期重算，沿用箱规和MOQ；已有采购任务时暂缓新增建议。', '库存天数和采购交期仍显示实际值；本提示不代表已经下单。'];
  [LEVEL_URGENT, LEVEL_SUGGESTED, LEVEL_PLANNED].forEach(function (level, index) {
    LEVEL_HELP[level] = [
      ['需补货且当前可售天数≤35天。', '需补货且35天<当前可售天数≤65天。', '需补货且当前可售天数>65天。'][index],
      '分层采用 FBA 严格可售库存 ÷ 补货日销，不计在途和本地库存，不扣采购交期。',
      '采购库存池包含FBA可用及在途、本地库存池、海外仓可用及在途；按原交期、需求和箱规规则计算补货量。合并组缺少可靠可售口径时保留原组层级。'
    ];
  });
  var text = {
    loading: "\u52a0\u8f7d\u4e2d...",
    loadFailed: "\u52a0\u8f7d\u5931\u8d25\uff0c\u8bf7\u68c0\u67e5\u8865\u8d27\u7ed3\u679c\u8868\u3002",
    noRows: "\u5f53\u524d\u7b5b\u9009\u65e0\u8865\u8d27 SKU\u3002",
    noResult: "\u6682\u65e0\u8865\u8d27\u7ed3\u679c",
    replenishDate: "\u8865\u8d27\u65e5\u671f ",
    allSites: "\u5168\u90e8\u7ad9\u70b9",
    allStores: "\u5168\u90e8\u5e97\u94fa",
    replenishSku: "\u9700\u8981\u8865\u8d27 MSKU",
    replenishValue: "\u8865\u8d27\u8d27\u503c",
    skuCount: "\u5f53\u65e5\u603b MSKU",
    detailRows: "\u660e\u7ec6\u884c\u6570",
    calcMsku: "\u8fdb\u5165\u8865\u8d27\u8ba1\u7b97",
    replenishQty: "\u8865\u8d27\u6570\u91cf",
    calculatedReplenishQty: "\u8ba1\u7b97\u8865\u8d27\u91cf",
    supplierMoq: "\u6700\u5c0f\u8d77\u8ba2\u91cf",
    moqShortfall: "\u8d77\u8ba2\u5dee\u989d",
    moqStatus: "MOQ \u72b6\u6001",
    moqWarning: "\u4f4e\u4e8e\u6700\u5c0f\u8d77\u8ba2\u91cf",
    avgSupportDays: "\u5e73\u5747\u652f\u6491\u5929\u6570",
    actionLayers: "\u8865\u8d27\u5206\u5c42",
    basePool: "\u6d4b\u7b97\u8303\u56f4\u5206\u5e03",
    layerRank: "\u5c42\u7ea7",
    allMsku: "\u5168\u91cf MSKU",
    calcQty: "\u9700\u8865 SKU",
    all: LEVEL_ALL,
    level: "\u5c42\u7ea7",
    store: "\u5e97\u94fa",
    site: "\u56fd\u5bb6\u7c7b\u522b",
    dailySales: "补货日销",
    supportDays: "\u652f\u6491\u5929\u6570",
    available: "FBA\u53ef\u7528",
    inTransit: "FBA\u5728\u9014",
    local: "\u672c\u5730\u5728\u4ed3",
    purchasePlan: "\u8ba1\u5212\u91c7\u8d2d\u6570",
    sales30d: "30\u5929\u9500\u91cf",
    periodSalableDailySales: "天链接日均销量",
    periodProfitRate: "\u5929\u8ba2\u5355\u6bdb\u5229\u7387",
    needQty: "\u9700\u6c42\u91cf",
    boxQty: "\u7bb1\u6570",
    followStatus: "\u662f\u5426\u8ddf\u5356",
    followOriginLink: "\u8ddf\u5356\u539f\u59cb\u94fe\u63a5",
    followedStatus: "\u662f\u5426\u88ab\u8ddf\u5356",
    followedByLinks: "\u88ab\u8ddf\u5356\u65b9",
    replenishBlockReason: "\u4e0d\u8865\u8d27\u539f\u56e0",
    asinMergeStatus: "\u662f\u5426ASIN\u5408\u5e76",
    asinMergeTarget: "ASIN\u5408\u5e76\u76ee\u6807",
    asinMergeReason: "ASIN\u5408\u5e76\u539f\u56e0",
    listingTags: "\u5546\u54c1\u6807\u7b7e",
    productTags: "产品标签",
    countryPerformance: "\u56fd\u5bb6\u8868\u73b0",
    countryDetail: "\u56fd\u5bb6\u660e\u7ec6",
    countryCount: "\u56fd\u5bb6\u6570",
    periodSales: "\u5468\u671f\u9500\u91cf",
    periodAmount: "\u5468\u671f\u9500\u552e\u989d",
    periodMargin: "\u5468\u671f\u8ba2\u5355\u6bdb\u5229\u7387",
    listingPrice: "\u4ef7\u683c",
    marginPrices: "\u6bdb\u5229\u5b9a\u4ef7",
    marginPrice35: "35\u6bdb\u5229\u5b9a\u4ef7",
    marginPrice10: "10\u6bdb\u5229\u5b9a\u4ef7",
    salableDailySales: "\u53ef\u552e\u65e5\u9500",
    salesAmount: "\u9500\u552e\u989d",
    profit: "\u8ba2\u5355\u6bdb\u5229\u6da6",
    avgRanking: "\u6700\u540e\u4e00\u5929\u6392\u540d",
    bestRanking: "\u6700\u597d\u6392\u540d",
    worstRanking: "\u6700\u5dee\u6392\u540d",
    conversionRate: "\u8f6c\u5316\u7387",
    adSpend: "\u5e7f\u544a\u82b1\u8d39",
    adSales: "\u5e7f\u544a\u9500\u552e\u989d",
    skuInfo: "SKU \u4fe1\u606f",
    replenishAdvice: "\u8865\u8d27\u5efa\u8bae",
    inventoryStructure: "\u5e93\u5b58\u7ed3\u6784",
    salesSupport: "\u9500\u552e\u652f\u6491",
    category: "\u4ea7\u54c1\u5206\u7c7b",
    margin: "\u8ba2\u5355\u6bdb\u5229\u7387\u533a\u95f4",
    flowChange: "\u8f83\u4e0a\u671f",
    flowNew: "\u65b0\u589e",
    flowIn: "\u6d41\u5165",
    flowOut: "\u6d41\u51fa",
    flowExit: "\u9000\u51fa",
    flowStay: "\u4fdd\u6301",
    flowDetail: "\u5c42\u7ea7\u6d41\u8f6c",
    flowReason: "\u53d8\u5316\u539f\u56e0",
    prevLevel: "\u6628\u5929\u5c42\u7ea7",
    curLevel: "\u4eca\u5929\u5c42\u7ea7",
    totalPrefix: "\u5171 ",
    totalMiddle: " \u6761\uff0c\u7b2c ",
    totalSuffix: " \u9875"
  };
  var state = {
    snapshot_date: query.get("snapshot_date") || "",
    level: query.get("level") || "all",
    category: query.get("category") || "all",
    decision_path: ["B", "C", "302"].includes(query.get("decision_path")) ? query.get("decision_path") : "all",
    site: query.get("site") || "all",
    store: query.get("store") || "all",
    keyword: query.get("keyword") || "",
    moq_status: query.get("moq_status") || "all",
    category_period_days: 90,
    sort_field: query.get("sort_field") || "",
    sort_dir: query.get("sort_dir") || "",
    page: Number(query.get("page") || 1),
    page_size: normalizePageSize(query.get("page_size"))
  };
  var elements = {};
  var meta = null;
  var openMsku = query.get("detail") || "";
  var token = 0;
  var datePickerMonth = null;
  var countryDrawer = {
    open: false,
    period_days: 30,
    row: null,
    sort_field: "",
    sort_dir: ""
  };
  var marginPricePopover = null;
  var leadTimePopover = null;
  var flowDrawer = {
    open: false,
    level: "all",
    flow_type: "all",
    chart: null
  };

  document.addEventListener("DOMContentLoaded", init);

  function init() {
    [
      "datePickerBtn", "datePickerValue", "datePickerPanel", "levelSelect", "siteSelect", "storeSelect", "keywordInput", "orderKeywordInput", "salesRoleSelect", "clearFiltersBtn",
      "periodHint", "summaryGrid", "regularSummary", "layerVizGrid", "levelTabs", "tableWrap", "paginationInfo", "paginationNumbers", "pageSizeSelect",
      "prevPageBtn", "nextPageBtn", "sortQtyBtn", "sortSupportBtn", "exportReplenishmentBtn",
      "exportLabel", "exportNotice", "exportNoticeTitle", "exportNoticeDetail", "exportDownload", "exportRetry", "exportNoticeClose",
      "countryDrawerMask", "countryDrawer", "countryDrawerTitle", "countryDrawerSubtitle", "countryDrawerCloseBtn",
      "countryPeriodTabs", "countrySummaryGrid", "countryMetricsWrap", "regularDetail",
      "decisionTabs", "decisionView", "countriesView", "countryMetricsPanel", "decisionScroll", "decisionKicker",
      "flowDrawerMask", "flowDrawer", "flowDrawerTitle", "flowDrawerSubtitle", "flowDrawerCloseBtn",
      "flowSummaryGrid", "flowSankeyChart", "flowDetailWrap"
    ].forEach(function (id) {
      elements[id] = document.getElementById(id);
    });
    bindEvents();
    render();
  }

  function bindEvents() {
    [
      ["levelSelect", "level"],
      ["siteSelect", "site"],
      ["storeSelect", "store"],
      ["salesRoleSelect", "category"]
    ].forEach(function (pair) {
      elements[pair[0]].addEventListener("change", function () {
        state[pair[1]] = this.value;
        if (pair[1] === "level") {
          state.moq_status = "all";
          state.decision_path = "all";
        }
        state.page = 1;
        render();
      });
    });
    elements.datePickerBtn.addEventListener("click", function () {
      toggleDatePicker();
    });
    elements.datePickerPanel.addEventListener("click", function (event) {
      event.preventDefault();
      event.stopPropagation();
      var action = event.target.closest("[data-date-action]");
      var dateButton = event.target.closest("[data-date-value]");
      if (action) {
        datePickerMonth = shiftMonth(datePickerMonth || monthStartFromValue(state.snapshot_date), Number(action.dataset.dateAction || 0));
        renderDatePicker();
        return;
      }
      if (dateButton && !dateButton.disabled) {
        selectDateValue(dateButton.dataset.dateValue);
      }
    });
    document.addEventListener("click", function (event) {
      if (!elements.datePickerPanel.hidden && !event.target.closest(".replenishment-date-control")) {
        closeDatePicker();
      }
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape") {
        closeDatePicker();
        closeCountryDrawer();
        closeFlowDrawer();
      }
    });
    elements.keywordInput.addEventListener("input", function () {
      state.keyword = this.value.trim();
      state.page = 1;
      render();
    });
    elements.clearFiltersBtn.addEventListener("click", function () {
      state.level = "all";
      state.category = "all";
      state.decision_path = "all";
      state.site = "all";
      state.store = "all";
      state.keyword = "";
      state.moq_status = "all";
      state.sort_field = "";
      state.sort_dir = "";
      state.page = 1;
      if (elements.orderKeywordInput) elements.orderKeywordInput.value = "";
      syncControls();
      render();
    });
    elements.prevPageBtn.addEventListener("click", function () {
      if (state.page > 1) {
        state.page -= 1;
        render();
      }
    });
    elements.nextPageBtn.addEventListener("click", function () {
      state.page += 1;
      render();
    });
    elements.pageSizeSelect.addEventListener("change", function () {
      state.page_size = normalizePageSize(this.value);
      state.page = 1;
      render();
    });
    elements.sortQtyBtn.addEventListener("click", function () {
      state.page = 1;
      state.sort_field = "replenish_qty";
      state.sort_dir = state.sort_dir === "desc" ? "asc" : "desc";
      render();
    });
    elements.sortSupportBtn.addEventListener("click", function () {
      state.page = 1;
      state.sort_field = "support_days";
      state.sort_dir = state.sort_dir === "asc" ? "desc" : "asc";
      render();
    });
    elements.exportReplenishmentBtn.addEventListener("click", exportReplenishment);
    elements.exportNoticeClose.addEventListener("click", dismissExportNotice);
    elements.tableWrap.addEventListener("click", function (event) {
      var copyButton = event.target.closest("[data-replenishment-copy]");
      if (copyButton) {
        event.preventDefault();
        event.stopPropagation();
        copyReplenishmentCode(copyButton);
        if (event.detail > 0) copyButton.blur();
        return;
      }
      var button = event.target.closest("[data-country-detail]");
      if (!button) return;
      var row = window.replenishmentCountryRowMap ? window.replenishmentCountryRowMap[button.dataset.rowKey || ""] : null;
      if (row) openCountryDrawer(row);
    });
    elements.countryDrawerCloseBtn.addEventListener("click", closeCountryDrawer);
    elements.decisionView.addEventListener("click", function () { showDetailPanel(true); });
    elements.countriesView.addEventListener("click", function () { showDetailPanel(false); });
    elements.countryDrawerMask.addEventListener("click", closeCountryDrawer);
    elements.flowDrawerCloseBtn.addEventListener("click", closeFlowDrawer);
    elements.flowDrawerMask.addEventListener("click", closeFlowDrawer);
    elements.countryPeriodTabs.addEventListener("click", function (event) {
      var button = event.target.closest("[data-country-period]");
      if (!button) return;
      countryDrawer.period_days = Number(button.dataset.countryPeriod || 30);
      fetchCountryMetrics();
    });
    document.addEventListener("click", function (event) {
      var button = event.target.closest("[data-margin-price-key]");
      if (!button) return;
      event.preventDefault();
      event.stopPropagation();
      event.stopImmediatePropagation();
      toggleMarginPricePopover(button, button.dataset.marginPriceKey || "");
    }, true);
    document.addEventListener("click", function (event) {
      var button = event.target.closest("[data-lead-time-key]");
      if (!button) return;
      event.preventDefault();
      event.stopPropagation();
      event.stopImmediatePropagation();
      toggleLeadTimePopover(button, button.dataset.leadTimeKey || "");
    }, true);
    document.addEventListener("click", function (event) {
      if (!marginPricePopover) return;
      if (event.target.closest(".margin-price-popover") || event.target.closest("[data-margin-price-key]")) return;
      closeMarginPricePopover();
    });
    document.addEventListener("click", function (event) {
      if (!leadTimePopover) return;
      if (event.target.closest(".lead-time-popover") || event.target.closest("[data-lead-time-key]")) return;
      closeLeadTimePopover();
    });
  }

  function render() {
    var current = ++token;
    writeQuery();
    elements.tableWrap.innerHTML = '<div class="empty-state compact">' + text.loading + '</div>';
    app.apiGet("/api/replenishment", state, state.page_size === 0 ? {timeoutMs: 120000} : {}).then(function (payload) {
      if (current !== token) return;
      var regularLevel = (meta && meta.levels || []).some(function (item) {
        return item.regular_only && item.key === state.level;
      });
      meta = payload.meta || meta || {};
      if ((regularLevel || (state.decision_path && state.decision_path !== "all")) && !(payload.summary || {}).regular_total) {
        state.decision_path = "all";
        state.level = "all";
        state.page = 1;
        render();
        return;
      }
      if (!state.snapshot_date && payload.snapshot_date) state.snapshot_date = payload.snapshot_date;
      populateFilters();
      syncControls();
      renderHeader(payload);
      renderSummary(payload);
      renderRegularSummary(payload.summary || {});
      renderLayerViz(payload);
      renderTabs(payload);
      renderTable(payload);
      renderPagination(payload);
      if (openMsku) {
        var matches = (payload.items || []).filter(function (row) { return row.msku === openMsku; });
        if (matches.length === 1) openCountryDrawer(matches[0]);
        openMsku = "";
      }
    }).catch(function (error) {
      if (current !== token) return;
      console.error(error);
      elements.tableWrap.innerHTML = '<div class="empty-state compact">' + text.loadFailed + '</div>';
    });
  }

  function populateFilters() {
    if (!meta) return;
    if (!datePickerMonth) datePickerMonth = monthStartFromValue(state.snapshot_date || (meta.dates || [])[0]);
    renderDatePicker();
    elements.levelSelect.innerHTML = (meta.levels || []).map(function (item) {
      return '<option value="' + app.escapeHtml(item.key) + '">' + app.escapeHtml(item.label) + '</option>';
    }).join("");
    app.setSelectOptions(elements.siteSelect, meta.sites || [], text.allSites);
    app.setSelectOptions(elements.storeSelect, meta.stores || [], text.allStores);
  }

  function syncControls() {
    elements.datePickerValue.textContent = state.snapshot_date || "--";
    elements.levelSelect.value = state.level || "all";
    elements.salesRoleSelect.value = state.category || "all";
    elements.siteSelect.value = state.site || "all";
    elements.storeSelect.value = state.store || "all";
    elements.keywordInput.value = state.keyword || "";
    elements.pageSizeSelect.value = String(normalizePageSize(state.page_size));
  }

  function renderHeader(payload) {
    elements.periodHint.textContent = payload.snapshot_date ? text.replenishDate + payload.snapshot_date : text.noResult;
  }

  function renderSummary(payload) {
    var s = payload.summary || {};
    var missing = (s.regular_total || {}).missing_cost_count || 0;
    var cards = [
      [text.replenishSku, formatNumber(s.calc_msku_count), "primary", "\u8865", s.regular_total ? "含常规和专项补货" : "紧急/建议/计划/提前补货合计"],
      [text.replenishQty, formatNumber(s.replenish_qty), "quantity", "\u6570", s.regular_total ? "起订量处理后，含停售理论量" : "按箱规整后的补货总数"],
      [text.replenishValue, knownCost(s.replenish_cost, missing), "value", "\u00a5", missing ? formatNumber(missing) + " 条缺货值，未计金额" : "按采购价和头程费汇总"],
      [text.skuCount, formatNumber(s.all_msku_count || s.sku_count), "context", "\u603b", "\u53c2\u4e0e\u8865\u8d27\u6d4b\u7b97"],
      [LEVEL_SUFFICIENT + " / " + LEVEL_ZERO_SALES, formatNumber((s.sufficient_count || 0) + (s.zero_sales_count || 0)), "context", "\u4f59", "\u4e0d\u8fdb\u5165\u8865\u8d27\u8ba1\u7b97"]
    ];
    elements.summaryGrid.innerHTML = cards.map(function (card) {
      return [
        '<div class="action-kpi-card ' + card[2] + '">',
        '<i class="kpi-glyph">' + app.escapeHtml(card[3] || "") + '</i>',
        '<span>' + app.escapeHtml(card[0]) + '</span>',
        '<strong>' + app.escapeHtml(card[1]) + '</strong>',
        '<small>' + app.escapeHtml(card[4] || "") + '</small>',
        '</div>'
      ].join("");
    }).join("");
  }

  function knownCost(value, missing) {
    if (!missing) return formatCurrency(value);
    return value ? "已知 " + formatCurrency(value) : "货值不完整";
  }

  var PATH_NAMES = { B: "B 历史优秀", C: "C 近期稳定", "302": "302 新品试销" };

  function renderRegularSummary(summary) {
    var area = elements.regularSummary;
    var groups = summary.regular_suggestions || [];
    area.hidden = !groups.length;
    if (area.hidden) return;
    function amounts(row) {
      return formatNumber(row.count) + ' 条 · ' + formatNumber(row.qty) + ' 件 · ' + knownCost(row.cost, row.missing_cost_count);
    }
    function buttons(label, rows) {
      return '<div class="regular-group"><span>' + label + '</span><div class="segmented-tabs alert-type-tabs" aria-label="' + label + '">' + rows.map(function (row) {
        var name = app.escapeHtml(row.filter);
        return '<button type="button" data-regular="' + name + '" class="' + (state.level === row.filter ? "active" : "") + '">' +
          app.escapeHtml(row.label || row.filter) + '　' + amounts(row) + '</button>';
      }).join("") + '</div></div>';
    }
    var paths = groups.filter(function (row) { return row.path; }).map(function (row) {
      return Object.assign({}, row, {label: PATH_NAMES[row.path] || row.label});
    });
    if (summary.trial_total) paths.push(Object.assign({filter: "302 · 有建议", label: PATH_NAMES["302"]}, summary.trial_total));
    var selected = PATH_NAMES[state.decision_path];
    var total = summary.regular_total;
    var other = summary.other_total;
    var warning = total && total.missing_cost_count ? '<small class="regular-warning">常规建议中有 ' + formatNumber(total.missing_cost_count) +
      ' 条缺采购价、头程费或货值，保留件数，仅汇总已知货值。</small>' : '';
    area.innerHTML = '<div class="regular-totals"><strong>常规补货　' + (total ? amounts(total) : '') + '</strong>' +
      (other && other.count ? '<span>新品及其他专项　' + amounts(other) + '</span>' : '') + '</div>' +
      (selected ? '<button type="button" class="path-clear">已筛选 ' + selected + '　×</button>' : '') +
      buttons('有补货量', paths) +
      buttons('常规承接状态', groups.filter(function (row) {
        return !row.path && (row.filter !== '缺销售状态' || row.count || row.filter === state.level);
      })) + warning + '<small>点击角色或路径筛选明细，再次点击取消。「有量」指建议量大于 0，含停售理论量。</small>';
    var clear = area.querySelector('.path-clear');
    if (clear) clear.addEventListener('click', function () {
      selectLayerDetails(state.level, state.category);
    });
    area.querySelectorAll('[data-regular]').forEach(function (button) {
      button.addEventListener('click', function () {
        state.level = state.level === button.dataset.regular ? 'all' : button.dataset.regular;
        state.moq_status = 'all';
        state.decision_path = 'all';
        state.page = 1;
        render();
      });
    });
  }

  function renderLayerViz(payload) {
    var rows = payload.level_summary || [];
    if (!rows.length) {
      elements.layerVizGrid.innerHTML = "";
      return;
    }
    var actionRows = rows.filter(function (row) { return [1, 2, 3, 9].indexOf(Number(row.sort)) >= 0; });
    var passiveRows = rows.filter(function (row) {
      return Number(row.sort || 0) > 3 && Number(row.sort || 0) !== 7 && Number(row.sort || 0) !== 9 && row.level !== LEVEL_BELOW_MOQ;
    });
    var maxQty = actionRows.reduce(function (max, row) {
      return Math.max(max, Number(row.replenish_qty || 0));
    }, 0) || 1;
    elements.layerVizGrid.innerHTML = [
      '<div class="panel replenish-action-panel">',
      '<div class="replenish-panel-title"><span>' + text.actionLayers + '</span><strong>' + text.replenishQty + '</strong><strong>' + text.replenishValue + '</strong></div>',
      actionRows.map(function (row) {
        var level = row.level || "";
        var width = Math.max(2, Math.round(Number(row.replenish_qty || 0) / maxQty * 100));
        var active = state.level === level ? " active" : "";
        return [
          '<div class="replenish-layer-row level-' + app.escapeHtml(String(row.sort || "")) + active + '" data-level="' + app.escapeHtml(level) + '" role="button" tabindex="0">',
          '<span class="layer-mark">' + layerGlyph(row.sort) + '</span>',
          '<span class="layer-name"><span class="layer-title"><span>' + app.escapeHtml(level) + '</span>' + renderLevelHelp(level, (payload.summary || {}).regular_total) + '<small>' + formatNumber(row.sku_count) + ' MSKU</small></span>',
          renderFlowChips(row),
          renderCategoryMix(row.category_mix, row.sku_count, level),
          row.path_mix && row.path_mix.length && Number(row.sort) <= 3 ? renderPathMix(row.path_mix, level) : "",
          '</span>',
          '<strong>' + formatNumber(row.replenish_qty) + '</strong>',
          '<strong>' + knownCost(row.replenish_cost, row.missing_cost_count) + '</strong>',
          '<span class="layer-progress"><i style="width:' + width + '%"></i></span>',
          '</div>'
        ].join("");
      }).join(""),
      '</div>',
      '<div class="panel replenish-pool-panel">',
      '<div class="replenish-pool-title">' + text.basePool + '</div>',
      passiveRows.map(function (row) {
        return [
          '<button type="button" class="pool-chip level-' + app.escapeHtml(String(row.sort || "")) + '" data-level="' + app.escapeHtml(row.level || "") + '">',
          '<span class="mix-icon">' + layerGlyph(row.sort) + '</span>',
          '<span class="pool-chip-title">' + app.escapeHtml(row.level || "") + renderLevelHelp(row.level || "") + '</span>',
          '<strong>' + formatNumber(row.sku_count) + '</strong>',
          '<small>' + text.replenishQty + ' ' + formatNumber(row.replenish_qty) + '</small>',
          '</button>'
        ].join("");
      }).join(""),
      '<button type="button" class="pool-chip moq-warning-chip' + (state.moq_status === "below_minimum" || state.level === LEVEL_BELOW_MOQ ? " active" : "") + '" data-moq-status="below_minimum">',
      '<span class="mix-icon">!</span>',
      '<span class="pool-chip-title">' + text.moqWarning + '</span>',
      '<strong>' + formatNumber((payload.summary || {}).moq_warning_count || 0) + '</strong>',
      ((payload.summary || {}).regular_suggestions || []).length ?
        '<small>' + text.calculatedReplenishQty + ' ' + formatNumber((payload.summary || {}).moq_warning_calculated_qty || 0) + '</small>' :
        '<small>' + text.replenishQty + ' ' + formatNumber((payload.summary || {}).moq_warning_calculated_qty || 0) + '</small>',
      '</button>',
      '<div class="pool-note">' + text.skuCount + ' ' + formatNumber((payload.summary || {}).all_msku_count || (payload.summary || {}).sku_count) + '</div>',
      '</div>'
    ].join("");
    Array.from(elements.layerVizGrid.querySelectorAll("[data-moq-status]")).forEach(function (node) {
      node.addEventListener("click", function () {
        state.moq_status = "below_minimum";
        state.level = "all";
        state.category = "all";
        state.decision_path = "all";
        state.page = 1;
        render();
      });
    });
    Array.from(elements.layerVizGrid.querySelectorAll("[data-category]")).forEach(function (node) {
      node.addEventListener("click", function (event) {
        event.preventDefault();
        event.stopPropagation();
        var category = this.dataset.category;
        selectLayerDetails(this.dataset.level, state.category === category ? "all" : category, state.decision_path);
      });
    });
    Array.from(elements.layerVizGrid.querySelectorAll("[data-path]")).forEach(function (node) {
      node.addEventListener("click", function (event) {
        event.stopPropagation();
        var path = this.dataset.path;
        selectLayerDetails(this.dataset.pathLevel, state.category, state.decision_path === path ? "all" : path);
      });
    });
    Array.from(elements.layerVizGrid.querySelectorAll("[data-flow-type]")).forEach(function (node) {
      node.addEventListener("click", function (event) {
        event.preventDefault();
        event.stopPropagation();
        openLevelFlowDrawer(this.dataset.flowLevel || "all", this.dataset.flowType || "all");
      });
    });
    Array.from(elements.layerVizGrid.querySelectorAll("[data-level]:not([data-category])")).forEach(function (node) {
      node.addEventListener("click", function (event) {
        if (event.target.closest(".layer-help, .layer-category-mix button")) return;
        selectLayerDetails(this.dataset.level || "all", "all");
      });
      node.addEventListener("keydown", function (event) {
        if (event.target !== this || (event.key !== "Enter" && event.key !== " ")) return;
        event.preventDefault();
        selectLayerDetails(this.dataset.level || "all", "all");
      });
    });
  }

  function selectLayerDetails(level, category, path) {
    state.decision_path = path || "all";
    state.level = level || "all";
    state.category = category || "all";
    state.moq_status = "all";
    state.page = 1;
    render();
    window.setTimeout(function () {
      var detailSection = elements.tableWrap && elements.tableWrap.closest(".dashboard-section");
      if (detailSection) detailSection.scrollIntoView({ behavior: "smooth", block: "start" });
    }, 0);
  }

  function renderLevelHelp(level, regular) {
    var lines = (LEVEL_HELP[level] || []).slice();
    if ([LEVEL_URGENT, LEVEL_SUGGESTED, LEVEL_PLANNED].indexOf(level) >= 0) {
      lines = lines.concat(regular ? REGULAR_DAILY_HELP : DAILY_SALES_HELP, FLOW_HELP);
    }
    if (!lines.length) return "";
    var body = lines.map(function (line) {
      return '<span>' + app.escapeHtml(line) + '</span>';
    }).join("");
    return [
      '<span class="layer-help" tabindex="0" aria-label="' + app.escapeHtml(lines.join(" ")) + '">',
      '<span class="layer-help-icon">?</span>',
      '<span class="layer-help-popover" role="tooltip">' + body + '</span>',
      '</span>'
    ].join("");
  }

  function renderCategoryMix(rows, total, level) {
    var itemMap = {};
    (rows || []).forEach(function (row) {
      if (!row || !row.category) return;
      itemMap[row.category] = row;
    });
    var orderedItems = CATEGORY_MIX_ORDER.map(function (category) {
      return itemMap[category] || {category: category, sku_count: 0};
    });
    var extraItems = (rows || []).filter(function (row) {
      return row && row.category && CATEGORY_MIX_ORDER.indexOf(row.category) < 0;
    });
    var items = orderedItems.concat(extraItems);
    var denominator = Number(total || 0) || items.reduce(function (sum, row) {
      return sum + Number(row.sku_count || 0);
    }, 0) || 1;
    return '<span class="layer-category-mix"><span class="mix-label">本链接角色 · ' + state.category_period_days + '天</span>' + items.sort(categoryOrder).map(function (row) {
      var count = Number(row.sku_count || 0);
      var category = row.category || "-";
      var active = state.category === category ? " active" : "";
      return '<button type="button" class="' + categoryTone(category) + active + '" aria-pressed="' + Boolean(active) + '"' +
        (count || active ? '' : ' disabled') + ' data-level="' + app.escapeHtml(level || "all") + '" data-category="' + app.escapeHtml(category) + '">' + app.escapeHtml(category) + ' ' + formatNumber(count) + '<b>' + formatPercent(count / denominator) + '</b></button>';
    }).join("") + '</span>';
  }

  function renderPathMix(rows, level) {
    return '<span class="layer-category-mix path-mix"><span class="mix-label">补货路径</span>' + rows.map(function (row) {
      var active = state.decision_path === row.path;
      var label = PATH_NAMES[row.path];
      var detail = row.count ? '<b>有量 ' + formatNumber(row.positive) + '</b>' : '';
      return '<button type="button" class="' + (active ? 'active' : '') + '" data-path="' + app.escapeHtml(row.path) +
        '" data-path-level="' + app.escapeHtml(level) + '" aria-pressed="' + active + '"' + (row.count || active ? '' : ' disabled') +
        '>' + app.escapeHtml(label) + ' ' + formatNumber(row.count) + detail + '</button>';
    }).join("") + '</span>';
  }

  function categoryTone(category) {
    if (category === "明星产品") return "positive";
    if (category === "潜力产品") return "band-low";
    if (category === "瘦狗产品") return "warning";
    if (category === "问题产品") return "negative";
    return "neutral";
  }

  function categoryOrder(a, b) {
    var order = {"明星产品": 1, "潜力产品": 2, "瘦狗产品": 3, "问题产品": 4};
    return (order[a.category] || 9) - (order[b.category] || 9);
  }

  function renderFlowChips(row) {
    // Movement compares entire levels across snapshots. A path is specific to one snapshot.
    if (state.decision_path !== "all" || (meta.levels || []).some(function (item) {
      return item.regular_only && item.key === state.level;
    })) return "";
    var flow = row.flow || {};
    var level = row.level || "";
    var chips = [
      [text.flowChange, Number(flow.delta_count || 0), "all"],
      [text.flowIn, Number(flow.in_count || 0), "\u6d41\u5165"],
      [text.flowOut, Number(flow.out_count || 0), "\u6d41\u51fa"],
      [text.flowExit, Number(flow.exit_count || 0), "\u9000\u51fa"],
      [text.flowNew, Number(flow.new_count || 0), "\u65b0\u589e"]
    ];
    return '<span class="level-flow-chips">' + chips.map(function (chip) {
      var value = chip[1];
      var signed = chip[2] === "all";
      var tone = value > 0 ? "up" : (value < 0 ? "down" : "flat");
      var label = signed ? signedNumber(value) : formatNumber(value, 0);
      return [
        '<button type="button" class="level-flow-chip ' + tone + '" data-flow-level="' + app.escapeHtml(level) + '" data-flow-type="' + app.escapeHtml(chip[2]) + '">',
        '<span>' + app.escapeHtml(chip[0]) + '</span>',
        '<strong>' + app.escapeHtml(label) + '</strong>',
        '</button>'
      ].join("");
    }).join("") + '</span>';
  }

  function openLevelFlowDrawer(level, flowType) {
    flowDrawer.open = true;
    flowDrawer.level = level || "all";
    flowDrawer.flow_type = flowType || "all";
    elements.flowDrawer.hidden = false;
    elements.flowDrawerMask.hidden = false;
    elements.flowDrawer.setAttribute("aria-hidden", "false");
    elements.flowDrawerTitle.textContent = flowDrawer.level === "all" ? text.flowDetail : flowDrawer.level + " - " + text.flowDetail;
    elements.flowDrawerSubtitle.textContent = text.loading;
    elements.flowSummaryGrid.innerHTML = "";
    elements.flowSankeyChart.innerHTML = "";
    elements.flowDetailWrap.innerHTML = '<div class="empty-state compact">' + text.loading + '</div>';
    fetchLevelFlow();
  }

  function closeFlowDrawer() {
    if (!elements.flowDrawer) return;
    flowDrawer.open = false;
    elements.flowDrawer.hidden = true;
    elements.flowDrawerMask.hidden = true;
    elements.flowDrawer.setAttribute("aria-hidden", "true");
    if (flowDrawer.chart) {
      flowDrawer.chart.dispose();
      flowDrawer.chart = null;
    }
  }

  function fetchLevelFlow() {
    var level = flowDrawer.level;
    var flowType = flowDrawer.flow_type;
    app.apiGet("/api/replenishment/level-flow", {
      snapshot_date: state.snapshot_date,
      level: level,
      flow_type: flowType,
      category: state.category,
      site: state.site,
      store: state.store,
      keyword: state.keyword,
      category_period_days: state.category_period_days
    }).then(function (payload) {
      if (!flowDrawer.open || flowDrawer.level !== level || flowDrawer.flow_type !== flowType) return;
      renderFlowDrawer(payload);
    }).catch(function (error) {
      console.error(error);
      elements.flowDetailWrap.innerHTML = '<div class="empty-state compact">' + text.loadFailed + '</div>';
    });
  }

  function renderFlowDrawer(payload) {
    var dates = payload.dates || {};
    elements.flowDrawerSubtitle.textContent = (dates.prev_date || "--") + " \u2192 " + (dates.cur_date || "--");
    renderFlowSummary(payload.summary || {});
    renderFlowSankey(payload.sankey || {}, payload.summary || {});
    renderFlowDetailTable(payload.items || []);
  }

  function renderFlowSummary(summary) {
    var cards = [
      [text.skuInfo, formatNumber(summary.sku_count, 0)],
      [text.flowIn, formatNumber(summary.in_count, 0)],
      [text.flowOut, formatNumber(summary.out_count, 0)],
      [text.flowExit, formatNumber(summary.exit_count, 0)],
      [text.flowNew, formatNumber(summary.new_count, 0)],
      [text.replenishQty, signedNumber(summary.replenish_qty_delta || 0)],
      [text.replenishValue, signedCurrency(summary.replenish_cost_delta || 0)]
    ];
    elements.flowSummaryGrid.innerHTML = cards.map(function (card) {
      return '<div class="country-summary-card"><span>' + app.escapeHtml(card[0]) + '</span><strong>' + app.escapeHtml(card[1]) + '</strong></div>';
    }).join("");
  }

  function renderFlowSankey(sankey, summary) {
    if (typeof echarts === "undefined" || !elements.flowSankeyChart) return;
    var chartData = enrichFlowSankey(sankey, summary);
    if (flowDrawer.chart) flowDrawer.chart.dispose();
    flowDrawer.chart = echarts.init(elements.flowSankeyChart);
    flowDrawer.chart.setOption({
      backgroundColor: "#ffffff",
      tooltip: {
        trigger: "item",
        formatter: function (params) {
          if (!params.data || params.data.source == null) {
            return [
              app.escapeHtml(params.name || ""),
              "<br/>SKU\uff1a" + formatNumber(params.data && params.data.flow_count, 0),
              "<br/>\u5360\u6bd4\uff1a" + formatPercent(params.data && params.data.flow_percent)
            ].join("");
          }
          return [
            app.escapeHtml(params.data.source + " \u2192 " + params.data.target),
            "<br/>SKU\u6570\uff1a" + formatNumber(params.data.value, 0),
            "<br/>\u8865\u8d27\u6570\u91cf\uff1a" + formatNumber(params.data.replenish_qty, 0),
            "<br/>\u8865\u8d27\u8d27\u503c\uff1a" + formatCurrency(params.data.replenish_cost)
          ].join("");
        }
      },
      series: [{
        type: "sankey",
        left: 84,
        right: 128,
        top: 22,
        bottom: 24,
        nodeWidth: 16,
        nodeGap: 14,
        layoutIterations: 0,
        draggable: false,
        label: {
          color: "#10213a",
          fontWeight: 700,
          align: "center",
          lineHeight: 16,
          overflow: "break",
          width: 72,
          formatter: function (params) {
            return params.data && params.data.flow_label ? params.data.flow_label : params.name;
          }
        },
        itemStyle: { borderColor: "rgba(255,255,255,0.95)", borderWidth: 1 },
        lineStyle: { color: "gradient", opacity: 0.22, curveness: 0.5 },
        emphasis: { focus: "adjacency" },
        data: chartData.nodes,
        links: chartData.links
      }]
    });
    window.setTimeout(function () {
      if (flowDrawer.chart) flowDrawer.chart.resize();
    }, 80);
  }

  function enrichFlowSankey(sankey, summary) {
    var nodes = sankey.nodes || [];
    var links = sankey.links || [];
    var nodeTotals = {};
    var denominator = Number((summary || {}).sku_count || 0);
    links.forEach(function (link) {
      var value = Number(link.value || 0);
      if (link.source) nodeTotals[link.source] = (nodeTotals[link.source] || 0) + value;
      if (link.target) nodeTotals[link.target] = (nodeTotals[link.target] || 0) + value;
    });
    return {
      nodes: nodes.map(function (node) {
        var count = Number(nodeTotals[node.name] || 0);
        var percent = denominator ? count / denominator : 0;
        return Object.assign({}, node, {
          flow_count: count,
          flow_percent: percent,
          flow_label: node.name
        });
      }),
      links: links
    };
  }

  function renderFlowDetailTable(rows) {
    if (!rows.length) {
      elements.flowDetailWrap.innerHTML = '<div class="empty-state compact">\u6682\u65e0\u6d41\u8f6c\u660e\u7ec6</div>';
      return;
    }
    elements.flowDetailWrap.innerHTML = '<div id="flowDetailAgGrid"></div>';
    window.kanbanGrid.makeGrid("flowDetailAgGrid", {
      rowData: rows,
      rowHeight: 52,
      domLayout: "normal",
      columnDefs: [
        { headerName: "MSKU / SKU", field: "msku", pinned: "left", width: 150, cellRenderer: function (params) { return window.kanbanGrid.subCell(params.data.msku || "-", params.data.sku || ""); } },
        { headerName: text.store, field: "store", width: 120 },
        { headerName: text.site, field: "country", width: 110 },
        { headerName: text.prevLevel, field: "prev_level", width: 120 },
        { headerName: text.curLevel, field: "cur_level", width: 120 },
        { headerName: text.flowDetail, field: "flow_type", width: 96, cellRenderer: function (params) { return '<span class="status-pill">' + app.escapeHtml(params.value || "") + '</span>'; } },
        { headerName: text.flowReason, field: "reason", width: 122 },
        numberColumn("\u6628\u652f\u6491\u5929", "prev_support_days", 112, 2),
        numberColumn("\u4eca\u652f\u6491\u5929", "cur_support_days", 112, 2),
        numberColumn("\u6628\u8865\u8d27\u6570", "prev_replenish_qty", 112, 0),
        numberColumn("\u4eca\u8865\u8d27\u6570", "cur_replenish_qty", 112, 0),
        { headerName: "\u6628\u8865\u8d27\u8d27\u503c", field: "prev_replenish_cost", width: 132, type: "numericColumn", cellRenderer: function (params) { return formatCurrency(params.value); } },
        { headerName: "\u4eca\u8865\u8d27\u8d27\u503c", field: "cur_replenish_cost", width: 132, type: "numericColumn", cellRenderer: function (params) { return formatCurrency(params.value); } }
      ]
    });
  }

  function renderTabs(payload) {
    var rows = payload.level_summary || [];
    var allButton = '<button type="button" class="' + (state.level === "all" ? "active" : "") + '" data-level="all">' + text.all + '</button>';
    elements.levelTabs.innerHTML = [allButton].concat(rows.map(function (row) {
      return '<button type="button" class="' + (state.level === row.level ? "active" : "") + '" data-level="' + app.escapeHtml(row.level) + '">' + app.escapeHtml(row.level) + ' &middot; ' + formatNumber(row.sku_count) + '</button>';
    })).join("");
    Array.from(elements.levelTabs.querySelectorAll("[data-level]")).forEach(function (node) {
      node.addEventListener("click", function () {
        selectLayerDetails(this.dataset.level || "all", "all");
      });
    });
  }

  function fallbackCopyText(value) {
    return new Promise(function (resolve, reject) {
      var textarea = document.createElement("textarea");
      textarea.value = value;
      textarea.setAttribute("readonly", "");
      textarea.style.position = "fixed";
      textarea.style.opacity = "0";
      document.body.appendChild(textarea);
      textarea.select();
      try {
        if (document.execCommand("copy")) resolve();
        else reject(new Error("copy command failed"));
      } catch (error) {
        reject(error);
      } finally {
        document.body.removeChild(textarea);
      }
    });
  }

  function copyText(value) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(value).catch(function () {
        return fallbackCopyText(value);
      });
    }
    return fallbackCopyText(value);
  }

  function copyReplenishmentCode(button) {
    if (!button) return;
    var value = String(button.dataset.copyValue || "").trim();
    var kind = String(button.dataset.replenishmentCopy || "").toUpperCase();
    if (!value) return;
    var defaultLabel = "复制 " + kind + " " + value;
    copyText(value).then(function () {
      button.classList.add("is-success");
      button.setAttribute("aria-label", kind + " " + value + " 已复制");
      button.title = "已复制";
    }).catch(function () {
      button.classList.add("is-error");
      button.setAttribute("aria-label", kind + " " + value + " 复制失败");
      button.title = "复制失败";
    }).then(function () {
      window.setTimeout(function () {
        button.setAttribute("aria-label", defaultLabel);
        button.title = "复制 " + kind;
        button.classList.remove("is-success", "is-error");
      }, 1200);
    });
  }

  function renderReplenishmentCopyButton(kind, value) {
    if (!value) return "";
    var label = String(kind || "").toUpperCase();
    return '<button type="button" class="replenishment-code-copy" data-replenishment-copy="' +
      app.escapeHtml(String(kind || "")) + '" data-copy-value="' + app.escapeHtml(value) +
      '" aria-label="复制 ' + app.escapeHtml(label + " " + value) + '" title="复制 ' +
      app.escapeHtml(label) + '"><svg class="replenishment-copy-icon" viewBox="0 0 16 16" aria-hidden="true" focusable="false">' +
      '<rect x="5" y="5" width="8" height="8" rx="1"></rect><path d="M3 10V3h7"></path></svg></button>';
  }

  function renderReplenishmentCodeCell(params) {
    var row = params.data || {};
    var msku = String(row.msku || "").trim();
    var sku = String(row.sku || "").trim();
    return '<span class="replenishment-code-cell"><span class="replenishment-code-line replenishment-code-primary">' +
      '<span class="replenishment-code-value">' + app.escapeHtml(msku || "-") + '</span>' +
      renderReplenishmentCopyButton("msku", msku) + '</span>' +
      '<span class="replenishment-code-line replenishment-code-secondary"><span class="replenishment-code-value">' +
      app.escapeHtml(sku || "-") + '</span>' + renderReplenishmentCopyButton("sku", sku) + '</span></span>';
  }

  function formatLeadTimeMetric(value, digits, suffix) {
    if (value === null || value === undefined || value === "") return "-";
    return formatNumber(value, digits) + (suffix || "");
  }

  function leadTimeStatusLabel(value) {
    if (value === "configured") return "已配置";
    if (value === "unconfigured") return "未配置（0天）";
    return value || "-";
  }

  function renderLeadTimeCell(params) {
    var row = params.data || {};
    var supportDays = row.support_days;
    var leadDays = row.effective_purchase_lead_days;
    var arrivalDays = row.arrival_inventory_support_days;
    var unconfigured = row.purchase_lead_status === "unconfigured";
    var calculable = Number(row.daily_sales || 0) > 0 &&
      supportDays !== null && supportDays !== undefined &&
      arrivalDays !== null && arrivalDays !== undefined;
    var riskClass = !calculable || unconfigured
      ? "neutral"
      : Number(row.lead_time_stockout_flag || 0) === 1 ? "danger" : "safe";
    var riskText = !calculable
      ? "无法计算"
      : unconfigured
        ? "未配置"
        : riskClass === "danger"
          ? "预计断货" + formatLeadTimeMetric(row.lead_time_stockout_days, 2, "天")
          : "安全";
    var leadText = unconfigured
      ? "未配置（0天）"
      : "交期" + formatLeadTimeMetric(leadDays, 0, "天");
    var arrivalText = formatLeadTimeMetric(arrivalDays, 2, "天");
    return [
      '<button type="button" class="replenishment-lead-time-cell" data-lead-time-key="' + app.escapeHtml(row._lead_time_key || "") + '" aria-label="查看交期影响明细">',
      '<span class="lead-time-primary"><strong>' + (calculable ? formatLeadTimeMetric(supportDays, 2, "天") : "-") + '</strong>',
      '<i class="lead-time-risk ' + riskClass + '">' + app.escapeHtml(riskText) + '</i></span>',
      '<small>' + app.escapeHtml(leadText) + ' → 到货<span class="' + (Number(arrivalDays) < 0 ? "is-negative" : "") + '">' + app.escapeHtml(arrivalText) + '</span></small>',
      '</button>'
    ].join("");
  }

  function renderReplenishmentLevelCell(params) {
    var value = params.value || '';
    var classes = 'status-pill replenishment-level-badge level-' + app.escapeHtml(String((params.data || {}).level_sort || ''));
    if (value === '可售紧张，暂不新增补货') {
      return '<span class="' + classes + '" title="' + app.escapeHtml(value) + '"><strong>可售紧张</strong><small>暂不新增补货</small></span>';
    }
    return '<span class="' + classes + '" title="' + app.escapeHtml(value) + '">' + app.escapeHtml(value) + '</span>';
  }

  function renderTable(payload) {
    var rows = payload.items || [];
    var regular = (payload.summary && payload.summary.regular_suggestions || []).length > 0;
    closeLeadTimePopover();
    window.replenishmentLeadTimeRowMap = {};
    if (!rows.length) {
      elements.tableWrap.innerHTML = '<div class="empty-state compact">' + text.noRows + '</div>';
      return;
    }
    rows.forEach(function (row, index) {
      row._lead_time_key = "lead-time-" + index;
      window.replenishmentLeadTimeRowMap[row._lead_time_key] = row;
    });
    var categoryPeriod = state.category_period_days;
    window.replenishmentCountryRowMap = rows.reduce(function (map, row) {
      map[countryRowKey(row)] = row;
      return map;
    }, {});
    elements.tableWrap.innerHTML = '<div id="replenishmentAgGrid"></div>';
    window.kanbanGrid.makeGrid("replenishmentAgGrid", {
      rowData: rows,
      domLayout: "normal",
      rowHeight: 62,
      overlayNoRowsTemplate: '<span class="ag-empty-copy">' + app.escapeHtml(text.noRows) + '</span>',
      onFilterChanged: handleGridFilterChanged,
      columnDefs: [
        { headerName: text.level, field: "level", pinned: "left", width: 138, minWidth: 132, maxWidth: 190, sort: colSort("level"), cellClass: 'replenishment-level-cell', tooltipField: 'level', cellRenderer: renderReplenishmentLevelCell },
        { headerName: '当前可售天数', field: 'preview_support_days', width: 140, sortable: false, tooltipField: 'calculation_reason', cellRenderer: function (params) { return params.value == null ? '—' : formatNumber(params.value, 2); } },
        { headerName: '总库存可支撑天数', field: 'support_days', colId: 'total_support_days', width: 174, sortable: false, type: 'numericColumn', headerTooltip: '总库存可支撑天数＝采购库存池÷补货日销。包含FBA可用、FBA在途、本地库存池、海外仓可用及海外仓在途。历史快照按当时已采集范围展示。', cellRenderer: function (params) { return params.value == null ? '—' : formatNumber(params.value, 2); } },
        { headerName: "MSKU / SKU", field: "msku", pinned: "left", width: 178, sort: colSort("msku"), cellRenderer: renderReplenishmentCodeCell },
        { headerName: '补货路径 / 未补原因', field: 'regular_route', width: 218, sortable: false,
          valueGetter: function (params) { return params.data && window.replenishmentDecision.decision(params.data)?.label; },
          tooltipValueGetter: function (params) { return params.data && window.replenishmentDecision.decision(params.data)?.reason; },
          headerTooltip: '点击查看销售角色、试销采购资格、到货库存和起订量。分层反映可售情况，可执行采购量还需通过其他条件。', cellRenderer: renderDecisionLink },
        { headerName: text.store, field: "store", width: 130, sort: colSort("store") },
        { headerName: text.site, field: "country", width: 110, sort: colSort("country") },
        { headerName: "库容预警", field: "capacity_status_label", width: 240, sortable: false, tooltipField: "capacity_tooltip", tooltipComponent: CapacityTooltip, headerTooltip: "自动匹配商品仓储类型，比较本行和店铺同类型的全量补货体积与剩余库容。悬停查看体积、剩余及超出量；只预警，不改补货数量。", cellRenderer: renderDashCell },
        { headerName: text.countryPerformance, field: "country_summary", width: 188, cellRenderer: renderCountrySummaryCell },
        { headerName: text.listingTags, field: "listing_tags", width: 190, minWidth: 150, maxWidth: 260, sort: colSort("listing_tags"), tooltipField: "listing_tags", cellClass: "ag-truncate-column listing-tags-column", cellRenderer: renderDashCell },
        { headerName: text.productTags, field: "product_tags", width: 190, minWidth: 150, maxWidth: 260, sortable: false, tooltipField: "product_tags", headerTooltip: "本地产品当前标签，历史补货结果也展示当前标签", cellClass: "ag-truncate-column listing-tags-column", cellRenderer: renderDashCell },
        numberColumn(text.dailySales, "daily_sales", 120, 2),
        { headerName: '常规补货判定说明', field: 'regular_reason', width: 258, hide: !regular, sortable: false, tooltipField: 'regular_reason', cellClass: 'ag-truncate-column', cellRenderer: renderDashCell },
        { headerName: '销售状态', field: 'sales_status', width: 146, hide: !regular, sortable: false,
          cellRenderer: function (params) {
            if (params.data.regular_rule_version && params.data.replenish_qty > 0 && params.value === '停售中') return '<span class="status-pill warning">停售 · 理论量</span>';
            return renderDashCell(params);
          } },
        numberColumn(categoryPeriod + text.periodSalableDailySales, "category_daily_sales_30d", 158, 2),
        { headerName: categoryPeriod + text.periodProfitRate, field: "profit_rate_30d", width: 120, type: "numericColumn", sort: colSort("profit_rate_30d"), cellRenderer: function (params) { return window.kanbanGrid.percent(params.value, 2); } },
        { headerName: "本链接销售角色 · 90天", field: "category", width: 188, sort: colSort("category"), headerTooltip: "按近 90 个自然日统计本链接的整体销售角色。常规补货资格、跟卖合并结果见常规补货路径和判定说明。" },
        {
          headerName: "总库存 / 交期",
          field: "support_days",
          width: 176,
          minWidth: 166,
          maxWidth: 196,
          type: "numericColumn",
          sort: colSort("support_days"),
          cellRenderer: renderLeadTimeCell
        },
        numberColumn(text.available, "available_total", 104, 0),
        { headerName: "FBA可售库存（件）", field: "afn_fulfillable_quantity", width: 152, type: "numericColumn", sort: colSort("afn_fulfillable_quantity"), headerTooltip: "当前链接的FBA可售库存，与当前可售天数使用同一可售库存口径。", cellRenderer: function (params) { return params.value == null ? "—" : formatNumber(params.value, 0); } },
        numberColumn(text.inTransit, "stock_up_num", 104, 0),
        numberColumn(text.local, "local_quantity", 104, 0),
        { headerName: "海外仓可用（件）", field: "oversea_valid_quantity", width: 154, type: "numericColumn", sort: colSort("oversea_valid_quantity"), headerTooltip: "纳入补货采购库存池，与FBA在途及本地库存分开计算；旧快照未采集时显示—。", cellRenderer: function (params) { return params.value == null ? "—" : formatNumber(params.value, 0); } },
        { headerName: "海外仓在途（件）", field: "oversea_shipping_quantity", width: 154, type: "numericColumn", sort: colSort("oversea_shipping_quantity"), headerTooltip: "纳入补货采购库存池，与FBA在途及本地库存分开计算；旧快照未采集时显示—。", cellRenderer: function (params) { return params.value == null ? "—" : formatNumber(params.value, 0); } },
        numberColumn(text.purchasePlan, "purchase_plan_quantity", 118, 0),
        numberColumn(text.sales30d, "sales_30d", 110, 0),
        numberColumn(text.needQty, "need_qty", 120, 2),
        numberColumn(text.calculatedReplenishQty, "calculated_replenish_qty", 132, 0),
        numberColumn(text.supplierMoq, "supplier_moq", 118, 0),
        numberColumn(text.moqShortfall, "moq_shortfall_qty", 112, 0),
        { headerName: text.moqStatus, field: "moq_status", width: 128, cellRenderer: function (params) { return '<span class="status-pill moq-' + app.escapeHtml(params.value || "") + '">' + app.escapeHtml(moqStatusLabel(params.value)) + '</span>'; } },
        numberColumn(text.replenishQty, "replenish_qty", 122, 0),
        { headerName: "来源剩余库容(m³)", field: "capacity_remaining_m3", width: 156, sortable: false, type: "numericColumn", tooltipField: "capacity_tooltip", tooltipComponent: CapacityTooltip, cellRenderer: function (params) { return params.value == null ? "—" : formatNumber(params.value, 6); } },
        { headerName: "本行补货体积估算(m³)", field: "capacity_demand_volume_m3", width: 178, sortable: false, type: "numericColumn", tooltipField: "capacity_tooltip", tooltipComponent: CapacityTooltip, cellRenderer: function (params) { return params.value == null ? "—" : formatNumber(params.value, 6); } },
        numberColumn(text.boxQty, "box_qty", 96, 0),
        { headerName: text.replenishValue, field: "cost", width: 132, type: "numericColumn", sort: colSort("cost"), cellRenderer: function (params) { return params.value == null ? "货值缺失" : formatCurrency(params.value); } },
        { headerName: text.followStatus, field: "follow_status", width: 112, sort: colSort("follow_status"), cellRenderer: function (params) { return '<span class="status-pill">' + app.escapeHtml(params.value || "") + '</span>'; } },
        { headerName: text.followOriginLink, field: "follow_origin_link", width: 142, sort: colSort("follow_origin_link"), tooltipField: "follow_origin_link", cellClass: "ag-truncate-column", cellRenderer: renderDashCell },
        { headerName: text.followedStatus, field: "followed_status", width: 118, sort: colSort("followed_status"), cellRenderer: function (params) { return '<span class="status-pill">' + app.escapeHtml(params.value || "") + '</span>'; } },
        { headerName: text.followedByLinks, field: "followed_by_links", width: 112, sort: colSort("followed_by_links"), tooltipField: "followed_by_links", cellRenderer: renderLinkSummaryCell },
        { headerName: text.replenishBlockReason, field: "replenish_block_reason", width: 136, sort: colSort("replenish_block_reason"), tooltipField: "replenish_block_reason", cellClass: "ag-truncate-column", cellRenderer: renderDashCell },
        { headerName: text.asinMergeStatus, field: "asin_merge_status", width: 118, sort: colSort("asin_merge_status"), cellRenderer: function (params) { return '<span class="status-pill">' + app.escapeHtml(params.value || "") + '</span>'; } },
        { headerName: text.asinMergeTarget, field: "asin_merge_target", width: 132, sort: colSort("asin_merge_target"), tooltipField: "asin_merge_target", cellClass: "ag-truncate-column", cellRenderer: renderDashCell },
        { headerName: text.asinMergeReason, field: "asin_merge_reason", width: 144, sort: colSort("asin_merge_reason"), tooltipField: "asin_merge_reason", cellClass: "ag-truncate-column", cellRenderer: renderDashCell },
        { headerName: text.margin, field: "margin_range", width: 146, sort: colSort("margin_range") }
      ],
      // AG Grid re-sorts each fetched page locally. Keep the server's missing-data tail.
      postSortRows: function (params) {
        params.nodes.sort(function (a, b) {
          return Number(a.data?.level_sort === 10) - Number(b.data?.level_sort === 10);
        });
      },
      onSortChanged: handleGridSortChanged
    });
  }

  function renderLinkSummaryCell(params) {
    var data = params.data || {};
    var value = params.value || "";
    if (!value) return "-";
    var count = Number(data.followed_by_count || 0);
    if (!count) {
      count = String(value).split("|").filter(function (part) { return part.trim(); }).length;
    }
    return app.escapeHtml(String(count)) + "个链接";
  }

  function renderDashCell(params) {
    return '<span class="ag-truncate-cell">' + app.escapeHtml(params.value || "-") + '</span>';
  }

  function CapacityTooltip() {}
  CapacityTooltip.prototype.init = function (params) {
    this.element = document.createElement("div");
    this.element.className = "ag-tooltip replenishment-capacity-tooltip";
    this.element.setAttribute("role", "tooltip");
    this.element.textContent = params.value || "";
    Object.assign(this.element.style, {
      width: "380px", maxWidth: "calc(100vw - 32px)", boxSizing: "border-box",
      whiteSpace: "pre-line", overflowWrap: "anywhere", padding: "12px 14px",
      background: "#ffffff", color: "#24364b", border: "1px solid #dce4ed",
      borderRadius: "8px", fontSize: "13px", lineHeight: "1.7",
      boxShadow: "0 6px 20px rgba(22, 42, 68, 0.14)"
    });
  };
  CapacityTooltip.prototype.getGui = function () { return this.element; };

  function renderCountrySummaryCell(params) {
    var data = params.data || {};
    var summary = data.country_summary || {};
    var countryCount = Number(summary.country_count || 0);
    var top = summary.top_countries || "";
    var label = countryCount ? (top || ("\u56fd\u5bb6 " + countryCount + " \u4e2a")) : "\u67e5\u770b\u660e\u7ec6";
    var key = countryRowKey(data);
    var hint = countryCount ? "30天销量最高" : "点击查看 7/14/30/90 天";
    if (data.regular_rule_version) hint = countryCount ? "30天销量最高 · 查看补货依据" : "查看补货依据与国家明细";
    return [
      '<button type="button" class="country-summary-button" data-country-detail="1" data-row-key="' + app.escapeHtml(key) + '">',
      '<span>' + app.escapeHtml(label) + '</span>',
      '<small>' + app.escapeHtml(hint) + '</small>',
      '</button>'
    ].join("");
  }

  function countryRowKey(row) {
    row = row || {};
    return [row.cur_date || "", row.country || "", row.store || "", row.msku || ""].map(function (part) {
      return encodeURIComponent(String(part));
    }).join("|");
  }

  function renderDecisionLink(params) {
    var row = params.data;
    var info = row && window.replenishmentDecision.decision(row);
    if (!info) return "—";
    var label = info.label;
    var note = window.replenishmentDecision.brief(row, info);
    return '<button type="button" class="rd-link rd-' + app.escapeHtml(info.kind) + (note ? ' rd-explained' : '') + '" data-country-detail="1" data-row-key="' +
      app.escapeHtml(countryRowKey(row)) + '" aria-label="' + app.escapeHtml(row.msku + " " + label + "，查看补货依据") +
      '">' + app.escapeHtml(label) + '<span aria-hidden="true"> ↗</span>' +
      (note ? '<small>' + app.escapeHtml(note) + '</small>' : '') + '</button>';
  }

  function showDetailPanel(decision) {
    elements.decisionView.setAttribute("aria-pressed", String(decision));
    elements.countriesView.setAttribute("aria-pressed", String(!decision));
    elements.regularDetail.hidden = !decision;
    elements.countryMetricsPanel.hidden = decision;
    elements.decisionScroll.scrollTop = 0;
    if (!decision && !countryDrawer.loaded) {
      countryDrawer.loaded = true;
      fetchCountryMetrics();
    }
  }

  function openCountryDrawer(row) {
    countryDrawer.previousFocus = document.activeElement;
    countryDrawer.loaded = false;
    countryDrawer.open = true;
    countryDrawer.row = row;
    countryDrawer.period_days = 30;
    countryDrawer.sort_field = "";
    countryDrawer.sort_dir = "";
    elements.countryDrawer.hidden = false;
    elements.countryDrawerMask.hidden = false;
    elements.countryDrawer.setAttribute("aria-hidden", "false");
    elements.countryDrawerTitle.textContent = [row.msku || "-", row.store || "-", row.country || "-"].join(" / ");
    elements.countryDrawerSubtitle.textContent = (row.sku || "") + (row.level ? (" · " + row.level) : "");
    var decision = !!window.replenishmentDecision.decision(row);
    elements.decisionKicker.textContent = decision ? "商品补货明细" : "国家明细";
    elements.decisionTabs.hidden = !decision;
    elements.regularDetail.replaceChildren();
    if (decision) window.replenishmentDecision.render(elements.regularDetail, row);
    showDetailPanel(decision);
    elements.countryDrawerCloseBtn.focus({preventScroll: true});
  }

  function closeCountryDrawer() {
    if (!elements.countryDrawer) return;
    countryDrawer.open = false;
    countryDrawer.row = null;
    elements.countryDrawer.hidden = true;
    elements.countryDrawerMask.hidden = true;
    elements.countryDrawer.setAttribute("aria-hidden", "true");
    if (countryDrawer.previousFocus && countryDrawer.previousFocus.isConnected) {
      countryDrawer.previousFocus.focus({preventScroll: true});
    }
    countryDrawer.previousFocus = null;
  }

  function fetchCountryMetrics() {
    var row = countryDrawer.row;
    if (!row) return;
    var request = countryDrawer.request = (countryDrawer.request || 0) + 1;
    elements.countrySummaryGrid.replaceChildren();
    renderCountryPeriodTabs();
    elements.countryMetricsWrap.innerHTML = '<div class="empty-state compact">' + text.loading + '</div>';
    app.apiGet("/api/replenishment/country-metrics", {
      snapshot_date: state.snapshot_date,
      site: row.country,
      store: row.store,
      msku: row.msku,
      period_days: countryDrawer.period_days,
      sort_field: countryDrawer.sort_field,
      sort_dir: countryDrawer.sort_dir
    }).then(function (payload) {
      if (countryDrawer.row !== row || request !== countryDrawer.request) return;
      renderCountrySummary(payload);
      renderCountryMetricsTable(payload);
    }).catch(function (error) {
      if (countryDrawer.row !== row || request !== countryDrawer.request) return;
      countryDrawer.loaded = false;
      console.error(error);
      elements.countryMetricsWrap.innerHTML = '<div class="empty-state compact">' + text.loadFailed + '</div>';
    });
  }

  function renderCountryPeriodTabs() {
    var periods = [7, 14, 30, 90];
    elements.countryPeriodTabs.innerHTML = periods.map(function (period) {
      var active = Number(countryDrawer.period_days) === period ? " active" : "";
      return '<button type="button" class="' + active + '" data-country-period="' + period + '">' + period + '\u5929</button>';
    }).join("");
  }

  function renderCountrySummary(payload) {
    var summary = payload.summary || {};
    var cards = [
      [text.countryCount, formatNumber(summary.country_count, 0)],
      [text.periodSales, formatNumber(summary.sales_qty, 0)],
      [text.periodAmount, formatCurrency(summary.sales_amount)],
      [text.periodMargin, window.kanbanGrid.percent(summary.order_gross_margin, 2)]
    ];
    elements.countrySummaryGrid.innerHTML = cards.map(function (card) {
      return [
        '<div class="country-summary-card">',
        '<span>' + app.escapeHtml(card[0]) + '</span>',
        '<strong>' + app.escapeHtml(card[1]) + '</strong>',
        '</div>'
      ].join("");
    }).join("");
  }

  function renderCountryMetricsTable(payload) {
    var rows = payload.items || [];
    if (!rows.length) {
      elements.countryMetricsWrap.innerHTML = '<div class="empty-state compact">\u6682\u65e0\u56fd\u5bb6\u660e\u7ec6</div>';
      return;
    }
    closeMarginPricePopover();
    window.replenishmentMarginPriceRowMap = {};
    rows.forEach(function (row, index) {
      row._margin_price_key = "margin-price-" + index;
      window.replenishmentMarginPriceRowMap[row._margin_price_key] = row;
    });
    elements.countryMetricsWrap.innerHTML = '<div id="countryMetricsAgGrid"></div>';
    window.kanbanGrid.makeGrid("countryMetricsAgGrid", {
      rowData: rows,
      rowHeight: 52,
      overlayNoRowsTemplate: '<span class="ag-empty-copy">\u6682\u65e0\u56fd\u5bb6\u660e\u7ec6</span>',
      columnDefs: [
        { headerName: "\u56fd\u5bb6", field: "country", pinned: "left", width: 92 },
        { headerName: "Listing SKU", field: "local_sku_list", width: 150, cellRenderer: function (params) { return '<span class="sku-list-cell">' + app.escapeHtml(params.value || "-") + '</span>'; } },
        countryNumberColumn(text.periodSales, "sales_qty", 100, 0),
        countryNumberColumn(text.listingPrice, "listing_price", 100, 2),
        {
          headerName: text.marginPrices,
          field: "margin_price_35",
          width: 126,
          type: "numericColumn",
          cellRenderer: renderMarginPriceCell
        },
        countryNumberColumn(text.salableDailySales, "salable_daily_sales", 110, 2),
        { headerName: text.salesAmount, field: "sales_amount", width: 116, type: "numericColumn", cellRenderer: function (params) { return formatCurrency(params.value); } },
        { headerName: text.profit, field: "order_gross_profit", width: 112, type: "numericColumn", cellRenderer: function (params) { return formatCurrency(params.value); } },
        { headerName: "\u8ba2\u5355\u6bdb\u5229\u7387", field: "order_gross_margin", width: 120, type: "numericColumn", cellRenderer: function (params) { return window.kanbanGrid.percent(params.value, 2); } },
        countryNumberColumn(text.avgRanking, "avg_ranking", 104, 0),
        countryNumberColumn(text.bestRanking, "best_ranking", 104, 0),
        countryNumberColumn(text.worstRanking, "worst_ranking", 104, 0),
        countryNumberColumn("Sessions", "sessions_total", 110, 0),
        { headerName: text.conversionRate, field: "conversion_rate", width: 104, type: "numericColumn", cellRenderer: function (params) { return window.kanbanGrid.percent(params.value, 2); } },
        { headerName: text.adSpend, field: "ad_spend", width: 112, type: "numericColumn", cellRenderer: function (params) { return formatCurrency(params.value); } },
        { headerName: text.adSales, field: "ad_sales", width: 116, type: "numericColumn", cellRenderer: function (params) { return formatCurrency(params.value); } },
        { headerName: "ACOS", field: "acos", width: 92, type: "numericColumn", cellRenderer: function (params) { return window.kanbanGrid.percent(params.value, 2); } },
        {
          headerName: "TACOS",
          field: "tacos",
          width: 96,
          type: "numericColumn",
          valueGetter: function (params) {
            var data = params.data || {};
            var salesAmount = Number(data.sales_amount || 0);
            return salesAmount ? Number(data.ad_spend || 0) / salesAmount : 0;
          },
          cellRenderer: function (params) { return window.kanbanGrid.percent(params.value, 2); }
        }
      ]
    });
  }

  function countryNumberColumn(label, field, width, digits) {
    return {
      headerName: label,
      field: field,
      width: width,
      type: "numericColumn",
      cellRenderer: function (params) { return '<strong class="ag-number-strong">' + formatNumber(params.value, digits) + '</strong>'; }
    };
  }

  function renderMarginPriceCell(params) {
    var data = params.data || {};
    var prices = Array.isArray(data.margin_prices) ? data.margin_prices : [];
    var defaultItem = prices.find(function (item) { return Number(item.target) === 35; }) || prices[0] || null;
    var value = defaultItem ? defaultItem.price : data.margin_price_35;
    if (!prices.length && !value) return '<span class="muted-cell">-</span>';
    var label = defaultItem ? defaultItem.label : "35\u6bdb\u5229";
    return [
      '<button type="button" class="margin-price-trigger" data-margin-price-key="' + app.escapeHtml(data._margin_price_key || "") + '" title="\u67e5\u770b\u5168\u90e8\u6bdb\u5229\u5b9a\u4ef7">',
      '<strong>' + formatNumber(value, 2) + '</strong>',
      '<span>' + app.escapeHtml(label) + '</span>',
      '<i aria-hidden="true">\u2304</i>',
      '</button>'
    ].join("");
  }

  function toggleMarginPricePopover(button, key) {
    if (marginPricePopover && marginPricePopover.dataset.key === key) {
      closeMarginPricePopover();
      return;
    }
    var row = window.replenishmentMarginPriceRowMap ? window.replenishmentMarginPriceRowMap[key] : null;
    var prices = row && Array.isArray(row.margin_prices) ? row.margin_prices : [];
    closeMarginPricePopover();
    if (!prices.length) return;
    marginPricePopover = document.createElement("div");
    marginPricePopover.className = "margin-price-popover";
    marginPricePopover.dataset.key = key;
    marginPricePopover.innerHTML = [
      '<table>',
      '<thead><tr><th>\u6bdb\u5229\u6863\u4f4d</th><th>\u5b9a\u4ef7</th></tr></thead>',
      '<tbody>',
      prices.map(function (item) {
        return '<tr><td>' + app.escapeHtml(item.label || "") + '</td><td>' + formatNumber(item.price, 2) + '</td></tr>';
      }).join(""),
      '</tbody>',
      '</table>'
    ].join("");
    document.body.appendChild(marginPricePopover);
    positionMarginPricePopover(button);
  }

  function positionMarginPricePopover(button) {
    if (!marginPricePopover) return;
    var rect = button.getBoundingClientRect();
    var width = marginPricePopover.offsetWidth || 220;
    var left = Math.min(Math.max(12, rect.left), window.innerWidth - width - 12);
    var top = rect.bottom + 8;
    if (top + marginPricePopover.offsetHeight > window.innerHeight - 12) {
      top = Math.max(12, rect.top - marginPricePopover.offsetHeight - 8);
    }
    marginPricePopover.style.left = left + "px";
    marginPricePopover.style.top = top + "px";
  }

  function closeMarginPricePopover() {
    if (!marginPricePopover) return;
    marginPricePopover.remove();
    marginPricePopover = null;
  }

  function toggleLeadTimePopover(button, key) {
    if (leadTimePopover && leadTimePopover.dataset.key === key) {
      closeLeadTimePopover();
      return;
    }
    var row = window.replenishmentLeadTimeRowMap ? window.replenishmentLeadTimeRowMap[key] : null;
    closeLeadTimePopover();
    if (!row) return;
    leadTimePopover = document.createElement("div");
    leadTimePopover.className = "lead-time-popover";
    leadTimePopover.dataset.key = key;
    leadTimePopover.innerHTML = [
      '<div class="lead-time-popover-head"><b>交期影响明细</b><span>' + app.escapeHtml(row.msku || "-") + '</span></div>',
      '<dl>',
      '<div><dt>采购交期</dt><dd>' + app.escapeHtml(formatLeadTimeMetric(row.effective_purchase_lead_days, 0, "天")) + '</dd></div>',
      '<div><dt>到货时支撑</dt><dd class="' + (Number(row.arrival_inventory_support_days) < 0 ? "is-negative" : "") + '">' + app.escapeHtml(formatLeadTimeMetric(row.arrival_inventory_support_days, 2, "天")) + '</dd></div>',
      '<div><dt>交期预计消耗</dt><dd>' + app.escapeHtml(formatLeadTimeMetric(row.lead_time_demand_qty, 2, "件")) + '</dd></div>',
      '<div><dt>到货预计库存</dt><dd class="' + (Number(row.arrival_inventory_qty) < 0 ? "is-negative" : "") + '">' + app.escapeHtml(formatLeadTimeMetric(row.arrival_inventory_qty, 2, "件")) + '</dd></div>',
      '<div><dt>预计断货天数</dt><dd>' + app.escapeHtml(formatLeadTimeMetric(row.lead_time_stockout_days, 2, "天")) + '</dd></div>',
      '<div><dt>交期状态</dt><dd>' + app.escapeHtml(leadTimeStatusLabel(row.purchase_lead_status)) + '</dd></div>',
      '</dl>'
    ].join("");
    document.body.appendChild(leadTimePopover);
    positionLeadTimePopover(button);
  }

  function positionLeadTimePopover(button) {
    if (!leadTimePopover) return;
    var rect = button.getBoundingClientRect();
    var width = leadTimePopover.offsetWidth || 280;
    var left = Math.min(Math.max(12, rect.left), window.innerWidth - width - 12);
    var top = rect.bottom + 8;
    if (top + leadTimePopover.offsetHeight > window.innerHeight - 12) {
      top = Math.max(12, rect.top - leadTimePopover.offsetHeight - 8);
    }
    leadTimePopover.style.left = left + "px";
    leadTimePopover.style.top = top + "px";
  }

  function closeLeadTimePopover() {
    if (!leadTimePopover) return;
    leadTimePopover.remove();
    leadTimePopover = null;
  }

  function numberColumn(label, field, width, digits) {
    return {
      headerName: label,
      field: field,
      width: width,
      type: "numericColumn",
      sort: colSort(field),
      cellRenderer: function (params) { return params.value == null ? '—' : '<strong class="ag-number-strong">' + formatNumber(params.value, digits) + '</strong>'; }
    };
  }

  function colSort(field) {
    return state.sort_field === field ? state.sort_dir : null;
  }

  function handleGridSortChanged(event) {
    var sortedColumn = (event.api.getColumnState() || []).find(function (column) { return column.sort; });
    var nextField = sortedColumn ? sortedColumn.colId : "";
    var nextDir = sortedColumn ? sortedColumn.sort : "";
    if ((state.sort_field || "") === nextField && (state.sort_dir || "") === nextDir) return;
    state.sort_field = nextField;
    state.sort_dir = nextDir;
    state.page = 1;
    render();
  }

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

  function exportReplenishment() {
    var params = new URLSearchParams();
    ["snapshot_date", "level", "category", "decision_path", "category_period_days", "site", "store", "keyword", "moq_status", "sort_field", "sort_dir"].forEach(function (key) {
      var value = state[key];
      if (value !== undefined && value !== null && value !== "" && value !== "all") params.set(key, value);
    });
    return requestReplenishmentExport(params);
  }

  function setExportButton(status, label, percent, rows) {
    var button = elements.exportReplenishmentBtn;
    var busy = status === "waiting" || status === "writing";
    button.disabled = busy || status === "done";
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
      elements.exportRetry.onclick = function () { requestReplenishmentExport(params); };
    } finally {
      if (stopProgress) stopProgress();
      clearTimeout(timeout);
    }
  }

  function handleGridFilterChanged(event) {
    var model = event.api.getFilterModel ? event.api.getFilterModel() : {};
    var nextCategory = filterModelValue(model.category);
    if (!nextCategory) nextCategory = "all";
    if (nextCategory === state.category) return;
    state.category = nextCategory;
    state.page = 1;
    render();
  }

  function filterModelValue(model) {
    if (!model) return "";
    if (Array.isArray(model.values) && model.values.length === 1) return model.values[0];
    if (typeof model.filter === "string") return model.filter;
    return "";
  }

  function toggleDatePicker() {
    if (elements.datePickerPanel.hidden) {
      datePickerMonth = monthStartFromValue(state.snapshot_date || ((meta || {}).dates || [])[0]);
      renderDatePicker();
      elements.datePickerPanel.hidden = false;
      elements.datePickerBtn.setAttribute("aria-expanded", "true");
    } else {
      closeDatePicker();
    }
  }

  function closeDatePicker() {
    elements.datePickerPanel.hidden = true;
    elements.datePickerBtn.setAttribute("aria-expanded", "false");
  }

  function selectDateValue(value) {
    if (!value || state.snapshot_date === value) {
      closeDatePicker();
      return;
    }
    state.snapshot_date = value;
    state.page = 1;
    datePickerMonth = monthStartFromValue(value);
    closeDatePicker();
    syncControls();
    render();
  }

  function renderDatePicker() {
    if (!elements.datePickerPanel) return;
    var availableDates = (meta || {}).dates || [];
    var availableMap = availableDates.reduce(function (map, value) {
      map[value] = true;
      return map;
    }, {});
    var month = datePickerMonth || monthStartFromValue(state.snapshot_date || availableDates[0]);
    var firstDay = new Date(month.getFullYear(), month.getMonth(), 1);
    var daysInMonth = new Date(month.getFullYear(), month.getMonth() + 1, 0).getDate();
    var leading = (firstDay.getDay() + 6) % 7;
    var todayValue = dateToValue(new Date());
    var cells = [];
    for (var blank = 0; blank < leading; blank += 1) {
      cells.push('<span class="calendar-day-spacer"></span>');
    }
    for (var day = 1; day <= daysInMonth; day += 1) {
      var date = new Date(month.getFullYear(), month.getMonth(), day);
      var value = dateToValue(date);
      var enabled = !!availableMap[value];
      var classes = ["calendar-day"];
      if (value === state.snapshot_date) classes.push("boundary");
      if (value === todayValue) classes.push("today");
      if (!enabled) classes.push("disabled");
      cells.push([
        '<button type="button" class="' + classes.join(" ") + '" data-date-value="' + app.escapeHtml(value) + '"' + (enabled ? "" : " disabled") + '>',
        day,
        '</button>'
      ].join(""));
    }
    elements.datePickerPanel.innerHTML = [
      '<div class="date-range-toolbar replenishment-calendar-toolbar">',
      '<button class="date-nav-button" type="button" data-date-action="-1" aria-label="上一月">&lsaquo;</button>',
      '<strong>' + app.escapeHtml(formatMonthTitle(month)) + '</strong>',
      '<button class="date-nav-button" type="button" data-date-action="1" aria-label="下一月">&rsaquo;</button>',
      '</div>',
      '<div class="calendar-month replenishment-calendar-month">',
      '<div class="calendar-weekdays">',
      ["一", "二", "三", "四", "五", "六", "日"].map(function (dayName) {
        return '<span class="calendar-weekday">' + dayName + '</span>';
      }).join(""),
      '</div>',
      '<div class="calendar-days">' + cells.join("") + '</div>',
      '</div>',
      '<div class="replenishment-calendar-foot">\u53ea\u663e\u793a\u5df2\u751f\u6210\u8865\u8d27\u7ed3\u679c\u7684\u65e5\u671f</div>'
    ].join("");
  }

  function parseDateValue(value) {
    var match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value || "");
    if (!match) return null;
    return new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
  }

  function monthStartFromValue(value) {
    var parsed = parseDateValue(value) || new Date();
    return new Date(parsed.getFullYear(), parsed.getMonth(), 1);
  }

  function shiftMonth(value, offset) {
    var month = value || monthStartFromValue("");
    return new Date(month.getFullYear(), month.getMonth() + offset, 1);
  }

  function formatMonthTitle(value) {
    return value.getFullYear() + "\u5e74" + String(value.getMonth() + 1).padStart(2, "0") + "\u6708";
  }

  function dateToValue(value) {
    return [
      value.getFullYear(),
      String(value.getMonth() + 1).padStart(2, "0"),
      String(value.getDate()).padStart(2, "0")
    ].join("-");
  }

  function renderPagination(payload) {
    state.page = payload.page || 1;
    state.page_size = normalizePageSize(payload.page_size ?? state.page_size);
    elements.pageSizeSelect.value = String(state.page_size);
    elements.paginationInfo.textContent = text.totalPrefix + formatNumber(payload.total || 0) + text.totalMiddle + state.page + " / " + (payload.total_pages || 1) + text.totalSuffix;
    elements.prevPageBtn.disabled = state.page <= 1;
    elements.nextPageBtn.disabled = state.page >= (payload.total_pages || 1);
    elements.paginationNumbers.innerHTML = '<span>' + state.page + '</span>';
  }

  function writeQuery() {
    var params = new URLSearchParams();
    Object.keys(state).forEach(function (key) {
      var value = state[key];
      if (value == null || value === "" || value === "all") return;
      params.set(key, String(value));
    });
    window.history.replaceState({}, "", window.location.pathname + (params.toString() ? "?" + params.toString() : ""));
  }

  function normalizePageSize(value) {
    if (value === "0" || value === 0) return 0;
    var pageSize = Number(value);
    return [20, 50, 100, 200, 500].includes(pageSize) ? pageSize : 50;
  }

  function formatNumber(value, digits) {
    var options = { maximumFractionDigits: typeof digits === "number" ? digits : 2 };
    if (typeof digits === "number") options.minimumFractionDigits = digits;
    return Number(value || 0).toLocaleString("zh-CN", options);
  }

  function formatCurrency(value) {
    return "\u00a5" + Number(value || 0).toLocaleString("zh-CN", { maximumFractionDigits: 2 });
  }

  function moqStatusLabel(value) {
    if (value === "below_minimum") return "\u4f4e\u4e8e MOQ";
    if (value === "met") return "\u5df2\u8fbe MOQ";
    if (value === "unconfigured") return "MOQ \u672a\u914d\u7f6e";
    if (value === "not_applicable") return "\u8865\u8d27\u6570\u91cf\u4e3a0";
    return "-";
  }

  function signedCurrency(value) {
    var amount = Number(value || 0);
    return (amount > 0 ? "+" : "") + formatCurrency(amount);
  }

  function signedNumber(value) {
    var amount = Number(value || 0);
    return (amount > 0 ? "+" : "") + amount.toLocaleString("zh-CN", { maximumFractionDigits: 0 });
  }

  function flowTypeLabel(value) {
    if (value === "\u65b0\u589e") return text.flowNew;
    if (value === "\u6d41\u5165") return text.flowIn;
    if (value === "\u6d41\u51fa") return text.flowOut;
    if (value === "\u9000\u51fa") return text.flowExit;
    if (value === "\u4fdd\u6301") return text.flowStay;
    return text.flowDetail;
  }

  function formatPercent(value) {
    return Number(value || 0).toLocaleString("zh-CN", {
      minimumFractionDigits: 1,
      maximumFractionDigits: 1,
      style: "percent"
    });
  }

  function layerGlyph(sort) {
    var key = Number(sort || 0);
    if (key === 1) return "\u6025";
    if (key === 2) return "\u5efa";
    if (key === 3) return "\u8ba1";
    if (key === 4) return "\u8db3";
    if (key === 5) return "0";
    if (key === 6) return "\u53f2";
    if (key === 7) return "\u8d77";
    if (key >= 10 && key <= 15) return ["缺", "并", "禁", "无", "角", "月"][key - 10];
    return "-";
  }
})();
