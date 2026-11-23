"""sql_guard 静态校验层单测(纯函数, 无 DB)。

逐条覆盖规格要求: 仅 SELECT / 禁止分号多语句 / 禁止 DDL/DML /
必须包含 user_id 参数占位符 / 表白名单, 以及归一化与纵深防御。
"""
from __future__ import annotations

import datetime as dt
import decimal
import uuid

import pytest

from app.db import sql_guard as g

GOOD = (
    "SELECT category, ROUND(SUM(amount)::numeric, 2) AS total FROM transactions "
    "WHERE user_id = :user_id AND occurred_at >= '2026-10-01' "
    "AND occurred_at < '2026-11-01' GROUP BY category"
)


def rejects(sql, *, match=None):
    with pytest.raises(g.SqlGuardError, match=match):
        g.validate_llm_sql(sql)


# ---------------------------------------------------------------- 正向
def test_valid_sql_normalized():
    clean = g.validate_llm_sql(GOOD)
    assert ":user_id" in clean          # 占位符原样可被 SQLAlchemy text() 识别
    assert "%(" not in clean            # pyformat 残留已还原
    assert ";" not in clean
    assert "LIMIT 500" in clean.upper()  # 缺省 LIMIT 注入
    assert "DECIMAL" in clean.upper()   # 归一化重生成(非原样回显)


def test_trailing_semicolon_tolerated():
    g.validate_llm_sql(GOOD + ";")
    g.validate_llm_sql(GOOD + " ;\n ")


def test_explicit_limit_kept():
    clean = g.validate_llm_sql(GOOD + " LIMIT 10")
    assert clean.upper().count("LIMIT") == 1 and "LIMIT 10" in clean


def test_cte_and_union_allowed():
    g.validate_llm_sql(
        "WITH m AS (SELECT occurred_at, amount FROM transactions WHERE user_id = :user_id) "
        "SELECT date_trunc('month', occurred_at) AS mo, SUM(amount) FROM m GROUP BY 1"
    )
    g.validate_llm_sql(
        "SELECT amount FROM transactions WHERE user_id = :user_id "
        "UNION ALL SELECT amount FROM budgets WHERE user_id = :user_id"
    )


def test_qualified_schema_public_allowed():
    g.validate_llm_sql("SELECT id FROM public.transactions t WHERE t.user_id = :user_id")


# ---------------------------------------------------------------- 规格五大禁令
def test_multi_statement_rejected():
    rejects(
        "SELECT id FROM transactions WHERE user_id=:user_id; DROP TABLE transactions",
        match="单条语句",
    )


@pytest.mark.parametrize("bad", [
    "INSERT INTO transactions (user_id, amount) VALUES (1, 10)",
    "UPDATE transactions SET amount = 0 WHERE user_id = :user_id",
    "DELETE FROM transactions WHERE user_id = :user_id",
    "DROP TABLE transactions",
    "CREATE TABLE evil (a int)",
    "ALTER TABLE transactions ADD COLUMN evil int",
    "TRUNCATE transactions",
    "GRANT ALL ON transactions TO PUBLIC",
    "SELECT * INTO evil FROM transactions WHERE user_id = :user_id",  # SELECT INTO
    "COPY transactions TO '/tmp/x.csv'",
    "SET search_path TO evil",
    "CALL some_proc()",
])
def test_ddl_dml_and_meta_rejected(bad):
    rejects(bad)


def test_user_id_placeholder_required():
    rejects("SELECT SUM(amount) FROM transactions WHERE user_id = 42", match="占位符|谓词")
    # 有占位符但不在过滤谓词里 → 依然拒绝(不能只 select 出来当摆设)
    rejects("SELECT :user_id AS uid FROM transactions", match="谓词")


def test_only_user_id_placeholder_allowed():
    rejects(
        "SELECT * FROM transactions WHERE user_id = :user_id AND occurred_at >= :start",
        match="仅允许 :user_id",
    )


@pytest.mark.parametrize("bad", [
    "SELECT * FROM users WHERE id = :user_id",
    "SELECT * FROM pg_catalog.pg_user",
    "SELECT * FROM information_schema.tables",
    "SELECT * FROM secret_table WHERE user_id = :user_id",
])
def test_table_whitelist(bad):
    rejects(bad, match="白名单|schema|系统目录")


def test_no_table_rejected():
    rejects("SELECT 1", match="未引用任何")


def test_empty_rejected():
    rejects("   ")
    rejects("")


# ---------------------------------------------------------------- 纵深防御
def test_dangerous_funcs_rejected():
    rejects("SELECT pg_sleep(10) FROM transactions WHERE user_id = :user_id", match="禁用函数")
    rejects("SELECT pg_read_file('/etc/passwd') FROM transactions WHERE user_id = :user_id")


def test_comment_smuggling_neutralized():
    sql = "SELECT id FROM transactions WHERE user_id = :user_id -- ; DROP TABLE x"
    clean = g.validate_llm_sql(sql)
    assert ";" not in clean and "--" not in clean and "DROP" not in clean.upper()
    sql2 = "SELECT id FROM transactions /* 假装 ; DELETE FROM x */ WHERE user_id = :user_id"
    clean2 = g.validate_llm_sql(sql2)
    assert "/*" not in clean2 and "DELETE" not in clean2.upper()


def test_iter_table_names():
    assert set(g.iter_table_names(GOOD)) == {"transactions"}


# ---------------------------------------------------------------- 值归一化
def test_json_safe_conversions():
    assert g._json_safe(decimal.Decimal("233.50")) == 233.5
    assert g._json_safe(dt.datetime(2026, 11, 1, 9, 30)) == "2026-11-01 09:30:00"
    assert g._json_safe(dt.date(2026, 11, 1)) == "2026-11-01"
    assert g._json_safe(b"\x01\x02") == "0102"
    assert g._json_safe(uuid.UUID(int=0)) == "00000000-0000-0000-0000-000000000000"
    assert g._json_safe([decimal.Decimal("1.5"), None]) == [1.5, None]
    assert g._json_safe(7) == 7


async def _never_runs():  # run_readonly 的守卫分支不需要真实 DB
    rejects_ok = False
    try:
        await g.run_readonly("SELECT 1", 1)
    except g.SqlGuardError:
        rejects_ok = True
    assert rejects_ok


def test_run_readonly_requires_placeholder():
    import asyncio

    asyncio.run(_never_runs())
