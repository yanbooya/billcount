/**
 * SSE 帧解析器 —— 配合 wx.request({ enableChunked: true }) 的 onChunkReceived 使用。
 *
 * 关键处理:
 *  1. chunk 是 ArrayBuffer, 边界可能把一个 UTF-8 汉字劈成两半
 *     → StringDecoder/TextDecoder 流式解码, 不丢字符;
 *  2. 帧以空行(\n\n)分隔 → 不完整帧留在 buffer, 下个 chunk 到达再切;
 *  3. 帧内 event:/data: 两行, data 为 JSON。
 */
function createParser(handlers) {
  let buf = '';
  let decoder = null;

  if (typeof StringDecoder !== 'undefined') {
    decoder = new StringDecoder('utf8');
  } else if (typeof TextDecoder !== 'undefined') {
    const td = new TextDecoder('utf-8');
    decoder = { write: (ab) => td.decode(new Uint8Array(ab), { stream: true }) };
  }

  function toText(data) {
    if (typeof data === 'string') return data;
    if (decoder) return decoder.write(data);
    // 最后兜底: 手搓 UTF-8(可能丢半字符, 仅限极老基础库)
    const bytes = new Uint8Array(data);
    let s = '';
    for (let i = 0; i < bytes.length; i++) s += String.fromCharCode(bytes[i]);
    return decodeURIComponent(escape(s));
  }

  function handleFrame(frame) {
    let event = 'message';
    const dataLines = [];
    frame.split('\n').forEach((line) => {
      if (line.indexOf('event:') === 0) event = line.slice(6).trim();
      else if (line.indexOf('data:') === 0) dataLines.push(line.slice(5).trim());
    });
    if (!dataLines.length) return;
    let payload;
    try { payload = JSON.parse(dataLines.join('\n')); }
    catch (e) { payload = { raw: dataLines.join('\n') }; }
    const fn = handlers[event] || handlers.onAny;
    if (fn) fn(event, payload);
  }

  return {
    feed(arrayBuffer) {
      buf += toText(arrayBuffer);
      let idx;
      while ((idx = buf.indexOf('\n\n')) >= 0) {
        handleFrame(buf.slice(0, idx));
        buf = buf.slice(idx + 2);
      }
    },
  };
}

module.exports = { createParser };
