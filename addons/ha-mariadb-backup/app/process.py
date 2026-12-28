"""Begrenzte Prozessgruppen-Ausführung für MariaDB-Clients und Dumps."""

from __future__ import annotations

import os
import selectors
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class ProcessResult:
    pid: int | None
    returncode: int | None
    stdout: bytes
    stderr: bytes
    stdout_size: int
    stderr_size: int
    timed_out: bool = False
    cancelled: bool = False
    stdout_overflow: bool = False
    stderr_overflow: bool = False


def run_process(
    command: list[str],
    *,
    timeout_seconds: float,
    cancel_event: threading.Event | None = None,
    stdout_limit: int | None = None,
    stderr_limit: int | None = None,
    stderr_keep: int = 65536,
    stdout_handler: Callable[[bytes], None] | None = None,
    pass_fds: tuple[int, ...] = (),
) -> ProcessResult:
    """Führt einen Prozess mit eigener Prozessgruppe und endlichen Reads aus.

    Die Gruppe wird auch dann getötet, wenn ihr Leader bereits beendet ist,
    aber Nachkommen noch Pipes offen halten. Nachkommen, die bewusst eine neue
    Session erzeugen, liegen außerhalb dieser Grenze.
    """

    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds muss positiv sein")
    for name, value in (
        ("stdout_limit", stdout_limit),
        ("stderr_limit", stderr_limit),
        ("stderr_keep", stderr_keep),
    ):
        if value is not None and value < 0:
            raise ValueError(f"{name} darf nicht negativ sein")
    if cancel_event is not None and cancel_event.is_set():
        return ProcessResult(None, None, b"", b"", 0, 0, cancelled=True)

    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
        start_new_session=True,
        pass_fds=pass_fds,
    )
    pid = process.pid
    selector: selectors.BaseSelector | None = None
    stdout_chunks: list[bytes] = []
    stderr_chunks: list[bytes] = []
    stdout_size = 0
    stderr_size = 0
    stderr_retained = 0
    timed_out = False
    cancelled = False
    stdout_overflow = False
    stderr_overflow = False
    returncode: int | None = None

    def kill_group() -> None:
        try:
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, OSError):
            pass

    def bounded_reap() -> None:
        try:
            process.wait(timeout=1)
        except (subprocess.TimeoutExpired, OSError):
            pass

    try:
        assert process.stdout is not None and process.stderr is not None
        os.set_blocking(process.stdout.fileno(), False)
        os.set_blocking(process.stderr.fileno(), False)
        deadline = time.monotonic() + timeout_seconds
        selector = selectors.DefaultSelector()
        selector.register(process.stdout, selectors.EVENT_READ, "stdout")
        selector.register(process.stderr, selectors.EVENT_READ, "stderr")
        while True:
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                kill_group()
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                kill_group()
                break
            if not selector.get_map():
                try:
                    returncode = process.wait(timeout=min(0.2, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
            events = selector.select(min(0.2, remaining))
            for key, _mask in events:
                stream = key.data
                source = key.fileobj
                limit = stdout_limit if stream == "stdout" else stderr_limit
                current_size = stdout_size if stream == "stdout" else stderr_size
                read_size = 65536
                if limit is not None:
                    read_size = min(read_size, max(1, limit - current_size + 1))
                try:
                    chunk = os.read(key.fd, read_size)
                except BlockingIOError:
                    continue
                if not chunk:
                    selector.unregister(source)
                    source.close()
                    continue
                if stream == "stdout":
                    if stdout_limit is not None and stdout_size + len(chunk) > stdout_limit:
                        allowed = max(0, stdout_limit - stdout_size)
                        if stdout_handler is None and allowed:
                            stdout_chunks.append(chunk[:allowed])
                        stdout_size += len(chunk)
                        stdout_overflow = True
                        kill_group()
                        break
                    stdout_size += len(chunk)
                    if stdout_handler is not None:
                        stdout_handler(chunk)
                    else:
                        stdout_chunks.append(chunk)
                    continue
                if stderr_limit is not None and stderr_size + len(chunk) > stderr_limit:
                    allowed = max(0, min(len(chunk), stderr_limit - stderr_size))
                    retained = max(0, min(allowed, stderr_keep - stderr_retained))
                    if retained:
                        stderr_chunks.append(chunk[:retained])
                        stderr_retained += retained
                    stderr_size += len(chunk)
                    stderr_overflow = True
                    kill_group()
                    break
                stderr_size += len(chunk)
                retained = max(0, min(len(chunk), stderr_keep - stderr_retained))
                if retained:
                    stderr_chunks.append(chunk[:retained])
                    stderr_retained += retained
            if timed_out or cancelled or stdout_overflow or stderr_overflow:
                break
    except BaseException:
        kill_group()
        bounded_reap()
        raise
    finally:
        if timed_out or cancelled or stdout_overflow or stderr_overflow:
            bounded_reap()
        if selector is not None:
            selector.close()
        if process.stdout is not None:
            process.stdout.close()
        if process.stderr is not None:
            process.stderr.close()

    if returncode is None:
        returncode = process.poll()
    return ProcessResult(
        pid=pid,
        returncode=returncode,
        stdout=b"".join(stdout_chunks),
        stderr=b"".join(stderr_chunks),
        stdout_size=stdout_size,
        stderr_size=stderr_size,
        timed_out=timed_out,
        cancelled=cancelled,
        stdout_overflow=stdout_overflow,
        stderr_overflow=stderr_overflow,
    )
