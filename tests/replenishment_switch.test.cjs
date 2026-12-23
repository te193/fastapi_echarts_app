const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const vm = require('node:vm');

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
    console: {error() {}}, elements: {tableWrap: {innerHTML: ''}},
    app: {apiGet() {return new Promise((resolve, reject) => pending.push({resolve, reject}));}},
  };
  for (const name of ['writeQuery', 'populateFilters', 'syncControls', 'renderHeader',
    'renderSummary', 'renderRegularSummary', 'renderLayerViz', 'renderTabs', 'renderPagination']) context[name] = () => {};
  const opened = [];
  context.openCountryDrawer = row => opened.push(row.msku);
  context.renderTable = payload => {context.elements.tableWrap.innerHTML = payload.page;};
  vm.createContext(context);
  vm.runInContext(render, context);
  context.render();
  context.render();
  pending[1].resolve({page: 'page 2', items: [{msku:'YY075a'}, {msku:'VMP_YY075a'}]});
  await new Promise(setImmediate);
  pending[0].reject(new Error('old request timeout'));
  await new Promise(setImmediate);
  assert.equal(context.elements.tableWrap.innerHTML, 'page 2');
  assert.deepEqual(opened, ['YY075a']);
  assert.equal(context.openMsku, '');
  context.render();
  pending[2].reject(new Error('current request failure'));
  await new Promise(setImmediate);
  assert.match(context.elements.tableWrap.innerHTML, /failed/);
});
