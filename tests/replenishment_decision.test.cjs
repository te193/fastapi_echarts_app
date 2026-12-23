const {test} = require('node:test');
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const vm = require('node:vm');

const window = {kanbanApp: {escapeHtml: s => s.replaceAll('<', '&lt;').replaceAll('>', '&gt;')}};
vm.runInNewContext(readFileSync('app/static/js/replenishment_decision.js', 'utf8'), {window});
function render(row) {
  const area = {};
  window.replenishmentDecision.render(area, {regular_rule_version:'v1', replenish_qty:0, cost:0, ...row});
  return area;
}

test('B uses the stored selection and the non-peak daily value, not the highest month', () => {
  const months = [
    {month:'2026-06', daily:5, rank_median:845, days:30, retained_days:28, retained_qty:140, trim_each:1},
    {month:'2026-07', daily:2, rank_median:500},
    {month:'2026-08', daily:3, rank_median:600},
    {month:'2026-09', daily:4, rank_median:700}
  ];
  const view = render({
    regular_route:'B', daily_sales:2.25, decision_stock_qty:40, effective_purchase_lead_days:10,
    arrival_inventory_support_days:7.78, calculated_replenish_qty:250, replenish_qty:250,
    cost:500, max_cg_price:1.8, max_cg_transport_costs:0.2, max_cg_box_pcs:50, supplier_moq:100,
    regular_detail:{
      periods:{90:{passed:false, tag:103, margin:0.1476},180:{passed:true},365:{passed:true}},
      qualified_months:4, months, selected_months:months.slice(1), history_daily:3, smooth_live_days:40,
      take_min:true, rule:'历史取小', smooth_qty:101.25, smooth_daily:2.25, down:true
    }
  });
  assert.match(view.innerHTML, /毛利率 14.76%/);
  assert.match(view.innerHTML, /6月（845）排名靠后/);
  assert.match(view.innerHTML, /2.0000 \+ 3.0000 \+ 4.0000/);
  assert.match(view.innerHTML, /非旺季 90 天平滑日销.*已采用/);
  assert.match(view.innerHTML, /分母保底 45 天/);
  assert.match(view.innerHTML, /起订量 100 件，已满足/);
  assert.match(view.innerHTML, /¥500.00/);
  const proof = {};
  const button = {dataset:{monthIndex:'0'},getAttribute(){return this.state;},setAttribute(k,v){this.state=v;}};
  view.querySelector = () => proof;
  view.querySelectorAll = () => [button];
  const click = () => view.onclick({target:{closest:()=>button}});
  click();
  assert.match(proof.innerHTML,/合格，未入选/);
  assert.match(proof.innerHTML,/140 件 ÷ 28 天/);
  click();
  assert.equal(proof.hidden,true);
});

test('C keeps history when no cap applies and distinguishes measured from orderable units', () => {
  const {innerHTML} = render({regular_route:'C', daily_sales:2, moq_status:'below_minimum',
    calculated_replenish_qty:38, replenish_qty:-0, cost:-0, supplier_moq:100, moq_shortfall_qty:62,
    max_cg_box_pcs:38, arrival_inventory_support_days:89, regular_detail:{
      history_daily:2, smooth_daily:1, take_min:false, down:false, selected_months:[{month:'2026-01',daily:2}]
    }});
  assert.match(innerHTML, /历史均值.*已采用/);
  assert.match(innerHTML, /平滑日销.*不参与/);
  assert.match(innerHTML, /测算 38 件，未达到 100 件起订量/);
  assert.doesNotMatch(innerHTML, /-0 件|¥-0/);
});

test('B without sufficient months stops before daily and inventory; absent sales are not zero', () => {
  const {innerHTML} = render({regular_route:'B', daily_sales:null,
    regular_reason:'合格月不足 <unsafe>', regular_detail:{qualified_months:1}});
  assert.match(innerHTML, /合格月不足 &lt;unsafe&gt;/);
  assert.doesNotMatch(innerHTML, /确定补货日销|库存与补货量|<unsafe>|0.0000/);
});

test('suspended recipient and non-recipient never show an active recommendation', () => {
  const row = {regular_route:'B', regular_detail:{merged:true, member_count:2}, store:'A',msku:'sku',
    asin_merge_target:'A/sku', sales_status:'停售中', daily_sales:2, arrival_inventory_support_days:12};
  const stopped = render({...row,replenish_qty:120}).innerHTML;
  assert.match(stopped, /停售理论量/);
  assert.doesNotMatch(stopped, /建议补货/);
  const original = render({...row,store:'B',level_sort:11,replenish_block_reason:'同ASIN已合并至主链接'}).innerHTML;
  assert.match(original, /同ASIN已合并至主链接/);
  assert.doesNotMatch(original, /触发补货|整箱测算/);
});

test('trial quantities use the independent fixed order rule', () => {
  const {innerHTML} = render({regular_rule_version:null, trial_fixed_replenish_qty:100, daily_sales:2,
    arrival_inventory_support_days:10, calculated_replenish_qty:100, replenish_qty:100});
  assert.match(innerHTML, /试销建议固定 100 件/);
  assert.doesNotMatch(innerHTML, /筛选历史月份|120 天需求缺口/);
});

test('a missing period is not a failed role and a previous route alone does not explain it', () => {
  const prior = render({regular_route:'B'}).innerHTML;
  assert.match(prior, /周期指标未保存/);
  assert.doesNotMatch(prior, /近 90 天未达标/);
  const missing = render({regular_detail:{periods:{90:{source:'日表复算', observed_days:54}}}}).innerHTML;
  assert.match(missing, /已报 54\/90 天/);
  assert.match(missing, /缺判断依据/);
  assert.doesNotMatch(missing, /未通过资格/);
});
