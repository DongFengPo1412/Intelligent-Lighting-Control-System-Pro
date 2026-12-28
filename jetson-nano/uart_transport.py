"""Jetson Nano Serial UART Transport Layer.
Handles robust bidirectional communication, timeout re-sync, req_id matching,
and binary frame delivery over /dev/ttyTHS1 (or configurable port).
"""
import json
import logging
import time
import threading
from typing import Any, Callable, Dict, Optional, Union, Tuple

from protocol import BIN_FULL_FRAME, MAGIC

ReplyKey = Union[str, Tuple[str, str, int]]

logger = logging.getLogger("JetsonUart")

try:
    import serial
except ImportError:
    serial = None


class JetsonUartTransport:
    """Manages serial connection and bidirectional packet flow with ESP32-S3."""

    def __init__(
        self,
        port: str = "/dev/ttyTHS1",
        baudrate: int = 115200,
        timeout: float = 1.0,
        simulate: bool = False,
    ):
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self.simulate = simulate

        self.ser = None
        self.is_connected = False
        self._lock = threading.RLock()
        self._running = False
        self._reader_thread = None

        self._pending_requests: Dict[ReplyKey, Dict[str, Any]] = {}
        self._request_events: Dict[ReplyKey, threading.Event] = {}
        self._legacy_frame_ack = False
        self._req_counter = 0

        self.on_frame_received: Optional[Callable[[Dict[str, Any]], None]] = None

    def connect(self) -> bool:
        """Opens the serial port."""
        if self.is_connected:
            return True
        if self.simulate:
            logger.info("[UART] Running in SIMULATION mode (no physical serial port).")
            self.is_connected = True
            return True

        if serial is None:
            logger.error("[UART] pyserial is not installed! Run: pip3 install pyserial")
            return False

        try:
            self.ser = serial.Serial(
                port=self.port,
                baudrate=self.baudrate,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=self.timeout,
                write_timeout=self.timeout,
                xonxoff=False,
                rtscts=False,
                dsrdtr=False,
            )
            self.is_connected = True
            self._running = True
            self._reader_thread = threading.Thread(
                target=self._reader_loop, args=(self.ser,), daemon=True, name="JetsonUartReader"
            )
            self._reader_thread.start()
            logger.info(f"[UART] Connected to {self.port} at {self.baudrate} baud.")
            return True
        except Exception as e:
            logger.error(f"[UART] Failed to open {self.port}: {e}")
            self.is_connected = False
            return False

    def close(self):
        """Closes the serial connection."""
        with self._lock:
            self._running = False
            self.is_connected = False
            for ev in self._request_events.values():
                ev.set()
            self._request_events.clear()
            self._pending_requests.clear()
            self._legacy_frame_ack = False
            if self.ser and self.ser.is_open:
                try:
                    self.ser.close()
                except Exception as exc:
                    logger.warning("UART close failed: %s", exc)

    def _next_req_id(self) -> str:
        with self._lock:
            self._req_counter += 1
            return f"j_{int(time.time()*1000)%1000000}_{self._req_counter}"

    def _exchange(self, payload, key, timeout, simulated):
        with self._lock:
            if not self.is_connected or not payload:
                return None
            if self.simulate:
                return dict(status="ok", simulated=True, **simulated)
            if key is not None:
                if key in self._request_events:
                    raise ValueError("Duplicate pending UART request")
                waiter = threading.Event()
                self._request_events[key] = waiter
            try:
                if self.ser.write(payload) != len(payload):
                    raise OSError("Short UART write")
                self.ser.flush()
            except Exception as exc:
                logger.error("UART write failed: %s", exc)
                self.close()
                return None
        if key is None:
            return {"status": "ok"}
        try:
            signaled = waiter.wait(timeout)
        finally:
            with self._lock:
                reply = None
                if self._request_events.get(key) is waiter:
                    self._request_events.pop(key)
                    reply = self._pending_requests.pop(key, None)
        return reply if signaled else None

    def send_line(self, line: str, wait_reply: bool = False, timeout: float = 1.5) -> Optional[Dict[str, Any]]:
        line = line.strip()
        key = None
        if wait_reply:
            try:
                data = json.loads(line)
            except ValueError:
                data = None
            if isinstance(data, dict):
                key = data.get("req_id") or self._next_req_id()
                data["req_id"] = key
                # Keep a 384-byte hex chunk with a UTF-8 session ID within
                # the receiver's 1024-byte line limit after adding req_id.
                if data.get("cmd") == "canvas_chunk":
                    line = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
                else:
                    line = json.dumps(data)
        simulated = {"req_id": key}
        if self.simulate and wait_reply and isinstance(data, dict) and data.get("cmd") == "session":
            simulated.update(session_id=data.get("session_id"), active=data.get("action") != "stop",
                             mode_executed="mode" in data)
        reply = self._exchange((line + "\n").encode("utf-8"), key, timeout, simulated)
        if (wait_reply and isinstance(data, dict) and data.get("cmd") == "session"
                and data.get("action") in ("start", "resume") and reply
                and reply.get("active") is True and reply.get("status") == "ok"
                and reply.get("session_id") == data.get("session_id")):
            # Early v2 firmware tagged writes only. Keep its single-writer path.
            self._legacy_frame_ack = (reply.get("owned_canvas") is True
                                      and reply.get("tagged_ack") is not True)
        return reply

    def send_raw(self, raw_bytes: bytes) -> bool:
        return self._exchange(raw_bytes, None, 0, {}) is not None

    def send_raw_with_ack(
        self, raw_bytes: bytes, expected_frame_seq: int, timeout: float = 1.0
    ) -> Optional[Dict[str, Any]]:
        key = f"bin_{expected_frame_seq}"
        tagged = len(raw_bytes) >= 52 and raw_bytes[:6] == MAGIC + bytes((BIN_FULL_FRAME, 2))
        simulated = {
            "type": "bin_frame", "frame_id": expected_frame_seq,
            "committed": True, "received_bytes": max(0, len(raw_bytes) - (52 if tagged else 16)),
        }
        if tagged and not self._legacy_frame_ack:
            owner = raw_bytes[16:52].hex()
            key = ("bin", owner, expected_frame_seq)
            simulated["frame_owner"] = owner
        return self._exchange(raw_bytes, key, timeout, simulated)

    def _reader_loop(self, port=None):
        port = port or self.ser
        try:
            self._receive(port)
        except Exception as exc:
            if self._running:
                logger.warning("UART RX error: %s", exc)
        finally:
            with self._lock:
                if port is self.ser:
                    self.close()

    def _receive(self, port):
        """Background thread reading lines from ESP32."""
        buffer = bytearray()
        while self._running and port is self.ser and port and port.is_open:
            chunk = port.read(port.in_waiting or 1)
            if port is not self.ser:
                return
            for byte in chunk:
                if byte in (10, 13):
                    if buffer:
                        self._dispatch_line(buffer.decode("utf-8", errors="replace").strip())
                        buffer.clear()
                elif len(buffer) < 4096:
                    buffer.append(byte)
                else:
                    buffer.clear()

    def _dispatch_line(self, line: str):
        logger.debug(f"[UART RX] {line}")
        try:
            parsed = json.loads(line)
            if isinstance(parsed, dict):
                key = parsed.get("req_id")
                if parsed.get("type") == "bin_frame" and "frame_id" in parsed:
                    owner = parsed.get("frame_owner")
                    key = (("bin", owner, parsed["frame_id"]) if owner is not None
                           else f"bin_{parsed['frame_id']}")
                with self._lock:
                    waiter = self._request_events.get(key)
                    if waiter:
                        self._pending_requests[key] = parsed
                        waiter.set()

                if self.on_frame_received:
                    self.on_frame_received(parsed)
        except Exception:
            pass


# Friendly alias for handoff docs and concise scripts
UartTransport = JetsonUartTransport
