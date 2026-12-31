"""Audio forwarding protocol tests (no tablet or sound device required)."""

import socket
import threading
import time
import unittest
from unittest import mock

import array

from tabbridge.audio import AUDIO_CODEC_RAW, AudioForwarder, AudioSink, apply_gain


class RecordingSink:
    def __init__(self):
        self.chunks = []
        self.started = False
        self.closed = False

    def start(self):
        self.started = True

    def write(self, data):
        self.chunks.append(bytes(data))

    def close(self):
        self.closed = True


def packet(data: bytes, pts: int = 0) -> bytes:
    return pts.to_bytes(8, "big") + len(data).to_bytes(4, "big") + data


class AudioForwarderTests(unittest.TestCase):
    def _start(self, during=None):
        a, b = socket.socketpair()
        sink = RecordingSink()
        logs = []
        fwd = AudioForwarder(a, sink, log=logs.append)
        fwd.start()
        if during:
            during(b)
        # Local socketpair round-trip: 0.15s is plenty for the scripted bytes.
        time.sleep(0.15)
        fwd.stop()
        b.close()
        return sink, logs, fwd

    def test_raw_packets_are_forwarded(self):
        payload = bytes(range(256)) * 4

        def send(b):
            b.sendall(AUDIO_CODEC_RAW.to_bytes(4, "big"))
            b.sendall(packet(b"abcd", 100))
            b.sendall(packet(payload, 200))

        sink, logs, fwd = self._start(send)
        self.assertTrue(sink.started)
        self.assertEqual(b"".join(sink.chunks), b"abcd" + payload)
        self.assertEqual(fwd.bytes_forwarded, 4 + len(payload))
        self.assertTrue(any("音频流已开始" in line for line in logs))

    def test_disabled_stream_codec_zero(self):
        def send(b):
            b.sendall((0).to_bytes(4, "big"))

        sink, logs, _ = self._start(send)
        self.assertEqual(sink.chunks, [])
        self.assertTrue(any("不可用" in line for line in logs))

    def test_error_stream_codec_one(self):
        def send(b):
            b.sendall((1).to_bytes(4, "big"))

        sink, logs, _ = self._start(send)
        self.assertEqual(sink.chunks, [])
        self.assertTrue(any("配置错误" in line for line in logs))

    def test_unexpected_codec(self):
        def send(b):
            b.sendall((0x12345678).to_bytes(4, "big"))

        sink, logs, _ = self._start(send)
        self.assertEqual(sink.chunks, [])
        self.assertTrue(any("意外的音频编码" in line for line in logs))

    def test_invalid_packet_size_stops(self):
        def send(b):
            b.sendall(AUDIO_CODEC_RAW.to_bytes(4, "big"))
            b.sendall((0).to_bytes(8, "big") + (0xFFFFFFFF).to_bytes(4, "big"))

        sink, logs, _ = self._start(send)
        self.assertEqual(sink.chunks, [])
        self.assertTrue(any("音频包长度无效" in line for line in logs))

    def test_apply_gain_scales_and_clips(self):
        samples = array.array("h", [1000, -1000, 20000, -20000])
        raw = samples.tobytes()
        doubled = apply_gain(raw, 2.0)
        out = array.array("h")
        out.frombytes(doubled)
        self.assertEqual(list(out), [2000, -2000, 32767, -32768])
        half = apply_gain(raw, 0.5)
        out2 = array.array("h")
        out2.frombytes(half)
        self.assertEqual(list(out2), [500, -500, 10000, -10000])
        self.assertEqual(apply_gain(raw, 1.0), raw)

    def test_forwarder_applies_gain(self):
        def send(b):
            b.sendall(AUDIO_CODEC_RAW.to_bytes(4, "big"))
            b.sendall(packet(array.array("h", [100, -100]).tobytes()))

        a, b = socket.socketpair()
        sink = RecordingSink()
        fwd = AudioForwarder(a, sink, log=lambda _: None, gain=2.0)
        fwd.start()
        send(b)
        time.sleep(0.15)
        fwd.stop()
        b.close()
        out = array.array("h")
        out.frombytes(b"".join(sink.chunks))
        self.assertEqual(list(out), [200, -200])
        self.assertEqual(fwd.bytes_forwarded, 4)

    def test_audio_sink_target_in_command(self):
        with mock.patch("tabbridge.audio.shutil.which",
                        side_effect=lambda n: "/usr/bin/" + n if n == "pw-play" else None):
            sink = AudioSink(latency_ms=40, target="alsa_output.test", log=lambda _: None)
            candidates = list(sink._candidates())
        self.assertEqual(len(candidates), 1)
        name, cmd = candidates[0]
        self.assertIn("--target", cmd)
        self.assertIn("alsa_output.test", cmd)
        self.assertIn("40ms", cmd)

    def test_stop_closes_sink_and_thread(self):
        a, b = socket.socketpair()
        sink = RecordingSink()
        fwd = AudioForwarder(a, sink, log=lambda _: None)
        fwd.start()
        time.sleep(0.05)
        fwd.stop()
        b.close()
        self.assertTrue(sink.closed)
        self.assertFalse(fwd._thread.is_alive())


if __name__ == "__main__":
    unittest.main()
