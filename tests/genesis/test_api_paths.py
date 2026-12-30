"""Tests for the API version prefix helper."""

from __future__ import annotations

from my_extensions.genesis.api_paths import API_PREFIX, api_path, strip_api_prefix


def test_the_prefix_constant_is_api_v1():
    assert API_PREFIX == "/api/v1"


def test_api_path_adds_the_prefix():
    assert api_path("/productivity/tasks") == "/api/v1/productivity/tasks"
    assert api_path("/auth/login") == "/api/v1/auth/login"
    assert api_path("/profile") == "/api/v1/profile"


def test_api_path_is_idempotent():
    """A path that already carries the prefix is returned unchanged."""
    assert api_path("/api/v1/productivity/tasks") == "/api/v1/productivity/tasks"
    assert api_path("/api/v1") == "/api/v1"


def test_strip_api_prefix_removes_a_trailing_prefix():
    assert strip_api_prefix("http://p3:8765/api/v1") == "http://p3:8765"
    assert strip_api_prefix("http://p3:8765/api/v1/") == "http://p3:8765"


def test_strip_api_prefix_leaves_a_bare_host_alone():
    assert strip_api_prefix("http://p3:8765") == "http://p3:8765"
    assert strip_api_prefix("http://p3:8765/") == "http://p3:8765"
