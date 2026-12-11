"""Tests for the lazily built LLM client in analysis/llm_common.py."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from analysis import llm_common

SRC = Path(__file__).resolve().parent.parent / "src"


@pytest.fixture
def fresh_client(monkeypatch):
    """Clear the cached client before and after, so tests don't leak one into each other."""
    llm_common.get_client.cache_clear()
    yield monkeypatch
    llm_common.get_client.cache_clear()


def test_importing_analysis_code_needs_no_client():
    # An explicitly empty CLIENT also stops load_dotenv from filling it in from .env
    env = {**os.environ, "CLIENT": "", "PYTHONPATH": str(SRC)}
    result = subprocess.run(
        [sys.executable, "-c", "import analysis.amendment_analysis_client, calc_amendment_ideology"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_get_client_rejects_unknown_provider(fresh_client):
    fresh_client.setattr(llm_common, "CLIENT", None)
    with pytest.raises(ValueError, match="CLIENT"):
        llm_common.get_client()


@pytest.mark.parametrize("provider", sorted(llm_common.PROVIDERS))
def test_get_client_uses_provider_endpoint_and_key(fresh_client, provider):
    base_url, key_var = llm_common.PROVIDERS[provider]
    fresh_client.setattr(llm_common, "CLIENT", provider)
    fresh_client.setenv(key_var, f"{provider}-key")

    client = llm_common.get_client()
    assert client.api_key == f"{provider}-key"
    if base_url:
        assert str(client.base_url).rstrip("/") == base_url.rstrip("/")
    assert llm_common.get_client() is client  # built once

