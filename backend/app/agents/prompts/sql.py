"""SQL Agent 提示词: schema 文档 / 查询规范 / few-shot / rewrite 与生成消息组装。"""
from __future__ import annotations

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage

# ---------------------------------------------------------------------------
# Schema 文档(静态, 供 retrieve_schema 节点按问题相关性拼装)
# ---------------------------------------------------------------------------
SCHEMA_SECTIONS: dict[str, str] = {
    "transactions": """\
# transactions —— 收支流水表(核心表)
  id           BIGINT        主键
  user_id      BIGINT        账目所有者 —— 任何查询必须过滤 user_id = :user_id
  amount       NUMERIC(12,2) 金额, 恒为正数
  category     TEXT          受控枚举: 餐饮/交通/购物/住房/娱乐/医疗/教育/工资/理财/其他
                             其中 工资、理财 属于收入, 其余为支出
  occurred_at  TIMESTAMPTZ   账目发生时间(时间范围一律用它, 不用 created_at)
  description  TEXT          备注文本
  embedding    vector(1024)  向量列 —— 禁止在分析 SQL 中引用""",
    "budgets": """\
# budgets —— 预算表
  id         BIGINT        主键
  user_id    BIGINT        必须过滤 user_id = :user_id
  category   TEXT          分类枚举同上; 特殊值 'ALL' 表示总预算
  amount     NUMERIC(12,2) 预算金额
  period     TEXT          'monthly' | 'weekly'""",
    "chat_sessions": "# chat_sessions —— id, user_id, created_at (极少用于分析)",
    "messages": "# messages —— id, session_id, role, content, created_at (无 user_id 列, 一般禁止查询)",
}

QUERY_RULES = """\
硬性规范(违反任何一条都会被后端校验层直接拒绝):
1. 只写一条 SELECT(可含 WITH/UNION), 禁止分号、注释、任何写操作。
2. 每个被引用的 transactions/budgets 都必须带 user_id = :user_id —— :user_id 是服务端
   绑定的唯一占位符, 禁止写成具体数字, 禁止发明其它 :占位符; 时间等值一律写字面量。
3. 只允许表: transactions, budgets, chat_sessions (messages 除非明确要聊天记录否则不用)。
4. 时间范围用半开区间: occurred_at >= 'YYYY-MM-DD' AND occurred_at < 'YYYY-MM-DD'。
5. 金额聚合用 ROUND(SUM(amount)::numeric, 2); 计数用 COUNT(*)。
6. "支出"= category NOT IN ('工资','理财'); "收入"= category IN ('工资','理财')。
7. 结尾不要 LIMIT 除非问题含"前N/最少的几笔"这类要求。
8. 输出 JSON: {"sql": "<一条SQL>", "explanation": "<一句话思路>"} , 不要别的文字。"""

FEW_SHOTS: list[tuple[str, str]] = [
    (
        "2026年10月餐饮总支出是多少",
        "SELECT ROUND(SUM(amount)::numeric, 2) AS total "
        "FROM transactions WHERE user_id = :user_id AND category = '餐饮' "
        "AND occurred_at >= '2026-10-01' AND occurred_at < '2026-11-01'",
    ),
    (
        "最近半年每月支出趋势",
        "SELECT to_char(date_trunc('month', occurred_at), 'YYYY-MM') AS month, "
        "ROUND(SUM(amount)::numeric, 2) AS total FROM transactions "
        "WHERE user_id = :user_id AND category NOT IN ('工资','理财') "
        "AND occurred_at >= '2026-05-01' AND occurred_at < '2026-11-24' "
        "GROUP BY 1 ORDER BY 1",
    ),
    (
        "这个月餐饮预算还差多少超支",
        "SELECT ROUND(SUM(t.amount)::numeric, 2) AS spent, MAX(b.amount) AS budget, "
        "ROUND((SUM(t.amount) - MAX(b.amount))::numeric, 2) AS over "
        "FROM transactions t JOIN budgets b ON b.user_id = :user_id AND b.category = '餐饮' "
        "WHERE t.user_id = :user_id AND t.category = '餐饮' "
        "AND t.occurred_at >= '2026-11-01' AND t.occurred_at < '2026-12-01' AND b.period = 'monthly'",
    ),
]

# ---------------------------------------------------------------------------
# rewrite_question: 把问题里的相对时间落成绝对日期区间
# ---------------------------------------------------------------------------
REWRITE_SYSTEM = """\
你是记账查询规划器。把用户问题改写为规范检索问题, 并把相对时间("上个月/本周/最近三天")
按当前日期解析为绝对日期区间(左闭右开)。无法确定时间时 time_start/time_end 填 null。
只输出 JSON: {"question": "<规范问题>", "time_start": "YYYY-MM-DD"|null,
"time_end": "YYYY-MM-DD"|null, "note": "<可选: 口径说明, 如支出含哪些分类>"}"""


def build_rewrite_messages(question: str, today: str) -> list[BaseMessage]:
    return [
        SystemMessage(content=REWRITE_SYSTEM),
        HumanMessage(content=f"当前日期: {today}\n用户问题: {question}\n请输出 JSON。"),
    ]


# ---------------------------------------------------------------------------
# generate_sql
# ---------------------------------------------------------------------------
GEN_SYSTEM = f"""\
你是 PostgreSQL 记账查询 SQL 生成器。基于给定 schema 与规范生成一条只读 SELECT。
{QUERY_RULES}

示例:
""" + "\n\n".join(
    f"问: {q}\n答: {{\"sql\": \"{s}\", \"explanation\": \"...\"}}" for q, s in FEW_SHOTS
)


def build_gen_messages(
    *,
    question: str,
    time_start: str | None,
    time_end: str | None,
    today: str,
    schema_ctx: str,
    feedback: str | None = None,
    prev_sql: str | None = None,
) -> list[BaseMessage]:
    parts = [
        f"当前日期: {today}",
        f"参考时间区间(若为 null 需自行从问题推断): [{time_start}, {time_end})",
        schema_ctx,
        f"问题: {question}",
    ]
    if feedback:  # reflect 节点的重试反馈
        parts.append(
            "上一版 SQL 未通过, 修正后重新输出。\n"
            f"失败原因: {feedback}"
            + (f"\n上一版 SQL:\n{prev_sql}" if prev_sql else "")
        )
    return [SystemMessage(content=GEN_SYSTEM), HumanMessage(content="\n\n".join(parts))]
