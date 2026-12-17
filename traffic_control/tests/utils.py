from typing import Any

from django.conf import settings

MIN_X, MIN_Y, MAX_X, MAX_Y = settings.SRID_BOUNDARIES.get(settings.SRID)

DEFAULT_PLAN_ID = "00000000-0000-4000-0000-000000000000"


class DummyRequestForAxes:
    def __init__(self, locked_out=False, meta=None, headers=None):
        self.axes_locked_out = False
        self.META = meta or {}
        self.headers = headers or {}


def plan_payload(*, request_object_id: str = DEFAULT_PLAN_ID, **kwargs: Any) -> dict:
    """Builds the plan part of a v1/plans/bulk-insert request.

    Args:
        request_object_id (str): ID of the plan within the request.
        **kwargs: Fields that override or extend the default payload.

    Returns:
        dict: The plan payload.
    """
    result = {
        "id": request_object_id,
        "name": "Example plan for v1/plans/bulk-insert operation",
        "decision_id": "DEC-2026",
        "drawing_numbers": [],
        "derive_location": True,
    }
    result.update(kwargs)
    return result
