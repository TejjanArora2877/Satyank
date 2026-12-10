"""
Golden-output check for refactoring the grading engine without changing behaviour.

Opt-in pytest plugin (loaded by conftest.py, inactive unless EIOS_GOLDEN is set):

    EIOS_GOLDEN=record pytest -p no:cacheprovider   # before the refactor: save outputs
    EIOS_GOLDEN=verify pytest -p no:cacheprovider   # after each step: compare

It wraps GradingEngine.evaluate_criterion and records, for every call made by every
test (including expected failures), the inputs and the complete result: marks,
reasons, feedback, concept lists, citations and the feedback statistics the call
updates. In verify mode a test whose calls differ in any way errors at teardown and
names the first difference. Floats are compared exactly. Test files added after the
recording are not compared; re-record to include them.

The outputs depend on the machine (GPU or CPU arithmetic), so the file is local:
record and verify on the same machine. Record and verify with the whole suite: in a
partial run the embedding caches hold different texts, so embeddings (an input that is
compared) can differ in their last bits. EIOS_GOLDEN_FILE sets its path
(default: tests/.golden_evaluate_criterion.json, ignored by git).
"""
import hashlib
import json
import os
from pathlib import Path

import numpy as np
import pytest

from backend.app.services.grading import GradingEngine

MODE = os.getenv("EIOS_GOLDEN", "").strip().lower()
GOLDEN_FILE = Path(os.getenv("EIOS_GOLDEN_FILE", Path(__file__).parent / ".golden_evaluate_criterion.json"))

_recorded = {}   # nodeid -> list of calls (record mode)
_expected = {}   # nodeid -> list of calls (verify mode)
_recorded_files = set()  # test files with at least one recorded call (verify mode)


def _plain(value):
    """JSON-friendly copy of an argument; arrays and models become comparable data."""
    if isinstance(value, np.ndarray):
        # Inputs only: a digest keeps the file small and still detects any change
        data = np.ascontiguousarray(value)
        return {"ndarray_sha256": hashlib.sha256(data.tobytes()).hexdigest(),
                "shape": list(data.shape), "dtype": str(data.dtype)}
    if hasattr(value, "model_dump"):
        return value.model_dump(mode="json")
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


# Arguments that are timing measurements, not inputs to the grading decision
_IGNORED_ARGS = {"stage_timings"}


def _first_difference(expected, actual, path="call"):
    if type(expected) is not type(actual):
        return f"{path}: type {type(expected).__name__} != {type(actual).__name__}"
    if isinstance(expected, dict):
        for key in sorted(set(expected) | set(actual)):
            if key not in expected or key not in actual:
                return f"{path}.{key}: present only on one side"
            diff = _first_difference(expected[key], actual[key], f"{path}.{key}")
            if diff:
                return diff
        return None
    if isinstance(expected, list):
        if len(expected) != len(actual):
            return f"{path}: length {len(expected)} != {len(actual)}"
        for i, (e, a) in enumerate(zip(expected, actual)):
            diff = _first_difference(e, a, f"{path}[{i}]")
            if diff:
                return diff
        return None
    if expected != actual:
        return f"{path}: {expected!r} != {actual!r}"
    return None


def pytest_configure(config):
    if MODE not in ("", "record", "verify"):
        raise pytest.UsageError(f"EIOS_GOLDEN must be 'record' or 'verify', not {MODE!r}")
    if MODE == "verify":
        if not GOLDEN_FILE.exists():
            raise pytest.UsageError(f"No golden outputs at {GOLDEN_FILE}: run once with EIOS_GOLDEN=record")
        _expected.update(json.loads(GOLDEN_FILE.read_text(encoding="utf-8")))
        _recorded_files.update(nodeid.split("::")[0] for nodeid in _expected)


def pytest_sessionfinish(session, exitstatus):
    if MODE == "record":
        GOLDEN_FILE.write_text(json.dumps(_recorded, sort_keys=True), encoding="utf-8")
        calls = sum(len(v) for v in _recorded.values())
        print(f"\n[golden] recorded {calls} evaluate_criterion calls from {len(_recorded)} tests to {GOLDEN_FILE}")


# Patches by hand rather than with the monkeypatch fixture: requesting monkeypatch here
# would change the teardown order of other tests' fixtures.
@pytest.fixture(autouse=True)
def golden_evaluate_criterion(request):
    if not MODE:
        yield
        return

    calls = []
    original = GradingEngine.evaluate_criterion.__func__

    def recording(cls, *args, **kwargs):
        result, citations = original(cls, *args, **kwargs)
        inputs = {k: _plain(v) for k, v in kwargs.items() if k not in _IGNORED_ARGS}
        inputs["_positional"] = _plain(list(args))
        calls.append({
            "inputs": inputs,
            "result": _plain(result),
            "citations": _plain(citations),
            # evaluate_criterion updates these in place; only the decision flags of
            # stage_timings are compared, not its durations
            "feedback_stats_after": _plain(kwargs.get("feedback_stats")),
            "stage_flags_after": {
                k: v for k, v in (kwargs.get("stage_timings") or {}).items() if not k.endswith("_ms")
            },
            "needs_llm_feedback_attr": getattr(result, "_needs_llm_feedback", None),
        })
        return result, citations

    saved = GradingEngine.__dict__["evaluate_criterion"]
    GradingEngine.evaluate_criterion = classmethod(recording)
    try:
        yield
    finally:
        GradingEngine.evaluate_criterion = saved

    nodeid = request.node.nodeid.replace("\\", "/")
    if MODE == "record":
        if calls:
            _recorded[nodeid] = calls
        return
    if nodeid not in _expected and nodeid.split("::")[0] not in _recorded_files:
        return  # a test file added after the recording: nothing to compare against
    expected = _expected.get(nodeid, [])
    # Round-trip through JSON so both sides have the same types (tuples -> lists, ...)
    actual = json.loads(json.dumps(calls, sort_keys=True))
    diff = _first_difference(expected, actual)
    if diff:
        pytest.fail(f"[golden] evaluate_criterion output changed in {nodeid}: {diff}", pytrace=False)
