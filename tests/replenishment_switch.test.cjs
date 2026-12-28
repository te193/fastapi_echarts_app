const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const vm = require('node:vm');

test('SKU page size defaults to 50 and preserves the all-results setting', () => {
  const source = readFileSync('app/static/js/replenishment.js', 'utf8');
  const normalize = vm.runInNewContext('(' + source.slice(source.indexOf('  function normalizePageSize('),
    source.indexOf('  function formatNumber(')) + ')');
  for (const size of [0,20,50,100,200,500]) {
    assert.equal(normalize(String(size)),size);
    assert.equal(normalize(size),size);
  }
  for (const raw of [null,undefined,'','invalid','-1']) assert.equal(normalize(raw),50);
});

test('advance demand is rendered in the action panel, not the passive pool', () => {
  const source = readFileSync('app/static/js/replenishment.js', 'utf8');
  const fn = source.slice(source.indexOf('  function knownCost('), source.indexOf('  function renderLevelHelp('));
  const context = {elements:{layerVizGrid:{innerHTML:'',querySelectorAll:()=>[]}},state:{},text:{},LEVEL_BELOW_MOQ:'低于最小起订量',
    app:{escapeHtml:String},formatNumber:String,formatCurrency:String,
    layerGlyph:()=>'',renderFlowChips:()=>'',renderLevelHelp:()=>'',renderCategoryMix:()=>'',renderFlowMetrics:()=>'',renderFlowSummary:()=>''};
  vm.createContext(context);
  vm.runInContext(fn,context);
  context.renderLayerViz({summary:{},level_summary:[{sort:9,level:'提前补货',sku_count:1,replenish_qty:300,replenish_cost:600}]});
  const html=context.elements.layerVizGrid.innerHTML;
  const action=html.slice(0,html.indexOf('replenish-pool-panel'));
  assert.ok(action.includes('提前补货'));
  assert.ok(action.includes('300'));
  assert.ok(!html.slice(html.indexOf('replenish-pool-panel')).includes('pool-chip-title">提前补货'));
});

test('a failed older request cannot replace the newly selected page', async () => {
  const source = readFileSync('app/static/js/replenishment.js', 'utf8');
  const render = source.slice(source.indexOf('  function render() {'), source.indexOf('  function populateFilters()'));
  const pending = [];
  const context = {
    token: 0, meta: {}, state: {}, openMsku: 'YY075a', text: {loading: 'loading', loadFailed: 'failed'},
    countryDrawer: {open: true}, flowDrawer: {open: true},
    closeCountryDrawer() {context.countryDrawer.open = false;},
    closeFlowDrawer() {context.flowDrawer.open = false;},
    console: {error() {}}, elements: {tableWrap: {innerHTML: ''}, exportReplenishmentBtn: {dataset: {}}},
    app: {apiGet() {return new Promise((resolve, reject) => pending.push({resolve, reject}));}},
  };
  for (const name of ['writeQuery', 'populateFilters', 'syncControls', 'renderHeader',
    'renderSummary', 'renderRegularSummary', 'renderLayerViz', 'renderTabs', 'renderPagination']) context[name] = () => {};
  const opened = [];
  context.openCountryDrawer = row => opened.push(row.msku);
  context.renderTable = payload => {context.elements.tableWrap.innerHTML = payload.page;};
  vm.createContext(context);
  vm.runInContext(render, context);
  const button = context.elements.exportReplenishmentBtn;
  context.render();
  assert.ok(button.disabled && !context.batchReady);
  assert.ok(!context.countryDrawer.open && !context.flowDrawer.open);
  context.render();
  pending[1].resolve({page: 'page 2', batch_id: 'new', items: [{msku:'YY075a'}, {msku:'VMP_YY075a'}]});
  await new Promise(setImmediate);
  pending[0].reject(new Error('old request timeout'));
  await new Promise(setImmediate);
  assert.equal(context.elements.tableWrap.innerHTML, 'page 2');
  assert.deepEqual(opened, ['YY075a']);
  assert.equal(context.openMsku, '');
  assert.equal(context.publishedBatch, 'new');
  assert.ok(context.batchReady && !button.disabled);
  context.render();
  pending[2].reject(new Error('current request failure'));
  await new Promise(setImmediate);
  assert.match(context.elements.tableWrap.innerHTML, /failed/);
  assert.ok(button.disabled && !context.batchReady);
  context.render();
  context.render();
  button.dataset.state = "writing";
  pending[4].resolve({page: 'page 5', batch_id: 'latest'});
  pending[3].resolve({page: 'page 4', batch_id: 'old'});
  await new Promise(setImmediate);
  assert.equal(context.elements.tableWrap.innerHTML, 'page 5');
  assert.equal(context.publishedBatch, 'latest');
  assert.ok(context.batchReady && button.disabled, "an export is still running");
});

test("an earlier flow response cannot overwrite a reopened drawer", async () => {
  const src = readFileSync("app/static/js/replenishment.js", "utf8");
  const pending = [];
  const context = {
    flowDrawer: {open:true, level:"紧急补货", flow_type:"all"},
    publishedBatch:"first", state:{},
    elements:{flowDetailWrap:{innerHTML:""}},
    renderFlowDrawer(p) {context.elements.flowDetailWrap.innerHTML = p.name;},
    app:{apiGet(url, data) {return new Promise((resolve,reject)=>pending.push({data,resolve,reject}));}},
  };
  vm.createContext(context);
  vm.runInContext(src.slice(src.indexOf("  function fetchLevelFlow()"), src.indexOf("  function renderFlowDrawer(")), context);
  context.fetchLevelFlow();
  context.fetchLevelFlow();
  context.publishedBatch = "second";
  context.fetchLevelFlow();
  pending[2].resolve({name:"current"});
  pending[1].reject(new Error("stale timeout"));
  pending[0].resolve({name:"previous"});
  await new Promise(setImmediate);
  assert.equal(pending[2].data.batch_id, "second");
  assert.equal(context.elements.flowDetailWrap.innerHTML, "current");
});


test('role and route chips preserve zeroes and distinguish positive suggestions', () => {
  const source = readFileSync('app/static/js/replenishment.js', 'utf8');
  const context = {app:{escapeHtml:String}, formatNumber:String, formatPercent:n=>n*100+'%',
    state:{category_period_days:90,category:'all',decision_path:'all'}};
  vm.createContext(context);
  for (const [start,end] of [['var CATEGORY_MIX_ORDER', 'var LEVEL_HELP'], ['var PATH_NAMES','function renderRegularSummary'],
    ['function renderCategoryMix(', 'function renderFlowChips(']]) {
    vm.runInContext(source.slice(source.indexOf(start),source.indexOf(end,source.indexOf(start))),context);
  }
  const roles=context.renderCategoryMix([{category:'潜力产品',sku_count:1}],1,'紧急补货');
  assert.equal(roles.match(/data-category=/g).length,4);
  assert.equal(roles.match(/ disabled/g).length,3);
  assert.match(roles,/本链接角色 · 90天/);
  assert.match(roles,/明星产品 0/);
  assert.match(roles,/潜力产品 1<b>100%/);
  assert.match(context.renderPathMix([{path:'302',count:19,positive:16}],'紧急补货'),/302 新品试销 19<b>有量 16/);
});
