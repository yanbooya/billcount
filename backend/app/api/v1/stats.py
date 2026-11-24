"""统计聚合接口 —— 纯代码 SQL + 纯函数口径, 不经过 LLM(架构原则 5:
精确数值聚合不交给 RAG; 这里连 SQL Agent 都不需要, 直接确定性查询)。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.core.deps import get_current_user
from app.schemas.review import ReviewIn, ReviewOut
from app.services import review_service, stats_service as ss

router = APIRouter(prefix="/stats", tags=["stats"])


@router.get("/summary")
async def month_summary(
    request: Request,
    user_id: int = Depends(get_current_user),
    month: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}$"),
):
    """月度总览: 收入/支出/结余 + 分类占比 + 预算达成。month 缺省为当月。"""
    month = month or ss.current_month()
    try:
        start, end = ss.parse_month(month)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    data = await request.app.state.stats_store.summary_data(user_id, start, end)
    return ss.build_summary(month, data)


@router.get("/trend")
async def month_trend(
    request: Request,
    user_id: int = Depends(get_current_user),
    months: int = Query(default=6, ge=1, le=24),
    end_month: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}$"),
):
    """近 N 个月支出/收入趋势(缺失月份补零), 供 echarts 折线/柱状图。"""
    end_month = end_month or ss.current_month()
    try:
        end_first, _ = ss.parse_month(end_month)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    start = ss.add_months(end_first, -(months - 1))
    expense = await request.app.state.stats_store.trend_data(user_id, start)
    income = await request.app.state.stats_store.trend_data(user_id, start, income=True)
    return ss.build_trend(f"{start:%Y-%m}", months, expense, income)


@router.post("/review", response_model=ReviewOut)
async def monthly_review(
    body: ReviewIn,
    request: Request,
    user_id: int = Depends(get_current_user),
):
    """月度消费 AI 点评(结构化 JSON 卡片, 一次生成)。

    数字全部来自上面的确定性统计; LLM 只写评述, 未溯源数字会被审计拦下
    (status=fallback 时前端退化为纯数字卡)。身份只认 JWT, body 伪造无效。
    """
    month = (body.month or "").strip() or ss.current_month()
    try:
        ss.parse_month(month)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return await review_service.generate_review(
        user_id, month, stats_store=request.app.state.stats_store)
