const { request } = require('../../utils/request');
const auth = require('../../utils/auth');
const { BASE_URL } = require('../../utils/config');

Page({
  data: {
    loaded: false,
    logging: false,
    saving: false,
    error: '',
    uid: 0,
    nickname: '',
    avatar: '',            // data:image/...;base64, 存服务器
    avatarPreview: '',     // 展示用(已存 base64 或临时文件路径)
    server: BASE_URL,
  },

  onShow() {
    this.refresh();
  },

  async refresh() {
    const token = auth.getToken();
    if (!token) {
      this.setData({ loaded: true, uid: 0, nickname: '', avatar: '', avatarPreview: '' });
      return;
    }
    try {
      const me = await request('/api/v1/auth/me');
      this.setData({
        loaded: true, uid: me.user_id,
        nickname: me.nickname, avatar: me.avatar,
        avatarPreview: me.avatar || '', error: '',
      });
    } catch (e) {
      this.setData({ loaded: true, error: e.message || '资料加载失败' });
    }
  },

  // ---------------- 登录 ----------------
  async doLogin() {
    if (this.data.logging) return;
    this.setData({ logging: true, error: '' });
    try {
      auth.clear();
      await auth.login();
      await this.refresh();
      wx.showToast({ title: '已登录', icon: 'success' });
    } catch (e) {
      this.setData({ error: '登录失败: ' + (e.message || '请检查网络') });
    } finally {
      this.setData({ logging: false });
    }
  },

  async doLogout() {
    wx.showModal({
      title: '退出登录？',
      content: '本机退出后需重新用微信登录，账单仍保存在服务器',
      confirmColor: '#d43c33',
      success: (res) => {
        if (!res.confirm) return;
        auth.clear();
        this.setData({ uid: 0, nickname: '', avatar: '', avatarPreview: '', loaded: true });
        this.toast('已退出');
      },
    });
  },

  // ---------------- 资料编辑 ----------------
  onNickname(e) { this.setData({ nickname: e.detail.value }); },

  // 头像选择: chooseAvatar 给的是临时文件, 读成 base64 才能整段存服务器
  onChooseAvatar(e) {
    const tmp = e.detail.avatarUrl;
    if (!tmp) return;
    this.setData({ avatarPreview: tmp });   // 先用临时路径即时预览
    wx.getFileSystemManager().readFile({
      filePath: tmp,
      encoding: 'base64',
      success: (r) => this.setData({ avatar: 'data:image/png;base64,' + r.data }),
      fail: () => this.toast('头像读取失败, 请重试'),
    });
  },

  async save() {
    if (this.data.saving || !auth.getToken()) return;
    if (!this.data.avatar) { this.setData({ error: '请先选择头像' }); return; }
    if (this.data.avatar.length > 300000) {
      this.setData({ error: '头像过大, 请换一张小图' }); return;
    }
    this.setData({ saving: true, error: '' });
    try {
      const me = await request('/api/v1/auth/profile', {
        method: 'PUT',
        data: { nickname: this.data.nickname, avatar: this.data.avatar },
      });
      this.setData({ nickname: me.nickname, avatar: me.avatar, avatarPreview: me.avatar });
      wx.showToast({ title: '已保存', icon: 'success' });
    } catch (e) {
      this.setData({ error: this.friendly(e.message) });
    } finally {
      this.setData({ saving: false });
    }
  },

  friendly(msg) {
    try {
      const d = JSON.parse(msg);
      if (d && d.errors && d.errors.length) return d.errors[0];
    } catch (e) { /* 非 JSON */ }
    return msg || '保存失败';
  },

  toast(msg) { wx.showToast({ title: msg, icon: 'none' }); },
});
