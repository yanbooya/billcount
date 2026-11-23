from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.core.deps import get_current_user
from app.schemas.chat import MessageOut, SessionOut

router = APIRouter(prefix="/sessions", tags=["sessions"])


@router.get("", response_model=list[SessionOut])
async def list_sessions(
    request: Request,
    user_id: int = Depends(get_current_user),
    limit: int = Query(default=30, le=100),
):
    rows = await request.app.state.chat_store.list_sessions(user_id, limit=limit)
    return [SessionOut(**r) for r in rows]


@router.post("", response_model=SessionOut)
async def create_session(request: Request, user_id: int = Depends(get_current_user)):
    sid = await request.app.state.chat_store.ensure_session(user_id, None)
    return SessionOut(id=sid)


@router.get("/{session_id}/messages", response_model=list[MessageOut])
async def list_messages(
    session_id: int,
    request: Request,
    user_id: int = Depends(get_current_user),
    limit: int = Query(default=100, le=500),
):
    rows = await request.app.state.chat_store.list_messages(user_id, session_id, limit=limit)
    if rows is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return [MessageOut(**r) for r in rows]
