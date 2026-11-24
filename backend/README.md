# billcount backend — AI 记账小程序服务端

FastAPI + LangGraph + PostgreSQL/pgvector。架构铁律：**LLM 只产出候选，一切执行/落库由后端校验层把关**。

## 运行

```bash
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt
# 国内网络建议: pip -i https://mirrors.aliyun.com/pypi/simple/ <pkg>
cp .env.example .env        # 填 OPENAI_API_KEY 等
docker compose up -d        # postgres16+pgvector (见项目根, 后续模块提供)

# 初始化库(按序执行):
psql "$DATABASE_URL" -f migrations/sql/0001_init.sql   # 五表最小集 + embedding/HNSW
psql "$DATABASE_URL" -f migrations/sql/0002_user_context.sql
psql "$DATABASE_URL" -f migrations/sql/0003_txn_account.sql
psql "$DATABASE_URL" -f migrations/sql/0004_profile.sql    # users.avatar(「我的」页资料)

.venv/Scripts/uvicorn app.main:app --reload --port 8000
pytest tests -q             # 全离线单测(零网络零数据库), 145 项
```

## LangGraph 拓扑

```
START → intent_router ─┬─ structured_query → sql_agent 子图(rewrite→schema→generate→validate→execute→reflect)
                       ├─ semantic_query  → rag 子图(embed→retrieve→generate|no_context)
                       └─ record_transaction → recorder 子图(extract→validate→reflect, ≤1次回喂)
                                                    └→ 仅产出 proposal 卡片, 永不写库
```

安全层要点：意图置信度 <0.6 降级 semantic_query；SQL 必过 `sql_guard` 五防线（仅 SELECT/禁多语句/禁 DDL/DML/强制 `:user_id` 占位符/表白名单），执行层只读事务恒回滚；RAG 回答带数值溯源审计；记账落库唯一入口是 `POST /transactions/confirm`（对客户端回传值重新全量规则校验）。

## REST 接口（前缀 /api/v1，除 login 外均需 `Authorization: Bearer`）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/auth/login` | wx code（无 AppID 时用 `dev:<标识>`）→ JWT |
| GET | `/auth/me` | 当前登录用户资料（昵称/头像；身份只认 JWT） |
| PUT | `/auth/profile` | 保存微信头像/昵称（昵称截断清洗，头像须 data:image base64 且 <300KB） |
| POST | `/chat/stream` | SSE：meta/progress/data/proposal/token/done/error |
| POST | `/transactions/confirm` | 确认卡片落库（规则层唯一裁判） |
| GET | `/transactions?category=&month=YYYY-MM` | 流水列表（可按分类精确、按月份北京口径区间过滤；强制 user_id） |
| PUT | `/transactions/{id}` | 修改一笔流水（全字段回传 + 规则层全量重校验，occurred_at 必填以防历史账被挪到当天；越权 404；改后刷新 RAG 向量） |
| DELETE | `/transactions/{id}` | 删除（强制 user_id） |
| GET/PUT/DELETE | `/budgets[/{id}]` | 预算 CRUD（(category,period) 幂等 upsert，联动 RAG 向量刷新） |
| GET | `/stats/summary?month=YYYY-MM` | 月度收支/分类占比/预算达成（纯 SQL+纯函数，不经 LLM） |
| GET | `/stats/trend?months=6&end_month=` | 近 N 月收支趋势（补零对齐） |
| POST | `/stats/review` | AI 月度点评：确定性统计事实 → 强模型 JSON 评述 → 数值溯源审计（编造数字被回喂/降级），RAG 上下文尽力注入 |
| GET/POST | `/sessions`，GET `/sessions/{id}/messages` | 会话（越权静默新建/404） |

user_id 一律取自 JWT `sub`；请求体伪造的身份字段全部忽略。

## 云服务器部署(Docker Compose)

```bash
# 项目根目录(含 docker-compose.yml):
cp .env.production.example .env   # 填 POSTGRES_PASSWORD / JWT_SECRET / OPENAI_* / WX_*
mkdir -p deploy/certs             # 放置 fullchain.pem + privkey.pem(微信要求 HTTPS)
bash deploy/deploy.sh             # 构建 + 启动 db/api + 健康检查 + 容器内冒烟
```

nginx 服务挂了 `profiles: ["proxy"]`，默认 `up -d` 不启动（联调期 80/443 可能被宿主机服务占用，
小程序调试直接走 `http://IP:8000` + 开发者工具勾选"不校验合法域名"）。域名备案+证书就绪后：
`docker compose --profile proxy up -d`。

注意：首次启动 migrations/sql 由 initdb.d 自动执行；数据卷已存在时需手动
`docker compose exec -T db psql -U billcount -d billcount -f /docker-entrypoint-initdb.d/0004_profile.sql`（新增迁移按序 0001→0004）。
国内云服务器直连 api.openai.com 通常不通，OPENAI_BASE_URL 需配中转或国内兼容端点（换 embedding 模型务必同步改迁移里的向量维度）。

## 小程序端

四栏 tabBar：`record` 记账（分类九宫格+金额，直连 /transactions/confirm）、`stats` 统计（echarts 环形图+分类总和+可折叠预算）、`review` AI 月度点评（/stats/review 结构化卡片）、`profile` 我的（微信一键登录/头像昵称资料/退出，走 /auth/me + /auth/profile）；聊天页 `chat`（SSE 打字机+确认卡片）从点评页「问 AI」进入。
统计页点任一分类行进入 `txns` 分类明细页（`?category=&month=`，本月该类的逐笔流水，支持删除与弹层编辑 PUT，返回后统计页自动刷新）。
字典与后端白名单同步于 `utils/dict.js` ↔ `app/services/txn_rules.py`。
`ec-canvas/` 组件与 `echarts.js` 需存在（GitHub 直连受限时可走 `https://cdn.jsdelivr.net/gh/ecomfe/echarts-for-weixin@master/ec-canvas/<file>`）。
