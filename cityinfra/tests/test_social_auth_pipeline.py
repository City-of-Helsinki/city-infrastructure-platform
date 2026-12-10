"""Tests for the AD/Tunnistamo login pipeline in settings.SOCIAL_AUTH_PIPELINE."""

import pytest
from django.conf import settings


def test__social_auth_pipeline__leaves_out_fetch_api_tokens() -> None:
    """Checks that the pipeline does not fetch API tokens, as nothing reads them from the session."""
    assert "helusers.pipeline.fetch_api_tokens" not in settings.SOCIAL_AUTH_PIPELINE


@pytest.mark.parametrize(
    "step",
    (
        "social_core.pipeline.social_auth.social_uid",
        "helusers.pipeline.ensure_uid_is_uuid",
        "social_core.pipeline.social_auth.social_user",
        "helusers.pipeline.create_or_update_user",
        "social_core.pipeline.social_auth.associate_user",
        # The helusers logout views need the end session URL it stores in the session
        "helusers.pipeline.store_end_session_url",
    ),
)
def test__social_auth_pipeline__includes_login_step(step: str) -> None:
    """Checks that the pipeline, derived from the helusers default, still includes a step the login needs.

    Args:
        step (str): The import path of the pipeline step.
    """
    assert step in settings.SOCIAL_AUTH_PIPELINE
