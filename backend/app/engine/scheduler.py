"""DST-aware America/New_York APScheduler for automated scans, intraday tracking, and EOD snapshots."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Callable

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from app.db import Database
from app.engine.market_calendar import NY_TZ, is_nyse_early_close_day, is_us_trading_day
from app.engine.scanner import run_scan
from app.engine.tracker import record_equity_snapshot, refresh_positions
from app.providers.base import MarketDataProvider

logger = logging.getLogger(__name__)


class RadarScheduler:
    """Single-worker background scheduler aligned to NYSE hours (America/New_York)."""

    def __init__(
        self,
        db: Database,
        provider_getter: Callable[[], MarketDataProvider],
    ) -> None:
        self._db = db
        self._provider_getter = provider_getter
        self._scheduler = BackgroundScheduler(timezone=NY_TZ)
        self._started = False

    def _can_run_market_job(self) -> bool:
        settings = self._db.get_settings()
        if not settings.get("scheduler_enabled", True):
            return False
        today_et = datetime.now(NY_TZ).date()
        return is_us_trading_day(today_et)

    def _job_opening_scan(self) -> None:
        if not self._can_run_market_job():
            return
        try:
            provider = self._provider_getter()
            logger.info("Running scheduled 09:46 ET opening scan (provider=%s)", provider.name)
            run_scan(self._db, provider, trigger_type="SCHEDULED")
        except Exception as exc:  # noqa: BLE001
            logger.exception("Scheduled opening scan failed: %s", exc)

    def _job_intraday_track(self) -> None:
        if not self._can_run_market_job():
            return
        try:
            provider = self._provider_getter()
            result = refresh_positions(self._db, provider, record_snapshot=False)
            logger.info(
                "Intraday tracker check done: checked=%s closed=%s stale=%s",
                result["checked_count"],
                result["closed_count"],
                result["stale_count"],
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Scheduled intraday tracker failed: %s", exc)

    def _job_eod_risk_cut(self, *, early_close_only: bool = False) -> None:
        if not self._can_run_market_job():
            return
        today_et = datetime.now(NY_TZ).date()
        is_early = is_nyse_early_close_day(today_et)
        if early_close_only and not is_early:
            return
        if not early_close_only and is_early:
            return
        try:
            provider = self._provider_getter()
            result = refresh_positions(
                self._db, provider, record_snapshot=True, force_eod_check=True
            )
            logger.info(
                "EOD overnight risk cut done: checked=%s closed=%s",
                result["checked_count"],
                result["closed_count"],
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Scheduled EOD overnight risk cut failed: %s", exc)

    def _job_eod_snapshot(self) -> None:
        if not self._can_run_market_job():
            return
        try:
            provider = self._provider_getter()
            refresh_positions(self._db, provider, record_snapshot=False)
            today_iso = provider.get_current_market_date().isoformat()
            record_equity_snapshot(self._db, today_iso)
            logger.info("Recorded EOD equity snapshot for %s", today_iso)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Scheduled EOD snapshot failed: %s", exc)

    def start(self) -> None:
        if self._started:
            return
        # 1. Opening scan: 09:46 ET Mon-Fri
        self._scheduler.add_job(
            self._job_opening_scan,
            CronTrigger(day_of_week="mon-fri", hour=9, minute=46, timezone=NY_TZ),
            id="opening_scan",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        # 2. Intraday tracker: every 5 minutes from 09:35 to 15:55 ET Mon-Fri
        self._scheduler.add_job(
            self._job_intraday_track,
            CronTrigger(day_of_week="mon-fri", hour=9, minute="35-55/5", timezone=NY_TZ),
            id="intraday_track_open_hour",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        self._scheduler.add_job(
            self._job_intraday_track,
            CronTrigger(day_of_week="mon-fri", hour="10-15", minute="*/5", timezone=NY_TZ),
            id="intraday_track_main_hours",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        # 3. EOD overnight risk cut: 15:50 ET regular days + 12:50 ET NYSE half-days
        self._scheduler.add_job(
            self._job_eod_risk_cut,
            CronTrigger(day_of_week="mon-fri", hour=15, minute=50, timezone=NY_TZ),
            kwargs={"early_close_only": False},
            id="eod_risk_cut_regular",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        self._scheduler.add_job(
            self._job_eod_risk_cut,
            CronTrigger(day_of_week="mon-fri", hour=12, minute=50, timezone=NY_TZ),
            kwargs={"early_close_only": True},
            id="eod_risk_cut_early_close",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        # 4. EOD equity snapshot: 16:05 ET Mon-Fri
        self._scheduler.add_job(
            self._job_eod_snapshot,
            CronTrigger(day_of_week="mon-fri", hour=16, minute=5, timezone=NY_TZ),
            id="eod_snapshot",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
        )
        self._scheduler.start()
        self._started = True
        logger.info("RadarScheduler started (America/New_York)")

    def stop(self) -> None:
        if self._started:
            self._scheduler.shutdown(wait=False)
            self._started = False
            logger.info("RadarScheduler stopped")
