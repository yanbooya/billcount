"""★ SQL 安全校验 + 参数化只读执行层（架构安全核心）。

LLM 生成的任何 SQL 都必须先过 `validate_llm_sql`, 只允许本模块产出的
"归一化 SQL"(sql_final)进入 `run_readonly` 执行; LLM 原始候选永远不执行。

validate_llm_sql 的静态防线(sqlglot AST, 非正则猜测):
  1. 单语句: sqlglot.parse 结果必须恰好 1 条(多语句/分号拼接直接拒绝)
  2. 仅 SELECT: 根节点 ∈ {Select, Union(含 intersect/except)};
     且全树遍历封杀 Insert/Update/Delete/Drop/Create/Alter/Truncate/
     Grant/Copy/Merge/Into/Command/Use/Set/Refresh 等 DDL/DML/过程节点
  3. 表白名单: 仅 transactions/budgets/chat_sessions/messages(CTE 别名除外);
     pg_*/pg_catalog/information_schema 一律拒绝
  4. 参数占位符: 必须含且仅含 :user_id; 且 AST 中存在 user_id 列与 :user_id
     组成的比较谓词(user_id = :user_id / IN), 拒绝硬编码数字 ID
  5. 归一化重生成: 输出去注释(comments=False, 防注释走私)、补默认 LIMIT、
     pyformat 占位符还原为 :user_id; 序列化结果再验无 ';'/未授权占位符
run_readonly 的运行时防线:
  SET LOCAL TRANSACTION READ ONLY + statement_timeout; 绑定 user_id 参数;
  行数截断; 无论成败最终 ROLLBACK —— 执行层永不 commit(回滚验证)。
"""
from __future__ import annotations

import datetime as dt
import decimal
import re
import uuid
from typing import Any, Iterable

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

ALLOWED_TABLES = frozenset({"transactions", "budgets", "chat_sessions", "messages"})
ALLOWED_SCHEMAS = frozenset({"", "public"})
PLACEHOLDER = "user_id"  # 唯一允许的服务端绑定参数名

# 全树封杀的节点类型: 任何写入/结构变更/权限/过程调用/元命令
FORBIDDEN_NODES: tuple[type[exp.Expression], ...] = tuple(
    cls
    for cls in (
        getattr(exp, n, None)
        for n in (
            "Insert", "Update", "Delete", "Merge", "Drop", "Create", "Alter",
            "AlterColumn", "TruncateTable", "Grant", "GrantPrivilege",
            "Revoke", "Copy", "Command", "Into", "Use", "Set", "SetItem",
            "Refresh", "Attach", "Detach", "Transaction", "Commit",
            "Rollback", "Call", "Prepare", "Execute",
        )
    )
    if cls is not None
)

# 文件/网络/DoS 类危险函数(无论解析为 Anonymous 还是内置 Func)
DANGEROUS_FUNCS = frozenset({
    "pg_read_file", "pg_read_binary_file", "pg_ls_dir", "pg_stat_file",
    "pg_ls_waldir", "pg_ls_archive_statusdir", "pg_switch_wal", "pg_sleep",
    "pg_sleep_for", "pg_advisory_lock", "pg_cancel_backend",
    "pg_terminate_backend", "pg_reload_conf", "pg_create_restore_point",
    "lo_import", "lo_export", "dblink", "dblink_exec", "dblink_connect",
    "query_to_xml", "xmltext_from_file", "system", "sys_eval", "sys_exec",
})

# 输出中的异常绑定符: pyformat 残留 / 其他 :word 占位符 → 全部拒绝
_STRAY_BIND_RE = re.compile(r"%\(|(?<![:\w]):[a-zA-Z_]\w*")


class SqlGuardError(ValueError):
    """SQL 未通过安全校验。消息面向开发者, 可回喂给模型自我修正。"""


# ---------------------------------------------------------------------------
# 静态校验
# ---------------------------------------------------------------------------
def validate_llm_sql(sql: str, *, default_limit: int = 500) -> str:
    """校验并归一化 LLM 候选 SQL, 返回唯一可执行形态; 违规抛 SqlGuardError。"""
    text = (sql or "").strip().rstrip(";").strip()
    if not text:
        raise SqlGuardError("SQL 为空")

    # -- 防线 1: 单语句 ------------------------------------------------------
    try:
        parsed = [s for s in sqlglot.parse(text, read="postgres") if s is not None]
    except SqlglotError as e:
        raise SqlGuardError(f"SQL 无法解析: {e}") from e
    if len(parsed) != 1:
        raise SqlGuardError(f"仅允许单条语句, 检测到 {len(parsed)} 条(疑似分号拼接)")
    root = parsed[0]

    # -- 防线 2: 仅 SELECT ---------------------------------------------------
    # 注: 必须用 find_all 而非 walk() —— walk 产出 (node, parent, key) 三元组
    if not isinstance(root, (exp.Select, exp.Union, exp.Subquery, exp.Intersect, exp.Except)):
        raise SqlGuardError(f"仅允许 SELECT 查询, 收到 {type(root).__name__}")
    hit = next(root.find_all(*FORBIDDEN_NODES), None)
    if hit is not None:
        raise SqlGuardError(f"检测到禁用语法节点: {type(hit).__name__}")

    # -- 防线 3: 表白名单 / 系统目录 -----------------------------------------
    cte_names = {c.alias_or_name.lower() for c in root.find_all(exp.CTE)}
    used: set[str] = set()
    for t in root.find_all(exp.Table):
        name = (t.name or "").lower()
        schema = (t.db or "").lower()
        if not name:
            continue
        if schema not in ALLOWED_SCHEMAS:
            raise SqlGuardError(f"禁止访问非常规 schema: {schema or '?'}.{name}")
        if name.startswith("pg_") or schema.startswith("pg_"):
            raise SqlGuardError(f"禁止访问系统目录: {schema + '.' if schema else ''}{name}")
        if name in cte_names:
            continue  # CTE 别名不是物理表
        used.add(name)
    if not used:
        raise SqlGuardError("查询未引用任何数据表")
    illegal = used - ALLOWED_TABLES
    if illegal:
        raise SqlGuardError(f"表不在白名单 {sorted(ALLOWED_TABLES)}: {sorted(illegal)}")

    # -- 防线 4: 唯一的 :user_id 占位符 + 真实谓词 ---------------------------
    phs = {p.this for p in root.find_all(exp.Placeholder)}
    if not phs:
        raise SqlGuardError("缺少 :user_id 参数占位符(禁止裸 SQL 或硬编码用户 ID)")
    if phs - {PLACEHOLDER}:
        raise SqlGuardError(f"仅允许 :{PLACEHOLDER} 占位符, 发现: {sorted(phs - {PLACEHOLDER})}")
    if PLACEHOLDER not in phs:
        raise SqlGuardError(f"缺少 :{PLACEHOLDER} 参数占位符")
    if not _has_user_id_predicate(root):
        raise SqlGuardError("必须存在 user_id 与 :user_id 组成的过滤谓词, 如 user_id = :user_id")

    # -- 危险函数 -------------------------------------------------------------
    for fn in root.find_all(exp.Func):
        fname = (fn.name if isinstance(fn, exp.Anonymous) else type(fn).__name__).lower()
        if fname in DANGEROUS_FUNCS:
            raise SqlGuardError(f"禁用函数调用: {fname}()")

    # -- 防线 5: 归一化重生成(去注释 + 缺省 LIMIT) ----------------------------
    if root.args.get("limit") is None and hasattr(root, "limit"):
        root = root.limit(default_limit)
    clean = root.sql(dialect="postgres", comments=False)
    # sqlglot 把 :user_id 渲染为 psycopg 风格 %(user_id)s, 还原为 SQLAlchemy text() 语法
    clean = clean.replace(f"%({PLACEHOLDER})s", f":{PLACEHOLDER}")
    # 把合法的 :user_id 摘除后, 残余文本里不允许再出现绑定符(先排除误伤自己)
    residue = clean.replace(f":{PLACEHOLDER}", "")
    if ";" in clean or _STRAY_BIND_RE.search(residue):
        raise SqlGuardError("内部防线触发: 归一化 SQL 含分号或未知绑定符")
    return clean


def _has_user_id_predicate(root: exp.Expression) -> bool:
    """AST 中存在 user_id 列与 :user_id 占位符构成的过滤谓词。"""
    for pred in root.find_all((exp.EQ, exp.Is, exp.In)):
        cols = {c.name.lower() for c in pred.find_all(exp.Column)}
        phs = {p.this for p in pred.find_all(exp.Placeholder)}
        if PLACEHOLDER in cols and PLACEHOLDER in phs:
            return True
    return False


# ---------------------------------------------------------------------------
# 参数化只读执行
# ---------------------------------------------------------------------------
async def run_readonly(
    sql_final: str,
    user_id: int,
    *,
    timeout_ms: int = 5000,
    max_rows: int = 500,
) -> tuple[list[dict[str, Any]], bool]:
    """执行**已过校验**的 SQL: 只读事务 + 绑定 user_id + 执行后回滚。

    返回 (json 可序列化的行, 是否被截断)。仅接受 validate_llm_sql 的产物。
    """
    if f":{PLACEHOLDER}" not in sql_final:  # 防御: 未经校验的 SQL 禁止进入
        raise SqlGuardError("run_readonly 仅接受含 :user_id 占位符的归一化 SQL")
    from sqlalchemy import text  # 惰性 import: 让离线单测不依赖 DB 栈

    from app.db.session import get_sessionmaker

    sm = get_sessionmaker()
    async with sm() as session:
        conn = await session.connect()
        tx = await conn.begin()
        try:
            await conn.execute(text("SET LOCAL TRANSACTION READ ONLY"))
            await conn.execute(text(f"SET LOCAL statement_timeout = {int(timeout_ms)}"))
            result = await conn.execute(
                text(sql_final), {PLACEHOLDER: int(user_id)}
            )
            rows = [
                {k: _json_safe(v) for k, v in dict(m).items()}
                for m in result.mappings().all()
            ]
            truncated = len(rows) > max_rows
            return rows[:max_rows], truncated
        finally:
            # 回滚验证: 查询层永不提交 —— 即使连接池复用也不留任何事务痕迹
            await tx.rollback()


def _json_safe(v: Any) -> Any:
    """DB 值 → JSON 可序列化(数值转 float 以免 Decimal 破坏 SSE 帧)。"""
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return v.isoformat(sep=" ") if isinstance(v, dt.datetime) else v.isoformat()
    if isinstance(v, uuid.UUID):
        return str(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        return bytes(v).hex()
    if isinstance(v, list):
        return [_json_safe(x) for x in v]
    return v


def iter_table_names(sql: str) -> Iterable[str]:
    try:
        for stmt in sqlglot.parse(sql, read="postgres"):
            if stmt:
                for t in stmt.find_all(exp.Table):
                    if t.name:
                        yield t.name.lower()
    except SqlglotError:
        return
