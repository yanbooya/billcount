"""数据存取层(原生 SQL, asyncpg)。所有语句强制 user_id 归属过滤。

三个 Store 类均通过 app.state 注入到 API, 测试以鸭子类型的假实现替换。
"""
from __future__ import annotations

import datetime as dt
from typing import Any

from app.services import rag_store

# 业务时区: 微信用户全部在中国大陆, 无夏令时, 固定 +08 偏移即可
CN_TZ = dt.timezone(dt.timedelta(hours=8))


def _cn_aware(v: str | dt.date | dt.datetime) -> dt.datetime:
    """str/date/naive datetime → 带时区的 datetime。

    asyncpg 类型极严: timestamptz 参数只收 tz-aware datetime,
    传 str/date/naive datetime 会直接抛 InvalidInputError(离线 fake
    store 测不出来)。规则层产出的 ISO 串按北京时间理解。
    """
    if isinstance(v, str):
        v = dt.datetime.fromisoformat(v)
    if isinstance(v, dt.date) and not isinstance(v, dt.datetime):
        v = dt.datetime(v.year, v.month, v.day)
    return v.replace(tzinfo=CN_TZ) if v.tzinfo is None else v


def _sm():
    from app.db.session import get_sessionmaker

    return get_sessionmaker()


class UserStore:
    async def get_or_create(self, openid: str) -> int:
        from sqlalchemy import text as sqltext

        async with _sm()() as s, s.begin():
            r = await s.execute(
                sqltext("INSERT INTO users (openid) VALUES (:o) "
                        "ON CONFLICT (openid) DO UPDATE SET openid = EXCLUDED.openid "
                        "RETURNING id"),
                {"o": openid},
            )
            return int(r.scalar_one())

    async def get_profile(self, user_id: int) -> dict | None:
        """只按 JWT 派生的 user_id 查询 —— 不存在返回 None。"""
        from sqlalchemy import text as sqltext

        async with _sm()() as s:
            r = await s.execute(
                sqltext("SELECT id, nickname, avatar FROM users WHERE id = :uid"),
                {"uid": user_id},
            )
            row = r.mappings().first()
            return dict(row) if row else None

    async def set_profile(self, user_id: int, *, nickname: str, avatar: str) -> dict:
        from sqlalchemy import text as sqltext

        async with _sm()() as s, s.begin():
            r = await s.execute(
                sqltext("UPDATE users SET nickname = :n, avatar = :a WHERE id = :uid "
                        "RETURNING id, nickname, avatar"),
                {"uid": user_id, "n": nickname, "a": avatar},
            )
            return dict(r.mappings().one())


class ChatStore:
    """会话与消息。session 归属校验内置在每条 SQL 里。"""

    async def ensure_session(self, user_id: int, session_id: int | None) -> int:
        from sqlalchemy import text as sqltext

        async with _sm()() as s, s.begin():
            if session_id is not None:
                r = await s.execute(
                    sqltext("SELECT id FROM chat_sessions WHERE id = :id AND user_id = :uid"),
                    {"id": session_id, "uid": user_id},
                )
                row = r.fetchone()
                if row:
                    return int(row[0])
                # 不属于该用户/不存在 → 静默新建, 不泄露"存在但无权"信息
            r = await s.execute(
                sqltext("INSERT INTO chat_sessions (user_id) VALUES (:uid) RETURNING id"),
                {"uid": user_id},
            )
            return int(r.scalar_one())

    async def load_history(self, user_id: int, session_id: int,
                           limit: int = 12) -> list[tuple[str, str]]:
        """返回旧→新的 (role, content)。"""
        from sqlalchemy import text as sqltext

        async with _sm()() as s:
            r = await s.execute(
                sqltext("SELECT m.role, m.content FROM messages m "
                        "JOIN chat_sessions cs ON cs.id = m.session_id "
                        "WHERE m.session_id = :sid AND cs.user_id = :uid "
                        "ORDER BY m.id DESC LIMIT :n"),
                {"sid": session_id, "uid": user_id, "n": limit},
            )
            return [(row[0], row[1]) for row in reversed(r.fetchall())]

    async def add_message(self, user_id: int, session_id: int, role: str,
                          content: str, meta: dict | None = None) -> int:
        """写入前校验 session 归属: 不存在/非本人 → LookupError。"""
        import json

        from sqlalchemy import text as sqltext

        async with _sm()() as s, s.begin():
            r = await s.execute(
                sqltext("INSERT INTO messages (session_id, role, content, meta) "
                        "SELECT :sid, :role, :c, CAST(:meta AS jsonb) "
                        "WHERE EXISTS (SELECT 1 FROM chat_sessions "
                        "              WHERE id = :sid AND user_id = :uid) "
                        "RETURNING id"),
                {"sid": session_id, "role": role, "c": content, "uid": user_id,
                 "meta": json.dumps(meta or {}, ensure_ascii=False)},
            )
            mid = r.scalar()
            if mid is None:
                raise LookupError("session 不存在或不属于该用户")
            return int(mid)

    async def list_sessions(self, user_id: int, limit: int = 30) -> list[dict]:
        from sqlalchemy import text as sqltext

        async with _sm()() as s:
            r = await s.execute(
                sqltext("SELECT cs.id, cs.created_at::text, "
                        " (SELECT content FROM messages m WHERE m.session_id = cs.id "
                        "  ORDER BY m.id DESC LIMIT 1) AS last_message "
                        "FROM chat_sessions cs WHERE cs.user_id = :uid "
                        "ORDER BY cs.id DESC LIMIT :n"),
                {"uid": user_id, "n": limit},
            )
            return [dict(m) for m in r.mappings()]

    async def list_messages(self, user_id: int, session_id: int,
                            limit: int = 100) -> list[dict] | None:
        """None = 会话不存在或不属于该用户。"""
        from sqlalchemy import text as sqltext

        async with _sm()() as s:
            own = await s.execute(
                sqltext("SELECT 1 FROM chat_sessions WHERE id = :sid AND user_id = :uid"),
                {"sid": session_id, "uid": user_id},
            )
            if own.fetchone() is None:
                return None
            r = await s.execute(
                sqltext("SELECT id, role, content, meta, created_at::text "
                        "FROM messages WHERE session_id = :sid ORDER BY id LIMIT :n"),
                {"sid": session_id, "n": limit},
            )
            return [dict(m) for m in r.mappings()]


class TxnStore:
    """写入唯一入口: /transactions/confirm(用户确认后)。记账分支不触库。"""

    async def create(self, user_id: int, proposal: dict[str, Any]) -> dict:
        from sqlalchemy import text as sqltext

        async with _sm()() as s, s.begin():
            r = await s.execute(
                sqltext("INSERT INTO transactions "
                        "(user_id, amount, category, occurred_at, description, account) "
                        "VALUES (:uid, :amount, :cat, CAST(:occ AS timestamptz), :desc, :acct) "
                        "RETURNING id, amount::text, category, occurred_at::text, "
                        "description, account, created_at::text"),
                {"uid": user_id, "amount": proposal["amount"],
                 "cat": proposal["category"],
                 "occ": _cn_aware(proposal["occurred_at"]),
                 "desc": proposal["description"], "acct": proposal["account"]},
            )
            row = dict(r.mappings().one())
        row["amount"] = float(row["amount"])
        # 摘要向量异步补写(RAG 语料); 失败不影响记账本身
        try:
            await rag_store.index_transaction(
                user_id=user_id, txn_id=int(row["id"]),
                occurred_at=row["occurred_at"], category=row["category"],
                amount=row["amount"], description=row["description"],
            )
        except Exception:  # noqa: BLE001
            import logging

            logging.getLogger(__name__).warning("embedding 索引写入失败(不影响落账)", exc_info=True)
        return row

    async def list(self, user_id: int, *, limit: int = 50, offset: int = 0,
                   category: str | None = None,
                   start: dt.date | None = None, end: dt.date | None = None) -> list[dict]:
        from sqlalchemy import text as sqltext

        cond, params = "", {"uid": user_id, "n": min(limit, 200), "o": max(offset, 0)}
        if category:
            cond += " AND category = :cat"
            params["cat"] = category
        if start is not None and end is not None:
            # 月口径与 stats 一致: [月初, 下月初) 北京时间半开区间
            cond += " AND occurred_at >= :st AND occurred_at < :en"
            params["st"], params["en"] = _cn_aware(start), _cn_aware(end)
        async with _sm()() as s:
            r = await s.execute(
                sqltext("SELECT id, amount::text, category, occurred_at::text, "
                        "description, account FROM transactions "
                        f"WHERE user_id = :uid{cond} "
                        "ORDER BY occurred_at DESC, id DESC LIMIT :n OFFSET :o"),
                params,
            )
            return [self._row(dict(m)) for m in r.mappings()]

    async def update(self, user_id: int, txn_id: int, proposal: dict[str, Any]) -> dict | None:
        """修改唯一入口: 规则层已全量重校验。WHERE 带 user_id —— 越权改返回 None。"""
        from sqlalchemy import text as sqltext

        async with _sm()() as s, s.begin():
            r = await s.execute(
                sqltext("UPDATE transactions SET amount = :amount, category = :cat, "
                        "occurred_at = CAST(:occ AS timestamptz), description = :desc, "
                        "account = :acct "
                        "WHERE id = :id AND user_id = :uid "
                        "RETURNING id, amount::text, category, occurred_at::text, "
                        "description, account"),
                {"uid": user_id, "id": txn_id, "amount": proposal["amount"],
                 "cat": proposal["category"],
                 "occ": _cn_aware(proposal["occurred_at"]),
                 "desc": proposal["description"], "acct": proposal["account"]},
            )
            row = r.mappings().first()
            if row is None:
                return None
            row = dict(row)
        row["amount"] = float(row["amount"])
        try:  # 摘要向量同步刷新(RAG 语料跟账走); 失败不影响修改本身
            await rag_store.index_transaction(
                user_id=user_id, txn_id=int(row["id"]),
                occurred_at=row["occurred_at"], category=row["category"],
                amount=row["amount"], description=row["description"],
            )
        except Exception:  # noqa: BLE001
            import logging

            logging.getLogger(__name__).warning("embedding 刷新失败(不影响修改)", exc_info=True)
        return row

    async def delete(self, user_id: int, txn_id: int) -> bool:
        """删除强制 WHERE user_id —— 越权删除返回 False。"""
        from sqlalchemy import text as sqltext

        async with _sm()() as s, s.begin():
            r = await s.execute(
                sqltext("DELETE FROM transactions WHERE id = :id AND user_id = :uid"),
                {"id": txn_id, "uid": user_id},
            )
            return r.rowcount > 0

    @staticmethod
    def _row(d: dict) -> dict:
        d["amount"] = float(d["amount"])
        return d


class BudgetStore:
    """预算 CRUD。每 (user_id, category, period) 唯一, 写入走 upsert;
    变更后同步刷新 RAG 向量文档(尽力而为, 失败不影响预算本身)。"""

    async def list(self, user_id: int) -> list[dict]:
        from sqlalchemy import text as sqltext

        async with _sm()() as s:
            r = await s.execute(
                sqltext("SELECT id, category, amount::text, period, updated_at::text "
                        "FROM budgets WHERE user_id = :uid "
                        "ORDER BY (category = 'ALL') DESC, category"),
                {"uid": user_id},
            )
            return [TxnStore._row(dict(m)) for m in r.mappings()]

    async def upsert(self, user_id: int, *, category: str, amount: float,
                     period: str) -> dict:
        from sqlalchemy import text as sqltext

        async with _sm()() as s, s.begin():
            r = await s.execute(
                sqltext("INSERT INTO budgets (user_id, category, amount, period) "
                        "VALUES (:uid, :cat, :amt, :per) "
                        "ON CONFLICT (user_id, category, period) DO UPDATE "
                        "SET amount = EXCLUDED.amount, updated_at = now() "
                        "RETURNING id, category, amount::text, period, updated_at::text"),
                {"uid": user_id, "cat": category, "amt": amount, "per": period},
            )
            row = TxnStore._row(dict(r.mappings().one()))
        try:
            from app.services import rag_store

            await rag_store.upsert_budget_document(
                user_id=user_id, budget_id=int(row["id"]), category=row["category"],
                amount=row["amount"], period=row["period"],
            )
        except Exception:  # noqa: BLE001
            import logging

            logging.getLogger(__name__).warning("预算向量刷新失败(不影响预算保存)", exc_info=True)
        return row

    async def delete(self, user_id: int, budget_id: int) -> bool:
        from sqlalchemy import text as sqltext

        async with _sm()() as s, s.begin():
            r = await s.execute(
                sqltext("DELETE FROM budgets WHERE id = :id AND user_id = :uid RETURNING id"),
                {"id": budget_id, "uid": user_id},
            )
            gone = r.scalar()
            if gone is None:
                return False
            # 同步清掉该预算的向量文档, 防止 RAG 引用已删预算
            await s.execute(
                sqltext("DELETE FROM user_context "
                        "WHERE user_id = :uid AND source = 'budget' AND ref_id = :rid"),
                {"uid": user_id, "rid": int(gone)},
            )
            return True


class StatsStore:
    """统计原始行数据读取(纯参数化 SQL, 无 LLM); 口径计算在 stats_service 纯函数层。"""

    async def summary_data(self, user_id: int, start, end) -> dict:
        from sqlalchemy import text as sqltext

        async with _sm()() as s:
            r = await s.execute(
                sqltext("SELECT category, ROUND(SUM(amount)::numeric, 2) AS total, "
                        "COUNT(*) AS cnt FROM transactions "
                        "WHERE user_id = :uid AND occurred_at >= :st AND occurred_at < :en "
                        "GROUP BY category"),
                {"uid": user_id, "st": _cn_aware(start), "en": _cn_aware(end)},
            )
            by_cat = [
                {"category": m["category"], "total": float(m["total"]), "count": int(m["cnt"])}
                for m in r.mappings()
            ]
            r = await s.execute(
                sqltext("SELECT id, category, amount::text, period FROM budgets "
                        "WHERE user_id = :uid"),
                {"uid": user_id},
            )
            budgets = [
                {"id": int(m["id"]), "category": m["category"],
                 "amount": float(m["amount"]), "period": m["period"]}
                for m in r.mappings()
            ]
        return {"by_category": by_cat, "budgets": budgets,
                "start": start.isoformat(), "end": end.isoformat()}

    async def trend_data(self, user_id: int, start, *, income: bool = False) -> list[dict]:
        from sqlalchemy import text as sqltext

        cond = ("category IN ('工资','理财')" if income
                else "category NOT IN ('工资','理财')")
        async with _sm()() as s:
            r = await s.execute(
                # AT TIME ZONE: 按月分桶必须按北京时间切, 不依赖会话 TimeZone
                # (月初/月末凌晨的账在 UTC 会话下会被归错月份)
                sqltext(f"SELECT to_char(date_trunc('month', "
                        f"occurred_at AT TIME ZONE 'Asia/Shanghai'), 'YYYY-MM') "
                        f"AS month, ROUND(SUM(amount)::numeric, 2) AS total "
                        f"FROM transactions WHERE user_id = :uid AND {cond} "
                        f"AND occurred_at >= :st GROUP BY 1 ORDER BY 1"),
                {"uid": user_id, "st": _cn_aware(start)},
            )
            return [{"month": m["month"], "total": float(m["total"])} for m in r.mappings()]
