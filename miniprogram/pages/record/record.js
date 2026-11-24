const { request } = require('../../utils/request');
const auth = require('../../utils/auth');
const dict = require('../../utils/dict');

Page({
  data: {
    cats: dict.CATEGORIES,
    accounts: dict.ACCOUNTS,
    category: '餐饮',
    account: '微信',
    isIncome: false,
    amount: '',
    desc: '',
    recent: [],
    saving: false,
    error: '',
  },

  onShow() {
    auth.ensureLogin()
      .then(() => this.loadRecent())
      .catch((e) => this.setData({ error: e.message || '登录失败' }));
  },

  pickCat(e) {
    const name = e.currentTarget.dataset.name;
    this.setData({ category: name, isIncome: dict.isIncome(name) });
  },

  pickAcct(e) {
    this.setData({ account: e.currentTarget.dataset.name });
  },

  onAmount(e) { this.setData({ amount: e.detail.value }); },
  onDesc(e) { this.setData({ desc: e.detail.value }); },

  async save() {
    const amount = parseFloat(this.data.amount);
    if (!(amount > 0)) { this.toast('请输入大于 0 的金额'); return; }
    if (this.data.saving) return;
    this.setData({ saving: true });
    try {
      // 唯一落库入口: 后端规则层会对回传值重新全量校验
      await request('/api/v1/transactions/confirm', {
        method: 'POST',
        data: {
          amount,
          category: this.data.category,
          occurred_at: '',            // 空 → 后端按当前时间记录
          description: this.data.desc,
          account: this.data.account,
        },
      });
      wx.showToast({ title: '已记账', icon: 'success' });
      this.setData({ amount: '', desc: '' });
      this.loadRecent();
    } catch (e) {
      this.toast(this.friendly(e.message));
    } finally {
      this.setData({ saving: false });
    }
  },

  async loadRecent() {
    try {
      const r = await request('/api/v1/transactions?limit=5');
      this.setData({
        recent: (r.items || []).map((t) => ({
          id: t.id,
          icon: dict.ICON[t.category] || '🧾',
          category: t.category,
          account: t.account,
          description: t.description,
          income: dict.isIncome(t.category),
          signed: (dict.isIncome(t.category) ? '+' : '-') + t.amount,
          time: this.fmtTime(t.occurred_at),
        })),
      });
    } catch (e) { /* 流水拉取失败不打扰记账主流程 */ }
  },

  // "2026-11-24 12:00:00+08:00" → "11-24 12:00"
  fmtTime(s) {
    const m = /^\d{4}-(\d{2}-\d{2})[T ](\d{2}:\d{2})/.exec(s || '');
    return m ? `${m[1]} ${m[2]}` : (s || '');
  },

  // 422 的 detail 是 {errors:[...]} 被 request.js JSON.stringify 过, 还原首条
  friendly(msg) {
    try {
      const d = JSON.parse(msg);
      if (d && d.errors && d.errors.length) return d.errors[0];
    } catch (e) { /* 非 JSON 原样返回 */ }
    return msg || '保存失败';
  },

  toast(msg) { wx.showToast({ title: msg, icon: 'none' }); },
});
