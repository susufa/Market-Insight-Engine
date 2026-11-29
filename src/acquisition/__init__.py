"""
src/acquisition/__init__.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~
Modular Data Acquisition Subsystem.
"""

from acquisition.base import (
    BaseProvider,
    RawProviderResponse,
    VolumeNormalizationSpec,
    VolumeUnit,
)
from acquisition.normalizer import BarNormalizer
from acquisition.registry import (
    ProviderNotFoundError,
    ProviderRegistrationError,
    ProviderRegistry,
)

__all__ = [
    "BaseProvider",
    "RawProviderResponse",
    "VolumeUnit",
    "VolumeNormalizationSpec",
    "BarNormalizer",
    "ProviderRegistry",
    "ProviderRegistrationError",
    "ProviderNotFoundError",
]
