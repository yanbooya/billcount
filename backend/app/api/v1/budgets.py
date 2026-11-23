from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from app.core.deps import get_current_user
from app.schemas.budget import BudgetIn, BudgetOut

router = APIRouter(prefix="/budgets", tags=["budgets"])


@router.get("", response_model=list[BudgetOut])
async def list_budgets(request: Request, user_id: int = Depends(get_current_user)):
    return await request.app.state.budget_store.list(user_id)


@router.put("", response_model=BudgetOut)
async def upsert_budget(
    body: BudgetIn,
    request: Request,
    user_id: int = Depends(get_current_user),
):
    """(category, period) 维度幂等: 已有则改额, 没有则新建。"""
    row = await request.app.state.budget_store.upsert(
        user_id, category=body.category, amount=body.amount, period=body.period
    )
    return BudgetOut(**{k: row[k] for k in ("id", "category", "amount", "period")})


@router.delete("/{budget_id}", status_code=204)
async def delete_budget(
    budget_id: int,
    request: Request,
    user_id: int = Depends(get_current_user),
):
    if not await request.app.state.budget_store.delete(user_id, budget_id):
        raise HTTPException(status_code=404, detail="预算不存在或无权访问")
