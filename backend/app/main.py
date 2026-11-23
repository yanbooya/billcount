"""FastAPI 入口。

app.state 依赖注入约定(测试/开发可整体替换为内存实现):
  graph       —— 编译后的 LangGraph 主图(默认懒构建)
  user_store / chat_store / txn_store —— services.stores 的 DB 实现
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.router import api_router
from app.services import stores

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("billcount")


def create_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        from app.db.session import dispose_engine

        await dispose_engine()

    app = FastAPI(title="billcount", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],  # 小程序不校验 CORS; 便于本地 web 调试
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(api_router)

    app.state.graph = None  # chat_service 首次请求时懒构建
    app.state.user_store = stores.UserStore()
    app.state.chat_store = stores.ChatStore()
    app.state.txn_store = stores.TxnStore()
    app.state.budget_store = stores.BudgetStore()
    app.state.stats_store = stores.StatsStore()

    @app.get("/healthz", include_in_schema=False)
    async def healthz():
        return {"status": "ok"}

    return app


app = create_app()
