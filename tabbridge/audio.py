"""Android audio playback forwarding to the PC speakers.

The scrcpy server is started with:

    audio=true audio_codec=raw audio_source=output
    send_stream_meta=true send_frame_meta=true

Raw avoids any codec library on the PC: Android's AudioRecord captures
48 kHz stereo PCM s16le, and the scrcpy protocol sends:

    4 bytes codec id ("raw" = 0x00726177; 0 = disabled; 1 = error)
    repeated {
        8 bytes PTS/flags
        4 bytes packet size
        <size bytes PCM s16le>
    }

We pipe the PCM directly into the desktop audio server (PipeWire pw-play,
PulseAudio pacat/paplay, ALSA aplay, or ffplay as a last resort).
"""

from __future__ import annotations

import array
import errno
import shutil
import socket
import subprocess
import sys
import threading
import time
from typing import Callable

AUDIO_SAMPLE_RATE = 48000
AUDIO_CHANNELS = 2
AUDIO_CODEC_RAW = 0x00726177  # "raw" in ASCII, scrcpy AudioCodec.RAW
MAX_PACKET_SIZE = 64 * 1024 * 1024  # scrcpy SC_PACKET_MAX_SIZE


def apply_gain(data: bytes, gain: float) -> bytes:
    """Amplify/attenuate s16le PCM, clipping to int16 bounds."""
    if not data or abs(gain - 1.0) < 1e-9:
        return data
    usable = len(data) - (len(data) % 2)
    if usable <= 0:
        return data
    samples = array.array("h")
    samples.frombytes(data[:usable])
    if sys.byteorder != "little":
        samples.byteswap()
    g = float(gain)
    for i in range(len(samples)):
        v = int(samples[i] * g)
        if v > 32767:
            v = 32767
        elif v < -32768:
            v = -32768
        samples[i] = v
    if sys.byteorder != "little":
        samples.byteswap()
    out = samples.tobytes()
    if usable < len(data):
        out += data[usable:]
    return out


class AudioSink:
    """One long-lived player process fed with raw s16le PCM on stdin."""

    def __init__(self, latency_ms: int = 50, log: Callable[[str], None] = print,
                 target: str | None = None):
        self.latency_ms = max(20, int(latency_ms))
        self.log = log
        self.target = (target or "").strip() or None
        self.proc: subprocess.Popen | None = None
        self.name = ""
        self._lock = threading.Lock()

    def _candidates(self):
        ms = self.latency_ms
        target = self.target
        if shutil.which("pw-play"):
            cmd = [
                "pw-play", "--raw",
                "--rate", str(AUDIO_SAMPLE_RATE),
                "--channels", str(AUDIO_CHANNELS),
                "--format", "s16",
                "--latency", f"{ms}ms",
            ]
            if target:
                cmd += ["--target", target]
            yield "pipewire (pw-play)", cmd + ["-"]
        if shutil.which("pacat"):
            cmd = [
                "pacat", "--playback", "--raw",
                f"--rate={AUDIO_SAMPLE_RATE}",
                f"--channels={AUDIO_CHANNELS}",
                "--format=s16le",
                f"--latency-msec={ms}",
            ]
            if target:
                cmd += [f"--device={target}"]
            yield "pulse (pacat)", cmd
        if shutil.which("paplay"):
            cmd = [
                "paplay", "--raw",
                f"--rate={AUDIO_SAMPLE_RATE}",
                f"--channels={AUDIO_CHANNELS}",
                "--format=s16le",
                f"--latency-msec={ms}",
            ]
            if target:
                cmd += [f"--device={target}"]
            yield "pulse (paplay)", cmd
        if shutil.which("aplay"):
            # aplay's --buffer-time unit is microseconds.
            cmd = [
                "aplay", "-q", "-t", "raw", "-f", "S16_LE",
                "-r", str(AUDIO_SAMPLE_RATE), "-c", str(AUDIO_CHANNELS),
                f"--buffer-time={ms * 1000}",
            ]
            if target:
                cmd += ["-D", target]
            yield "alsa (aplay)", cmd + ["-"]
        if shutil.which("ffplay"):
            yield "ffplay", [
                "ffplay", "-nodisp", "-autoexit", "-loglevel", "error",
                "-f", "s16le", "-ar", str(AUDIO_SAMPLE_RATE),
                "-ac", str(AUDIO_CHANNELS), "-i", "pipe:0",
            ]

    def start(self) -> None:
        errors = []
        for name, cmd in self._candidates():
            proc = None
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    bufsize=0,
                )
                time.sleep(0.12)
                if proc.poll() is None and proc.stdin is not None:
                    self.proc = proc
                    self.name = name
                    self.log(f"音频输出：{name} "
                             f"（原始 PCM {AUDIO_SAMPLE_RATE} Hz 立体声 s16le，"
                             f"延迟 {self.latency_ms} ms）")
                    return
                rc = proc.poll()
                errors.append(f"{name}: exited {rc}")
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=0.5)
                except Exception:
                    pass
            except OSError as exc:
                errors.append(f"{name}: {exc}")
                if proc is not None:
                    try:
                        proc.kill()
                    except OSError:
                        pass
        raise RuntimeError("找不到可用的音频输出（" + "; ".join(errors) + "）")

    def write(self, data: bytes) -> None:
        proc = self.proc
        if proc is None or proc.stdin is None:
            raise OSError(errno.EPIPE, "音频输出进程未运行")
        if proc.poll() is not None:
            raise OSError(errno.EPIPE, f"音频输出进程已退出（{proc.returncode}）")
        try:
            proc.stdin.write(data)
            proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise OSError(errno.EPIPE, f"写入音频输出失败：{exc}") from exc

    def close(self) -> None:
        with self._lock:
            proc = self.proc
            self.proc = None
            if proc is None:
                return
            try:
                if proc.stdin is not None:
                    proc.stdin.close()
            except OSError:
                pass
            if proc.poll() is None:
                proc.terminate()
            try:
                proc.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                proc.kill()
                try:
                    proc.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    pass


class AudioForwarder:
    """Reader thread for the scrcpy raw PCM audio socket."""

    def __init__(self, sock: socket.socket, sink: AudioSink,
                 log: Callable[[str], None] = print, gain: float = 1.0):
        self.sock = sock
        self.sink = sink
        self.log = log
        try:
            self.gain = max(0.0, float(gain))
        except (TypeError, ValueError):
            self.gain = 1.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._started_sink = False
        self.bytes_forwarded = 0

    def start(self) -> None:
        self.sink.start()
        self._started_sink = True
        self._thread = threading.Thread(
            target=self._run, name="tabbridge-audio", daemon=True
        )
        self._thread.start()

    def _recv_exact(self, size: int) -> bytes | None:
        buf = bytearray()
        while len(buf) < size:
            if self._stop.is_set():
                return None
            try:
                chunk = self.sock.recv(size - len(buf))
            except socket.timeout:
                continue
            except OSError:
                return None
            if not chunk:
                return None
            buf.extend(chunk)
        return bytes(buf)

    def _run(self) -> None:
        try:
            header = self._recv_exact(4)
            if header is None:
                return
            codec_id = int.from_bytes(header, "big")
            if codec_id == 0:
                self.log("Android 音频捕获不可用或被禁用，继续运行但不转发音频")
                return
            if codec_id == 1:
                self.log("Android 音频捕获配置错误，继续运行但不转发音频")
                return
            if codec_id != AUDIO_CODEC_RAW:
                self.log(f"意外的音频编码 id 0x{codec_id:08x}，继续运行但不转发音频")
                return
            self.log("Android 音频流已开始（原始 PCM 48 kHz 立体声）")
            while not self._stop.is_set():
                pkt_header = self._recv_exact(12)
                if pkt_header is None:
                    break
                size = int.from_bytes(pkt_header[8:12], "big")
                if size <= 0 or size > MAX_PACKET_SIZE:
                    self.log(f"警告：音频包长度无效（{size}），停止音频转发")
                    break
                data = self._recv_exact(size)
                if data is None:
                    break
                if abs(self.gain - 1.0) >= 1e-9:
                    data = apply_gain(data, self.gain)
                try:
                    self.sink.write(data)
                except OSError as exc:
                    self.log(f"警告：音频输出已停止（{exc}），停止音频转发")
                    break
                self.bytes_forwarded += len(data)
        except Exception as exc:
            if not self._stop.is_set():
                self.log(f"警告：音频转发已停止：{exc}")
        finally:
            self.sink.close()

    def stop(self) -> None:
        self._stop.set()
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        # Closing the sink unblocks a driver thread stuck in stdin.write().
        self.sink.close()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=0.5)
        try:
            self.sock.close()
        except OSError:
            pass
