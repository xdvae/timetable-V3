"""Crash-proof generation on small servers (backend/solver/safe_run.py)."""
import os

import pytest

from backend.solver import safe_run

FALLBACK = ("FEASIBLE", [{"assignment_id": 1, "day": "Mon", "start_period": 0,
                          "length": 1, "room_id": 1}], None)


@pytest.fixture
def small(monkeypatch):
    monkeypatch.setenv("SOLVER_ISOLATE", "1")
    monkeypatch.setenv("SAFE_MEMORY_LIMIT_MB", "2048")   # big enough to try the optimiser
    monkeypatch.setenv("SAFE_CPU_FRACTION", "1")
    import backend.solver.runner as runner
    monkeypatch.setattr(runner, "greedy_timetable", lambda **kw: FALLBACK)
    yield


def _optimiser_ok(**kw):
    return ("OPTIMAL", [{"assignment_id": 9, "day": "Tue", "start_period": 1,
                         "length": 1, "room_id": 2}], None)


def _optimiser_crash(**kw):
    os._exit(137)  # what an out-of-memory kill looks like


def _optimiser_raises(**kw):
    raise MemoryError("boom")


def _optimiser_unknown(**kw):
    return ("UNKNOWN", [], "time limit")


def test_big_server_runs_unchanged(monkeypatch):
    monkeypatch.setenv("SOLVER_ISOLATE", "0")
    assert safe_run.run_safely(_optimiser_ok, {"time_limit_seconds": 5})[0] == "OPTIMAL"


def test_small_server_uses_optimiser_result(small):
    st, pl, _ = safe_run.run_safely(_optimiser_ok, {"time_limit_seconds": 5})
    assert st == "OPTIMAL" and pl[0]["assignment_id"] == 9


@pytest.mark.parametrize("func", [_optimiser_crash, _optimiser_raises, _optimiser_unknown])
def test_small_server_falls_back_instead_of_failing(small, func):
    st, pl, msg = safe_run.run_safely(func, {"time_limit_seconds": 5})
    assert st == "FEASIBLE" and pl == FALLBACK[1]


def test_tiny_memory_skips_optimiser(small, monkeypatch):
    monkeypatch.setenv("SAFE_MEMORY_LIMIT_MB", "512")
    called = []
    st, pl, _ = safe_run.run_safely(lambda **kw: called.append(1) or _optimiser_ok(),
                                    {"time_limit_seconds": 5})
    assert st == "FEASIBLE" and pl == FALLBACK[1] and not called


def test_slow_cpu_stretches_wall_time(monkeypatch):
    monkeypatch.setenv("SOLVER_ISOLATE", "1")
    monkeypatch.setenv("SAFE_CPU_FRACTION", "0.1")
    monkeypatch.setenv("SOLVER_MAX_WALL_SECONDS", "1800")
    assert safe_run.wall_time_limit(120) == 1200
    monkeypatch.setenv("SOLVER_MAX_WALL_SECONDS", "600")
    assert safe_run.wall_time_limit(120) == 600
