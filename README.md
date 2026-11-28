# billcount · AI 记账小程序

一个「对话即记账」的微信小程序：用自然语言说一句 *"午饭花了 28 块"*，即可生成可确认的记账卡片；支持统计图表、预算管理、AI 月度点评，以及基于自然语言的流水查询 / 数据分析。

> 核心设计铁律：**LLM 只产出候选，一切执行与落库由后端校验层把关**——规则层是唯一裁判，确认接口会重新全量校验，绝不信任客户端（包括被篡改的卡片）回传的任何值。

## ✨ 核心特性

- **自然语言记账**：LangGraph 意图路由 (intent_router) → 记账 / 结构化查询 / 语义问答三路分发；记账经规则层校验，仅产出 proposal 卡片，用户确认后才落库。
- **统计可视化**：月度收支、分类占比环形图、分类总和、可折叠预算（ECharts 渲染）。
- **AI 月度点评**：确定性统计事实 → 强模型生成 JSON 评述 → 数值溯源审计（编造数字被回喂 / 降级）。
- **语义检索 (RAG)**：流水摘要 + 预算 / 偏好进入 pgvector，回答带数值溯源。
- **对话式查询**：NL → SQL，SQL 必经 `sql_guard` 五道防线（仅 SELECT / 禁多语句 / 禁 DDL/DML / 强制 `:user_id` 占位符 / 表白名单），只读事务恒回滚。
- **微信一键登录**：`wx.login` code 换 JWT；资料页支持头像 / 昵称。
- **多账号隔离**：`user_id` 一律取自 JWT `sub`，请求体伪造的身份字段全部忽略。

## 🧱 技术栈

| 层 | 技术 |
|---|---|
| 后端 | Python · FastAPI · LangGraph · LangChain OpenAI |
| 数据库 | PostgreSQL 16 · **pgvector** (HNSW 向量检索) · asyncpg / SQLAlchemy |
| LLM | OpenAI 兼容端点（智谱 / DashScope / DeepSeek / 中转站均可），路由 / 强模型 / embedding 三层分用 |
| 前端 | 微信原生小程序 · ECharts (`ec-canvas`) |
| 部署 | Docker Compose（db + api + nginx[profile=proxy]） |

## 📁 目录结构

```
billcount/
├── backend/                 # FastAPI 服务端
│   ├── app/
│   │   ├── agents/          # LangGraph: graph / state / nodes / prompts
│   │   ├── api/v1/          # 路由: auth / chat / transactions / budgets / stats / sessions
│   │   ├── core/            # 配置 (pydantic-settings) / 安全 / 依赖
│   │   ├── db/              # 会话 / sql_guard 五防线
│   │   ├── schemas/         # Pydantic 模型
│   │   └── services/        # chat / rag / review / stats / txn_rules / wechat / stores
│   ├── migrations/sql/      # 0001~0004 建表脚本(首次启动自动执行)
│   ├── tests/               # pytest 全离线单测
│   ├── Dockerfile
│   ├── requirements.txt
│   └── README.md
├── miniprogram/             # 微信小程序端
│   ├── pages/               # record/stats/review/txns/profile/chat
│   ├── ec-canvas/           # ECharts 小程序组件
│   └── utils/               # request / auth / sse / dict / config
├── deploy/                  # deploy.sh / nginx.conf
├── docker-compose.yml
├── .env.production.example  # 生产环境变量模板
└── project.config.json
```

## 🚀 快速开始（本地开发）

### 1. 后端

```bash
cd backend
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt
# 国内网络建议: pip -i https://mirrors.aliyun.com/pypi/simple/ <pkg>
cp .env.example .env        # 填 OPENAI_API_KEY / OPENAI_BASE_URL 等
```

启动数据库（项目根目录）：

```bash
docker compose up -d db     # postgres16 + pgvector
```

首次启动 `migrations/sql/` 由 `initdb.d` 自动按 0001→0004 执行；已有数据卷时需手动：

```bash
docker compose exec -T db psql -U billcount -d billcount -f /docker-entrypoint-initdb.d/0004_profile.sql
```

启动 API：

```bash
.venv/Scripts/uvicorn app.main:app --reload --port 8000
```

### 2. 小程序端

1. 用微信开发者工具打开 `miniprogram/` 目录（AppID 见 `project.config.json`）。
2. 后端地址在 `miniprogram/utils/config.js` 的 `BASE_URL` 中配置。
3. 联调阶段在开发者工具勾选「**不校验合法域名**」，即可直连 `http://<IP>:8000`。

### 3. 测试

```bash
cd backend && pytest tests -q    # 全离线单测，零网络零数据库
```

## 🖥️ 云服务器部署

```bash
# 项目根目录
cp .env.production.example .env   # 填 POSTGRES_PASSWORD / JWT_SECRET / OPENAI_* / WX_*
mkdir -p deploy/certs             # 放置 fullchain.pem + privkey.pem(微信要求 HTTPS)
bash deploy/deploy.sh             # 构建 + 启动 db/api + 健康检查 + 容器内闭环冒烟
```

- nginx 挂了 `profiles: ["proxy"]`，默认 `up -d` 不启动；域名备案 + 证书就绪后：`docker compose --profile proxy up -d`。
- 首次启动建表自动完成；后续新增迁移需手动 `psql -f`（按序 0001→0004）。
- 国内云服务器直连 `api.openai.com` 通常不通，`OPENAI_BASE_URL` 需配中转或国内兼容端点；**换 embedding 模型务必同步改 `0001/0002.sql` 里的向量维度（默认 1024 对应 embed-3）**。

## 🔑 环境变量

| 变量 | 说明 |
|---|---|
| `POSTGRES_PASSWORD` | 数据库密码（compose 自动拼接 `DATABASE_URL`） |
| `JWT_SECRET` / `JWT_EXPIRE_MINUTES` | 鉴权密钥与令牌有效期 |
| `WX_APP_ID` / `WX_APP_SECRET` | 微信登录凭证（留空则 `/auth/login` 只收 `dev:<标识>` 测试码） |
| `OPENAI_API_KEY` / `OPENAI_BASE_URL` | LLM 接入（OpenAI 兼容端点） |
| `ROUTER_MODEL` / `STRONG_MODEL` | 意图路由轻模型 / 生成强模型 |
| `EMBEDDING_MODEL` / `EMBEDDING_DIMENSIONS` | 向量模型与维度（默认 embed-3 = 1024） |

## 🧭 LangGraph 拓扑

```
START → intent_router ─┬─ structured_query → sql_agent 子图 (rewrite→schema→generate→validate→execute→reflect)
                       ├─ semantic_query  → rag 子图     (embed→retrieve→generate | no_context)
                       └─ record_transaction → recorder 子图 (extract→validate→reflect, ≤1次回喂)
                                               └→ 仅产出 proposal 卡片, 永不写库
```

## 📡 REST 接口（前缀 `/api/v1`，除 login 外均需 `Authorization: Bearer`）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/auth/login` | wx code（无 AppID 时用 `dev:<标识>`）→ JWT |
| GET | `/auth/me` | 当前用户资料（身份只认 JWT） |
| PUT | `/auth/profile` | 保存微信头像 / 昵称 |
| POST | `/chat/stream` | SSE：meta/progress/data/proposal/token/done/error |
| POST | `/transactions/confirm` | 确认卡片落库（规则层唯一裁判） |
| GET | `/transactions?category=&month=` | 流水列表（强制 user_id） |
| PUT | `/transactions/{id}` | 修改流水（规则层全量重校验，改后刷新 RAG 向量） |
| DELETE | `/transactions/{id}` | 删除 |
| GET/PUT/DELETE | `/budgets[/{id}]` | 预算 CRUD（(category,period) 幂等 upsert） |
| GET | `/stats/summary?month=` | 月度收支 / 分类占比 / 预算达成（纯 SQL，不经 LLM） |
| GET | `/stats/trend?months=6` | 近 N 月收支趋势（补零对齐） |
| POST | `/stats/review` | AI 月度点评（数值溯源审计） |
| GET/POST | `/sessions`，GET `/sessions/{id}/messages` | 会话管理 |

## 📱 分类与账户字典

- **分类（白名单）**：餐饮、交通、购物、住房、娱乐、医疗、教育、工资、理财、其他（其中「工资 / 理财」为收入）。
- **账户（白名单）**：微信、支付宝、信用卡、借记卡、现金、其他。
- 字典同步于 `miniprogram/utils/dict.js` ↔ `backend/app/services/txn_rules.py`。

## 📄 License

MIT