from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "addons" / "ha-mariadb-backup"))

from app.process import run_process  # noqa: E402

PYTHON = sys.executable


def process_state(pid: int) -> str:
    try:
        text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except FileNotFoundError:
        return "missing"
    return text.rsplit(")", 1)[1].split()[0]


class ProcessTests(unittest.TestCase):
    def assert_not_running(self, pid: int) -> None:
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            state = process_state(pid)
            if state in {"missing", "Z", "X"}:
                return
            time.sleep(0.05)
        self.fail(f"Prozess {pid} läuft noch: {process_state(pid)}")

    def grandchild_command(self) -> list[str]:
        child = (
            "import os,time; "
            "from pathlib import Path; "
            "Path(os.environ['GRANDCHILD_PID_FILE']).write_text(str(os.getpid())); "
            "time.sleep(30)"
        )
        leader = (
            "import subprocess,sys; "
            f"subprocess.Popen([sys.executable,'-c',{child!r}])"
        )
        return [PYTHON, "-c", leader]

    def test_timeout_kills_grandchild_after_leader_exit_and_preserves_sentinel(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            pid_file = Path(temporary) / "grandchild.pid"
            sentinel = subprocess.Popen(
                [PYTHON, "-c", "import time; time.sleep(30)"],
                start_new_session=True,
            )
            try:
                with patch.dict(os.environ, {"GRANDCHILD_PID_FILE": str(pid_file)}):
                    started = time.monotonic()
                    result = run_process(self.grandchild_command(), timeout_seconds=1)
                    elapsed = time.monotonic() - started
                self.assertTrue(result.timed_out)
                self.assertLess(elapsed, 4)
                self.assertTrue(pid_file.exists())
                grandchild = int(pid_file.read_text())
                self.assertNotEqual(grandchild, result.pid)
                self.assert_not_running(grandchild)
                self.assertIsNone(sentinel.poll())
            finally:
                sentinel.kill()
                sentinel.wait(timeout=2)

    def test_cancellation_kills_grandchild(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            pid_file = Path(temporary) / "grandchild.pid"
            cancel = threading.Event()
            timer = threading.Timer(0.2, cancel.set)
            timer.start()
            try:
                with patch.dict(os.environ, {"GRANDCHILD_PID_FILE": str(pid_file)}):
                    started = time.monotonic()
                    result = run_process(
                        self.grandchild_command(),
                        timeout_seconds=10,
                        cancel_event=cancel,
                    )
                    elapsed = time.monotonic() - started
                self.assertTrue(result.cancelled)
                self.assertLess(elapsed, 4)
                self.assert_not_running(int(pid_file.read_text()))
            finally:
                timer.cancel()

    def test_selector_setup_failures_kill_and_reap_child(self) -> None:
        for failure in ("constructor", "register"):
            with self.subTest(failure=failure):
                held: dict[str, subprocess.Popen] = {}
                real_popen = subprocess.Popen

                def tracking_popen(*args, **kwargs):
                    process = real_popen(*args, **kwargs)
                    held["process"] = process
                    return process

                with patch("app.process.subprocess.Popen", side_effect=tracking_popen):
                    with patch("app.process.selectors.DefaultSelector") as selector_class:
                        if failure == "constructor":
                            selector_class.side_effect = OSError(
                                "simulierter Selector-Fehler"
                            )
                        else:
                            selector_class.return_value.register.side_effect = OSError(
                                "simulierter Register-Fehler"
                            )
                        with self.assertRaises(OSError):
                            run_process(
                                [PYTHON, "-c", "import time; time.sleep(30)"],
                                timeout_seconds=5,
                            )
                process = held["process"]
                self.assertIsNotNone(process.poll())
                self.assert_not_running(process.pid)

    def test_output_limits_are_enforced_while_reading(self) -> None:
        for stream in ("stdout", "stderr"):
            with self.subTest(stream=stream):
                code = (
                    "import sys; "
                    f"sys.{stream}.write('x' * 4096); sys.{stream}.flush()"
                )
                started = time.monotonic()
                result = run_process(
                    [PYTHON, "-c", code],
                    timeout_seconds=5,
                    stdout_limit=1024,
                    stderr_limit=1024,
                    stderr_keep=1024,
                )
                self.assertLess(time.monotonic() - started, 3)
                self.assertEqual(
                    result.stdout_overflow if stream == "stdout" else result.stderr_overflow,
                    True,
                )
                captured = result.stdout if stream == "stdout" else result.stderr
                self.assertLessEqual(len(captured), 1024)

    def test_exact_output_limit_is_accepted(self) -> None:
        result = run_process(
            [PYTHON, "-c", "import sys; sys.stdout.write('x' * 1024)"],
            timeout_seconds=5,
            stdout_limit=1024,
        )
        self.assertFalse(result.stdout_overflow)
        self.assertEqual(len(result.stdout), 1024)
        self.assertEqual(result.returncode, 0)

    def test_trickle_is_bounded_by_deadline(self) -> None:
        code = (
            "import sys,time\n"
            "for _ in range(100):\n"
            " sys.stdout.write('x'); sys.stdout.flush(); time.sleep(0.05)"
        )
        started = time.monotonic()
        result = run_process([PYTHON, "-c", code], timeout_seconds=0.3)
        self.assertTrue(result.timed_out)
        self.assertLess(time.monotonic() - started, 3)

    def test_stderr_is_drained_but_only_prefix_is_retained(self) -> None:
        result = run_process(
            [
                PYTHON,
                "-c",
                "import sys; sys.stderr.write('x' * 10000); sys.exit(7)",
            ],
            timeout_seconds=5,
            stderr_keep=1024,
        )
        self.assertEqual(result.returncode, 7)
        self.assertEqual(result.stderr_size, 10000)
        self.assertEqual(len(result.stderr), 1024)


if __name__ == "__main__":
    unittest.main()
