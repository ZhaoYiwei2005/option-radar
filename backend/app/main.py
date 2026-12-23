"""FastAPI application factory, CORS setup, and APScheduler lifecycle."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import api_router, public_router
from app.config import APP_VERSION, RuntimeConfig
from app.db import Database
from app.engine.scheduler import RadarScheduler
from app.providers.mock_provider import MockMarketDataProvider
from app.providers.yfinance_provider import YFinanceMarketDataProvider


def create_app(
    *,
    config: Optional[RuntimeConfig] = None,
    enable_scheduler: Optional[bool] = None,
) -> FastAPI:
    cfg = config or RuntimeConfig.from_env()
    logging.basicConfig(
        level=getattr(logging, cfg.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    logger = logging.getLogger("options_radar")

    if cfg.api_token == "dev-radar-token-change-me":
        logger.warning(
            "Using default RADAR_API_TOKEN. Set a strong secret in .env before public deployment!"
        )

    db = Database(cfg.db_path, initial_provider=cfg.default_provider)
    yf_provider = YFinanceMarketDataProvider()
    mock_provider = MockMarketDataProvider()

    run_scheduler = cfg.enable_scheduler if enable_scheduler is None else enable_scheduler

    def _get_provider():
        name = (db.get_settings().get("data_provider") or "yfinance").lower()
        return mock_provider if name == "mock" else yf_provider

    scheduler = RadarScheduler(db=db, provider_getter=_get_provider)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if run_scheduler:
            scheduler.start()
        try:
            yield
        finally:
            scheduler.stop()
            db.close()

    app = FastAPI(
        title="Options Radar API",
        version=APP_VERSION,
        description="US Equity Options Opening Candidate Scanner & Auto-Stop Tracker",
        lifespan=lifespan,
    )

    app.state.config = cfg
    app.state.db = db
    app.state.yf_provider = yf_provider
    app.state.mock_provider = mock_provider
    app.state.scheduler = scheduler

    allow_all = "*" in cfg.allowed_origins
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"] if allow_all else cfg.allowed_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
        expose_headers=["Content-Disposition"],
    )

    app.include_router(public_router)
    app.include_router(api_router)
    return app


app = create_app()
