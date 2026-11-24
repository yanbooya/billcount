-- 0004: users 增加头像列(「我的」页资料完善: 微信 chooseAvatar 后的 base64 图片)
-- nickname 列 0001 已有, 不动。头像以 data:image/...;base64 形态整段入库,
-- 上限由应用层校验(<300KB), 避免引入文件上传/静态服务/OSS 依赖。
ALTER TABLE users ADD COLUMN IF NOT EXISTS avatar TEXT NOT NULL DEFAULT '';
