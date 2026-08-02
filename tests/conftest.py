"""Fixtures for Neighborhue tests."""

from __future__ import annotations

from collections.abc import Generator

import pytest

# Bind sys.modules["custom_components"] to THIS repo before HA's
# loader._async_mount_config_dir binds it to phcc's testing_config copy.
# Without this a test module that never imports custom_components.* at module
# scope sees an empty custom-integration set.
import custom_components  # noqa: F401

# pytest-homeassistant-custom-component registers itself via its pytest11 entry
# point. Do NOT add a pytest_plugins line.


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(
    enable_custom_integrations: None,
) -> Generator[None]:
    """Enable loading of custom_components/ in every test."""
    yield
