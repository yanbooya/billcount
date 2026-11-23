-- 0003: transactions 增加资金账户列
-- 动机: 记账 Pipeline 的抽取字段包含"账户"(微信/支付宝/信用卡/借记卡/现金/其他),
-- 0001 最小集无对应列; 不入库则抽取信息丢失。
ALTER TABLE transactions ADD COLUMN IF NOT EXISTS account TEXT NOT NULL DEFAULT '其他';

-- 可选约束(白名单由应用层 txn_rules 把关, 不建 DB CHECK, 便于后续扩充枚举):
-- ALTER TABLE transactions ADD CONSTRAINT chk_account CHECK (account IN
--   ('微信','支付宝','信用卡','借记卡','现金','其他'));
