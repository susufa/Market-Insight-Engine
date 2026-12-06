"""
src/acquisition/scheduler.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Calendar-aware scheduled update orchestrator incorporating Directive 7:
Post-market publication buffer enforcement to avoid ingesting provisional/unsettled data.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, time, timedelta
from typing import Any

from acquisition.task_manager import AcquisitionTaskManager
from core.entities import Market, Timeframe
from quality.calendar import TradingCalendar

logger = logging.getLogger("AcquisitionScheduler")


class AcquisitionScheduler:
    """
    Automated synchronization scheduler respecting trading calendars
    and official exchange publication settlement buffers.
    """

    # Official market close times in local exchange timezone (CST / HKT, UTC+8)
    MARKET_CLOSE_TIME_CST = time(15, 0)
    MARKET_CLOSE_TIMES_CST: dict[Market, time] = {
        Market.CN_A: time(15, 0),
        Market.INDEX: time(15, 0),
        Market.CN_HK: time(16, 0),
        Market.TW: time(13, 30),
        Market.JP: time(14, 30),
        Market.KR: time(14, 30),
    }
    DEFAULT_CLOSE_TIME_CST = time(15, 0)
    DEFAULT_BUFFER_MINUTES = 45  # Default wait until close + 45m

    def __init__(
        self,
        task_manager: AcquisitionTaskManager,
        market: Market = Market.CN_A,
        market_close_buffer_minutes: int = DEFAULT_BUFFER_MINUTES,
    ) -> None:
        self.task_manager = task_manager
        self.market = market
        self.buffer_minutes = max(0, market_close_buffer_minutes)
        self._running = False
        self._loop_task: asyncio.Task[Any] | None = None

    def get_market_close_time(self) -> time:
        """Return official local exchange closing time (CST/HKT, UTC+8) for target market."""
        return self.MARKET_CLOSE_TIMES_CST.get(self.market, self.DEFAULT_CLOSE_TIME_CST)

    def evaluate_sync_window(
        self,
        current_dt_utc: datetime | None = None,
    ) -> tuple[bool, str]:
        """
        Evaluate whether current moment is eligible for post-close daily ingestion.
        Returns (is_eligible, explanation_reason).
        """
        now_utc = current_dt_utc or datetime.now(UTC)
        if now_utc.tzinfo is not None:
            now_utc = now_utc.astimezone(UTC)
        # Convert UTC to CST / HKT (UTC+8)
        now_local = (now_utc + timedelta(hours=8)).replace(tzinfo=None)
        today_date = now_local.date()

        # 1. Trading day check
        is_trading = TradingCalendar.is_trading_day(today_date, self.market)
        if not is_trading:
            return False, f"Date {today_date} is not a trading day for {self.market.value}."

        # 2. Market close + publication buffer check using full datetime arithmetic
        #    so large buffers (e.g., buffer_minutes >= 540 crossing midnight) never overflow.
        close_time = self.get_market_close_time()
        market_close_dt = datetime.combine(today_date, close_time)
        earliest_trigger_dt = market_close_dt + timedelta(minutes=self.buffer_minutes)

        if now_local < earliest_trigger_dt:
            threshold_str = (
                earliest_trigger_dt.strftime("%H:%M")
                if earliest_trigger_dt.date() == today_date
                else earliest_trigger_dt.strftime("%Y-%m-%d %H:%M")
            )
            return (
                False,
                f"Market publication buffer active: current CST time "
                f"{now_local.strftime('%H:%M')} is earlier than settlement threshold "
                f"{threshold_str} (buffer={self.buffer_minutes}m).",
            )

        return True, "Eligible for daily settlement sync."

    async def trigger_daily_update(
        self,
        symbols: list[str],
        force_ignore_calendar: bool = False,
    ) -> str | None:
        """
        Trigger scheduled daily bar sync for the given universe.
        """
        if not force_ignore_calendar:
            eligible, reason = self.evaluate_sync_window()
            if not eligible:
                logger.info("Daily sync skipped: %s", reason)
                return None

        now_utc = datetime.now(UTC)
        start_date = now_utc - timedelta(days=30)  # Sync last 30 days incrementally

        task_id = await self.task_manager.create_task(
            symbols=symbols,
            timeframe=Timeframe.D1,
            start_date=start_date,
            end_date=now_utc,
            params={
                "trigger": "scheduled_daily_sync",
                "buffer_minutes": self.buffer_minutes,
            },
        )

        self.task_manager.start_background_task(task_id)
        logger.info("Scheduled daily sync task %s initiated for %d symbols", task_id, len(symbols))
        return str(task_id)
