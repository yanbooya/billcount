const { request } = require('../../utils/request');
const auth = require('../../utils/auth');

Page({
  data: {
    month: '',
    res: null,        // /stats/review 返回体
    busy: false,
    scoreCls: '',
    error: '',
  },

  _cache: {},         // month → res, 防连点重复烧 token

  onLoad() {
    const n = new Date();
    this.setData({ month: `${n.getFullYear()}-${String(n.getMonth() + 1).padStart(2, '0')}` });
  },

  async onShow() {
    try { await auth.ensureLogin(); } catch (e) { this.setData({ error: e.message }); }
  },

  shiftMonth(e) {
    const step = Number(e.currentTarget.dataset.step);
    const [y, m] = this.data.month.split('-').map(Number);
    const d = new Date(y, m - 1 + step, 1);
    this.setData({
      month: `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}`,
      res: null,
    });
  },

  async generate() {
    if (this.data.busy) return;
    const { month } = this.data;
    if (this._cache[month]) { this._apply(this._cache[month]); return; }
    this.setData({ busy: true, error: '' });
    try {
      const res = await request('/api/v1/stats/review', { method: 'POST', data: { month } });
      this._cache[month] = res;
      this._apply(res);
    } catch (e) {
      this.setData({ error: '生成失败: ' + (e.message || '稍后再试') });
    } finally {
      this.setData({ busy: false });
    }
  },

  _apply(res) {
    const s = res.score || 0;
    this.setData({
      res,
      scoreCls: res.status === 'ok' && s >= 80 ? 'good' : (s < 60 ? 'bad' : 'mid'),
    });
  },

  goChat() {
    wx.navigateTo({ url: '/pages/chat/chat' });
  },
});
