from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from app.core.deps import get_current_user
from app.schemas.chat import ChatRequest
from app.services.chat_service import stream_chat

router = APIRouter(tags=["chat"])


@router.post("/chat/stream")
async def chat_stream(
    body: ChatRequest,
    request: Request,
    user_id: int = Depends(get_current_user),  # ★ JWT 注入, 覆盖任何客户端身份
):
    """SSE 流式对话。小程序端: wx.request({enableChunked:true}) + onChunkReceived。"""
    gen = stream_chat(
        user_id=user_id,
        message=body.message,
        session_id=body.session_id,
        graph=getattr(request.app.state, "graph", None),
        store=getattr(request.app.state, "chat_store", None),
    )
    return StreamingResponse(
        gen,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",  # nginx 不缓冲
        },
    )
