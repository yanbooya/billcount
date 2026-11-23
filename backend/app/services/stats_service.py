"""统计口径纯函数层: 日期解析 + 汇总/趋势组装。

StatsStore 只回原始行, 所有派生计算(收入/支出/结余/占比/预算达成/补零)
集中在本模块 —— 无 DB 无 LLM, 可完整离线单测, 前后端口径唯一。
"""
from __future__ import annotations

import datetime as dt
import re

INCOME_CATEGORIES = ("工资", "理财")
_MONTH_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")


def parse_month(s: str) -> tuple[dt.date, dt.date]:
    """'YYYY-MM' → [月初, 下月初) 半开区间。非法格式抛 ValueError。"""
    m = _MONTH_RE.match((s or "").strip())
    if not m:
        raise ValueError("月份格式应为 YYYY-MM")
    y, mo = int(m.group(1)), int(m.group(2))
    start = dt.date(y, mo, 1)
    return start, add_months(start, 1)


def add_months(d: dt.date, k: int) -> dt.date:
    y, mo = divmod((d.year * 12 + d.month - 1 + k), 12)
    return dt.date(y, mo + 1, 1)


def current_month() -> str:
    n = dt.date.today()
    return f"{n:%Y-%m}"


def _r2(v: float) -> float:
    return round(v + 1e-9, 2)


# ---------------------------------------------------------------------------
def build_summary(month: str, data: dict) -> dict:
    """{month, expense, income, net, by_category[], budget_status[]}"""
    ym_start, _ = parse_month(month)

    cats = [
        {
            "category": row["category"],
            "total": _r2(row["total"]),
            "count": row["count"],
            "is_income": row["category"] in INCOME_CATEGORIES,
        }
        for row in data.get("by_category", [])
    ]
    expense = _r2(sum(c["total"] for c in cats if not c["is_income"]))
    income = _r2(sum(c["total"] for c in cats if c["is_income"]))
    for c in cats:
        base = income if c["is_income"] else expense
        c["pct"] = round(c["total"] / base * 100, 1) if base > 0 else 0.0
    cats.sort(key=lambda c: (c["is_income"], -c["total"]))

    spent_map = {c["category"]: c["total"] for c in cats if not c["is_income"]}
    budget_status = []
    for b in data.get("budgets", []):
        if b["period"] != "monthly":          # weekly 预算暂不进月度视图(后续周视图再启用)
            continue
        spent = expense if b["category"] == "ALL" else spent_map.get(b["category"], 0.0)
        budget_status.append({
            "category": b["category"],
            "budget": _r2(b["amount"]),
            "spent": _r2(spent),
            "remaining": _r2(b["amount"] - spent),
            "overspent": spent > b["amount"],
        })
    budget_status.sort(key=lambda x: (x["category"] != "ALL", x["category"]))

    return {
        "month": month,
        "month_start": f"{ym_start:%Y-%m-%d}",
        "expense": expense,
        "income": income,
        "net": _r2(income - expense),
        "by_category": cats,
        "budget_status": budget_status,
    }


def build_trend(start_month: str, months: int, expense_rows: list[dict],
                income_rows: list[dict] | None = None) -> dict:
    """补零对齐的月度趋势: labels + expense/income 序列(图表组件直接可用)。"""
    first, _ = parse_month(start_month)
    labels = []
    d = first
    for _ in range(months):
        labels.append(f"{d:%Y-%m}")
        d = add_months(d, 1)
    em = {r["month"]: _r2(r["total"]) for r in expense_rows}
    im = {r["month"]: _r2(r["total"]) for r in (income_rows or [])}
    return {
        "labels": labels,
        "expense": [em.get(l, 0.0) for l in labels],
        "income": [im.get(l, 0.0) for l in labels] if income_rows is not None else None,
        "total_expense": _r2(sum(em.values())),
        "max_month": max(labels, key=lambda l: em.get(l, 0.0)) if labels else None,
    }
