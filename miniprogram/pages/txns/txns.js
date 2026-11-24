const { request } = require('../../utils/request');
const auth = require('../../utils/auth');
const dict = require('../../utils/dict');

Page({
  data: {
    category: '',
    month: '',
    items: [],            // 已加工行: {id, amount, signed, icon, time, account, description}
    total: 0,
    income: false,
    loading: true,
    error: '',

    cats: dict.CATEGORIES.map((c) => c.name),
    accounts: dict.ACCOUNTS,

    // ---- 编辑弹层(预载原值, 全字段 PUT) ----
    editing: null,        // null=关闭; 否则 {id, amount, catIndex, acctIndex, date, time, desc}
    savingEdit: false,
  },

  async onLoad(q) {
    const n = new Date();
    // navigateTo query 参数不会自动解码, 中文分类必须先 decodeURIComponent
    const cat = q.category ? decodeURIComponent(q.category) : '';
    this.setData({
      category: cat,
      month: q.month || `${n.getFullYear()}-${String(n.getMonth() + 1).padStart(2, '0')}`,
    });
    wx.setNavigationBarTitle({ title: cat ? cat + ' · 明细' : '分类明细' });
    try {
      await auth.ensureLogin();
      await this.load();
    } catch (e) {
      this.setData({ error: e.message || '加载失败', loading: false });
    }
  },

  async load() {
    this.setData({ loading: true, error: '' });
    try {
      const r = await request(
        `/api/v1/transactions?category=${encodeURIComponent(this.data.category)}` +
        `&month=${this.data.month}&limit=200`
      );
      const income = dict.isIncome(this.data.category);
      const items = (r.items || []).map((t) => ({
        id: t.id,
        amount: t.amount,
        icon: dict.ICON[t.category] || '🧾',
        signed: (dict.isIncome(t.category) ? '+' : '-') + t.amount,
        time: this.fmtTime(t.occurred_at),
        _d: (t.occurred_at || '').slice(0, 10),
        _t: (t.occurred_at || '').slice(11, 16),
        account: t.account,
        description: t.description,
      }));
      let total = 0;
      for (const it of items) total += it.amount;
      this.setData({
        items, total: Math.round(total * 100) / 100, income, loading: false,
      });
    } catch (e) {
      this.setData({ error: e.message || '加载失败', loading: false });
    }
  },

  // "2026-11-24 12:00:00+08:00" → "11-24 12:00"
  fmtTime(s) {
    const m = /^\d{4}-(\d{2}-\d{2})[T ](\d{2}:\d{2})/.exec(s || '');
    return m ? `${m[1]} ${m[2]}` : (s || '');
  },

  onPullDownRefresh() {
    this.load().finally(() => wx.stopPullDownRefresh());
  },

  // ---------------- 删除 ----------------
  onDelete(e) {
    const id = e.currentTarget.dataset.id;
    wx.showModal({
      title: '删除这笔记录？',
      content: '删除后统计与点评数字会同步变化',
      confirmColor: '#d43c33',
      success: async (res) => {
        if (!res.confirm) return;
        try {
          await request(`/api/v1/transactions/${id}`, { method: 'DELETE' });
          this.toast('已删除');
          this.load();
        } catch (err) { this.toast(err.message || '删除失败'); }
      },
    });
  },

  // ---------------- 编辑 ----------------
  onEdit(e) {
    const src = this.data.items.find((i) => i.id === Number(e.currentTarget.dataset.id));
    if (!src) return;
    const ci = this.data.cats.indexOf(this.data.category);
    const ai = this.data.accounts.indexOf(src.account);
    this.setData({
      editing: {
        id: src.id,
        amount: String(src.amount),
        catIndex: ci < 0 ? 0 : ci,
        acctIndex: ai < 0 ? this.data.accounts.length - 1 : ai,
        date: src._d,
        time: src._t,
        desc: src.description || '',
      },
    });
  },

  closeEdit() { this.setData({ editing: null }); },
  noop() {},

  onAmt(e) { this.setData({ 'editing.amount': e.detail.value }); },
  onCat(e) { this.setData({ 'editing.catIndex': Number(e.detail.value) }); },
  onAcct(e) { this.setData({ 'editing.acctIndex': Number(e.detail.value) }); },
  onDate(e) { this.setData({ 'editing.date': e.detail.value }); },
  onTime(e) { this.setData({ 'editing.time': e.detail.value }); },
  onDesc(e) { this.setData({ 'editing.desc': e.detail.value }); },

  async saveEdit() {
    const ed = this.data.editing;
    if (!ed || this.data.savingEdit) return;
    const amount = parseFloat(ed.amount);
    if (!(amount > 0)) { this.toast('请输入大于 0 的金额'); return; }
    if (!ed.date || !ed.time) { this.toast('请选择日期与时间'); return; }
    this.setData({ savingEdit: true });
    try {
      await request(`/api/v1/transactions/${ed.id}`, {
        method: 'PUT',
        data: {
          amount,
          category: this.data.cats[ed.catIndex],
          account: this.data.accounts[ed.acctIndex],
          occurred_at: `${ed.date} ${ed.time}:00`,
          description: ed.desc,
        },
      });
      wx.showToast({ title: '已保存', icon: 'success' });
      this.setData({ editing: null });
      this.load();
    } catch (e) {
      this.toast(this.friendly(e.message));
    } finally {
      this.setData({ savingEdit: false });
    }
  },

  friendly(msg) {
    try {
      const d = JSON.parse(msg);
      if (d && d.errors && d.errors.length) return d.errors[0];
    } catch (e) { /* 非 JSON 原样 */ }
    return msg || '保存失败';
  },

  toast(msg) { wx.showToast({ title: msg, icon: 'none' }); },
});
