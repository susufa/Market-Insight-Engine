"""
src/api/container.py
~~~~~~~~~~~~~~~~~~~~
Lightweight application dependency-injection container (`AppContainer`) mounted
on `app.state.container` and resolved in routes via `Depends(get_container)`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from fastapi import Request

from alerts.engine import AlertEventHub, get_alert_event_hub
from api.market_stream_hub import MarketStreamHub, get_market_stream_hub
from config.settings import Settings, get_settings
from core.executors import RuntimeExecutors, get_runtime_executors

logger = logging.getLogger("api.container")


@dataclass
class AppContainer:
    """Holds shared runtime dependencies, caches, hubs, and executors for one FastAPI app."""

    settings: Settings
    executors: RuntimeExecutors = field(default_factory=get_runtime_executors)
    alert_hub: AlertEventHub = field(default_factory=get_alert_event_hub)
    market_stream_hub: MarketStreamHub = field(default_factory=get_market_stream_hub)
    storage_engine: Any | None = None
    task_manager: Any | None = None
    scheduler: Any | None = None
    bars_cache: Any | None = None
    analytics_cache: Any | None = None

    async def get_storage(self) -> Any:
        """Resolve active `CompositeStorageEngine` (delegating to `api.v1.market.get_storage`)."""
        from api.v1 import market as market_api  # noqa: PLC0415

        engine = await market_api.get_storage()
        self.storage_engine = engine
        self.bars_cache = market_api._bars_cache
        return engine

    async def get_task_manager(self) -> Any:
        """Resolve active `AcquisitionTaskManager` (delegating to `api.v1.acquisition`)."""
        from api.v1 import acquisition as acq_api  # noqa: PLC0415

        mgr = await acq_api.get_task_manager()
        self.task_manager = mgr
        return mgr

    def get_scheduler(self) -> Any:
        """Resolve configured `AcquisitionScheduler` bound to storage/task providers."""
        from acquisition.scheduler import get_scheduler  # noqa: PLC0415
        from api.v1 import acquisition as acq_api  # noqa: PLC0415
        from api.v1 import market as market_api  # noqa: PLC0415

        sched = get_scheduler(
            storage_provider=market_api.get_storage,
            task_manager_provider=acq_api.get_task_manager,
        )
        self.scheduler = sched
        return sched

    def reload_providers(self) -> None:
        """Hot-reload provider registry on active task manager."""
        from api.v1 import acquisition as acq_api  # noqa: PLC0415

        acq_api.reload_task_manager_providers()

    async def shutdown(self) -> None:
        """Gracefully close hubs, scheduler, task manager, raw queue, caches, and executors."""
        from acquisition.scheduler import stop_scheduler  # noqa: PLC0415
        from api.v1 import acquisition as acq_api  # noqa: PLC0415
        from api.v1 import analysis as analysis_api  # noqa: PLC0415
        from api.v1 import market as market_api  # noqa: PLC0415
        from api.v1 import prediction as prediction_api  # noqa: PLC0415

        try:
            await self.market_stream_hub.shutdown()
        except Exception as exc:
            logger.warning("Market stream hub shutdown error: %s", exc)

        try:
            await stop_scheduler()
            self.scheduler = None
        except Exception as exc:
            logger.warning("Acquisition scheduler shutdown error: %s", exc)

        try:
            await acq_api.shutdown_task_manager()
            self.task_manager = None
        except Exception as exc:
            logger.warning("Acquisition task manager shutdown error: %s", exc)

        try:
            from acquisition.service import shutdown_raw_archive_queue  # noqa: PLC0415

            shutdown_raw_archive_queue(timeout_seconds=5.0)
        except Exception as exc:
            logger.warning("Raw archive queue shutdown error: %s", exc)

        try:
            from models.training_manager import reset_training_manager_async  # noqa: PLC0415

            await reset_training_manager_async(timeout_seconds=5.0)
        except Exception as exc:
            logger.warning("Training task manager shutdown error: %s", exc)

        try:
            if prediction_api._execution_manager is not None:
                await prediction_api._execution_manager.shutdown_async(timeout_seconds=5.0)
                prediction_api._execution_manager = None
            prediction_api._registries.clear()
            prediction_api._eval_services.clear()
        except Exception as exc:
            logger.warning("Prediction execution shutdown error: %s", exc)

        try:
            market_api._bars_cache.clear()
            analysis_api._analytics_cache.invalidate_all()
        except Exception as exc:
            logger.warning("API cache clear during shutdown error: %s", exc)

        try:
            if market_api._storage_engine is not None:
                await market_api._storage_engine.close()
                market_api._storage_engine = None
            self.storage_engine = None
        except Exception as exc:
            logger.warning("Storage engine shutdown error: %s", exc)

        try:
            from acquisition.providers.baostock_provider import (  # noqa: PLC0415
                close_shared_baostock_session,
            )
            from core.network_proxy import close_shared_http_clients  # noqa: PLC0415

            await close_shared_http_clients()
            close_shared_baostock_session()
        except Exception as exc:
            logger.warning("Network pool/session shutdown error: %s", exc)

        try:
            self.executors.shutdown(wait=True, cancel_futures=False)
        except Exception as exc:
            logger.warning("Runtime executors shutdown error: %s", exc)


def create_default_container(settings: Settings | None = None) -> AppContainer:
    """Create a fresh `AppContainer` wired to active runtime modules."""
    from api.v1 import analysis as analysis_api  # noqa: PLC0415
    from api.v1 import market as market_api  # noqa: PLC0415

    return AppContainer(
        settings=settings or get_settings(),
        bars_cache=market_api._bars_cache,
        analytics_cache=analysis_api._analytics_cache,
    )


def get_container(request: Request) -> AppContainer:
    """FastAPI dependency returning the app's `AppContainer` instance."""
    container = getattr(request.app.state, "container", None)
    if container is None:
        container = create_default_container()
        request.app.state.container = container
    return container
