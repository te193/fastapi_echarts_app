const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const vm = require('node:vm');

test('a failed older request cannot replace the newly selected page', async () => {
  const source = readFileSync('app/static/js/replenishment.js', 'utf8');
  const render = source.slice(source.indexOf('  function render() {'), source.indexOf('  function populateFilters()'));
  const pending = [];
  const context = {
    token: 0, meta: {}, state: {}, text: {loading: 'loading', loadFailed: 'failed'},
    console: {error() {}}, elements: {tableWrap: {innerHTML: ''}},
    app: {apiGet() {return new Promise((resolve, reject) => pending.push({resolve, reject}));}},
  };
  for (const name of ['writeQuery', 'populateFilters', 'syncControls', 'renderHeader',
    'renderSummary', 'renderLayerViz', 'renderTabs', 'renderPagination']) context[name] = () => {};
  context.renderTable = payload => {context.elements.tableWrap.innerHTML = payload.page;};
  vm.createContext(context);
  vm.runInContext(render, context);
  context.render();
  context.render();
  pending[1].resolve({page: 'page 2'});
  await new Promise(setImmediate);
  pending[0].reject(new Error('old request timeout'));
  await new Promise(setImmediate);
  assert.equal(context.elements.tableWrap.innerHTML, 'page 2');
  context.render();
  pending[2].reject(new Error('current request failure'));
  await new Promise(setImmediate);
  assert.match(context.elements.tableWrap.innerHTML, /failed/);
});
