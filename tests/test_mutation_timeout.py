"""A mutation that makes a test hang can't stall the mutation run.

Switched off, a rule can leave a test waiting forever, and the run had no limit: on
2026-12-06 the row "a session whose channel was lost is restarted in place and gets the
message" hung its test file, and the whole pass with it, until it was stopped by hand
(ledger F348). Each row's run now has a time limit. A run that reaches it is stopped with
everything it started, and the test it hung in counts as red, beside those that failed before.
"""

import importlib.util
import pathlib
import sys
import time

import psutil

ROOT = pathlib.Path(__file__).parent.parent

HANGS = """
import pathlib, subprocess, sys, time

def test_it_fails_first():
    assert False

def test_it_hangs():
    helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    pathlib.Path({helper_pid!r}).write_text(str(helper.pid))
    time.sleep(600)

def test_it_never_runs():
    pass
"""


def _mutate(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("mutate_timeout", ROOT / "scripts/mutate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    project = tmp_path / "project"
    (project / "tests").mkdir(parents=True)
    monkeypatch.setattr(module, "ROOT", project)
    monkeypatch.setattr(module, "MUTATE_TMP", tmp_path / "mutate-tmp")
    monkeypatch.setattr(module, "ROW_SECONDS", 10)
    return module


def test_a_row_whose_tests_hang_is_stopped_and_counted_red(tmp_path, monkeypatch):
    mutate = _mutate(tmp_path, monkeypatch)
    helper_pid = tmp_path / "helper.pid"
    (mutate.ROOT / "tests" / "test_hangs.py").write_text(
        HANGS.format(helper_pid=str(helper_pid)), encoding="utf-8", newline=""
    )
    started = time.monotonic()
    count, failed, errored = mutate.run_suite()
    assert time.monotonic() - started < 60
    assert (count, failed, errored) == (2, ["test_it_fails_first", "test_it_hangs"], [])
    assert list(mutate.MUTATE_TMP.iterdir()) == []


def test_a_row_whose_tests_hang_is_stopped_with_everything_it_started(tmp_path, monkeypatch):
    mutate = _mutate(tmp_path, monkeypatch)
    helper_pid = tmp_path / "helper.pid"
    (mutate.ROOT / "tests" / "test_hangs.py").write_text(
        HANGS.format(helper_pid=str(helper_pid)), encoding="utf-8", newline=""
    )
    mutate.run_suite()
    helper = int(helper_pid.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 10
    while _running(helper):
        assert time.monotonic() < deadline, f"the hung test's helper {helper} still runs ({sys.platform})"
        time.sleep(0.1)


def _printing(mutate, monkeypatch, printed):
    """Have the suite print this. Upstream's tests of these rules stand in for subprocess.run; here
    pytest writes into a file."""

    def pytest(targets, temporary, output, env):
        output.write_text(printed, encoding="utf-8", newline="")
        return False

    monkeypatch.setattr(mutate, "_pytest", pytest)


def test_a_coloured_failure_line_is_still_attributed(tmp_path, monkeypatch):
    mutate = _mutate(tmp_path, monkeypatch)
    coloured = "\x1b[31mFAILED\x1b[0m tests/test_x.py::test_it[a] - assert\n\x1b[31m1 failed\x1b[0m in 0.1s\n"
    _printing(mutate, monkeypatch, coloured)
    assert mutate.run_suite() == (1, ["test_it"], [])


def test_failures_and_errors_both_count_as_tests_gone_red(tmp_path, monkeypatch):
    mutate = _mutate(tmp_path, monkeypatch)
    printed = (
        "FAILED tests/test_x.py::test_it - assert 1 failed\n"
        "ERROR tests/test_x.py::test_other - teardown\n"
        "ERROR tests/test_y.py - ImportError\n"
        "========= 1 failed, 1 passed, 2 errors in 0.1s =========\n"
    )
    _printing(mutate, monkeypatch, printed)
    assert mutate.run_suite() == (3, ["test_it"], ["tests/test_x.py::test_other", "tests/test_y.py"])


def _running(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False
