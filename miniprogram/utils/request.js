const { BASE_URL } = require('./config');
const auth = require('./auth');
const { createParser } = require('./sse');

/** 普通 JSON 请求: 自动带 JWT; 401 时静默重登并重试一次 */
function request(path, { method = 'GET', data, silent = false } = {}) {
  return new Promise((resolve, reject) => {
    const token = auth.getToken();
    wx.request({
      url: BASE_URL + path,
      method,
      data,
      header: token ? { Authorization: 'Bearer ' + token } : {},
      success: async (res) => {
        if (res.statusCode >= 200 && res.statusCode < 300) return resolve(res.data);
        if (res.statusCode === 401 && !silent) {
          try {
            auth.clear();
            await auth.login();
            return resolve(await request(path, { method, data, silent: true }));
          } catch (e) { return reject(e); }
        }
        const detail = res.data && res.data.detail;
        reject(new Error(typeof detail === 'string' ? detail : JSON.stringify(detail || '请求失败')));
      },
      fail: (err) => reject(new Error(err.errMsg || '网络错误')),
    });
  });
}

/**
 * SSE 流式对话。handlers: {meta, progress, data, token, proposal, done, error}
 * 返回 Promise, done/error 时 resolve/reject。
 */
function chatStream({ message, sessionId, handlers }) {
  return new Promise((resolve, reject) => {
    const parser = createParser(handlers);
    let finished = false;

    const token = auth.getToken();
    const task = wx.request({
      url: BASE_URL + '/api/v1/chat/stream',
      method: 'POST',
      enableChunked: true,          // ← 流式接收的关键开关
      data: { message, session_id: sessionId || undefined },
      header: {
        'Content-Type': 'application/json',
        Authorization: 'Bearer ' + token,
      },
      success: (res) => {
        if (res.statusCode === 200) {
          if (!finished) resolve();  // 流正常结束但未收到 done(容错)
        } else {
          reject(new Error('HTTP ' + res.statusCode));
        }
      },
      fail: (err) => reject(new Error(err.errMsg || '网络错误')),
    });

    task.onChunkReceived((res) => {
      // res.data: ArrayBuffer, 可能截断 UTF-8 多字节 → parser 内部有流式解码
      parser.feed(res.data);
      if (handlers._markFinished) handlers._markFinished();
    });
  });
}

module.exports = { request, chatStream };
