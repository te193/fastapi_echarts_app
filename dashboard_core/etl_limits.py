"""Shared ETL configuration read by the runner and its read-only monitor."""
import math
import os

DISK_WARNING_GIB = 60
DISK_STARTUP_GIB = 40
DISK_STAGE_GIB = 16


def environment_number(name, default, *, allow_zero=False):
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f'{name} must be a finite positive number') from None
    if not math.isfinite(value) or value < 0 or (value == 0 and not allow_zero):
        raise ValueError(f'{name} must be a finite positive number')
    return value
