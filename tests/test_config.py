import pytest
from pydantic import ValidationError

from app.config import Settings


def test_default_session_secret_is_rejected_in_production():
    with pytest.raises(ValidationError, match="SESSION_SECRET"):
        Settings(environment="production", session_secret="change-me-before-production")


def test_explicit_production_session_secret_is_accepted():
    configured = Settings(
        environment="production",
        session_secret="a-production-secret-that-is-not-the-default",
    )
    assert configured.environment == "production"
