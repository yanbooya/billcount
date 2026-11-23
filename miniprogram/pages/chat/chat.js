const { request, chatStream } = require('../../utils/request');
const auth = require('../../utils/auth');

const CATEGORIES = ['餐饮', '交通', '购物', '住房', '娱乐', '医疗', '教育', '工资', '理财', '其他'];
const ACCOUNTS = ['微信', '支付宝', '信用卡', '借记卡', '现金', '其他'];

Page({
  data: {
    messages: [],
    input: '',
    sessionId: null,
    sending: false,
    scrollTop: 0,
    CATEGORIES,
    ACCOUNTS,
    quickAsk: ['上个月餐饮花了多少', '为什么最近开销变大', '今天午饭微信35'],
  },

  _seq: 0,
  _pending: '',
  _pendingAid: null,
  _flushTimer: null,

  onInput(e) { this.setData({ input: e.detail.value }); },
  onQuick(e) { this.setData({ input: e.currentTarget.dataset.q }); },

  async onSend() {
    const text = (this.data.input || '').trim();
    if (!text || this.data.sending) return;
    this.setData({ input: '', sending: true });

    const aid = 'a' + (++this._seq);
    const userMsg = { id: 'u' + this._seq, role: 'user', content: text };
    const botMsg = {
      id: aid, role: 'assistant', content: '', status: '连接中…',
      rows: null, cols: [], sql: '', proposal: null, confirmed: false,
      confirmedText: '', proposalError: '', catIndex: 9, acctIndex: 5,
    };
    this.setData({ messages: this.data.messages.concat([userMsg, botMsg]) });
    this._scrollBottom();

    try { await auth.ensureLogin(); } catch (e) {
      this._patch(aid, { status: '', content: '登录失败，请检查后端服务是否启动。' });
      this.setData({ sending: false });
      return;
    }

    let ended = false;
    const finish = () => { ended = true; this._flush(); this._patch(aid, { status: '' }); this.setData({ sending: false }); };

    chatStream({
      message: text,
      sessionId: this.data.sessionId,
      handlers: {
        meta: (ev, d) => { if (d.session_id) this.setData({ sessionId: d.session_id }); this._patch(aid, { status: '理解意图中…' }); },
        progress: (ev, d) => this._patch(aid, { status: d.label || d.stage }),
        data: (ev, d) => {
          const rows = d.rows || [];
          this._patch(aid, { rows, cols: rows.length ? Object.keys(rows[0]) : [], sql: d.sql || '' });
        },
        token: (ev, d) => this._append(aid, d.delta || ''),
        proposal: (ev, d) => this._patch(aid, {
          status: '',
          proposal: Object.assign({}, d, { amountText: String(d.amount) }),
          catIndex: Math.max(0, CATEGORIES.indexOf(d.category)),
          acctIndex: Math.max(0, ACCOUNTS.indexOf(d.account)),
        }),
        done: finish,
        error: (ev, d) => {
          const cur = this._get(aid);
          if (!cur || !cur.content) this._patch(aid, { content: '出错了：' + (d.message || d.code || '未知错误') });
          finish();
        },
      },
    }).catch((err) => {
      if (!ended) { this._patch(aid, { content: this._get(aid).content || ('网络中断：' + err.message) }); finish(); }
    });
  },

  // ---------------- 记账确认卡片 ----------------
  onAmountInput(e) { this._editCard(e.currentTarget.dataset.id, { amountText: e.detail.value }); },
  onCatPick(e) {
    const id = e.currentTarget.dataset.id;
    const idx = Number(e.detail.value);
    this._patch(id, { catIndex: idx, proposal: this._cardWith(id, { category: CATEGORIES[idx] }) });
  },
  onAcctPick(e) {
    const id = e.currentTarget.dataset.id;
    const idx = Number(e.detail.value);
    this._patch(id, { acctIndex: idx, proposal: this._cardWith(id, { account: ACCOUNTS[idx] }) });
  },
  onCancelCard(e) { this._patch(e.currentTarget.dataset.id, { proposal: null }); },

  async onConfirmCard(e) {
    const id = e.currentTarget.dataset.id;
    const m = this._get(id);
    if (!m || !m.proposal || m.saving) return;
    const p = m.proposal;
    const payload = {
      amount: p.amountText,
      category: p.category,
      occurred_at: p.occurred_at,
      description: p.description,
      account: p.account,
      session_id: this.data.sessionId,
    };
    this._patch(id, { saving: true, proposalError: '' });
    try {
      const row = await request('/api/v1/transactions/confirm', { method: 'POST', data: payload });
      this._patch(id, { saving: false, confirmed: true, proposal: null, confirmedText: `${row.category} ${row.amount}元 · ${row.account}` });
    } catch (err) {
      this._patch(id, { saving: false, proposalError: '保存失败: ' + err.message });
    }
  },

  // ---------------- 工具 ----------------
  _get(id) { return this.data.messages.find((m) => m.id === id); },
  _cardWith(id, part) { const m = this._get(id); return Object.assign({}, m.proposal, part); },
  _editCard(id, part) { const m = this._get(id); if (m && m.proposal) this._patch(id, { proposal: Object.assign({}, m.proposal, part) }); },
  _patch(id, part) {
    this.setData({ messages: this.data.messages.map((m) => (m.id === id ? Object.assign({}, m, part) : m)) });
    this._scrollBottom();
  },
  _append(id, delta) {
    if (this._pendingAid && this._pendingAid !== id) this._flush();
    this._pendingAid = id;
    this._pending += delta;
    if (!this._flushTimer) this._flushTimer = setTimeout(() => this._flush(), 80); // 节流渲染
  },
  _flush() {
    if (this._flushTimer) { clearTimeout(this._flushTimer); this._flushTimer = null; }
    if (!this._pending) return;
    const id = this._pendingAid;
    const m = this._get(id);
    const merged = (m ? m.content : '') + this._pending;
    this._pending = '';
    this._patch(id, { content: merged });
  },
  _scrollBottom() { this.setData({ scrollTop: 1000000 + this.data.messages.length }); },
});
