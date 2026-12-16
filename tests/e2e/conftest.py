"""Shared e2e fixtures."""

from __future__ import annotations

import os
import platform
import shutil
import sys

import pytest

from micro_eval.engine.providers.os_policy import BubblewrapProvider, SeatbeltProvider
from micro_eval.models.task import WorkspaceSpec


@pytest.fixture
def os_provider(tmp_path):
    required = os.environ.get("MICRO_EVAL_REQUIRE_OS_POLICY") == "1"
    provider_cls = {"Darwin": SeatbeltProvider, "Linux": BubblewrapProvider}.get(platform.system())
    if provider_cls is None or shutil.which(provider_cls.executable) is None:
        reason = f"OS policy unavailable: {platform.system()} lacks the required sandbox executable"
        if required:
            pytest.fail(reason)
        pytest.skip(reason)
    provider = provider_cls(tmp_path)
    handle = provider.create(WorkspaceSpec(network_policy="none"), cell_id="availability", run_id="probe")
    try:
        result = provider.exec_command(handle, [
            sys.executable, "-c",
            "import sys; assert sys.prefix == sys.argv[1]; import pydantic; print('policy-ready')",
            sys.prefix,
        ])
    finally:
        provider.cleanup(handle)
    if result.exit_code or result.stdout.strip() != "policy-ready":
        reason = f"{provider.name} runtime probe failed: {result.stderr}"
        if required:
            pytest.fail(reason)
        pytest.skip(reason)
    expected = os.environ.get("MICRO_EVAL_EXPECT_OS_PROVIDER")
    assert expected is None or expected == provider.name
    print(f"Real policy provider: {provider.name}; Python: {sys.executable}")
    return provider.name
