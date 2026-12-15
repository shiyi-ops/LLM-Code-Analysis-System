"""FastAPI application entry point.

Run locally:
    uvicorn app.main:app --reload --port 8000
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from loguru import logger

from app.api.routes import eval as eval_routes
from app.api.routes import health as health_routes
from app.api.routes import reviews as review_routes
from app.core.config import settings
from app.core.database import init_db
from app.core.logging import setup_logging
from app.services.eval_service import mark_interrupted_eval_runs
from app.services.review_service import mark_interrupted_tasks


@asynccontextmanager
async def lifespan(_app: FastAPI):
    setup_logging(settings.debug)
    init_db()
    mark_interrupted_tasks()
    mark_interrupted_eval_runs()
    logger.info("{} {} 启动，core_root={}", settings.app_name, settings.app_version, settings.core_root)
    yield


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="LLM 代码审查系统后端：封装 code-review-mvp 的扫描→证据→审查→校验流程。",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health_routes.router)
app.include_router(review_routes.router, prefix=settings.api_prefix)
app.include_router(review_routes.history_router, prefix=settings.api_prefix)
app.include_router(review_routes.evidence_router, prefix=settings.api_prefix)
app.include_router(eval_routes.router, prefix=settings.api_prefix)
