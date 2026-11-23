-- 0002: RAG 长期上下文表(补充 0001 最小集)
-- 动机: 设计要求 budgets / 用户偏好声明 也进入 pgvector, 但最小集只有
-- transactions.embedding 一列可承载向量; 故新增统一上下文表, 避免给
-- budgets 逐表加向量列。流水摘要仍按设计写入 transactions.embedding。
--
-- 维度: text-embedding-3-small = 1536; 若切 bge-m3 改为 1024 并重建 embedding 数据。

CREATE TABLE IF NOT EXISTS user_context (
    id          BIGSERIAL PRIMARY KEY,
    user_id     BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    source      TEXT   NOT NULL CHECK (source IN ('budget', 'preference', 'note')),
    ref_id      BIGINT,                          -- source=budget 时指向 budgets.id
    content     TEXT   NOT NULL,                 -- 带 [标签] 前缀的可读摘要, 检索后直接注入 Prompt
    embedding   vector(1536),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_uctx_user      ON user_context (user_id, source);
CREATE INDEX IF NOT EXISTS idx_uctx_embedding ON user_context
    USING hnsw (embedding vector_cosine_ops);   -- 表内数据量大后生效; 小表顺序扫描即可

-- 提示: 正式接入 alembic 时, 本文件与 0001 一并翻译为 revision。
