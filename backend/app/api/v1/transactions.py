from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.core.deps import get_current_user
from app.schemas.transaction import RecordConfirmIn, TxnListOut, TxnOut
from app.services.txn_rules import TxnRuleError, normalize_record

router = APIRouter(prefix="/transactions", tags=["transactions"])


@router.post("/confirm", response_model=TxnOut)
async def confirm_record(
    body: RecordConfirmIn,
    request: Request,
    user_id: int = Depends(get_current_user),
):
    """记账落库唯一入口(recorder 分支只出卡片, 到这里才写库)。

    1. 对客户端回传值重新跑一遍与 recorder 完全相同的规则校验 → 422 拒绝;
    2. user_id 强制取 JWT, 客户端伪造的归属信息一律无效;
    3. 落库成功后同步写流水摘要向量(RAG 语料)。
    """
    try:
        proposal = normalize_record(body.model_dump())
    except TxnRuleError as e:
        raise HTTPException(status_code=422, detail={"errors": e.errors})

    row = await request.app.state.txn_store.create(user_id, proposal)

    if body.session_id is not None:
        try:  # 回写会话消息(尽力而为, 失败不影响记账结果)
            store = getattr(request.app.state, "chat_store", None)
            await store.add_message(
                user_id, body.session_id, "assistant",
                f"已记录：{proposal['category']} {proposal['amount']:g}元",
                meta={"txn_id": row["id"], "kind": "record_confirmed"},
            )
        except Exception:  # noqa: BLE001
            pass
    return TxnOut(**row)


@router.get("", response_model=TxnListOut)
async def list_transactions(
    request: Request,
    user_id: int = Depends(get_current_user),
    limit: int = Query(default=50, le=200),
    offset: int = Query(default=0, ge=0),
):
    items = await request.app.state.txn_store.list(user_id, limit=limit, offset=offset)
    return TxnListOut(items=[TxnOut(**i) for i in items], limit=limit, offset=offset)


@router.delete("/{txn_id}", status_code=204)
async def delete_transaction(
    txn_id: int,
    request: Request,
    user_id: int = Depends(get_current_user),
):
    ok = await request.app.state.txn_store.delete(user_id, txn_id)
    if not ok:
        raise HTTPException(status_code=404, detail="记录不存在或无权访问")
