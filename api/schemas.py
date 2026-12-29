"""Ninja request/response schemas."""
from typing import List, Optional

from ninja import Schema


class SnapPoint(Schema):
    lat: float
    lon: float
    timestamp: Optional[str] = None


class SnapRequest(Schema):
    points: List[SnapPoint]
    gps_accuracy: float = 20.0
    profile_override: Optional[str] = None


class ModeInfo(Schema):
    mode: str
    engine: str
    engine_name: str
    profile: str
    upstream_healthy: bool
    service_state: str
