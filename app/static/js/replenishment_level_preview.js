/* Independent read-only preview. Business pages do not load this script. */
(function () {
  'use strict';
  const byId = id => document.getElementById(id);
  const levels = ['紧急补货', '建议补货', '计划补货', '库存充足', '日销为0', '无法计算'];
  const accents = ['#c96550', '#c99b36', '#5688ad', '#4e9276', '#9aa5ac', '#ad9876'];
  const hints = ['≤35天', '35～65天', '65～90天', '＞90天', '日销为空或≤0', '数据依据不足'];
  let currentPage = 1, pages = 1, requestNumber = 0, controller;
  const initial = new URLSearchParams(location.search);
  ['keyword', 'newLevel', 'pageSize'].forEach(id => {
    const key = {newLevel:'new_level',pageSize:'page_size'}[id] || id;
    if (initial.has(key)) byId(id).value = initial.get(key);
  });
  byId('changedOnly').checked = initial.get('changed_only') === 'true';
  byId('urgentZeroOnly').checked = initial.get('urgent_zero_only') === 'true';
  ['snapshotDate', 'country', 'store'].forEach(id => {
    const key = {snapshotDate:'snapshot_date', country:'country', store:'store'}[id];
    if (initial.has(key)) byId(id).add(new Option(initial.get(key), initial.get(key), true, true));
  });

  const fmt = (value, digits=2) => value === null || value === undefined ? '—' : Number(value).toLocaleString('zh-CN', {maximumFractionDigits:digits});
  function element(tag, text, className) {
    const el = document.createElement(tag);
    if (text !== undefined) el.textContent = text;
    if (className) el.className = className;
    return el;
  }
  function options(id, values, label, selected) {
    const select = byId(id);
    select.replaceChildren(new Option(label, id === 'snapshotDate' ? '' : 'all'));
    values.forEach(value => select.add(new Option(value, value)));
    if (selected && selected !== 'all' && !values.includes(selected)) {
      select.add(new Option(selected + '（当前范围无数据）', selected));
    }
    select.value = selected || (id === 'snapshotDate' ? '' : 'all');
  }
  function params() {
    const p = new URLSearchParams();
    const names = {snapshotDate:'snapshot_date',country:'country',store:'store',keyword:'keyword',newLevel:'new_level',pageSize:'page_size'};
    Object.entries(names).forEach(([id,key]) => { if (byId(id).value) p.set(key, byId(id).value); });
    p.set('changed_only', String(byId('changedOnly').checked));
    p.set('urgent_zero_only', String(byId('urgentZeroOnly').checked));
    p.set('page', currentPage);
    return p;
  }
  function clearTableFilters() {
    byId('newLevel').value = 'all'; byId('changedOnly').checked = false; byId('urgentZeroOnly').checked = false;
  }
  function renderCards(summary) {
    const cards = levels.map((level, index) => ({title:level, count:summary.levels[level], hint:hints[index], accent:accents[index],
      active:byId('newLevel').value === level, click:() => {clearTableFilters(); byId('newLevel').value = level;}}));
    cards.push({title:'层级变化', count:summary.changed, hint:'仅已确认变化', accent:'#427f84', active:byId('changedOnly').checked,
      click:() => {clearTableFilters(); byId('changedOnly').checked = true;}});
    cards.push({title:'紧急但原补货为0', count:summary.urgent_zero_qty, hint:'优先复核发货', accent:'#ae6954', active:byId('urgentZeroOnly').checked,
      click:() => {clearTableFilters(); byId('urgentZeroOnly').checked = true;}});
    byId('summaryCards').replaceChildren(...cards.map(card => {
      const button = element('button', undefined, 'summary-card'); button.type = 'button';
      button.style.setProperty('--accent', card.accent); button.setAttribute('aria-pressed', String(card.active));
      button.append(element('span', card.title, 'card-title'), element('strong', fmt(card.count, 0)), element('small', card.hint));
      button.addEventListener('click', () => {card.click(); currentPage = 1; load();});
      return button;
    }));
  }
  function renderRows(items) {
    const body = byId('previewRows'); body.replaceChildren();
    if (!items.length) { const tr = element('tr'), td = element('td', '当前筛选没有记录，可清除表格筛选或切换快照日期。', 'empty-state'); td.colSpan=16; tr.append(td); body.append(tr); return; }
    items.forEach(item => {
      const tr = element('tr');
      const cell = (text, cls) => {const td = element('td', text, cls); tr.append(td); return td;};
      const product = cell(); product.append(element('div', item.msku, 'product-msku'), element('span', 'SKU ' + (item.sku || '—'), 'secondary'));
      const name = element('span', item.product_name || item.asin, 'secondary product-name'); name.title = item.product_name || item.asin; product.append(name);
      const identity = cell(item.country); identity.append(element('span', item.store, 'secondary'));
      cell().append(element('span', item.original_level, 'pill'));
      cell().append(element('span', item.new_level, 'pill level-' + item.new_level_sort));
      cell(fmt(item.original_replenish_qty), 'numeric' + (item.urgent_zero_qty ? ' zero-qty' : ''));
      cell(item.level_changed === null ? '待核验' : item.level_changed ? '已变化' : '一致', item.level_changed === null ? 'unknown-change' : item.level_changed ? 'change' : '');
      cell(item.calculation_scope);
      cell(fmt(item.preview_fulfillable_qty), 'numeric'); cell(fmt(item.preview_daily_sales, 6), 'numeric');
      cell(fmt(item.preview_support_days), 'numeric days-cell'); cell(fmt(item.original_support_days), 'numeric');
      cell(fmt(item.link_fulfillable_qty), 'numeric'); cell(fmt(item.stock_up_num), 'numeric'); cell(fmt(item.local_quantity), 'numeric');
      cell(fmt(item.purchase_lead_days), 'numeric');
      const notes = cell();
      if (item.special_states.length) notes.append(element('span', item.special_states.join(' · ')));
      if (item.calculation_reason) notes.append(element('span', item.calculation_reason, 'secondary'));
      if (!notes.childNodes.length) notes.textContent = '—';
      body.append(tr);
    });
  }
  async function load() {
    const sequence = ++requestNumber;
    if (controller) controller.abort(); controller = new AbortController();
    byId('tableWrap').setAttribute('aria-busy', 'true'); byId('summaryCards').setAttribute('aria-busy', 'true');
    byId('errorMessage').hidden = true; byId('previousPage').disabled = byId('nextPage').disabled = true;
    byId('resultCount').textContent = '正在读取快照…';
    const query = params();
    try {
      const response = await fetch('/api/replenishment-level-preview?' + query, {signal:controller.signal, cache:'no-store'});
      const data = await response.json();
      if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : '筛选参数无效，请重置后重试。');
      if (sequence !== requestNumber) return;
      currentPage = data.page; pages = data.pages;
      byId('snapshotLabel').textContent = data.snapshot_date || '暂无快照';
      options('snapshotDate', data.dates, '最新快照', data.snapshot_date);
      options('country', data.countries, '全部国家类别', query.get('country'));
      options('store', data.stores, '全部店铺', query.get('store'));
      renderCards(data.summary); renderRows(data.items);
      byId('resultCount').textContent = '当前对照 ' + fmt(data.total, 0) + ' 行 / 基础筛选范围 ' + fmt(data.summary.total, 0) + ' 行';
      byId('groupNotice').hidden = !data.group_notice;
      byId('groupNotice').textContent = data.group_notice;
      byId('pageInfo').textContent = '第 ' + currentPage + ' / ' + pages + ' 页 · 共 ' + fmt(data.total, 0) + ' 行';
      byId('previousPage').disabled = currentPage <= 1; byId('nextPage').disabled = currentPage >= pages;
      history.replaceState(null, '', location.pathname + '?' + params());
    } catch (error) {
      if (error.name === 'AbortError' || sequence !== requestNumber) return;
      byId('errorMessage').textContent = error.message || '读取失败，请重试。'; byId('errorMessage').hidden = false;
      byId('snapshotLabel').textContent = '读取失败'; byId('resultCount').textContent = '未显示旧请求结果，请重试。';
      byId('summaryCards').replaceChildren(); byId('previewRows').replaceChildren(); byId('pageInfo').textContent = '—'; byId('groupNotice').hidden = true;
    } finally {
      if (sequence === requestNumber) { byId('tableWrap').setAttribute('aria-busy','false'); byId('summaryCards').setAttribute('aria-busy','false'); }
    }
  }
  byId('previewFilters').addEventListener('submit', e => {e.preventDefault(); currentPage=1; load();});
  ['snapshotDate','country','store','newLevel','changedOnly','urgentZeroOnly','pageSize'].forEach(id => byId(id).addEventListener('change', () => {
    if (id === 'country') byId('store').value = 'all'; currentPage=1; load();
  }));
  byId('clearTableFilters').addEventListener('click', () => {clearTableFilters(); currentPage=1; load();});
  byId('resetFilters').addEventListener('click', () => {
    byId('snapshotDate').value=''; byId('country').value=byId('store').value='all'; byId('keyword').value=''; clearTableFilters(); currentPage=1; load();
  });
  byId('previousPage').addEventListener('click', () => {if(currentPage>1){currentPage--;load();}});
  byId('nextPage').addEventListener('click', () => {if(currentPage<pages){currentPage++;load();}});
  load();
})();
