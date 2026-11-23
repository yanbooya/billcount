const { BASE_URL } = require('./config');

const TOKEN_KEY = 'bc_token';
const UID_KEY = 'bc_uid';
const EXP_KEY = 'bc_exp';

function getToken() {
  const token = wx.getStorageSync(TOKEN_KEY);
  const exp = wx.getStorageSync(EXP_KEY) || 0;
  if (!token || Date.now() / 1000 > exp - 60) return '';
  return token;
}

function getUserId() { return wx.getStorageSync(UID_KEY) || 0; }

function clear() {
  wx.removeStorageSync(TOKEN_KEY);
  wx.removeStorageSync(UID_KEY);
  wx.removeStorageSync(EXP_KEY);
}

/** wx.login → code → 后端 /auth/login → JWT 落本地 */
function login() {
  return new Promise((resolve, reject) => {
    wx.login({
      success: ({ code }) => {
        if (!code) return reject(new Error('wx.login 未返回 code'));
        wx.request({
          url: `${BASE_URL}/api/v1/auth/login`,
          method: 'POST',
          data: { code },
          success: (res) => {
            if (res.statusCode === 200 && res.data.token) {
              wx.setStorageSync(TOKEN_KEY, res.data.token);
              wx.setStorageSync(UID_KEY, res.data.user_id);
              wx.setStorageSync(EXP_KEY, res.data.expires_at);
              resolve(res.data);
            } else {
              reject(new Error((res.data && res.data.detail) || '登录失败'));
            }
          },
          fail: reject,
        });
      },
      fail: reject,
    });
  });
}

async function ensureLogin() {
  if (getToken()) return true;
  await login();
  return true;
}

module.exports = { getToken, getUserId, login, clear, ensureLogin };
