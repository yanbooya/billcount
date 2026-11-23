"""SQL Agent 子图节点。

链路(装配见 app/agents/graph.py::build_sql_subgraph):

  rewrite_question → retrieve_schema → generate_sql → validate_sql
        → (通过) execute_sql → reflect ──(有数据)→ END
        → (拒绝) ────────↑      ↑──(空结果/异常, ≤2次)──→ generate_sql
                                    └──(重试耗尽)→ END(answer=友好文案)

铁律: LLM 只出现在 rewrite/generate 两个节点; validate/execute 是纯后端代码,
执行层只认 validate 产出的 sql_final, 且永远参数化 + 只读事务 + 回滚。
"""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import BaseModel, Field, field_validator

from app.agents.nodes._parse import content_to_text, extract_json
from app.agents.prompts import sql as sql_prompts
from app.agents.state import GraphState
from app.core.config import get_settings
from app.db import sql_guard

logger = logging.getLogger(__name__)

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class QuerySpec(BaseModel):
    """rewrite_question 的结构化输出。"""

    question: str
    time_start: str | None = None
    time_end: str | None = None
    note: str | None = None

    @field_validator("time_start", "time_end", mode="before")
    @classmethod
    def _date_or_none(cls, v):
        if v is None:
            return None
        v = str(v).strip()
        return v if _DATE_RE.match(v) else None

    @field_validator("question", mode="before")
    @classmethod
    def _str(cls, v):
        return str(v or "").strip()


class SqlGenOut(BaseModel):
    sql: str
    explanation: str = ""


def _today(state: GraphState) -> str:
    return state.get("today") or ""


# ---------------------------------------------------------------------------
# 1. rewrite_question —— 强模型: 规范化问题 + 解析相对时间为绝对区间
# ---------------------------------------------------------------------------
async def rewrite_question(state: GraphState, *, llm: BaseChatModel | None = None) -> dict:
    base = (state.get("rewritten_query") or state.get("message") or "").strip()
    fallback = QuerySpec(question=base)
    if not base:
        return {"query_spec": fallback.model_dump(), "errors": ["rewrite: 空问题"]}
    try:
        s = get_settings()
        llm = llm or _strong_llm()
        msgs = sql_prompts.build_rewrite_messages(base, _today(state))
        raw = await asyncio.wait_for(llm.ainvoke(msgs), timeout=s.router_timeout_s)
        spec = QuerySpec.model_validate(extract_json(content_to_text(raw.content)))
        if not spec.question:
            spec.question = base
    except Exception as e:  # 非关键路径: 失败就用路由阶段给的重写问题
        logger.warning("rewrite_question 降级: %s", e)
        spec = fallback
    return {"query_spec": spec.model_dump()}


# ---------------------------------------------------------------------------
# 2. retrieve_schema —— 确定性: 按问题关键词挑选相关表文档(无 LLM)
# ---------------------------------------------------------------------------
_BUDGET_HINTS = ("预算", "超支", "花销目标", "控制", "剩余额度")


def retrieve_schema(state: GraphState) -> dict:
    q = (state.get("query_spec") or {}).get("question") or state.get("message") or ""
    tables = ["transactions"]
    if any(k in q for k in _BUDGET_HINTS):
        tables.append("budgets")
    doc = "\n\n".join(sql_prompts.SCHEMA_SECTIONS[t] for t in tables)
    return {"schema_ctx": doc}


# ---------------------------------------------------------------------------
# 3. generate_sql —— 强模型: 产出候选 SQL(JSON), 带 reflect 反馈时进行修正
# ---------------------------------------------------------------------------
async def generate_sql(state: GraphState, *, llm: BaseChatModel | None = None) -> dict:
    s = get_settings()
    spec_raw = state.get("query_spec") or {}
    try:
        spec = QuerySpec.model_validate(spec_raw)
    except Exception:
        spec = QuerySpec(question=(state.get("message") or "").strip())
    try:
        llm = llm or _strong_llm()
        msgs = sql_prompts.build_gen_messages(
            question=spec.question,
            time_start=spec.time_start,
            time_end=spec.time_end,
            today=_today(state),
            schema_ctx=state.get("schema_ctx", ""),
            feedback=state.get("sql_reflection"),
            prev_sql=state.get("sql") or None,
        )
        raw = await asyncio.wait_for(llm.ainvoke(msgs), timeout=s.router_timeout_s * 2)
        gen = SqlGenOut.model_validate(extract_json(content_to_text(raw.content)))
        return {"sql": gen.sql.strip(), "sql_explanation": gen.explanation, "sql_error": None}
    except Exception as e:
        logger.warning("generate_sql 失败: %s", e)
        return {"sql": "", "sql_explanation": "", "sql_error": f"SQL 生成失败: {type(e).__name__}: {e}"}


# ---------------------------------------------------------------------------
# 4. validate_sql —— ★ 纯后端安全校验(sql_guard), 非 LLM
# ---------------------------------------------------------------------------
def validate_sql(state: GraphState) -> dict:
    try:
        clean = sql_guard.validate_llm_sql(
            state.get("sql") or "", default_limit=get_settings().sql_default_limit
        )
        return {"sql_final": clean, "sql_error": None}
    except sql_guard.SqlGuardError as e:
        return {"sql_final": None, "sql_error": f"SQL 校验拒绝: {e}"}


def route_after_validate(state: GraphState) -> str:
    return "execute_sql" if (state.get("sql_final") and not state.get("sql_error")) else "reflect"


# ---------------------------------------------------------------------------
# 5. execute_sql —— ★ 后端参数化只读执行(注入 user_id), 非 LLM
# ---------------------------------------------------------------------------
async def execute_sql(state: GraphState, *, db_runner=None) -> dict:
    sql_final = state.get("sql_final")
    if not sql_final or state.get("sql_error"):
        return {}  # 防御: 未经校验的 SQL 绝不执行(正常由条件边挡住)
    runner = db_runner or _default_runner
    try:
        rows, truncated = await runner(sql_final, int(state["user_id"]))
        return {"sql_result": rows, "sql_truncated": truncated, "sql_error": None}
    except Exception as e:
        logger.warning("execute_sql 运行错误: %s", e)
        return {"sql_result": None, "sql_error": f"SQL 执行出错: {type(e).__name__}: {str(e)[:200]}"}


async def _default_runner(sql: str, user_id: int) -> tuple[list[dict], bool]:
    s = get_settings()
    return await sql_guard.run_readonly(
        sql, user_id, timeout_ms=s.sql_timeout_ms, max_rows=s.sql_max_rows
    )


# ---------------------------------------------------------------------------
# 6. reflect —— 判定: 成功 / 重试(≤2) / 耗尽(友好文案)
# ---------------------------------------------------------------------------
def reflect(state: GraphState) -> dict:
    s = get_settings()
    err = state.get("sql_error")
    rows = state.get("sql_result")
    retry = int(state.get("sql_retry") or 0)

    if err is None and rows:  # 成功
        return {"sql_agent_status": "ok", "sql_retry": 0, "sql_reflection": None}

    if retry >= s.sql_max_retries:  # 重试耗尽 → 终态友好文案
        if err is None:  # 两次放宽后仍为空: 是"真没有数据", 不是故障
            answer = "没有查到你符合条件的账目记录。可以试试放宽时间范围，或者换个说法再问。"
            return {"sql_agent_status": "exhausted", "sql_retry": 0, "sql_reflection": None,
                    "sql_error": None, "answer": answer}
        answer = "抱歉，这个查询暂时没能完成。可以换一种问法（补上时间范围和分类），或稍后再试。"
        return {"sql_agent_status": "exhausted", "sql_retry": 0, "sql_reflection": None,
                "answer": answer, "errors": [f"sql_agent 重试{retry}次后放弃: {str(err)[:200]}"]}

    # 组织回喂给 generate_sql 的修正反馈
    if err:
        feedback = str(err)
    else:
        feedback = (
            "上一次查询执行成功但返回 0 行。请检查: 时间区间是否过窄或与问题不符; "
            "category 拼写是否属于枚举(餐饮/交通/购物/住房/娱乐/医疗/教育/工资/理财/其他); "
            "是否误把收入分类当成了支出。适当放宽条件后重新生成, 仍然只输出一版 SQL。"
        )
    return {"sql_agent_status": "retrying", "sql_retry": retry + 1,
            "sql_reflection": feedback, "sql_error": None, "sql_result": None}


def route_after_reflect(state: GraphState) -> str:
    from langgraph.graph import END

    return "generate_sql" if state.get("sql_agent_status") == "retrying" else END


# ---------------------------------------------------------------------------
def _strong_llm() -> BaseChatModel:
    from app.agents.llm import get_strong_llm  # 懒加载, 测试可注入假模型

    return get_strong_llm()
