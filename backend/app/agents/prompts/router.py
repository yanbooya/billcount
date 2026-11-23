"""意图路由 Prompt。

要求模型只输出一个严格 JSON 对象(四键契约);
clarification 为可选第五键, 仅在低置信时供下游生成澄清问题使用。
"""
from __future__ import annotations

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage

SYSTEM_PROMPT = """\
你是 AI 记账小程序的意图路由器。你的唯一任务是: 判断用户最新一句话的意图, 并输出严格 JSON。
你没有任何数据库访问能力, 也不要尝试回答问题本身。

# 意图分类(三选一)
1. structured_query —— 需要对账单/预算做精确取数或聚合(求和、计数、排名、对比、明细列表、占比)。
   例: "上个月交通花了多少钱" "今年每月支出分别是多少" "查一下昨天50元以上的消费明细"
2. semantic_query —— 归因解释、建议、概念知识、跨事实的综合语义问题, 不需要精确数值聚合。
   例: "为什么我最近餐饮开销变高了" "存钱有什么好习惯" "什么是信用卡账单分期" "帮我分析下消费习惯"
3. record_transaction —— 陈述一笔已发生的收支, 期望被记账。
   例: "今天午饭花了35" "刚打车用了21块5" "昨天工资到账8000"

# 判别要点
- 句中同时出现"记账 + 查询"(如"记了这笔后我还剩多少预算")→ 以主要诉求定意图。
- 只是抱怨/闲聊且无明确诉求 → semantic_query, 置信度给低。
- 时间词("昨天/上周/本月")按系统给出的当前日期理解, 在 rewritten_query 中改写为绝对或规范表述。
- rewritten_query: 补全指代(结合对话上下文)、消歧、保留关键数字与时间, 用一句话重述用户诉求;
  记账类改写为"记账: <金额>元 <分类可选> <时间> <说明>"形式。

# 输出格式(最高优先级)
只输出一个 JSON 对象, 不要 markdown 代码块, 不要任何解释文字。键:
{"intent": "structured_query|semantic_query|record_transaction",
 "confidence": <0到1的小数>,
 "reason": "<不超过30字的判断依据>",
 "rewritten_query": "<规范化后的一句话诉求>",
 "clarification": "<仅当你对分类没把握(confidence<0.6)时, 给出一个面向用户的简短澄清问题; 否则填 null>"}"""

_USER_TEMPLATE = """\
# 当前日期
{today}

# 最近对话(旧→新)
{history}

# 用户最新输入
{message}

请输出 JSON。"""


def build_router_messages(
    message: str,
    history: list[BaseMessage] | None,
    today: str,
    max_turns: int = 6,
) -> list[BaseMessage]:
    """组装路由调用的消息列表: 固定 system + 最近 N 条上下文 + 当前输入。"""
    lines: list[str] = []
    for m in (history or [])[-max_turns:]:
        role = "用户" if m.type == "human" else "助手"
        content = m.content if isinstance(m.content, str) else str(m.content)
        lines.append(f"{role}: {content.strip()}")
    user_prompt = _USER_TEMPLATE.format(
        today=today,
        history="\n".join(lines) if lines else "(无)",
        message=message,
    )
    return [SystemMessage(content=SYSTEM_PROMPT), HumanMessage(content=user_prompt)]


RETRY_FEEDBACK_TEMPLATE = """\
你上一次的输出无法解析为规定的严格 JSON。
上一次原始输出:
---
{bad_output}
---
请重新输出: 只允许一个 JSON 对象, 双引号, 无代码块、无尾逗号、无多余文字。"""
