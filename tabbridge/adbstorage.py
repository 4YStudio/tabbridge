"""Mount Android shared storage (/sdcard) under a PC directory via FUSE + ADB.

Uses the system python3-fuse (libfuse2 API) and only the adb executable.
No root, no MTP, no USB-mode switch: it works over the same USB / wireless
ADB connection as the rest of TabBridge.

Trade-offs: metadata operations and file reads go through `adb shell` /
`adb exec-out`; writes are buffered in a local temp file and uploaded with
`adb push` when the file is closed. It is aimed at convenient file transfer,
not at running a database or building a project in place.
"""

from __future__ import annotations

import errno
import os
import posixpath
import secrets
import shlex
import signal
import stat
import subprocess
import tempfile
import threading
import time
from typing import Callable

try:  # Debian: apt install python3-fuse fuse3
    import fuse

    fuse.fuse_python_api = (0, 2)
except ImportError:  # pragma: no cover
    fuse = None

_STAT_TTL = 10.0
_LOCAL_TIMEOUT = 2.0


class RemoteShell:
    """One persistent `adb shell -T` process for metadata commands.

    Spawning a fresh adb process for every stat/readdir/mkdir made file
    managers crawl. Keep one shell; each command ends with a random marker
    carrying its exit code, and replies are framed on a newline.
    """

    def __init__(self, adb: str, serial: str, log: Callable[[str], None] = print,
                 serial_resolver: Callable[[], str] | None = None):
        self.adb = adb
        self.serial = serial
        self.log = log
        self._serial_resolver = serial_resolver
        self._proc = None
        self._buf = bytearray()
        self._token = secrets.token_hex(8)
        self._seq = 0
        self._lock = threading.Lock()

    def _start(self):
        if self._serial_resolver is not None:
            try:
                resolved = self._serial_resolver()
                if resolved:
                    self.serial = resolved
            except Exception:
                pass
        self._proc = subprocess.Popen(
            [self.adb, "-s", self.serial, "shell", "-T"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
        )
        self._buf.clear()

    def close(self):
        with self._lock:
            proc = self._proc
            self._proc = None
            self._buf.clear()
            if proc is not None:
                try:
                    if proc.stdin is not None:
                        proc.stdin.close()
                except OSError:
                    pass
                if proc.poll() is None:
                    proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    try:
                        proc.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        pass

    def run(self, script: str, timeout: float = 20.0):
        """Run one shell snippet; return (rc, output bytes)."""
        import select

        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                self._start()
            proc = self._proc
            assert proc is not None and proc.stdin is not None and proc.stdout is not None
            self._seq += 1
            marker = f"__TABB_{self._token}_{self._seq}__"
            # Wrapping in `{ ...; }` preserves the snippet's exit status even
            # when it contains several statements. The marker is printed on
            # its own line; replies are read until `\n<marker> <rc>\n`.
            line = (
                "{ " + script + "; }; __tab_rc=$?; "
                + "printf '\\n" + marker + " %d\\n' \"$__tab_rc\"\n"
            )
            try:
                proc.stdin.write(line.encode("utf-8"))
                proc.stdin.flush()
            except (BrokenPipeError, OSError) as exc:
                self._reset_locked()
                raise OSError(errno.EIO, f"adb shell 写入失败：{exc}") from exc

            needle = b"\n" + marker.encode("ascii") + b" "
            deadline = time.monotonic() + timeout
            while True:
                start = self._buf.find(needle)
                if start >= 0:
                    end = self._buf.find(b"\n", start + 1)
                    if end >= 0:
                        rc_text = bytes(self._buf[start + len(needle):end])
                        try:
                            rc = int(rc_text.strip())
                        except ValueError:
                            rc = 1
                        output = bytes(self._buf[:start])
                        del self._buf[:end + 1]
                        return rc, output
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._reset_locked()
                    raise OSError(errno.ETIMEDOUT, "adb shell 命令超时")
                try:
                    ready, _, _ = select.select([proc.stdout], [], [], remaining)
                except (OSError, ValueError):
                    self._reset_locked()
                    raise OSError(errno.EIO, "adb shell 已关闭")
                if not ready:
                    continue
                try:
                    chunk = os.read(proc.stdout.fileno(), 65536)
                except OSError as exc:
                    self._reset_locked()
                    raise OSError(errno.EIO, f"adb shell 读取失败：{exc}") from exc
                if not chunk:
                    self._reset_locked()
                    raise OSError(errno.EIO, "adb shell 意外关闭")
                self._buf.extend(chunk)

    def _reset_locked(self):
        proc = self._proc
        self._proc = None
        self._buf.clear()
        if proc is not None:
            try:
                proc.kill()
            except OSError:
                pass
            try:
                proc.wait(timeout=1)
            except Exception:
                pass


def is_mounted(mountpoint: str) -> bool:
    target = os.path.abspath(mountpoint)
    try:
        with open("/proc/mounts", encoding="utf-8", errors="replace") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 2:
                    mp = parts[1].replace("\\040", " ")
                    if os.path.abspath(mp) == target:
                        return True
    except OSError:
        pass
    return False


def unmount(mountpoint: str, log: Callable[[str], None] = print) -> None:
    if not is_mounted(mountpoint):
        return
    for cmd in (["fusermount3", "-u", mountpoint],
                ["fusermount", "-u", mountpoint]):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if r.returncode == 0 and not is_mounted(mountpoint):
            return
    if is_mounted(mountpoint):
        log(f"警告：无法卸载 {mountpoint}（可手动执行：fusermount3 -u {mountpoint}）")


def _errno_from_message(message: str) -> int:
    msg = message.lower()
    if "no such file" in msg:
        return errno.ENOENT
    if "not a directory" in msg:
        return errno.ENOTDIR
    if "is a directory" in msg:
        return errno.EISDIR
    if "file exists" in msg:
        return errno.EEXIST
    if "directory not empty" in msg:
        return errno.ENOTEMPTY
    if "permission denied" in msg or "operation not permitted" in msg:
        return errno.EACCES
    if "read-only file system" in msg:
        return errno.EROFS
    if "invalid argument" in msg:
        return errno.EINVAL
    if "no space left" in msg:
        return errno.ENOSPC
    return errno.EIO


if fuse is not None:

    class AdbStorageFS(fuse.Fuse):
        def __init__(self, adb, serial, remote_root="/sdcard", **kw):
            self.adb = adb
            self.serial = serial
            self.remote_root = posixpath.normpath(remote_root or "/sdcard")
            self.log = kw.pop("log", print)
            self._cache: dict[str, tuple[float, object]] = {}
            self._cache_lock = threading.RLock()
            self._statvfs_cache: tuple[float, object] | None = None
            self.shell = RemoteShell(
                adb, serial, self.log, serial_resolver=self._current_serial
            )
            # Capture filesystem in a bound class: python-fuse constructs
            # file_class(path, flags, *mode).
            fs = self

            class _BoundFile(_AdbFile):
                def __init__(self, path, flags, *mode):
                    _AdbFile.__init__(self, fs, path, flags, *mode)

            self.file_class = _BoundFile
            fuse.Fuse.__init__(self, **kw)
            self.multithreaded = False

        # -- path/stat helpers -------------------------------------------------

        def _current_serial(self) -> str:
            """Follow the remembered ADB serial when it changes (USB→wireless)."""
            try:
                from .state import load_state
                saved = load_state().get("serial")
                if saved:
                    self.serial = str(saved)
            except Exception:
                pass
            return self.serial

        def _remote(self, path: str) -> str:
            norm = posixpath.normpath("/" + path.lstrip("/"))
            if norm == "/":
                return self.remote_root
            rel = norm.lstrip("/")
            full = posixpath.normpath(posixpath.join(self.remote_root, rel))
            root = self.remote_root.rstrip("/") or "/"
            if full != root and not full.startswith(root + "/"):
                raise OSError(errno.EPERM, "路径超出存储根目录")
            return full

        def _shell(self, script: str, timeout: float = 20.0):
            try:
                rc, raw = self.shell.run(script, timeout=timeout)
            except OSError as exc:
                raise OSError(errno.EIO, f"adb shell 失败：{exc}") from exc
            text = raw.decode("utf-8", "replace").replace("\r\n", "\n")
            return rc, text, ""

        def _fail(self, rc: int, out: str, err: str):
            if rc != 0:
                message = (out + "\n" + err).strip() or f"adb shell 退出码 {rc}"
                raise OSError(_errno_from_message(message), message[:200])

        def _make_stat(self, mode: int, size: int, mtime: int,
                       atime: int, ctime: int):
            return fuse.Stat(
                st_mode=mode,
                st_nlink=2 if stat.S_ISDIR(mode) else 1,
                st_uid=os.getuid(),
                st_gid=os.getgid(),
                st_size=size,
                st_atime=atime,
                st_mtime=mtime,
                st_ctime=ctime,
            )

        def _stat_remote(self, path: str):
            if path == "/":
                now = int(time.time())
                st = self._make_stat(stat.S_IFDIR | 0o755, 0, now, now, now)
                with self._cache_lock:
                    self._cache["/"] = (time.monotonic() + _STAT_TTL, st)
                return st
            remote = self._remote(path)
            q = shlex.quote(remote)
            rc, out, err = self._shell(
                f"stat -c '%f|%s|%Y|%X|%Z' -- {q} 2>/dev/null", timeout=10.0
            )
            text = out.strip()
            if rc != 0 or not text:
                raise OSError(errno.ENOENT, f"没有那个文件或目录：{path}")
            line = text.splitlines()[0]
            parts = line.strip().split("|")
            if len(parts) != 5:
                raise OSError(errno.EIO, f"无法解析 {path} 的 stat 输出：{line!r}")
            mode = int(parts[0], 16)
            st = self._make_stat(mode, int(parts[1]), int(parts[2]),
                                 int(parts[3]), int(parts[4]))
            with self._cache_lock:
                self._cache[path] = (time.monotonic() + _STAT_TTL, st)
            return st

        def _cached_stat(self, path: str, refresh: bool = False):
            if not refresh:
                with self._cache_lock:
                    item = self._cache.get(path)
                if item is not None and item[0] >= time.monotonic():
                    return item[1]
            return self._stat_remote(path)

        def _invalidate(self, *paths: str):
            with self._cache_lock:
                for p in paths:
                    if not p:
                        continue
                    p = posixpath.normpath(p)
                    prefix = p.rstrip("/") + "/"
                    for key in list(self._cache):
                        if key == p or key.startswith(prefix):
                            self._cache.pop(key, None)

        @staticmethod
        def _parent(path: str) -> str:
            return posixpath.dirname(path) or "/"

        # -- FUSE operations ---------------------------------------------------

        def getattr(self, path):
            return self._cached_stat(path)

        def readdir(self, path, offset):
            st = self._cached_stat(path)
            if not stat.S_ISDIR(st.st_mode):
                raise OSError(errno.ENOTDIR, f"不是目录：{path}")
            remote = self._remote(path)
            q = shlex.quote(remote)
            # One stat(1) invocation receives all expanded child paths in a
            # single Android command: no per-file process spawn.
            script = (
                f"d={q}; stat -c '%f|%s|%Y|%X|%Z|%n' -- "
                "\"$d\"/* \"$d\"/.[!.]* \"$d\"/..?* 2>/dev/null"
            )
            # Non-zero rc is normal for an empty directory (unmatched globs
            # passed literally to stat); the directory itself was checked
            # above, so simply ignore it and return . and .. plus any lines.
            _rc, out, _err = self._shell(script, timeout=30.0)

            yield fuse.Direntry(".", type=stat.S_IFDIR)
            yield fuse.Direntry("..", type=stat.S_IFDIR)
            prefix = remote.rstrip("/") + "/"
            now = time.monotonic()
            for line in out.splitlines():
                parts = line.split("|", 5)
                if len(parts) != 6:
                    continue
                fhex, size, mtime, atime, ctime, full = parts
                if full.startswith(prefix):
                    name = full[len(prefix):]
                else:
                    name = posixpath.basename(full)
                if not name or "/" in name or name in (".", ".."):
                    continue
                try:
                    mode = int(fhex, 16)
                    child_st = self._make_stat(
                        mode, int(size), int(mtime), int(atime), int(ctime)
                    )
                except ValueError:
                    continue
                child_path = "/" + name if path == "/" else path.rstrip("/") + "/" + name
                with self._cache_lock:
                    self._cache[child_path] = (now + _STAT_TTL, child_st)
                yield fuse.Direntry(name, type=stat.S_IFMT(mode))

        def readlink(self, path):
            remote = self._remote(path)
            rc, out, err = self._shell(
                f"readlink -- {shlex.quote(remote)} 2>/dev/null", timeout=10.0
            )
            if rc != 0 or not out:
                raise OSError(errno.EINVAL, "不是符号链接")
            return out.rstrip("\n")

        def mkdir(self, path, mode):
            remote = self._remote(path)
            rc, out, err = self._shell(
                f"mkdir -- {shlex.quote(remote)} 2>&1", timeout=15.0
            )
            self._fail(rc, out, err)
            self._invalidate(self._parent(path), path)
            return 0

        def rmdir(self, path):
            remote = self._remote(path)
            rc, out, err = self._shell(
                f"rmdir -- {shlex.quote(remote)} 2>&1", timeout=15.0
            )
            self._fail(rc, out, err)
            self._invalidate(self._parent(path), path)
            return 0

        def unlink(self, path):
            remote = self._remote(path)
            rc, out, err = self._shell(
                f"rm -- {shlex.quote(remote)} 2>&1", timeout=15.0
            )
            self._fail(rc, out, err)
            self._invalidate(self._parent(path), path)
            return 0

        def rename(self, path, path1):
            old = self._remote(path)
            new = self._remote(path1)
            rc, out, err = self._shell(
                f"mv -f -- {shlex.quote(old)} {shlex.quote(new)} 2>&1", timeout=30.0
            )
            self._fail(rc, out, err)
            self._invalidate(self._parent(path), path, self._parent(path1), path1)
            return 0

        def truncate(self, path, size):
            remote = self._remote(path)
            rc, out, err = self._shell(
                f"truncate -s {int(size)} -- {shlex.quote(remote)} 2>&1", timeout=15.0
            )
            self._fail(rc, out, err)
            self._invalidate(path)
            return 0

        def utime(self, path, times):
            try:
                atime, mtime = times
            except (TypeError, ValueError):
                return 0
            remote = self._remote(path)
            q = shlex.quote(remote)
            # Best effort: Android storage often ignores timestamps anyway.
            self._shell(f"touch -a -d @{int(atime)} -- {q} 2>/dev/null", timeout=5.0)
            self._shell(f"touch -m -d @{int(mtime)} -- {q} 2>/dev/null", timeout=5.0)
            self._invalidate(path)
            return 0

        def chmod(self, path, mode):
            return 0  # Android emulated storage does not expose POSIX modes

        def chown(self, path, uid, gid):
            return 0

        def access(self, path, mode):
            try:
                self._cached_stat(path)
            except OSError as exc:
                raise OSError(exc.errno or errno.EACCES, "无访问权限")
            return 0

        def statfs(self, path=None):
            now = time.monotonic()
            if self._statvfs_cache and self._statvfs_cache[0] > now:
                return self._statvfs_cache[1]
            # Defaults: a 64 GiB view; refine with `df -k` when available.
            total_kb = 64 * 1024 * 1024
            free_kb = total_kb
            try:
                rc, out, _ = self._shell(
                    f"df -k -- {shlex.quote(self.remote_root)} 2>/dev/null", timeout=5.0
                )
                if rc == 0:
                    lines = [l for l in out.splitlines() if l.strip()]
                    if len(lines) >= 2:
                        cols = lines[-1].split()
                        # ... kblocks used available ... (varies with -k output)
                        if len(cols) >= 4 and cols[1].isdigit() and cols[3].isdigit():
                            total_kb = int(cols[1])
                            free_kb = int(cols[3])
            except OSError:
                pass
            # df -k reports 1 KiB blocks; FUSE wants blocks of f_frsize.
            total_blocks = total_kb * 1024 // 4096
            free_blocks = free_kb * 1024 // 4096
            sv = fuse.StatVfs(
                f_bsize=4096,
                f_frsize=4096,
                f_blocks=total_blocks,
                f_bfree=free_blocks,
                f_bavail=free_blocks,
                f_files=1_000_000,
                f_ffree=1_000_000,
                f_favail=1_000_000,
                f_flag=0,
                f_namemax=255,
            )
            self._statvfs_cache = (now + 5.0, sv)
            return sv

        # -- helpers for AdbFile ------------------------------------------------

        def _upload_file(self, local_path: str, path: str, remote: str):
            parent = posixpath.dirname(remote) or "/"
            base = posixpath.basename(remote)
            tmp_remote = posixpath.join(
                parent, f".{base}.tabbridge-{os.getpid()}-{secrets.token_hex(4)}.tmp"
            )
            try:
                r = subprocess.run(
                    [self.adb, "-s", self.serial, "push", local_path, tmp_remote],
                    capture_output=True,
                    timeout=900.0,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise OSError(errno.EIO, f"adb push 失败：{exc}") from exc
            if r.returncode != 0:
                message = (r.stderr + r.stdout).decode("utf-8", "replace").strip()
                raise OSError(_errno_from_message(message), message[:200] or "adb push 失败")
            rc, out, err = self._shell(
                f"mv -f -- {shlex.quote(tmp_remote)} {shlex.quote(remote)} 2>&1",
                timeout=60.0,
            )
            if rc != 0:
                self._shell(f"rm -f -- {shlex.quote(tmp_remote)} 2>/dev/null", timeout=5.0)
                self._fail(rc, out, err)
            self._invalidate(path, self._parent(path), remote)
            self.log(f"已上传 {path}（{os.path.getsize(local_path)} 字节）")

        def _download_to(self, remote: str, dest_path: str, timeout: float = 120.0) -> bool:
            with open(dest_path, "wb") as out:
                try:
                    r = subprocess.run(
                        [self.adb, "-s", self.serial, "exec-out",
                         f"cat -- {shlex.quote(remote)}"],
                        stdout=out,
                        stderr=subprocess.DEVNULL,
                        timeout=timeout,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    return False
            return r.returncode == 0

    class _AdbFile:
        """Read streams via cat; writes use a temp file pushed at release."""

        def __init__(self, fs: AdbStorageFS, path: str, flags: int, *mode):
            self.fs = fs
            self.path = path
            self.flags = flags
            self.remote = fs._remote(path)
            self.read_only = (flags & os.O_ACCMODE) == os.O_RDONLY
            self.append = bool(flags & os.O_APPEND)
            self.fd = -1
            self.tmp_path = None
            self._proc = None
            self._pos = 0
            self._dirty = False

            if self.read_only:
                self._open_reader()
            else:
                fd, tmp = tempfile.mkstemp(prefix="tabbridge-upload-")
                os.close(fd)
                self.tmp_path = tmp
                if flags & os.O_TRUNC:
                    open(tmp, "wb").close()
                    self._dirty = True
                elif flags & os.O_CREAT:
                    # New file? If it already exists, preserve its content.
                    if not fs._download_to(self.remote, tmp, timeout=120.0):
                        open(tmp, "wb").close()
                        self._dirty = True
                else:
                    if not fs._download_to(self.remote, tmp, timeout=120.0):
                        raise OSError(errno.ENOENT, f"没有那个文件：{path}")
                self.fd = os.open(tmp, os.O_RDWR)
                if self.append:
                    os.lseek(self.fd, 0, os.SEEK_END)

        def _open_reader(self):
            self._pos = 0
            try:
                self._proc = subprocess.Popen(
                    [self.fs.adb, "-s", self.fs.serial, "exec-out",
                     f"cat -- {shlex.quote(self.remote)}"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    bufsize=0,
                )
            except OSError as exc:
                raise OSError(errno.EIO, f"无法启动 adb exec-out：{exc}") from exc

        def _close_reader(self):
            proc = self._proc
            self._proc = None
            if proc is not None:
                try:
                    if proc.stdout is not None:
                        proc.stdout.close()
                except OSError:
                    pass
                if proc.poll() is None:
                    proc.terminate()
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    try:
                        proc.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        pass

        def read(self, length, offset):
            if self.fd >= 0:
                return os.pread(self.fd, length, offset)
            if self._proc is None:
                self._open_reader()
            if offset != self._pos:
                self._close_reader()
                self._open_reader()
                to_skip = offset
                while to_skip > 0:
                    chunk = self._proc.stdout.read(min(to_skip, 65536))
                    if not chunk:
                        break
                    to_skip -= len(chunk)
                    self._pos += len(chunk)
            assert self._proc is not None and self._proc.stdout is not None
            data = self._proc.stdout.read(length)
            self._pos += len(data)
            return data

        def write(self, buf, offset):
            if self.read_only or self.fd < 0:
                raise OSError(errno.EBADF, "文件未以写入方式打开")
            if self.append:
                offset = os.lseek(self.fd, 0, os.SEEK_END)
            n = os.pwrite(self.fd, buf, offset)
            self._dirty = True
            return n

        def ftruncate(self, length):
            if self.read_only or self.fd < 0:
                raise OSError(errno.EBADF, "文件未以写入方式打开")
            os.ftruncate(self.fd, length)
            self._dirty = True
            return 0

        def flush(self):
            return 0

        def fsync(self, isfsyncfile):
            if self.fd >= 0:
                try:
                    os.fsync(self.fd)
                except OSError:
                    pass
            return 0

        def fgetattr(self):
            if self.fd >= 0:
                st = os.fstat(self.fd)
                return fuse.Stat(
                    st_mode=stat.S_IFREG | (st.st_mode & 0o7777),
                    st_nlink=1,
                    st_uid=os.getuid(),
                    st_gid=os.getgid(),
                    st_size=st.st_size,
                    st_atime=int(st.st_atime),
                    st_mtime=int(st.st_mtime),
                    st_ctime=int(st.st_ctime),
                )
            try:
                return self.fs.getattr(self.path)
            except OSError:
                now = int(time.time())
                return self.fs._make_stat(stat.S_IFREG | 0o644, 0, now, now, now)

        def release(self, flags):
            self._close_reader()
            if self.fd >= 0:
                try:
                    os.close(self.fd)
                except OSError:
                    pass
                self.fd = -1
            tmp = self.tmp_path
            self.tmp_path = None
            try:
                if tmp and self._dirty:
                    try:
                        self.fs._upload_file(tmp, self.path, self.remote)
                    except OSError as exc:
                        self.fs.log(
                            f"警告：上传 {self.path} 失败：{exc}"
                        )
            finally:
                if tmp:
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
            return 0

        def lock(self, cmd, owner, **kw):
            return 0


def run_mount(
    adb: str,
    serial: str,
    mountpoint: str,
    android_path: str = "/sdcard",
    log: Callable[[str], None] = print,
) -> None:
    if fuse is None:
        raise RuntimeError(
            "未安装 python3-fuse（请执行：sudo apt install python3-fuse fuse3）"
        )
    q = shlex.quote(android_path)
    r = subprocess.run([adb, "-s", serial, "shell", f"test -d {q}"],
                       capture_output=True, text=True, timeout=10)
    if r.returncode != 0:
        raise RuntimeError(f"Android 目录不存在：{android_path}")

    mp = os.path.abspath(os.path.expanduser(mountpoint))
    os.makedirs(mp, exist_ok=True)
    if is_mounted(mp):
        healthy = True
        try:
            os.listdir(mp)
        except OSError:
            healthy = False
        if healthy:
            raise RuntimeError(f"已经挂载在 {mp}（卸载：fusermount3 -u {mp}）")
        log(f"检测到 {mp} 是失效的旧挂载，正在卸载后重新挂载…")
        unmount(mp, log)

    fs = AdbStorageFS(
        adb,
        serial,
        android_path,
        version="tabbridge",
        usage="tabbridge: Android shared storage over ADB",
        dash_s_do="setsingle",
        log=log,
    )
    fs.fuse_args.setmod("foreground")
    fs.parse(["-f", mp], errex=1)
    log(f"已挂载 Android 目录 {android_path} 到 {mp}")
    old_term = signal.getsignal(signal.SIGTERM)

    def _term(_sig, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _term)
    try:
        fs.main()
    except KeyboardInterrupt:
        pass
    finally:
        signal.signal(signal.SIGTERM, old_term)
        try:
            fs.shell.close()
        except Exception:
            pass
        unmount(mp, log)
        log(f"已卸载 {mp}")
