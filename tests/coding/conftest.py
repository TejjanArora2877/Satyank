"""
Fixtures for the code judge tests.

Tests that run programs need the OS sandbox and the language runtimes. Where those are
missing they are skipped, unless SATYANK_REQUIRE_SANDBOX=1 (set in CI), which turns a
missing sandbox or runtime into a failure so it can't pass unnoticed.

Run on their own (without the written-grading models) with:
    pytest tests/coding --confcutdir=tests/coding
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import List, Optional, Tuple

import pytest

REQUIRE = os.getenv("SATYANK_REQUIRE_SANDBOX") == "1"
TIER1 = ["c", "cpp", "java", "python", "javascript", "typescript"]
TIER2 = ["csharp", "go", "rust", "kotlin", "php", "ruby", "r", "bash"]
# Tier 2 languages are offered where their runtime is there; CI names the ones it installed
# (SATYANK_REQUIRE_LANGS=go,rust,...), and only those turn a missing runtime into a failure.
REQUIRED_TIER2 = {x.strip() for x in os.getenv("SATYANK_REQUIRE_LANGS", "").split(",") if x.strip()}


def _unavailable(reason: str, required: bool = True):
    if REQUIRE and required:
        pytest.fail(reason)
    pytest.skip(reason)


@pytest.fixture(scope="session")
def sandbox():
    from backend.app.services.coding.sandbox import SandboxUnavailable, get_sandbox, selftest

    try:
        box = get_sandbox()
    except SandboxUnavailable as exc:
        _unavailable(f"No code sandbox here: {exc}")
    report = selftest.report()
    if not report.passed:
        _unavailable(f"Sandbox self-test failed: {report.summary()}")
    return box


@pytest.fixture(scope="session")
def language(sandbox):
    """language(id) -> the Language, skipping (or failing in CI) if it can't run here."""
    from backend.app.services.coding.languages import registry

    def get(lang_id: str):
        lang = registry.get(lang_id)
        reason = registry.availability(lang)
        if reason:
            _unavailable(f"{lang.name} is not available: {reason}",
                         required=lang_id not in TIER2 or lang_id in REQUIRED_TIER2)
        return lang
    return get


@pytest.fixture
def make_tests(tmp_path):
    """make_tests([(input, answer), ...], group='main') -> list of TestCase."""
    from backend.app.services.coding.judge import TestCase

    counter = [0]

    def build(pairs: List[Tuple[str, Optional[str]]], group: str = "main", encoding: str = "utf-8"):
        cases = []
        for inp, ans in pairs:
            counter[0] += 1
            n = counter[0]
            ip = tmp_path / f"{n}.in"
            ip.write_bytes(inp.encode(encoding) if isinstance(inp, str) else inp)
            ap = None
            if ans is not None:
                ap = tmp_path / f"{n}.ans"
                ap.write_bytes(ans.encode(encoding) if isinstance(ans, str) else ans)
            cases.append(TestCase(f"t{n}", Path(ip), ap, group))
        return cases
    return build
