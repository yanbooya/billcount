const auth = require('./utils/auth');

App({
  onLaunch() {
    auth.ensureLogin().catch((e) => {
      console.warn('自动登录失败(进入聊天页会重试):', e);
    });
  },
  globalData: {},
});
