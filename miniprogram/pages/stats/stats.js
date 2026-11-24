const { request } = require('../../utils/request');
const auth = require('../../utils/auth');
const echarts = require('../../ec-canvas/echarts');
const { PALETTE } = require('../../utils/chart_data');
const dict = require('../../utils/dict');

// ec-canvas 的 onInit 必须是 data 字面量里的模块级函数(官方样例模式),
// 页面实例经模块变量 P 桥接; 图表实例放 P._pie, 不进 data。
let P = null;

function initPie(canvas, width, height, dpr) {
  P._pie = echarts.init(canvas, null, { width, height, devicePixelRatio: dpr });
  canvas.setChart(P._pie);
  P._renderPie();
}

Page({
  data: {
    month: '',
    summary: null,          // /stats/summary
    budgetRows: [],         // /budgets 与 summary.budget_status 合并
    budgetOpen: false,
    catOptions: dict.BUDGET_CATS,
    catIndex: 1,
    amountInput: '',
    loading: true,
    error: '',
    ecPie: { onInit: initPie },
  },

  _pie: null,

  onLoad() {
    P = this;
    const n = new Date();
    this.setData({ month: `${n.getFullYear()}-${String(n.getMonth() + 1).padStart(2, '0')}` });
    this._start();
  },

  onUnload() { P = null; },

  // 从记账页/明细页返回时刷新(首屏由 onLoad 负责, 这里只处理二次进入)
  onShow() { if (this._loadedOnce) this._start(); },

  async _start() {
    try {
      await auth.ensureLogin();
      await this._loadSummary();
      await this._loadBudgets();
      this._loadedOnce = true;
    } catch (e) {
      this.setData({ error: e.message || '加载失败', loading: false });
    }
  },

  // 点击分类行 → 查看该分类本月流水(可删可改)
  openCat(e) {
    const cat = e.currentTarget.dataset.cat;
    if (!cat) return;
    wx.navigateTo({
      url: `/pages/txns/txns?category=${encodeURIComponent(cat)}&month=${this.data.month}`,
    });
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

  // ---------------- 交互 ----------------
  shiftMonth(e) {
    const step = Number(e.currentTarget.dataset.step);
    const [y, m] = this.data.month.split('-').map(Number);
    const d = new Date(y, m - 1 + step, 1);
    const month = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`;
    this.setData({ month, summary: null, loading: true });
    this._loadSummary().then(() => this._loadBudgets())
      .catch((err) => this.setData({ error: err.message, loading: false }));
  },

  toggleBudget() { this.setData({ budgetOpen: !this.data.budgetOpen }); },

  onCatPick(e) { this.setData({ catIndex: Number(e.detail.value) }); },
  onAmountInput(e) { this.setData({ amountInput: e.detail.value }); },

  async onSaveBudget() {
    const amount = parseFloat(this.data.amountInput);
    if (!(amount > 0)) { this.toast('请输入大于 0 的预算金额'); return; }
    try {
      await request('/api/v1/budgets', {
        method: 'PUT',
        data: { category: dict.BUDGET_CATS[this.data.catIndex], amount, period: 'monthly' },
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
