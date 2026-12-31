"""Global persistent log file shared by the CLI, the tray app and the API.

Everything TabBridge writes goes through ``log_line``: stderr/stdout of every
Python process is tee'd into ``$XDG_STATE_HOME/tabbridge/logs/tabbridge.log``
plus rotated files, so problems can be diagnosed after the fact.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import TextIO

from .state import state_dir

MAX_BYTES = 2 * 1024 * 1024   # rotate current file at 2 MiB
KEEP_FILES = 5                # keep .1 .. .5
PREFIX_PREFIX = "["

_installed = False
_locked_pid = False


def log_dir() -> Path:
    override = os.environ.get("TABBRIDGE_LOG_DIR")
    if override:
        return Path(override).expanduser()
    return state_dir() / "logs"


def log_path() -> Path:
    return log_dir() / "tabbridge.log"


def _rotate_if_needed(path: Path) -> None:
    try:
        size = path.stat().st_size
    except OSError:
        return
    if size < MAX_BYTES:
        return
    for idx in range(KEEP_FILES - 1, 0, -1):
        src = path.with_name(f"{path.name}.{idx}")
        dst = path.with_name(f"{path.name}.{idx + 1}")
        if src.exists():
            try:
                os.replace(src, dst)
            except OSError:
                pass
    try:
        os.replace(path, path.with_name(f"{path.name}.1"))
    except OSError:
        pass


class _Tee:
    """File-like wrapper that writes to stderr AND the log file."""

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream
        self._buf = ""

    def write(self, text: str) -> int:
        try:
            self._stream.write(text)
        except Exception:
            pass
        self._feed(text)
        return len(text)

    def flush(self) -> None:
        try:
            self._stream.flush()
        except Exception:
            pass
        self._flush_buf()

    def isatty(self) -> bool:
        try:
            return self._stream.isatty()
        except Exception:
            return False

    def _feed(self, text: str) -> None:
        self._buf += text
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            _write_raw(line.rstrip("\r"))

    def _flush_buf(self) -> None:
        if self._buf:
            line, self._buf = self._buf, ""
            _write_raw(line.rstrip("\r"))

    def __getattr__(self, name: str):
        return getattr(self._stream, name)


def _logfile() -> Path | None:
    if os.environ.get("TABBRIDGE_NO_LOG_FILE"):
        return None
    try:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        return path
    except OSError:
        return None


def _write_raw(line: str) -> None:
    path = _logfile()
    if path is None:
        return
    try:
        _rotate_if_needed(path)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        ms = int((time.time() % 1) * 1000)
        if len(line) > 2000:
            line = line[:2000] + f" …(截断，共 {len(line)} 字符)"
        data = f"{stamp}.{ms:03d} [{os.getpid()}] {line}\n".encode("utf-8", "replace")
        # one os.write with O_APPEND keeps the line atomic against other writers
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
    except OSError:
        pass


def log_line(message: str, source: str = "py") -> None:
    """Append one line to the persistent log (used by the Rust tray too)."""
    _write_raw(f"[{source}] {message}" if source else message)


def install_global_logging(
    argv: list[str] | None = None,
    source: str = "py",
    tee_stdout: bool | None = None,
) -> None:
    """Tee this process's stderr (and stdout if not a tty) into the log file."""
    global _installed
    if _installed:
        return
    _installed = True
    cmd = " ".join([Path(sys.argv[0]).name, *(argv if argv is not None else sys.argv[1:])])
    _write_raw(f"[{source}] ==== start pid={os.getpid()} argv={cmd} ver={_version()} ====")
    sys.stderr = _Tee(sys.stderr)  # type: ignore[assignment]
    # Capture stdout only for non-interactive processes (CLI run/wizard/API):
    # interactive prompts/responses stay clean on the terminal.
    try:
        if tee_stdout is None:
            tee_stdout = not sys.stdout.isatty()
        if tee_stdout:
            sys.stdout = _Tee(sys.stdout)  # type: ignore[assignment]
    except Exception:
        pass
    import atexit

    atexit.register(_atexit_flush, source)


def _atexit_flush(source: str) -> None:
    try:
        if isinstance(sys.stderr, _Tee):
            sys.stderr.flush()
        if isinstance(sys.stdout, _Tee):
            sys.stdout.flush()
        _write_raw(f"[{source}] ==== exit pid={os.getpid()} ====")
    except Exception:
        pass


def _version() -> str:
    try:
        from . import __version__

        return __version__
    except Exception:
        return "?"
