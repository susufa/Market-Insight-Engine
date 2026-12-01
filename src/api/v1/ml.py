"""
api/v1/ml.py
~~~~~~~~~~~~
Lightweight `/api/v1/ml/*` namespace reserved for 0.5.x ML training & inference lifecycle.
Zero heavy ML runtime dependencies are imported at API startup in 0.4.6.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from api.auth import require_read_auth_if_configured
from api.rate_limit import rate_limit_read
from api.v1.market import get_storage
from config import get_settings
from core.version import APP_VERSION

router = APIRouter(prefix="/ml", tags=["ML Reserved"])


class MlStatusResponse(BaseModel):
    status: str
    version: str
    models_dir: str
    registered_models: int


@router.get(
    "/status",
    response_model=MlStatusResponse,
    dependencies=[Depends(rate_limit_read), Depends(require_read_auth_if_configured)],
)
async def get_ml_status() -> MlStatusResponse:
    """Return reserved 0.5.x ML subsystem contract metadata and registry count."""
    settings = get_settings()
    storage = await get_storage()
    registered_count = await storage.sqlite.count_model_registry()
    return MlStatusResponse(
        status="reserved_for_0.5.x",
        version=APP_VERSION,
        models_dir=str(settings.models_dir),
        registered_models=registered_count,
    )
