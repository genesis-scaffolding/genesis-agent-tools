"""Tests for models.py: catalog loading and 4-branch resolution chain."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import pytest
import yaml

from my_extensions.subagent import models as m


# ---------------------------------------------------------------------------
# load_catalog
# ---------------------------------------------------------------------------

def test_load_catalog_prefers_workspace_over_global(tmp_path):
    """When both catalogs exist, workspace should win."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / ".pi" / "subagent").mkdir(parents=True)

    ws_catalog = workspace / ".pi" / "subagent" / "models.yaml"
    ws_catalog.write_text(yaml.dump({"default": "ws-model", "models": {"ws-model": {"model": "ws"}}}))

    global_home = tmp_path / "home"
    global_home.mkdir()
    (global_home / ".pi" / "agent" / "subagent").mkdir(parents=True)
    gl_catalog = global_home / ".pi" / "agent" / "subagent" / "models.yaml"
    gl_catalog.write_text(yaml.dump({"default": "gl-model", "models": {"gl-model": {"model": "gl"}}}))

    # Patch HOME temporarily
    old_home = os.environ.get("HOME")
    os.environ["HOME"] = str(global_home)
    try:
        cat = m.load_catalog(workspace)
    finally:
        if old_home is not None:
            os.environ["HOME"] = old_home

    assert cat.path == ws_catalog
    assert cat.default == "ws-model"
    assert "ws-model" in cat.models


def test_load_catalog_global_fallback(tmp_path):
    """When only global catalog exists, it should be used."""
    global_home = tmp_path / "home"
    global_home.mkdir()
    (global_home / ".pi" / "agent" / "subagent").mkdir(parents=True)
    gl_catalog = global_home / ".pi" / "agent" / "subagent" / "models.yaml"
    gl_catalog.write_text(yaml.dump({"default": "gl-model", "models": {"gl-model": {"model": "gl", "provider": "openai"}}}))

    old_home = os.environ.get("HOME")
    os.environ["HOME"] = str(global_home)
    try:
        cat = m.load_catalog(tmp_path / "nonexistent_workspace")
    finally:
        if old_home is not None:
            os.environ["HOME"] = old_home

    assert cat.path == gl_catalog
    assert cat.default == "gl-model"
    assert cat.models["gl-model"].provider == "openai"


def test_load_catalog_no_catalog(tmp_path):
    """When neither catalog exists, return empty catalog with no path."""
    cat = m.load_catalog(tmp_path)
    assert cat.path is None
    assert cat.default is None
    assert cat.models == {}


def test_load_catalog_parses_yaml_correctly(tmp_path):
    """Ensure all fields in the YAML are parsed into CatalogEntry."""
    catalog_file = tmp_path / ".pi" / "subagent" / "models.yaml"
    catalog_file.parent.mkdir(parents=True)
    catalog_file.write_text(yaml.dump({
        "default": "cloud",
        "models": {
            "cloud": {
                "provider": "openai",
                "model": "gpt-4o",
                "thinking": "medium",
            },
            "local": {
                "model": "archdesktop/dirk-qwen3-8-27b-ud",
            },
        },
    }))

    cat = m.load_catalog(tmp_path)
    assert cat.default == "cloud"
    cloud = cat.models["cloud"]
    assert cloud.provider == "openai"
    assert cloud.model == "gpt-4o"
    assert cloud.thinking == "medium"

    local = cat.models["local"]
    assert local.provider is None
    assert local.model == "archdesktop/dirk-qwen3-8-27b-ud"
    assert local.thinking is None


# ---------------------------------------------------------------------------
# resolve_model — 4 branches
# ---------------------------------------------------------------------------

def test_resolve_branch1_name_found_in_catalog(tmp_path):
    """--model given, name found → resolved from catalog entry."""
    catalog_file = tmp_path / ".pi" / "subagent" / "models.yaml"
    catalog_file.parent.mkdir(parents=True)
    catalog_file.write_text(yaml.dump({
        "default": "foo",
        "models": {"foo": {"provider": "anthropic", "model": "claude-3-5-sonnet", "thinking": "high"}},
    }))
    cat = m.load_catalog(tmp_path)

    resolved, warning = m.resolve_model(cat, "foo")

    assert resolved.provider == "anthropic"
    assert resolved.model == "claude-3-5-sonnet"
    assert resolved.thinking == "high"
    assert resolved.source == "catalog:foo"
    assert warning is None


def test_resolve_branch2_name_given_not_in_catalog_with_catalog(tmp_path):
    """--model given, catalog exists but name not found → pass through + warning."""
    catalog_file = tmp_path / ".pi" / "subagent" / "models.yaml"
    catalog_file.parent.mkdir(parents=True)
    catalog_file.write_text(yaml.dump({"models": {"foo": {"model": "foo"}}}))

    cat = m.load_catalog(tmp_path)

    resolved, warning = m.resolve_model(cat, "barf-model")

    assert resolved.model == "barf-model"
    assert resolved.provider is None
    assert resolved.thinking is None
    assert resolved.source == "pi-default"
    assert warning is not None
    assert "barf-model" in warning
    assert "not found" in warning


def test_resolve_branch2_name_given_no_catalog():
    """--model given, no catalog at all → pass through, no warning."""
    cat = m.ModelCatalog(path=None, default=None, models={})

    resolved, warning = m.resolve_model(cat, "some-raw-model")

    assert resolved.model == "some-raw-model"
    assert resolved.source == "pi-default"
    assert warning is None


def test_resolve_branch3_name_omitted_catalog_has_default(tmp_path):
    """--model omitted, catalog exists with default → use default."""
    catalog_file = tmp_path / ".pi" / "subagent" / "models.yaml"
    catalog_file.parent.mkdir(parents=True)
    catalog_file.write_text(yaml.dump({
        "default": "fast",
        "models": {"fast": {"model": "gpt-4o-mini", "thinking": "low"}},
    }))
    cat = m.load_catalog(tmp_path)

    resolved, warning = m.resolve_model(cat, None)

    assert resolved.model == "gpt-4o-mini"
    assert resolved.thinking == "low"
    assert resolved.source == "catalog:default:fast"
    assert warning is None


def test_resolve_branch3_name_omitted_catalog_no_default(tmp_path):
    """--model omitted, catalog exists but no default → pi default."""
    catalog_file = tmp_path / ".pi" / "subagent" / "models.yaml"
    catalog_file.parent.mkdir(parents=True)
    catalog_file.write_text(yaml.dump({"models": {"foo": {"model": "foo"}}}))

    cat = m.load_catalog(tmp_path)
    resolved, warning = m.resolve_model(cat, None)

    assert resolved.model is None
    assert resolved.source == "pi-default"
    assert warning is None


def test_resolve_branch4_no_catalog():
    """No catalog at all → pi default."""
    cat = m.ModelCatalog(path=None, default=None, models={})

    resolved, warning = m.resolve_model(cat, None)

    assert resolved.model is None
    assert resolved.source == "pi-default"
    assert warning is None


def test_resolve_default_in_catalog_but_not_in_models():
    """default: references a name not in models → pi default (not a crash)."""
    cat = m.ModelCatalog(path=Path("/test"), default="missing", models={})

    resolved, warning = m.resolve_model(cat, None)

    assert resolved.source == "pi-default"


# ---------------------------------------------------------------------------
# build_pi_argv
# ---------------------------------------------------------------------------

from my_extensions.subagent.models import ResolvedModel, CatalogEntry


def test_build_argv_basic():
    """--mode json always present; model flags only when non-None."""
    r = ResolvedModel(provider=None, model=None, thinking=None, source="pi-default")
    argv = m.build_pi_argv("hello world", r)

    assert "pi" in argv[0] or argv[0] == "pi"
    assert "--mode" in argv
    assert "json" in argv
    assert "--prompt" not in argv or "-p" not in argv  # we use -p in the call
    assert "--provider" not in argv
    assert "--model" not in argv


def test_build_argv_with_model():
    """When model is set, --model appears."""
    r = ResolvedModel(provider="openai", model="gpt-4o", thinking=None, source="catalog:foo")
    argv = m.build_pi_argv("say hi", r)

    assert "--provider" in argv
    assert argv[argv.index("--provider") + 1] == "openai"
    assert "--model" in argv
    assert argv[argv.index("--model") + 1] == "gpt-4o"
    assert "--thinking" not in argv


def test_build_argv_with_thinking():
    """When thinking is set, --thinking appears."""
    r = ResolvedModel(provider=None, model="gpt-4o", thinking="low", source="catalog:foo")
    argv = m.build_pi_argv("say hi", r)

    assert "--thinking" in argv
    assert argv[argv.index("--thinking") + 1] == "low"


def test_build_argv_with_session_id():
    """Session id is included when provided."""
    r = ResolvedModel(provider=None, model=None, thinking=None, source="pi-default")
    argv = m.build_pi_argv("say hi", r, session_id="s-abc12")

    assert "--session-id" in argv
    assert argv[argv.index("--session-id") + 1] == "s-abc12"


def test_build_argv_prompt_passed_verbatim():
    """The prompt is passed verbatim as a single arg (no shell escaping needed)."""
    r = ResolvedModel(provider=None, model=None, thinking=None, source="pi-default")
    prompt = "what is 2 + 2? with 'quotes' and \"double quotes\""
    argv = m.build_pi_argv(prompt, r)

    idx = argv.index(prompt)
    assert argv[idx - 1] == "-p"
