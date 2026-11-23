const { request } = require('../../utils/request');
const auth = require('../../utils/auth');
const echarts = require('../../ec-canvas/echarts');
const { PALETTE } = require('../../utils/chart_data');

const CATS = ['ALL', '餐饮', '交通', '购物', '住房', '娱乐', '医疗', '教育', '工资', '理财', '其他'];

// ec-canvas 的 onInit 必须是 data 字面量里的模块级函数(官方样例模式),
// 页面实例经模块变量 P 桥接; 图表实例放 P._pie/P._trend, 不进 data。
let P = null;

function initPie(canvas, width, height, dpr) {
  P._pie = echarts.init(canvas, null, { width, height, devicePixelRatio: dpr });
  canvas.setChart(P._pie);
  P._renderPie();
}

function initTrend(canvas, width, height, dpr) {
  P._trend = echarts.init(canvas, null, { width, height, devicePixelRatio: dpr });
  canvas.setChart(P._trend);
  if (P._trendCache) P._trend.setOption(P._trendOption(P._trendCache));
}

Page({
  data: {
    month: '',
    summary: null,          // /stats/summary
    budgetRows: [],         // /budgets 与 summary.budget_status 合并
    catOptions: CATS,
    catIndex: 1,
    amountInput: '',
    loading: true,
    error: '',
    ecPie: { onInit: initPie },
    ecTrend: { onInit: initTrend },
  },

  _pie: null, _trend: null, _trendCache: null,

  onLoad() {
    P = this;
    const n = new Date();
    this.setData({ month: `${n.getFullYear()}-${String(n.getMonth() + 1).padStart(2, '0')}` });
    this._start();
  },

  onUnload() { P = null; },

  async _start() {
    try {
      await auth.ensureLogin();
      await this._loadSummary();
      await this._loadBudgets();
      await this._loadTrend();
    } catch (e) {
      this.setData({ error: e.message || '加载失败', loading: false });
    }
  },

  // ---------------- 数据 ----------------
  async _loadSummary() {
    const summary = await request(`/api/v1/stats/summary?month=${this.data.month}`);
    this.setData({ summary, loading: false });
    this._renderPie();
  },

  async _loadBudgets() {
    const rows = await request('/api/v1/budgets');
    const status = {};
    for (const b of (this.data.summary && this.data.summary.budget_status) || []) {
      status[b.category] = b;
    }
    this.setData({ budgetRows: rows.map((b) => Object.assign({}, b, status[b.category] || {})) });
  },

  async _loadTrend() {
    const t = await request(`/api/v1/stats/trend?months=6&end_month=${this.data.month}`);
    this._trendCache = t;
    if (this._trend) this._trend.setOption(this._trendOption(t));
  },

  // ---------------- 图表渲染 ----------------
  _renderPie() {
    if (!this._pie || !this.data.summary) return;
    const s = this.data.summary;
    const data = (s.by_category || []).filter((c) => !c.is_income)
      .map((c) => ({ name: c.category, value: c.total }));
    this._pie.setOption({
      color: PALETTE,
      title: {
        text: `¥${s.expense}`, subtext: `${s.month} 支出`,
        left: 'center', top: '40%',
        textStyle: { fontSize: 15, fontWeight: 'bold' },
        subtextStyle: { fontSize: 10 },
      },
      series: data.length ? [{
        type: 'pie', radius: ['50%', '72%'], center: ['50%', '45%'],
        avoidLabelOverlap: true, label: { show: false }, data,
      }] : [],
    });
  },

  _trendOption(t) {
    return {
      grid: { left: 44, right: 8, top: 30, bottom: 24 },
      legend: { top: 0, itemWidth: 12, itemHeight: 8, textStyle: { fontSize: 10 } },
      xAxis: { type: 'category', data: t.labels, axisLabel: { fontSize: 9 } },
      yAxis: { type: 'value', axisLabel: { fontSize: 9 } },
      series: [
        { name: '支出', type: 'bar', data: t.expense, barMaxWidth: 16,
          itemStyle: { color: '#2f6bff', borderRadius: [3, 3, 0, 0] } },
        { name: '收入', type: 'bar', data: t.income, barMaxWidth: 16,
          itemStyle: { color: '#10ac84', borderRadius: [3, 3, 0, 0] } },
      ],
    };
  },

  // ---------------- 交互 ----------------
  shiftMonth(e) {
    const step = Number(e.currentTarget.dataset.step);
    const [y, m] = this.data.month.split('-').map(Number);
    const d = new Date(y, m - 1 + step, 1);
    const month = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`;
    this.setData({ month, summary: null, loading: true });
    this._loadSummary().then(() => this._loadBudgets()).then(() => this._loadTrend())
      .catch((err) => this.setData({ error: err.message, loading: false }));
  },

  onCatPick(e) { this.setData({ catIndex: Number(e.detail.value) }); },
  onAmountInput(e) { this.setData({ amountInput: e.detail.value }); },

  async onSaveBudget() {
    const amount = parseFloat(this.data.amountInput);
    if (!(amount > 0)) { this.toast('请输入大于 0 的预算金额'); return; }
    try {
      await request('/api/v1/budgets', {
        method: 'PUT',
        data: { category: CATS[this.data.catIndex], amount, period: 'monthly' },
      });
      this.setData({ amountInput: '' });
      this.toast('预算已保存');
      this._loadSummary().then(() => this._loadBudgets());
    } catch (e) { this.toast('保存失败: ' + e.message); }
  },

  async onDeleteBudget(e) {
    const id = e.currentTarget.dataset.id;
    try {
      await request(`/api/v1/budgets/${id}`, { method: 'DELETE' });
      this._loadSummary().then(() => this._loadBudgets());
    } catch (err) { this.toast(err.message); }
  },

  toast(msg) { wx.showToast({ title: msg, icon: 'none' }); },
});
