"""RAG 存取层: 三类语义上下文的写入(向量)与检索(pgvector)。

写入分流(与库表设计一致):
  - 流水摘要  → transactions.embedding(0001 既有列)
  - 预算快照 / 偏好声明 → user_context 表(0002 迁移)

所有文档写入时都带 `[标签]` 前缀(如 `[预算|月度|餐饮] 月度预算2000元`),
检索命中后原样注入 Prompt —— 前缀即引用来源, 供"回答必须引用来源"使用。

纯函数(格式化/排序过滤)可离线单测; SQL 函数走真实 PG+pgvector。
"""
from __future__ import annotations

import datetime as dt
import decimal
import re
from typing import Any, Sequence

from app.core.config import get_settings
from app.services.embedding import Embedder, get_embedder, to_vector_literal

SOURCE_LABEL_RE = re.compile(r"^\[([^\]]+)\]")

RagDoc = dict[str, Any]  # {content, source, similarity}


# ---------------------------------------------------------------------------
# 文档格式化(写入侧, 纯函数)
# ---------------------------------------------------------------------------
def fmt_money(x: decimal.Decimal | float | int | str) -> str:
    """金额展示归一: 2000.00 → '2000', 35.50 → '35.5'(影响溯源比对的数值形态)。"""
    d = decimal.Decimal(str(x))
    s = format(d.quantize(decimal.Decimal("0.01")), "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def _date_part(v: Any) -> str:
    if isinstance(v, dt.datetime):
        return v.date().isoformat()
    if isinstance(v, dt.date):
        return v.isoformat()
    return str(v)[:10]


def truncate_text(text: str, n: int | None = None) -> str:
    n = n or get_settings().rag_doc_max_chars
    text = re.sub(r"\s+", " ", (text or "").strip())
    return text[:n] + "…" if len(text) > n else text


def format_txn_document(*, occurred_at: Any, category: str,
                        amount: Any, description: str = "") -> str:
    desc = truncate_text(description, 80)
    tail = f" | {desc}" if desc else ""
    return f"[记账|{_date_part(occurred_at)}|{category}] {fmt_money(amount)}元{tail}"


def format_budget_document(*, category: str, amount: Any, period: str) -> str:
    per = "月度" if period == "monthly" else "周度"
    if category == "ALL":
        return f"[预算|{per}|总预算] {per}总预算为{fmt_money(amount)}元"
    return f"[预算|{per}|{category}] {per}{category}预算为{fmt_money(amount)}元"


def format_preference_document(text: str) -> str:
    return f"[偏好] {truncate_text(text)}"


def parse_source_label(content: str) -> str:
    m = SOURCE_LABEL_RE.match(content or "")
    return m.group(1) if m else "上下文"


# ---------------------------------------------------------------------------
# 检索结果排序过滤(纯函数)
# ---------------------------------------------------------------------------
def rank_documents(docs: Sequence[RagDoc], *, max_distance: float, top_k: int) -> list[RagDoc]:
    """按相似度降序; 剔除余弦距离超阈值的噪声; 按 content 去重; 截断 top_k。

    约定 doc["similarity"] = 1 - cosine_distance, 缺省视为 0.5 保留。
    """
    floor = 1.0 - max_distance
    seen: set[str] = set()
    kept: list[RagDoc] = []
    for d in sorted(docs, key=lambda x: x.get("similarity") or 0.0, reverse=True):
        sim = d.get("similarity")
        if sim is not None and sim < floor:
            continue
        if d["content"] in seen:
            continue
        seen.add(d["content"])
        kept.append(d)
        if len(kept) >= top_k:
            break
    return kept


# ---------------------------------------------------------------------------
# 写入(需要真实 DB)
# ---------------------------------------------------------------------------
async def _embed_one(text: str, embedder: Embedder | None) -> list[float]:
    return (await (embedder or get_embedder())([text]))[0]


def _session_factory():
    from app.db.session import get_sessionmaker

    return get_sessionmaker()


async def index_transaction(
    *, user_id: int, txn_id: int, occurred_at: Any, category: str,
    amount: Any, description: str = "", embedder: Embedder | None = None,
) -> str:
    """记账落库后同步调用: 生成摘要向量写入 transactions.embedding。返回文档文本。"""
    from sqlalchemy import text as sqltext

    content = format_txn_document(occurred_at=occurred_at, category=category,
                                  amount=amount, description=description)
    emb = to_vector_literal(await _embed_one(content, embedder))
    async with _session_factory()() as s, s.begin():
        await s.execute(
            sqltext("UPDATE transactions SET embedding = CAST(:v AS vector) "
                    "WHERE id = :id AND user_id = :uid"),
            {"v": emb, "id": txn_id, "uid": user_id},
        )
    return content


async def upsert_budget_document(
    *, user_id: int, budget_id: int, category: str, amount: Any, period: str,
    embedder: Embedder | None = None,
) -> str:
    """预算新建/修改后调用: 同一预算只保留最新一条向量文档。"""
    from sqlalchemy import text as sqltext

    content = format_budget_document(category=category, amount=amount, period=period)
    emb = to_vector_literal(await _embed_one(content, embedder))
    async with _session_factory()() as s, s.begin():
        await s.execute(
            sqltext("DELETE FROM user_context "
                    "WHERE user_id = :uid AND source = 'budget' AND ref_id = :rid"),
            {"uid": user_id, "rid": budget_id},
        )
        await s.execute(
            sqltext("INSERT INTO user_context (user_id, source, ref_id, content, embedding) "
                    "VALUES (:uid, 'budget', :rid, :c, CAST(:v AS vector))"),
            {"uid": user_id, "rid": budget_id, "c": content, "v": emb},
        )
    return content


async def add_preference_document(
    *, user_id: int, statement: str, ref_message_id: int | None = None,
    embedder: Embedder | None = None,
) -> str:
    """用户偏好声明入库存向量(来源: 对话中显式陈述, recorder 分支后续复用)。"""
    from sqlalchemy import text as sqltext

    content = format_preference_document(statement)
    emb = to_vector_literal(await _embed_one(content, embedder))
    async with _session_factory()() as s, s.begin():
        await s.execute(
            sqltext("INSERT INTO user_context (user_id, source, ref_id, content, embedding) "
                    "VALUES (:uid, 'preference', :rid, :c, CAST(:v AS vector))"),
            {"uid": user_id, "rid": ref_message_id, "c": content, "v": emb},
        )
    return content


# ---------------------------------------------------------------------------
# 检索(默认 retriever 实现, 双来源合并)
# ---------------------------------------------------------------------------
_SQL_TXN = """
SELECT id AS ref_id, occurred_at, category, amount, description,
       1 - (embedding <=> CAST(:q AS vector)) AS similarity
FROM transactions
WHERE user_id = :uid AND embedding IS NOT NULL
ORDER BY embedding <=> CAST(:q AS vector)
LIMIT :k
"""

_SQL_CTX = """
SELECT id AS ref_id, content,
       1 - (embedding <=> CAST(:q AS vector)) AS similarity
FROM user_context
WHERE user_id = :uid AND embedding IS NOT NULL
ORDER BY embedding <=> CAST(:q AS vector)
LIMIT :k
"""


async def retrieve_documents(embedding: Sequence[float], user_id: int) -> list[RagDoc]:
    """默认检索器: 流水摘要 + 预算/偏好 各取 top_k_each, 合并排序过滤。"""
    from sqlalchemy import text as sqltext

    s = get_settings()
    q = to_vector_literal(embedding)
    docs: list[RagDoc] = []
    async with _session_factory()() as session:
        r1 = await session.execute(
            sqltext(_SQL_TXN), {"q": q, "uid": user_id, "k": s.rag_top_k_each}
        )
        for row in r1.mappings():
            docs.append({
                "content": format_txn_document(
                    occurred_at=row["occurred_at"], category=row["category"],
                    amount=row["amount"], description=row["description"] or "",
                ),
                "source": "txn",
                "similarity": float(row["similarity"]),
            })
        r2 = await session.execute(
            sqltext(_SQL_CTX), {"q": q, "uid": user_id, "k": s.rag_top_k_each}
        )
        for row in r2.mappings():
            docs.append({
                "content": row["content"],
                "source": "context",
                "similarity": float(row["similarity"]),
            })
    return rank_documents(
        docs, max_distance=s.rag_max_distance, top_k=s.rag_top_k
    )


def default_retriever():
    return retrieve_documents
