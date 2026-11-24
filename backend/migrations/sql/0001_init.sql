-- 0001: 基础五表最小集 (users / chat_sessions / messages / transactions / budgets)
-- 与设计确认点对齐: messages.meta 承载审计快照(sql/引用/卡片), transactions.embedding
-- 承载流水摘要向量(列在此定义, 数据由 services/rag_store 维护; 其余向量见 0002)。
-- 维度: 智谱 embed-3 = 1024(本仓库默认)。换 text-embedding-3-small 需改回 1536。

CREATE EXTENSION IF NOT EXISTS vector;

-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS users (
    id          BIGSERIAL PRIMARY KEY,
    openid      TEXT   NOT NULL UNIQUE,
    nickname    TEXT   NOT NULL DEFAULT '',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS chat_sessions (
    id          BIGSERIAL PRIMARY KEY,
    user_id     BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_session_user ON chat_sessions (user_id, id DESC);

CREATE TABLE IF NOT EXISTS messages (
    id          BIGSERIAL PRIMARY KEY,
    session_id  BIGINT NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
    role        TEXT   NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
    content     TEXT   NOT NULL,
    meta        JSONB  NOT NULL DEFAULT '{}'::jsonb,  -- intent/sql/citations/proposal 等审计字段
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_message_session ON messages (session_id, id);

-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS transactions (
    id           BIGSERIAL PRIMARY KEY,
    user_id      BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    amount       NUMERIC(12,2) NOT NULL CHECK (amount > 0),   -- 恒为正数, 收支方向看 category
    category     TEXT   NOT NULL CHECK (category IN
                   ('餐饮','交通','购物','住房','娱乐','医疗','教育','工资','理财','其他')),
    occurred_at  TIMESTAMPTZ NOT NULL,                        -- 分析口径时间(非 created_at)
    description  TEXT   NOT NULL DEFAULT '',
    embedding    vector(1024),                                -- RAG 摘要向量, 允许异步补写
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_txn_user_time ON transactions (user_id, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_txn_user_cat  ON transactions (user_id, category);
CREATE INDEX IF NOT EXISTS idx_txn_embedding ON transactions
    USING hnsw (embedding vector_cosine_ops);

CREATE TABLE IF NOT EXISTS budgets (
    id          BIGSERIAL PRIMARY KEY,
    user_id     BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    category    TEXT   NOT NULL CHECK (category IN
                   ('ALL','餐饮','交通','购物','住房','娱乐','医疗','教育','工资','理财','其他')),
    amount      NUMERIC(12,2) NOT NULL CHECK (amount > 0),
    period      TEXT   NOT NULL DEFAULT 'monthly' CHECK (period IN ('monthly', 'weekly')),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (user_id, category, period)   -- 每类每周期一条预算, CRUD 走 upsert
);
CREATE INDEX IF NOT EXISTS idx_budget_user ON budgets (user_id, period);
