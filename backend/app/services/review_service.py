"""AI 月度消费点评: 确定性事实(SQL+纯函数) → 强模型 JSON 点评 → 数值溯源审计。

架构红线: 所有数字在 stats_service/stores 层算完塞进材料, LLM 只写评述文字;
评述中出现无材料出处的金额/百分比 → 一次回喂修正 → 仍不过则降级 fallback,
返回纯结构化事实(前端退化为数字卡), 绝不放行编造数字。

全 DI 签名(stats_store/llm/embedder/retriever 均可注入), 离线零网络零 DB 测试。
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
from typing import Any, Sequence

from langchain_core.messages import AIMessage

from app.agents.nodes._parse import content_to_text, extract_json
from app.agents.nodes.rag import ungrounded_money
from app.agents.prompts.review import build_review_messages
from app.core.config import get_settings
from app.services import stats_service as ss

logger = logging.getLogger(__name__)

_EXPECTED_ITEMS = 4


# ---------------------------------------------------------------------------
# 纯函数层: 事实组装(全部确定性数字, 无 LLM)
# ---------------------------------------------------------------------------
def assemble_facts(cur: dict, prev: dict) -> dict:
    """本月/上月 build_summary 结果 → 点评材料字典。

    mom_*_pct: 环比百分比, 上月基数为 0 时置 None(禁止除零造数)。
    """
    def mom(a: float, b: float) -> float | None:
        return round((a - b) / b * 100, 1) if b else None

    return {
        "month": cur["month"],
        "expense": cur["expense"],
        "income": cur["income"],
        "net": cur["net"],
        "by_category": [
            {"category": c["category"], "total": c["total"],
             "pct": c["pct"], "count": c["count"], "is_income": c["is_income"]}
            for c in cur["by_category"]
        ],
        "budget_status": cur["budget_status"],
        "prev_month": prev["month"],
        "prev_expense": prev["expense"],
        "prev_income": prev["income"],
        "mom_expense_pct": mom(cur["expense"], prev["expense"]),
        "mom_income_pct": mom(cur["income"], prev["income"]),
    }


def render_material(f: dict) -> str:
    """facts → 带单位(元/%)的可照抄文本。

    审计只识别带单位数字(ungrounded_money 的正则如此), JSON 里的裸数字
    "520.0" 不算出处 —— 所以必须渲染一份 元/% 形态给模型逐字引用。
    """
    lines = [
        f"本月 {f['month']}: 总支出 {f['expense']:g}元, 总收入 {f['income']:g}元, 结余 {f['net']:g}元",
        f"上月 {f['prev_month']}: 总支出 {f['prev_expense']:g}元, 总收入 {f['prev_income']:g}元",
    ]
    spends = [c for c in f["by_category"] if not c["is_income"]]
    incomes = [c for c in f["by_category"] if c["is_income"]]
    if spends:
        lines.append("支出分类:")
        lines += [f"  {c['category']} {c['total']:g}元 (占比 {c['pct']:g}%, {c['count']}笔)"
                  for c in spends]
    if incomes:
        lines.append("收入分类:")
        lines += [f"  {c['category']} {c['total']:g}元 (占比 {c['pct']:g}%, {c['count']}笔)"
                  for c in incomes]
    if f["budget_status"]:
        lines.append("预算执行:")
        for b in f["budget_status"]:
            lines.append(
                f"  {b['category']} 预算 {b['budget']:g}元, 已花 {b['spent']:g}元, "
                f"剩余 {b['remaining']:g}元 ({'已超支' if b['overspent'] else '未超支'})")
    else:
        lines.append("尚未设置预算")
    if f["mom_expense_pct"] is None:
        lines.append("环比: 上月没有支出, 无法计算支出环比")
    else:
        v = f["mom_expense_pct"]
        lines.append(f"环比: 支出比上月{'增长' if v >= 0 else '下降'} {abs(v):g}%")
    if f["mom_income_pct"] is None:
        lines.append("环比: 上月没有收入, 无法计算收入环比")
    else:
        v = f["mom_income_pct"]
        lines.append(f"环比: 收入比上月{'增长' if v >= 0 else '下降'} {abs(v):g}%")
    return "\n".join(lines)


def validate_review(obj: dict) -> dict:
    """结构校验(不合格抛 ValueError 触发回喂) + 宽松截断(不触发重试)。"""
    if not isinstance(obj, dict):
        raise ValueError("输出不是 JSON 对象")
    try:
        score = int(obj["score"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("score 缺失或不是整数")
    score = max(0, min(100, score))

    verdict = str(obj.get("verdict") or "").strip()
    if not verdict:
        raise ValueError("verdict 缺失或为空")

    items = obj.get("items")
    if not isinstance(items, list) or not (2 <= len(items) <= 8):
        raise ValueError(f"items 必须是 2-8 条数组, 实际 {items!r:.80}")
    norm = []
    for it in items:
        if not isinstance(it, dict) or not str(it.get("text") or "").strip():
            raise ValueError(f"items 元素缺 title/text: {it!r:.80}")
        norm.append({"title": str(it.get("title") or "")[:12],
                     "text": str(it["text"]).strip()[:120]})
    return {"score": score, "verdict": verdict[:60], "items": norm}


# ---------------------------------------------------------------------------
# 生成层
# ---------------------------------------------------------------------------
async def generate_review(
    user_id: int,
    month: str,
    *,
    stats_store: Any = None,
    llm: Any = None,
    embedder: Any = None,
    retriever: Any = None,
) -> dict:
    """返回 {status: ok|no_data|fallback, month, facts, [score/verdict/items]}。"""
    s = get_settings()
    store = stats_store if stats_store is not None else _default_stats_store()

    start, end = ss.parse_month(month)
    cur = ss.build_summary(month, await store.summary_data(user_id, start, end))
    prev_month = f"{ss.add_months(start, -1):%Y-%m}"
    p_start, p_end = ss.parse_month(prev_month)
    prev = ss.build_summary(
        prev_month, await store.summary_data(user_id, p_start, p_end))

    facts = assemble_facts(cur, prev)
    if facts["expense"] <= 0 and facts["income"] <= 0:
        return {"status": "no_data", "month": month, "facts": facts}

    refs = await _collect_refs(user_id, month,
                               embedder=embedder, retriever=retriever)
    material = render_material(facts)
    # 审计白名单 = 带单位渲染文本 + 原始 facts JSON + RAG 参考文档
    allowed_text = material + "\n" + json.dumps(facts, ensure_ascii=False)
    allowed_text += "\n" + "\n".join(refs)
    today = f"{dt.datetime.now():%Y-%m-%d}"

    llm = llm if llm is not None else _default_llm()
    msgs = build_review_messages(material, refs, today)
    timeout = s.router_timeout_s * 4

    text = ""
    stray: list[float] = []
    problem = ""
    for attempt in range(1 + s.rag_grounding_retries):
        review = None
        try:
            raw = await asyncio.wait_for(llm.ainvoke(msgs), timeout=timeout)
            text = content_to_text(raw.content).strip()
            review = validate_review(extract_json(text))
        except Exception as e:  # noqa: BLE001 — LLM 输出不可信, 全兜
            problem = f"输出未通过结构校验: {type(e).__name__}: {e}"

        if review is not None:
            answer_text = review["verdict"] + "\n" + "\n".join(
                f'{i["title"]}{i["text"]}' for i in review["items"])
            stray = ungrounded_money(answer_text, allowed_text)
            if not stray:
                return {"status": "ok", "month": month, "facts": facts, **review}
            problem = "以下金额/百分比在材料中找不到逐字出处"

        if attempt < s.rag_grounding_retries:
            # 回喂修正: 带上问题描述 + 无出处数字 + 上一版原文(同 rag 分支套路)
            msgs = build_review_messages(
                material, refs, today,
                feedback=problem, bad_values=stray, prev_text=text)
            continue
        logger.warning("月度点评降级(user=%s month=%s): %s stray=%s",
                       user_id, month, problem, stray)

    return {"status": "fallback", "month": month, "facts": facts}


async def _collect_refs(
    user_id: int, month: str,
    *, embedder: Any, retriever: Any,
) -> list[str]:
    """RAG 补充上下文: 用户偏好/预算向量文档, 尽力而为, 失败静默降级空表。"""
    s = get_settings()
    try:
        fn_e = embedder or _default_embedder()
        emb = (await asyncio.wait_for(
            fn_e([f"{month} 月度消费 预算 偏好"]), timeout=15))[0]
        fn_r = retriever or _default_retriever()
        docs = await asyncio.wait_for(fn_r(emb, user_id), timeout=15)
        return [d["content"][:s.rag_doc_max_chars] for d in docs[:s.rag_top_k]]
    except Exception as e:  # noqa: BLE001
        logger.warning("点评 RAG 上下文获取失败(忽略): %s", e)
        return []


def _default_stats_store():
    from app.services.stores import StatsStore
    return StatsStore()


def _default_llm():
    from app.agents.llm import get_strong_llm
    return get_strong_llm()


def _default_embedder():
    from app.services.embedding import get_embedder
    return get_embedder()


def _default_retriever():
    from app.services.rag_store import default_retriever
    return default_retriever()
