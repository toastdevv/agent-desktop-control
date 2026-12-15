#!/usr/bin/env python3
"""Local FastMCP server for human-like OS-level control over Hyprland (Wayland)."""

from __future__ import annotations

import contextlib
import difflib
import errno
import io
import json
import math
import os
import random
import re
import socket
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Annotated, Any, Callable, Iterator

from fastmcp import FastMCP
from fastmcp.utilities.types import Image as FastMCPImage
from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps, ImageStat
from pydantic import Field

SERVER_VERSION = "2.0.1"
SERVER_FILE = Path(__file__).resolve()
SERVER_STARTED_AT = int(time.time())
SERVER_LOADED_MTIME = SERVER_FILE.stat().st_mtime

DEFAULT_PLUGIN_ID = "toastdevv.agent-desktop-control"


def _default_runtime_dir() -> Path:
    """Resolve the runtime directory for kill-switch and widget state files."""
    override = os.environ.get("AGENT_CONTROL_RUNTIME_DIR", "").strip()
    if override:
        return Path(override)
    base = os.environ.get("XDG_RUNTIME_DIR", "").strip() or "/tmp"
    return Path(base) / "agent-control"


def _default_plugin_id() -> str:
    """Resolve the Omarchy plugin ID used for IPC refreshes."""
    return os.environ.get("AGENT_CONTROL_PLUGIN_ID", "").strip() or DEFAULT_PLUGIN_ID


def _default_capture_dir() -> Path:
    """Resolve the user-configured directory where disk screenshots may be saved."""
    override = os.environ.get("AGENT_CONTROL_CAPTURE_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    cache_base = os.environ.get("XDG_CACHE_HOME", "").strip()
    base_dir = Path(cache_base).expanduser() if cache_base else (Path.home() / ".cache")
    return base_dir / "agent-desktop-control" / "captures"


def _allow_overwrite() -> bool:
    """Return True only when the user explicitly authorized overwriting existing capture files."""
    val = os.environ.get("AGENT_CONTROL_ALLOW_OVERWRITE", "").strip().lower()
    return val in ("1", "true", "yes")


RUNTIME_DIR = _default_runtime_dir()
STOP_FILE = RUNTIME_DIR / "stop"
STATE_FILE = RUNTIME_DIR / "state.json"
PLUGIN_ID = _default_plugin_id()
CAPTURE_DIR = _default_capture_dir()
ABORTED_MSG = "ABORTED_BY_USER"
SESSION_LOCKED_MSG = "SESSION_LOCKED"
SESSION_LOCK_UNVERIFIABLE_MSG = "SESSION_LOCK_UNVERIFIABLE"
_SUSPENDED_MSGS = frozenset((ABORTED_MSG, SESSION_LOCKED_MSG, SESSION_LOCK_UNVERIFIABLE_MSG))
SESSION_LOCK_LOGIND_TTL_SEC = 0.10
_LOGIND_UNLOCKED_CACHE_UNTIL = 0.0


class _SessionSuspendedError(RuntimeError):
    """Internal signal raised when capture is halted mid-operation due to lock/stop."""

    def __init__(self, reason_code: str) -> None:
        super().__init__(reason_code)
        self.reason_code = reason_code


_TERMINAL_CLASS_KEYWORDS = (
    "ghostty",
    "alacritty",
    "kitty",
    "foot",
    "wezterm",
    "konsole",
    "xterm",
    "urxvt",
)

_BUTTON_CODES = {
    "left": "0xC0",
    "right": "0xC1",
    "middle": "0xC2",
}

_BUTTON_DOWN_CODES = {
    "left": "0x40",
    "right": "0x41",
    "middle": "0x42",
}

_BUTTON_UP_CODES = {
    "left": "0x80",
    "right": "0x81",
    "middle": "0x82",
}

_SCROLL_DIRS = {
    "up": (0, 1),
    "down": (0, -1),
    "right": (1, 0),
    "left": (-1, 0),
}

# Verified against /usr/include/linux/input-event-codes.h
_MOD_CODES = {
    "CTRL": 29,
    "CONTROL": 29,
    "LCTRL": 29,
    "LEFTCTRL": 29,
    "RCTRL": 97,
    "RIGHTCTRL": 97,
    "SHIFT": 42,
    "LSHIFT": 42,
    "LEFTSHIFT": 42,
    "RSHIFT": 54,
    "RIGHTSHIFT": 54,
    "ALT": 56,
    "LALT": 56,
    "LEFTALT": 56,
    "RALT": 100,
    "RIGHTALT": 100,
    "ALTGR": 100,
    "SUPER": 125,
    "META": 125,
    "WIN": 125,
    "MOD4": 125,
    "LMETA": 125,
    "LEFTMETA": 125,
    "RMETA": 126,
    "RIGHTMETA": 126,
    "RSUPER": 126,
}

_KEY_CODES = {
    # Letters
    "a": 30,
    "b": 48,
    "c": 46,
    "d": 32,
    "e": 18,
    "f": 33,
    "g": 34,
    "h": 35,
    "i": 23,
    "j": 36,
    "k": 37,
    "l": 38,
    "m": 50,
    "n": 49,
    "o": 24,
    "p": 25,
    "q": 16,
    "r": 19,
    "s": 31,
    "t": 20,
    "u": 22,
    "v": 47,
    "w": 17,
    "x": 45,
    "y": 21,
    "z": 44,
    # Digits
    "1": 2,
    "2": 3,
    "3": 4,
    "4": 5,
    "5": 6,
    "6": 7,
    "7": 8,
    "8": 9,
    "9": 10,
    "0": 11,
    # Navigation & editing
    "esc": 1,
    "escape": 1,
    "backspace": 14,
    "tab": 15,
    "enter": 28,
    "return": 28,
    "space": 57,
    "capslock": 58,
    "caps_lock": 58,
    "home": 102,
    "up": 103,
    "pageup": 104,
    "page_up": 104,
    "prior": 104,
    "left": 105,
    "right": 106,
    "end": 107,
    "down": 108,
    "pagedown": 109,
    "page_down": 109,
    "next": 109,
    "insert": 110,
    "ins": 110,
    "delete": 111,
    "del": 111,
    # Punctuation & keypad
    "minus": 12,
    "-": 12,
    "kp_subtract": 74,
    "kpminus": 74,
    "equal": 13,
    "=": 13,
    "kp_add": 78,
    "kpplus": 78,
    "leftbrace": 26,
    "bracketleft": 26,
    "[": 26,
    "rightbrace": 27,
    "bracketright": 27,
    "]": 27,
    "semicolon": 39,
    ";": 39,
    "apostrophe": 40,
    "'": 40,
    "grave": 41,
    "backtick": 41,
    "`": 41,
    "backslash": 43,
    "\\": 43,
    "comma": 51,
    ",": 51,
    "dot": 52,
    "period": 52,
    ".": 52,
    "slash": 53,
    "/": 53,
    "kp_decimal": 83,
    "kpdot": 83,
    "kp_enter": 96,
    "kpenter": 96,
    # Function keys
    "f1": 59,
    "f2": 60,
    "f3": 61,
    "f4": 62,
    "f5": 63,
    "f6": 64,
    "f7": 65,
    "f8": 66,
    "f9": 67,
    "f10": 68,
    "f11": 87,
    "f12": 88,
}

mcp = FastMCP(
    "hyprland-desktop",
    instructions=(
        "OS-level control for Hyprland (Wayland) on Omarchy Quattro. "
        "Check get_desktop_state().server.stale if schemas look outdated, and use "
        "switch_workspace/focus_window/list_windows for navigation. "
        "Prefer run_actions (with optional restore_workspace=True and mid-macro 'screenshot' steps) "
        "to batch multi-step click/drag/type/key/scroll/wait_for/screenshot sequences into one turn, "
        "paginate_and_capture to step through key- or click-paginated UIs (slide decks, PDF viewers, "
        "carousels, e-readers) in one call, "
        "wait_for to poll locally for text, pixel change, or UI settle instead of fixed sleeps, "
        "scroll_and_capture to inspect tall panes in one call, "
        "read_text for lightweight plain-JSON OCR of counters/headers without vision tokens, "
        "find_text or click_text (with dark-mode auto-inversion, small-crop 2x upscale, "
        "separator-normalized/fuzzy matching, and region/near/below_text/above_text) to locate targets by OCR, "
        "screenshot(region=..., grid=True, preset='lean') or save_path/save_dir with return_image=False/"
        "return_images=False for atomic disk output inside AGENT_CONTROL_CAPTURE_DIR (existing files are "
        "preserved unless AGENT_CONTROL_ALLOW_OVERWRITE=1), "
        "fast=True or cadence='minimal' for exact-coordinate bursts, and stop immediately on "
        "ABORTED_BY_USER, SESSION_LOCKED, or SESSION_LOCK_UNVERIFIABLE."
    ),
)


def is_stopped() -> bool:
    """Return True if the kill-switch lockfile (STOP_FILE) exists."""
    return STOP_FILE.exists()


def _check_hyprland_lock_state() -> tuple[str, str]:
    """Inspect Hyprland monitor solitaryBlockedBy flags for an active ext-session-lock."""
    try:
        raw_monitors = json.loads(_hypr_ipc("j/monitors") or "[]")
    except Exception as exc:
        return "unverifiable", f"hyprland_monitors_query_failed:{type(exc).__name__}"

    if not isinstance(raw_monitors, list) or not raw_monitors:
        return "unverifiable", "hyprland_no_monitors"

    saw_readable_unlocked = False
    saw_workspace_blocked = False
    for mon in raw_monitors:
        if not isinstance(mon, dict) or "solitaryBlockedBy" not in mon:
            continue
        blockers_raw = mon.get("solitaryBlockedBy")
        if blockers_raw is None:
            blockers: list[str] = []
        elif isinstance(blockers_raw, list):
            blockers = [str(b) for b in blockers_raw]
        else:
            continue

        if "LOCK" in blockers:
            return "locked", "compositor_session_lock"
        if "WORKSPACE" not in blockers:
            saw_readable_unlocked = True
        else:
            saw_workspace_blocked = True

    if saw_readable_unlocked:
        return "unlocked", "compositor_unlocked"
    if saw_workspace_blocked:
        return "unverifiable", "compositor_workspace_blocked"
    return "unverifiable", "compositor_lock_field_missing"


def _resolve_logind_session_id() -> str:
    """Resolve the active graphical session ID for loginctl queries."""
    sid = os.environ.get("XDG_SESSION_ID", "").strip()
    if sid:
        return sid
    try:
        proc = subprocess.run(
            ["loginctl", "show-user", str(os.getuid()), "-p", "Display", "--value"],
            capture_output=True,
            text=True,
            check=False,
            timeout=2,
        )
        if proc.returncode == 0:
            disp = proc.stdout.strip()
            if disp:
                return disp
    except Exception:
        pass
    return "auto"


def _check_logind_lock_state() -> tuple[str, str]:
    """Query systemd-logind for session LockedHint, Active, and State."""
    sid = _resolve_logind_session_id()
    try:
        proc = subprocess.run(
            ["loginctl", "show-session", sid, "-p", "LockedHint", "-p", "Active", "-p", "State"],
            capture_output=True,
            text=True,
            check=False,
            timeout=2,
        )
    except Exception as exc:
        return "unverifiable", f"loginctl_exec_failed:{type(exc).__name__}"

    if proc.returncode != 0:
        return "unverifiable", f"loginctl_exit_{proc.returncode}"

    props: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            props[k.strip()] = v.strip().lower()

    locked_hint = props.get("LockedHint")
    active = props.get("Active")
    state = props.get("State")
    if locked_hint is None or active is None or state is None:
        return "unverifiable", "loginctl_missing_properties"

    if locked_hint == "yes":
        return "locked", "logind_locked_hint"
    if active != "yes" or state != "active":
        return "locked", f"logind_session_inactive_{state}"
    if locked_hint != "no":
        return "unverifiable", f"loginctl_unexpected_locked_hint_{locked_hint}"
    return "unlocked", "logind_unlocked"


def get_session_lock_state(fresh: bool = False) -> dict[str, Any]:
    """Verify session lock state fail-closed across Hyprland compositor and logind."""
    global _LOGIND_UNLOCKED_CACHE_UNTIL

    comp_state, comp_reason = _check_hyprland_lock_state()

    now = time.monotonic()
    if fresh or now >= _LOGIND_UNLOCKED_CACHE_UNTIL:
        log_state, log_reason = _check_logind_lock_state()
        if log_state == "unlocked":
            _LOGIND_UNLOCKED_CACHE_UNTIL = now + SESSION_LOCK_LOGIND_TTL_SEC
        else:
            _LOGIND_UNLOCKED_CACHE_UNTIL = 0.0
    else:
        log_state, log_reason = "unlocked", "logind_unlocked_cached"

    if comp_state == "locked" or log_state == "locked":
        overall = "locked"
        reason = comp_reason if comp_state == "locked" else log_reason
    elif comp_state == "unverifiable" or log_state == "unverifiable":
        overall = "unverifiable"
        reason = comp_reason if comp_state == "unverifiable" else log_reason
    else:
        overall = "unlocked"
        reason = "unlocked"

    return {
        "state": overall,
        "locked": overall == "locked",
        "verified": overall != "unverifiable",
        "reason": reason,
        "compositor": {"state": comp_state, "reason": comp_reason},
        "logind": {"state": log_state, "reason": log_reason},
    }


def _check_suspended(fresh: bool = False, allow_manual_stop: bool = False) -> str | None:
    """Return suspension reason string if stopped, locked, or unverifiable; else None."""
    if not allow_manual_stop and is_stopped():
        return ABORTED_MSG
    lock = get_session_lock_state(fresh=fresh)
    if lock["state"] == "locked":
        return SESSION_LOCKED_MSG
    if lock["state"] != "unlocked":
        return SESSION_LOCK_UNVERIFIABLE_MSG
    return None


def _abort_result(allow_manual_stop: bool = False) -> str:
    """Return the active suspension reason string (kill-switch or session-lock)."""
    return _check_suspended(fresh=False, allow_manual_stop=allow_manual_stop) or ABORTED_MSG


def _interruptible_sleep(seconds: float, chunk: float = 0.02) -> bool:
    """Sleep in small increments, aborting immediately on kill-switch or session lock.

    Returns True if suspended (kill-switch or locked/unverifiable session), False if completed.
    """
    if _check_suspended(fresh=False) is not None:
        return True
    if seconds <= 0:
        return False

    deadline = time.monotonic() + seconds
    while True:
        if _check_suspended(fresh=False) is not None:
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(chunk, remaining))
        if _check_suspended(fresh=False) is not None:
            return True


def _desktop_env() -> dict[str, str]:
    """Build environment ensuring YDOTOOL_SOCKET and HYPRLAND_INSTANCE_SIGNATURE."""
    env = os.environ.copy()
    uid = os.getuid()
    runtime_dir = env.get("XDG_RUNTIME_DIR") or f"/run/user/{uid}"

    if not env.get("YDOTOOL_SOCKET"):
        for candidate in (
            Path(runtime_dir) / ".ydotool_socket",
            Path("/tmp/.ydotool_socket"),
        ):
            if candidate.exists():
                env["YDOTOOL_SOCKET"] = str(candidate)
                break

    if not env.get("HYPRLAND_INSTANCE_SIGNATURE"):
        hypr_dir = Path(runtime_dir) / "hypr"
        if hypr_dir.is_dir():
            sockets = sorted(
                hypr_dir.glob("*/.socket.sock"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if sockets:
                env["HYPRLAND_INSTANCE_SIGNATURE"] = sockets[0].parent.name

    return env


def _run_cmd(
    args: list[str],
    binary: bool = False,
    check: bool = True,
    input_data: str | bytes | None = None,
) -> subprocess.CompletedProcess[Any]:
    """Run a desktop subprocess and surface stderr/stdout on failure."""
    if binary and isinstance(input_data, str):
        payload: str | bytes | None = input_data.encode("utf-8")
    elif not binary and isinstance(input_data, bytes):
        payload = input_data.decode("utf-8", errors="replace")
    else:
        payload = input_data

    proc = subprocess.run(
        args,
        env=_desktop_env(),
        input=payload,
        capture_output=True,
        text=not binary,
        check=False,
    )
    if check and proc.returncode != 0:
        stderr = (
            proc.stderr.decode("utf-8", errors="replace")
            if isinstance(proc.stderr, bytes)
            else (proc.stderr or "")
        ).strip()
        stdout = (
            proc.stdout.decode("utf-8", errors="replace")
            if isinstance(proc.stdout, bytes)
            else (proc.stdout or "")
        ).strip()
        details = " | ".join(part for part in (stderr, stdout) if part)
        msg = f"Command {args!r} failed with exit status {proc.returncode}"
        if details:
            msg += f": {details}"
        raise RuntimeError(msg)
    return proc


def _wl_copy(text: str) -> None:
    """Copy UTF-8 text to Wayland clipboard without hanging on wl-copy's forked daemon."""
    proc = subprocess.run(
        ["wl-copy"],
        env=_desktop_env(),
        input=text.encode("utf-8"),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=5,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"wl-copy failed with exit status {proc.returncode}")


def _hypr_socket_path() -> Path | None:
    """Locate the active Hyprland .socket.sock Unix domain socket."""
    env = _desktop_env()
    runtime_dir = env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    sig = env.get("HYPRLAND_INSTANCE_SIGNATURE")
    if sig:
        candidate = Path(runtime_dir) / "hypr" / sig / ".socket.sock"
        if candidate.exists():
            return candidate

    hypr_dir = Path(runtime_dir) / "hypr"
    if hypr_dir.is_dir():
        sockets = sorted(
            hypr_dir.glob("*/.socket.sock"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if sockets:
            return sockets[0]
    return None


def _hypr_ipc(command: str, timeout: float = 2.0) -> str:
    """Send a command directly over Hyprland's .socket.sock, falling back to hyprctl."""
    sock_path = _hypr_socket_path()
    if sock_path is not None:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(str(sock_path))
            sock.sendall(command.encode("utf-8"))
            chunks: list[bytes] = []
            while True:
                data = sock.recv(65536)
                if not data:
                    break
                chunks.append(data)
            return b"".join(chunks).decode("utf-8", errors="replace")

    if command.startswith("j/"):
        return str(_run_cmd(["hyprctl", command[2:], "-j"]).stdout)
    if command.startswith("dispatch "):
        return str(_run_cmd(["hyprctl", "dispatch", command[len("dispatch "):]]).stdout)
    return str(_run_cmd(["hyprctl", *command.split()]).stdout)


def _hypr_dispatch(lua_expr: str) -> str:
    """Execute a Hyprland Lua dispatcher expression via IPC and verify 'ok'."""
    resp = _hypr_ipc(f"dispatch {lua_expr}").strip()
    if resp and resp != "ok":
        raise RuntimeError(f"Hyprland dispatch '{lua_expr}' failed: {resp}")
    return resp


def _wayland_socket_path() -> Path:
    """Locate the active Wayland display Unix domain socket."""
    env = _desktop_env()
    display = (env.get("WAYLAND_DISPLAY") or "").strip()
    if not display:
        raise RuntimeError("WAYLAND_DISPLAY is not set")
    display_path = Path(display)
    if display_path.is_absolute():
        sock_path = display_path
    else:
        runtime_dir = env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
        sock_path = Path(runtime_dir) / display
    if not sock_path.exists():
        raise RuntimeError(f"Wayland socket not found: {sock_path}")
    return sock_path


def _wl_pack_string(value: str) -> bytes:
    """Pack a Wayland wire string (uint32 len including NUL + UTF-8 + NUL + 4-byte padding)."""
    encoded = value.encode("utf-8") + b"\x00"
    pad = (4 - (len(encoded) % 4)) % 4
    return struct.pack("<I", len(encoded)) + encoded + (b"\x00" * pad)


def _wl_unpack_string(payload: bytes, offset: int = 0) -> tuple[str, int]:
    """Unpack a Wayland wire string and return (decoded_text, next_aligned_offset)."""
    (slen,) = struct.unpack_from("<I", payload, offset)
    start = offset + 4
    end = start + max(0, slen - 1) if slen > 0 else start
    text = payload[start:end].decode("utf-8", errors="replace")
    padded = ((slen + 3) // 4) * 4
    return text, start + padded


class _WaylandWireClient:
    """Minimal synchronous Wayland wire client for read-only protocol queries."""

    def __init__(self, socket_path: Path, timeout: float = 5.0) -> None:
        self._socket_path = socket_path
        self._timeout = timeout
        self._sock: socket.socket | None = None
        self._buf = bytearray()
        self._next_id = 2  # object 1 is wl_display

    def __enter__(self) -> _WaylandWireClient:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self._timeout)
        sock.connect(str(self._socket_path))
        self._sock = sock
        return self

    def __exit__(self, *_exc: Any) -> None:
        if self._sock is not None:
            with contextlib.suppress(OSError):
                self._sock.close()
            self._sock = None

    def alloc_id(self) -> int:
        """Allocate the next strictly sequential Wayland client object ID."""
        obj_id = self._next_id
        self._next_id += 1
        return obj_id

    def send(self, obj_id: int, opcode: int, payload: bytes = b"") -> None:
        """Send a single Wayland wire request."""
        if self._sock is None:
            raise RuntimeError("Wayland socket is not connected")
        msg_size = 8 + len(payload)
        header = struct.pack("<II", obj_id, (msg_size << 16) | opcode)
        self._sock.sendall(header + payload)

    def sync(self, handler: Callable[[int, int, bytes], None]) -> None:
        """Send wl_display.sync and dispatch incoming events until callback.done."""
        if self._sock is None:
            raise RuntimeError("Wayland socket is not connected")
        cb_id = self.alloc_id()
        self.send(1, 0, struct.pack("<I", cb_id))

        while True:
            while len(self._buf) >= 8:
                obj_id, size_op = struct.unpack_from("<II", self._buf, 0)
                size = size_op >> 16
                op = size_op & 0xFFFF
                if size < 8:
                    raise RuntimeError(f"Malformed Wayland message header: size={size}")
                if len(self._buf) < size:
                    break
                payload = bytes(self._buf[8:size])
                del self._buf[:size]
                if obj_id == 1 and op == 0:
                    err_obj, code = struct.unpack_from("<II", payload, 0)
                    msg, _ = _wl_unpack_string(payload, 8)
                    raise RuntimeError(
                        f"Wayland protocol error on object {err_obj} (code {code}): {msg}"
                    )
                if obj_id == 1 and op == 1:
                    continue  # wl_display.delete_id
                if obj_id == cb_id and op == 0:
                    return
                handler(obj_id, op, payload)

            chunk = self._sock.recv(8192)
            if not chunk:
                raise RuntimeError("Wayland socket closed unexpectedly during sync")
            self._buf.extend(chunk)


def list_foreign_toplevels() -> list[dict[str, Any]]:
    """Query foreign toplevel identifiers and Hyprland window addresses over Wayland."""
    with _WaylandWireClient(_wayland_socket_path()) as wl:
        reg_id = wl.alloc_id()
        wl.send(1, 1, struct.pack("<I", reg_id))  # wl_display.get_registry
        globals_map: dict[str, tuple[int, int]] = {}

        def _on_global(obj_id: int, op: int, payload: bytes) -> None:
            if obj_id == reg_id and op == 0:
                (global_name,) = struct.unpack_from("<I", payload, 0)
                iface, next_off = _wl_unpack_string(payload, 4)
                (ver,) = struct.unpack_from("<I", payload, next_off)
                globals_map[iface] = (global_name, ver)

        wl.sync(_on_global)

        if "ext_foreign_toplevel_list_v1" not in globals_map:
            raise RuntimeError("Compositor does not advertise ext_foreign_toplevel_list_v1")

        ft_name, ft_ver = globals_map["ext_foreign_toplevel_list_v1"]
        ft_id = wl.alloc_id()
        wl.send(
            reg_id,
            0,
            struct.pack("<I", ft_name)
            + _wl_pack_string("ext_foreign_toplevel_list_v1")
            + struct.pack("<II", min(ft_ver, 1), ft_id),
        )

        tm_id: int | None = None
        if "hyprland_toplevel_mapping_manager_v1" in globals_map:
            tm_name, tm_ver = globals_map["hyprland_toplevel_mapping_manager_v1"]
            tm_id = wl.alloc_id()
            wl.send(
                reg_id,
                0,
                struct.pack("<I", tm_name)
                + _wl_pack_string("hyprland_toplevel_mapping_manager_v1")
                + struct.pack("<II", min(tm_ver, 1), tm_id),
            )

        toplevels: dict[int, dict[str, Any]] = {}

        def _on_toplevel(obj_id: int, op: int, payload: bytes) -> None:
            if obj_id == ft_id and op == 0:
                (tid,) = struct.unpack_from("<I", payload, 0)
                toplevels[tid] = {"identifier": "", "app_id": "", "title": "", "address": None}
            elif obj_id in toplevels:
                if op == 2:
                    text, _ = _wl_unpack_string(payload, 0)
                    toplevels[obj_id]["title"] = text
                elif op == 3:
                    text, _ = _wl_unpack_string(payload, 0)
                    toplevels[obj_id]["app_id"] = text
                elif op == 4:
                    text, _ = _wl_unpack_string(payload, 0)
                    toplevels[obj_id]["identifier"] = text

        wl.sync(_on_toplevel)

        if tm_id is not None and toplevels:
            handles: dict[int, int] = {}
            for tid in toplevels:
                hid = wl.alloc_id()
                handles[hid] = tid
                wl.send(tm_id, 0, struct.pack("<II", hid, tid))  # get_window_for_toplevel

            def _on_mapping(obj_id: int, op: int, payload: bytes) -> None:
                if obj_id in handles and op == 0:
                    tid = handles[obj_id]
                    high, low = struct.unpack_from("<II", payload, 0)
                    toplevels[tid]["address"] = f"0x{(high << 32) | low:x}"

            wl.sync(_on_mapping)

        return [info for info in toplevels.values() if info.get("identifier")]


def _sanitize_state_text(value: Any, max_len: int = 120) -> str:
    """Strip control characters, collapse whitespace, and neutralize markup before writing state."""
    clean = re.sub(r"[\x00-\x1f\x7f]+", " ", str(value or ""))
    clean = re.sub(r"\s+", " ", clean).strip()
    clean = clean.replace("<", "\u2039").replace(">", "\u203a")
    if max_len > 0 and len(clean) > max_len:
        return clean[: max_len - 1] + "\u2026"
    return clean


def _notify_shell() -> None:
    """Best-effort non-blocking refresh of the Omarchy Quattro bar widget."""
    try:
        subprocess.Popen(
            ["omarchy-shell", "-q", PLUGIN_ID, "refresh"],
            env=_desktop_env(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        pass


def _update_state(
    status: str,
    action: str,
    detail: str = "",
    monitor: str = "",
) -> None:
    """Atomically write state JSON for the Omarchy bar widget and notify shell."""
    effective_status = "halted" if is_stopped() else status
    payload = {
        "status": effective_status,
        "action": action,
        "detail": _sanitize_state_text(detail, 120),
        "monitor": _sanitize_state_text(monitor, 32),
        "updated_at": int(time.time()),
    }
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if STATE_FILE.parent == RUNTIME_DIR:
            with contextlib.suppress(OSError):
                os.chmod(STATE_FILE.parent, 0o700)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{STATE_FILE.name}.",
            dir=str(STATE_FILE.parent),
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle)
                handle.write("\n")
            os.replace(tmp_name, STATE_FILE)
        except Exception:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
            raise
    except OSError as exc:
        print(f"Warning: failed to write {STATE_FILE}: {exc}", file=sys.stderr)
    _notify_shell()


@contextlib.contextmanager
def _active_action(action: str, detail: str, monitor: str = "") -> Iterator[None]:
    """Track an active input action and restore armed/halted state on exit."""
    _update_state("active", action, detail, monitor=monitor)
    try:
        yield
    finally:
        if is_stopped():
            _update_state("halted", "halted", "Stopped via kill-switch", monitor=monitor)
        else:
            _update_state("armed", "idle", f"Last: {detail}" if detail else "Ready", monitor=monitor)


def get_monitors() -> list[dict[str, Any]]:
    """Query Hyprland monitors and compute logical dimensions accounting for scale/rotation."""
    raw_monitors = json.loads(_hypr_ipc("j/monitors"))
    if not isinstance(raw_monitors, list) or not raw_monitors:
        raise RuntimeError("hyprctl monitors -j returned no monitors")

    monitors: list[dict[str, Any]] = []
    for raw in raw_monitors:
        phys_w = int(raw.get("width", 0))
        phys_h = int(raw.get("height", 0))
        scale = float(raw.get("scale", 1.0) or 1.0)
        transform = int(raw.get("transform", 0) or 0)
        rotated = transform in (1, 3, 5, 7)
        oriented_w = phys_h if rotated else phys_w
        oriented_h = phys_w if rotated else phys_h
        logical_w = round(oriented_w / scale) if scale > 0 else oriented_w
        logical_h = round(oriented_h / scale) if scale > 0 else oriented_h

        ws = raw.get("activeWorkspace") or {}
        monitors.append(
            {
                "name": str(raw.get("name", "")),
                "id": raw.get("id"),
                "x": int(raw.get("x", 0)),
                "y": int(raw.get("y", 0)),
                "physical_width": phys_w,
                "physical_height": phys_h,
                "logical_width": logical_w,
                "logical_height": logical_h,
                "scale": scale,
                "transform": transform,
                "focused": bool(raw.get("focused", False)),
                "active_workspace": ws.get("name") if isinstance(ws, dict) else ws,
            }
        )
    return monitors


def resolve_capture_target(
    monitors: list[dict[str, Any]],
    monitor: str | None = None,
    region: list[int] | None = None,
) -> dict[str, Any]:
    """Resolve grim command and logical coordinate box for region, focused, named, or all monitors."""
    if region is not None:
        if not isinstance(region, (list, tuple)) or len(region) != 4:
            raise ValueError("region must be a 4-element list [x, y, width, height]")
        rx, ry, rw, rh = (int(v) for v in region)
        if rw <= 0 or rh <= 0:
            raise ValueError("region width and height must be positive integers")
        return {
            "grim_args": ["grim", "-g", f"{rx},{ry} {rw}x{rh}", "-"],
            "monitor": monitor or "region",
            "region": [rx, ry, rw, rh],
            "origin_x": rx,
            "origin_y": ry,
            "logical_width": rw,
            "logical_height": rh,
        }

    if not monitors:
        raise ValueError("No monitors available")

    if monitor == "all":
        min_x = min(m["x"] for m in monitors)
        min_y = min(m["y"] for m in monitors)
        max_x = max(m["x"] + m["logical_width"] for m in monitors)
        max_y = max(m["y"] + m["logical_height"] for m in monitors)
        return {
            "grim_args": ["grim", "-"],
            "monitor": "all",
            "region": None,
            "origin_x": min_x,
            "origin_y": min_y,
            "logical_width": max_x - min_x,
            "logical_height": max_y - min_y,
        }

    target: dict[str, Any] | None = None
    if monitor is None:
        target = next((m for m in monitors if m.get("focused")), monitors[0])
    else:
        target = next((m for m in monitors if m["name"] == monitor), None)
        if target is None:
            available = ", ".join(m["name"] for m in monitors)
            raise ValueError(f"Unknown monitor '{monitor}'. Available monitors: {available}")

    return {
        "grim_args": ["grim", "-o", target["name"], "-"],
        "monitor": target["name"],
        "region": None,
        "origin_x": target["x"],
        "origin_y": target["y"],
        "logical_width": target["logical_width"],
        "logical_height": target["logical_height"],
    }


def monitor_at_point(monitors: list[dict[str, Any]], x: int, y: int) -> str | None:
    """Return the name of the monitor whose logical bounds contain (x, y)."""
    for m in monitors:
        x0, y0 = m["x"], m["y"]
        x1, y1 = x0 + m["logical_width"], y0 + m["logical_height"]
        if x0 <= x < x1 and y0 <= y < y1:
            return str(m["name"])
    return None


def _try_monitor_at_point(x: int, y: int) -> str:
    """Best-effort monitor lookup that never fails an input action."""
    try:
        return monitor_at_point(get_monitors(), x, y) or ""
    except Exception:
        return ""


def _read_cursor_pos() -> tuple[int, int]:
    """Read current global cursor coordinates via Hyprland IPC."""
    raw = _hypr_ipc("j/cursorpos").strip()
    try:
        data = json.loads(raw)
        if isinstance(data, dict) and "x" in data and "y" in data:
            return int(round(float(data["x"]))), int(round(float(data["y"])))
    except json.JSONDecodeError:
        pass

    parts = raw.replace(",", " ").split()
    if len(parts) >= 2:
        return int(round(float(parts[0]))), int(round(float(parts[1])))
    raise RuntimeError(f"Unable to parse Hyprland cursorpos output: {raw!r}")


def _try_get_active_window() -> dict[str, Any]:
    """Best-effort query of Hyprland's active window metadata."""
    try:
        raw = json.loads(_hypr_ipc("j/activewindow") or "{}")
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _is_terminal_window(active_window: dict[str, Any] | None) -> bool:
    """Return True if the active Hyprland window is tagged or classed as a terminal."""
    win = active_window or {}
    for tag in win.get("tags") or []:
        if str(tag).rstrip("*") == "terminal":
            return True
    win_classes = " ".join(
        str(win.get(key) or "").lower() for key in ("class", "initialClass")
    )
    return any(kw in win_classes for kw in _TERMINAL_CLASS_KEYWORDS)


def resolve_cadence(cadence: str | None, fast: bool = False) -> str:
    """Resolve input cadence mode ('human', 'fast', or 'minimal')."""
    if cadence is not None:
        norm = cadence.strip().lower()
        if norm == "instant":
            norm = "minimal"
        if norm not in ("human", "fast", "minimal"):
            raise ValueError("cadence must be 'human', 'fast', or 'minimal' ('instant')")
        return norm
    return "fast" if fast else "human"


def generate_bezier_path(
    start: tuple[int, int],
    end: tuple[int, int],
    fast: bool = False,
    cadence: str | None = None,
) -> list[tuple[int, int, float]]:
    """Generate a cubic Bézier cursor path ('human', 'fast', or 'minimal' 2-step)."""
    mode = resolve_cadence(cadence, fast)
    x0, y0 = start
    x3, y3 = end
    dx = x3 - x0
    dy = y3 - y0
    dist = math.hypot(dx, dy)

    if mode == "minimal":
        if dist < 1.0:
            return [(x3, y3, 0.005)]
        return [
            (round((x0 + x3) / 2), round((y0 + y3) / 2), 0.005),
            (x3, y3, 0.005),
        ]

    if dist < 1.0:
        return [(x3, y3, random.uniform(0.008, 0.015) if mode == "fast" else random.uniform(0.015, 0.030))]

    ux = dx / dist
    uy = dy / dist
    px = -uy
    py = ux

    arc_mag = max(4.0, min(dist * (0.15 if mode == "fast" else 0.25), 110.0 if mode == "fast" else 160.0))
    sign1 = random.choice((-1.0, 1.0))
    sign2 = sign1 if random.random() < 0.7 else -sign1

    t1 = random.uniform(0.25, 0.40)
    t2 = random.uniform(0.60, 0.75)
    off1 = sign1 * random.uniform(0.35, 1.0) * arc_mag
    off2 = sign2 * random.uniform(0.20, 0.85) * arc_mag

    x1 = x0 + dx * t1 + px * off1
    y1 = y0 + dy * t1 + py * off1
    x2 = x0 + dx * t2 + px * off2
    y2 = y0 + dy * t2 + py * off2

    if mode == "fast":
        steps = max(5, min(9, int(dist / 120) + random.randint(4, 6)))
        total_duration = max(0.035, min(0.09, 0.035 + (dist / 16000.0) * random.uniform(0.85, 1.15)))
    else:
        steps = max(12, min(36, int(dist / 30) + random.randint(6, 12)))
        total_duration = max(0.10, min(0.42, 0.10 + (dist / 3200.0) * random.uniform(0.85, 1.15)))
    base_dt = total_duration / steps

    path: list[tuple[int, int, float]] = []
    for i in range(1, steps + 1):
        s = i / steps
        u = 0.5 - 0.5 * math.cos(math.pi * s)
        omt = 1.0 - u
        bx = (
            (omt**3) * x0
            + 3 * (omt**2) * u * x1
            + 3 * omt * (u**2) * x2
            + (u**3) * x3
        )
        by = (
            (omt**3) * y0
            + 3 * (omt**2) * u * y1
            + 3 * omt * (u**2) * y2
            + (u**3) * y3
        )

        if i < steps:
            envelope = math.sin(math.pi * s)
            jx = random.uniform(-1.2, 1.2) * envelope
            jy = random.uniform(-1.2, 1.2) * envelope
            ix = int(round(bx + jx))
            iy = int(round(by + jy))
        else:
            ix, iy = x3, y3

        speed_factor = 1.25 - 0.5 * math.sin(math.pi * s)
        dt = base_dt * speed_factor * random.uniform(0.85, 1.15)
        path.append((ix, iy, dt))

    return path


def plan_scroll_chunks(amount: int, cadence: str = "human") -> list[int]:
    """Split a positive scroll amount into increments ('minimal' uses one deterministic chunk)."""
    if amount <= 0:
        raise ValueError("amount must be a positive integer")
    mode = resolve_cadence(cadence)
    if mode == "minimal":
        return [amount]
    if amount <= 2:
        return [amount]

    chunks: list[int] = []
    remaining = amount
    while remaining > 0:
        if remaining == 1:
            step = 1
        elif remaining == 2:
            step = 2 if chunks else 1
        elif remaining >= 6 and random.random() < 0.25:
            step = 3
        elif random.random() < 0.55:
            step = 1
        else:
            step = 2
        step = min(step, remaining)
        chunks.append(step)
        remaining -= step
    return chunks


def normalize_modifiers(modifiers: str) -> str:
    """Normalize modifier combos like 'CTRL+SHIFT' or 'Super, Alt'."""
    tokens = [
        tok.strip().upper()
        for tok in modifiers.replace("+", " ").replace(",", " ").split()
        if tok.strip()
    ]
    return " ".join(tokens)


def resolve_evdev_key(key: str) -> int | None:
    """Resolve a key name or symbol to a Linux evdev keycode, or None if unknown."""
    raw = key.strip()
    if not raw:
        return None
    lowered = raw.lower()
    if lowered.startswith("key_"):
        lowered = lowered[4:]
    if lowered in _KEY_CODES:
        return _KEY_CODES[lowered]
    uppered = raw.upper()
    if uppered in _MOD_CODES:
        return _MOD_CODES[uppered]
    return None


def resolve_evdev_modifiers(modifiers: str) -> list[int] | None:
    """Resolve a modifier string to evdev keycodes, or None if any modifier is unknown."""
    norm = normalize_modifiers(modifiers)
    if not norm:
        return []
    codes: list[int] = []
    for tok in norm.split():
        code = _MOD_CODES.get(tok)
        if code is None:
            return None
        codes.append(code)
    return codes


def build_ydotool_key_args(key_code: int, mod_codes: list[int]) -> list[str]:
    """Build `ydotool key` arguments pressing modifiers, tapping key, and releasing."""
    args = ["ydotool", "key"]
    args.extend(f"{m}:1" for m in mod_codes)
    args.append(f"{key_code}:1")
    args.append(f"{key_code}:0")
    args.extend(f"{m}:0" for m in reversed(mod_codes))
    return args


def _lua_str(value: str) -> str:
    """Escape and double-quote a Python string as a Lua string literal."""
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
    )
    return f'"{escaped}"'


def draw_coordinate_grid(
    img: Image.Image,
    origin_x: int,
    origin_y: int,
    logical_width: float,
    logical_height: float,
    grid_step: int = 100,
    subgrid: bool = True,
) -> Image.Image:
    """Draw a subtle labeled global-coordinate grid (with unlabeled half-step subgrid) onto an image."""
    step = max(10, int(grid_step))
    w, h = img.size
    if w <= 0 or h <= 0 or logical_width <= 0 or logical_height <= 0:
        return img.copy()

    scale_x = logical_width / w
    scale_y = logical_height / h

    base = img.convert("RGBA")
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    is_compact = w < 160 or h < 160 or step <= 25
    if is_compact:
        font_size = 8 if (min(w, h) < 100 or step <= 25) else 9
        font = ImageFont.load_default(size=font_size)
        pad_x = 1
        pad_y = 1
        pill_color = (0, 0, 0, 145)
    else:
        font = ImageFont.load_default(size=11)
        pad_x = 2
        pad_y = 1
        pill_color = (0, 0, 0, 180)

    line_color = (255, 80, 80, 95)
    sub_line_color = (255, 140, 140, 42)
    text_color = (255, 240, 120, 245)

    first_gx = math.ceil(origin_x / step) * step
    last_gx = int(origin_x + logical_width)
    first_gy = math.ceil(origin_y / step) * step
    last_gy = int(origin_y + logical_height)

    if subgrid and step >= 50:
        sub_step = step / 2.0
        sgx = first_gx - sub_step
        while sgx <= last_gx:
            if sgx >= origin_x:
                ix = round((sgx - origin_x) / scale_x)
                if 0 <= ix < w:
                    draw.line([(ix, 0), (ix, h - 1)], fill=sub_line_color, width=1)
            sgx += step

        sgy = first_gy - sub_step
        while sgy <= last_gy:
            if sgy >= origin_y:
                iy = round((sgy - origin_y) / scale_y)
                if 0 <= iy < h:
                    draw.line([(0, iy), (w - 1, iy)], fill=sub_line_color, width=1)
            sgy += step

    sample_tb = draw.textbbox((0, 0), "8888", font=font)
    sample_th = sample_tb[3] - sample_tb[1]
    top_reserved = (sample_th + pad_y * 2 + 3) if is_compact else 18

    # Estimate left Y-label column width in compact mode to avoid corner label collisions
    max_y_tw = 0
    if is_compact:
        for gy in range(first_gy, last_gy + 1, step):
            iy = round((gy - origin_y) / scale_y)
            if 0 <= iy < h and iy >= top_reserved:
                ytb = draw.textbbox((0, 0), str(gy), font=font)
                max_y_tw = max(max_y_tw, ytb[2] - ytb[0])
    min_compact_lx = (2 + max_y_tw + pad_x * 2 + 3) if (is_compact and max_y_tw > 0) else 2

    last_x_label_right = -1
    for gx in range(first_gx, last_gx + 1, step):
        ix = round((gx - origin_x) / scale_x)
        if 0 <= ix < w:
            draw.line([(ix, 0), (ix, h - 1)], fill=line_color, width=1)
            label = str(gx)
            tb = draw.textbbox((0, 0), label, font=font)
            tw, th = tb[2] - tb[0], tb[3] - tb[1]
            if is_compact:
                lx = min(max(2, ix + 1), max(2, w - tw - pad_x * 2 - 2))
                if lx < min_compact_lx and ix < min_compact_lx:
                    continue
                if last_x_label_right >= 0 and lx <= last_x_label_right + 2:
                    continue
                box_right = lx + tw + pad_x * 2
                draw.rectangle([lx - pad_x, 1, box_right, 1 + th + pad_y * 2], fill=pill_color)
                draw.text((lx, 1 + pad_y), label, fill=text_color, font=font)
                last_x_label_right = box_right
            else:
                lx = min(max(2, ix + 2), max(2, w - tw - 6))
                draw.rectangle([lx - 1, 2, lx + tw + 3, 2 + th + 3], fill=pill_color)
                draw.text((lx + 1, 3), label, fill=text_color, font=font)

    last_y_label_bottom = -1
    for gy in range(first_gy, last_gy + 1, step):
        iy = round((gy - origin_y) / scale_y)
        if 0 <= iy < h:
            draw.line([(0, iy), (w - 1, iy)], fill=line_color, width=1)
            if iy < top_reserved:
                continue
            label = str(gy)
            tb = draw.textbbox((0, 0), label, font=font)
            tw, th = tb[2] - tb[0], tb[3] - tb[1]
            if is_compact:
                ly = min(max(top_reserved, iy + 1), max(top_reserved, h - th - pad_y * 2 - 2))
                if last_y_label_bottom >= 0 and ly <= last_y_label_bottom + 2:
                    continue
                box_bottom = ly + th + pad_y * 2
                draw.rectangle([1, ly - pad_y, 1 + tw + pad_x * 2, box_bottom], fill=pill_color)
                draw.text((1 + pad_x, ly), label, fill=text_color, font=font)
                last_y_label_bottom = box_bottom
            else:
                ly = min(max(18, iy + 2), max(18, h - th - 5))
                draw.rectangle([2, ly - 1, 2 + tw + 4, ly + th + 3], fill=pill_color)
                draw.text((4, ly), label, fill=text_color, font=font)

    return Image.alpha_composite(base, overlay).convert("RGB")


_OCR_PREPROCESS_MODES = ("auto", "none", "invert", "upscale", "invert+upscale")
_OCR_CONFUSABLES_TABLE = str.maketrans({"I": "l", "1": "l", "|": "l", "0": "o", "O": "o"})


def _normalize_ocr_separators(text: str) -> str:
    """Normalize underscores, hyphens, dots, and whitespace to single spaces."""
    return re.sub(r"[_.\-\s]+", " ", text).strip()


def _fold_ocr_confusables(text: str) -> str:
    """Fold common OCR character confusions (I/1/| -> l, 0/O -> o) and lowercase."""
    return text.translate(_OCR_CONFUSABLES_TABLE).lower()


def _preprocess_image_for_ocr(
    pil_img: Image.Image,
    preprocess: str = "auto",
    allow_upscale: bool = True,
) -> tuple[Image.Image, float, str]:
    """Apply dark-mode inversion and/or 2x Lanczos upscaling for OCR accuracy.

    Returns (processed_image, upscale_factor, preprocess_used_label).
    """
    mode = preprocess.strip().lower()
    if mode not in _OCR_PREPROCESS_MODES:
        raise ValueError(
            "preprocess must be 'auto', 'none', 'invert', 'upscale', or 'invert+upscale'"
        )

    mean_luma = float(ImageStat.Stat(pil_img.convert("L")).mean[0])
    if mode == "none":
        do_invert, do_upscale = False, False
    elif mode == "invert":
        do_invert, do_upscale = True, False
    elif mode == "upscale":
        do_invert, do_upscale = False, True
    elif mode == "invert+upscale":
        do_invert, do_upscale = True, True
    else:  # auto
        do_invert = mean_luma < 115.0
        do_upscale = allow_upscale and (pil_img.width < 500 or pil_img.height < 200)

    work = ImageOps.invert(pil_img.convert("RGB")) if do_invert else pil_img
    if do_upscale:
        work = work.resize((max(1, work.width * 2), max(1, work.height * 2)), Image.Resampling.LANCZOS)
        upscale_factor = 2.0
    else:
        upscale_factor = 1.0

    if do_invert and do_upscale:
        label = "invert+upscale2x"
    elif do_invert:
        label = "invert"
    elif do_upscale:
        label = "upscale2x"
    else:
        label = "none"

    return work, upscale_factor, label


def _parse_tsv_grouped_lines(
    tsv_text: str,
    min_confidence: float = 30.0,
) -> list[list[dict[str, Any]]]:
    """Parse tesseract TSV output into sorted word lists grouped by text line."""
    lines_raw = [ln for ln in tsv_text.splitlines() if ln.strip()]
    if len(lines_raw) < 2:
        return []

    header = lines_raw[0].split("\t")
    col_idx = {name: i for i, name in enumerate(header)}
    required = (
        "level", "page_num", "block_num", "par_num", "line_num",
        "word_num", "left", "top", "width", "height", "conf", "text",
    )
    if not all(k in col_idx for k in required):
        return []

    grouped: dict[tuple[str, str, str, str], list[dict[str, Any]]] = {}
    for row in lines_raw[1:]:
        cols = row.split("\t")
        if len(cols) < len(header):
            continue
        if cols[col_idx["level"]] != "5":
            continue
        word_text = cols[col_idx["text"]].strip()
        if not word_text:
            continue
        try:
            conf = float(cols[col_idx["conf"]])
            left = int(cols[col_idx["left"]])
            top = int(cols[col_idx["top"]])
            width = int(cols[col_idx["width"]])
            height = int(cols[col_idx["height"]])
            word_num = int(cols[col_idx["word_num"]])
        except ValueError:
            continue
        if conf < min_confidence or width <= 0 or height <= 0:
            continue

        line_key = (
            cols[col_idx["page_num"]],
            cols[col_idx["block_num"]],
            cols[col_idx["par_num"]],
            cols[col_idx["line_num"]],
        )
        grouped.setdefault(line_key, []).append(
            {
                "word_num": word_num,
                "text": word_text,
                "left": left,
                "top": top,
                "right": left + width,
                "bottom": top + height,
                "conf": conf,
            }
        )

    lines: list[list[dict[str, Any]]] = []
    for words in grouped.values():
        words.sort(key=lambda w: w["word_num"])
        if words:
            lines.append(words)
    return lines


def parse_tesseract_tsv_lines(
    tsv_text: str,
    origin_x: int,
    origin_y: int,
    scale_x: float,
    scale_y: float,
    min_confidence: float = 30.0,
) -> list[dict[str, Any]]:
    """Parse tesseract TSV output into ordered text lines with global coordinates."""
    grouped_lines = _parse_tsv_grouped_lines(tsv_text, min_confidence=min_confidence)
    lines: list[dict[str, Any]] = []
    for words in grouped_lines:
        phrase = " ".join(w["text"] for w in words)
        raw_l = min(w["left"] for w in words)
        raw_t = min(w["top"] for w in words)
        raw_r = max(w["right"] for w in words)
        raw_b = max(w["bottom"] for w in words)
        avg_conf = sum(w["conf"] for w in words) / len(words)

        gx = round(origin_x + raw_l * scale_x)
        gy = round(origin_y + raw_t * scale_y)
        gw = max(1, round((raw_r - raw_l) * scale_x))
        gh = max(1, round((raw_b - raw_t) * scale_y))
        lines.append(
            {
                "text": phrase,
                "x": round(gx + gw / 2),
                "y": round(gy + gh / 2),
                "bbox": [gx, gy, gw, gh],
                "confidence": round(avg_conf, 1),
            }
        )

    lines.sort(key=lambda ln: (ln["bbox"][1], ln["bbox"][0]))
    return lines


def _build_match_record(
    window: list[dict[str, Any]],
    origin_x: int,
    origin_y: int,
    scale_x: float,
    scale_y: float,
    similarity: float | None = None,
) -> dict[str, Any]:
    """Construct a global-coordinate OCR match dictionary from a span of TSV words."""
    phrase = " ".join(w["text"] for w in window)
    raw_l = min(w["left"] for w in window)
    raw_t = min(w["top"] for w in window)
    raw_r = max(w["right"] for w in window)
    raw_b = max(w["bottom"] for w in window)
    avg_conf = sum(w["conf"] for w in window) / len(window)

    gx = round(origin_x + raw_l * scale_x)
    gy = round(origin_y + raw_t * scale_y)
    gw = max(1, round((raw_r - raw_l) * scale_x))
    gh = max(1, round((raw_b - raw_t) * scale_y))
    rec: dict[str, Any] = {
        "text": phrase,
        "x": round(gx + gw / 2),
        "y": round(gy + gh / 2),
        "bbox": [gx, gy, gw, gh],
        "target_size": min(gw, gh),
        "confidence": round(avg_conf, 1),
    }
    if similarity is not None:
        rec["similarity"] = round(similarity, 3)
    return rec


def parse_tesseract_tsv(
    tsv_text: str,
    query: str,
    origin_x: int,
    origin_y: int,
    scale_x: float,
    scale_y: float,
    case_sensitive: bool = False,
    match_mode: str = "contains",
    min_confidence: float = 30.0,
    normalize_separators: bool = True,
    fuzzy_threshold: float = 0.80,
) -> list[dict[str, Any]]:
    """Parse tesseract TSV output and return matching global coordinates."""
    clean_query = " ".join(query.strip().split())
    if not clean_query:
        raise ValueError("query must not be empty")
    mode = match_mode.strip().lower()
    if mode not in ("contains", "exact", "fuzzy"):
        raise ValueError("match_mode must be 'contains', 'exact', or 'fuzzy'")

    grouped_lines = _parse_tsv_grouped_lines(tsv_text, min_confidence=min_confidence)
    if not grouped_lines:
        return []

    matches: list[dict[str, Any]] = []
    if mode in ("contains", "exact"):
        q_cmp = clean_query if case_sensitive else clean_query.lower()
        q_tokens = clean_query.split()
        n_tok = len(q_tokens)

        for words in grouped_lines:
            if len(words) < n_tok:
                continue
            for idx in range(len(words) - n_tok + 1):
                window = words[idx : idx + n_tok]
                phrase = " ".join(w["text"] for w in window)
                p_cmp = phrase if case_sensitive else phrase.lower()
                matched = (p_cmp == q_cmp) if mode == "exact" else (q_cmp in p_cmp)
                if matched:
                    matches.append(
                        _build_match_record(window, origin_x, origin_y, scale_x, scale_y)
                    )

        if not matches and normalize_separators:
            q_norm = _normalize_ocr_separators(clean_query)
            if q_norm:
                q_norm_cmp = q_norm if case_sensitive else q_norm.lower()
                for words in grouped_lines:
                    norm_parts: list[str] = []
                    word_ranges: list[tuple[int, int, int]] = []
                    cursor = 0
                    for w_idx, w in enumerate(words):
                        wn = _normalize_ocr_separators(w["text"])
                        if not wn:
                            continue
                        if norm_parts:
                            cursor += 1  # single separator space
                        start = cursor
                        end = start + len(wn)
                        norm_parts.append(wn)
                        word_ranges.append((start, end, w_idx))
                        cursor = end
                    if not norm_parts:
                        continue
                    line_norm = " ".join(norm_parts)
                    line_cmp = line_norm if case_sensitive else line_norm.lower()
                    if mode == "exact":
                        if line_cmp == q_norm_cmp:
                            matches.append(
                                _build_match_record(words, origin_x, origin_y, scale_x, scale_y)
                            )
                        continue
                    search_pos = 0
                    while True:
                        hit_start = line_cmp.find(q_norm_cmp, search_pos)
                        if hit_start < 0:
                            break
                        hit_end = hit_start + len(q_norm_cmp)
                        span_indices = [
                            w_idx
                            for s, e, w_idx in word_ranges
                            if e > hit_start and s < hit_end
                        ]
                        if span_indices:
                            window = words[span_indices[0] : span_indices[-1] + 1]
                            matches.append(
                                _build_match_record(window, origin_x, origin_y, scale_x, scale_y)
                            )
                        search_pos = max(hit_start + 1, hit_end)

        matches.sort(key=lambda m: (m["y"], m["x"]))
        return matches

    # match_mode == "fuzzy"
    q_base = _normalize_ocr_separators(clean_query) if normalize_separators else clean_query
    if not q_base:
        q_base = clean_query
    q_cmp = q_base if case_sensitive else q_base.lower()
    q_conf = _fold_ocr_confusables(q_base) if not case_sensitive else q_base
    k_tok = max(1, len(q_base.split()))
    eff_threshold = max(float(fuzzy_threshold), 0.85) if len(q_cmp) <= 3 else float(fuzzy_threshold)

    for words in grouped_lines:
        n_words = len(words)
        lengths = set(range(max(1, k_tok - 2), min(n_words, k_tok + 2) + 1))
        if k_tok > 1:
            lengths.add(1)
        candidates: list[tuple[float, int, int]] = []
        for start in range(n_words):
            for span_len in sorted(lengths):
                end = start + span_len
                if end > n_words:
                    continue
                window = words[start:end]
                raw_phrase = " ".join(w["text"] for w in window)
                cand_base = (
                    _normalize_ocr_separators(raw_phrase)
                    if normalize_separators
                    else " ".join(raw_phrase.split())
                )
                if not cand_base:
                    continue
                cand_cmp = cand_base if case_sensitive else cand_base.lower()
                raw_ratio = difflib.SequenceMatcher(None, q_cmp, cand_cmp).ratio()
                if not case_sensitive:
                    cand_conf = _fold_ocr_confusables(cand_base)
                    conf_ratio = difflib.SequenceMatcher(None, q_conf, cand_conf).ratio() * 0.98
                    score = max(raw_ratio, conf_ratio)
                else:
                    score = raw_ratio
                if score >= eff_threshold:
                    candidates.append((score, start, end))

        candidates.sort(key=lambda item: (-item[0], item[2] - item[1], item[1]))
        used_indices: set[int] = set()
        for score, start, end in candidates:
            span_set = set(range(start, end))
            if used_indices & span_set:
                continue
            used_indices.update(span_set)
            matches.append(
                _build_match_record(
                    words[start:end],
                    origin_x,
                    origin_y,
                    scale_x,
                    scale_y,
                    similarity=score,
                )
            )

    matches.sort(key=lambda m: (-m.get("similarity", 0.0), m["y"], m["x"]))
    return matches


def _match_window_selector(
    windows: list[dict[str, Any]],
    window: str,
    workspace: str | None = None,
) -> dict[str, Any]:
    """Match a window selector (address, class, or title) within optional workspace filter."""
    clean = window.strip()
    if not clean:
        raise ValueError("window must not be empty")

    pool = windows
    if workspace is not None:
        pool = [w for w in pool if str(w.get("workspace") or "") == workspace]
        if not pool:
            raise ValueError(f"No windows found on workspace {workspace!r} matching {window!r}")

    norm_addr = clean.removeprefix("address:").lower()
    for w in pool:
        if w["address"].removeprefix("address:").lower() == norm_addr:
            return w

    lowered = clean.lower()
    for field in ("class", "initialClass", "title", "initialTitle"):
        for w in pool:
            if str(w.get(field) or "").lower() == lowered:
                return w

    for w in pool:
        if any(
            lowered in str(w.get(field) or "").lower()
            for field in ("class", "initialClass", "title", "initialTitle")
        ):
            return w

    available = ", ".join(
        f"{w['address']}:{w['class']}:{w['title'][:25]!r}" for w in pool[:8]
    )
    raise ValueError(f"No window matching {window!r}. Available windows: {available or 'none'}")


def _match_toplevel_identifier(
    win: dict[str, Any],
    toplevels: list[dict[str, Any]],
) -> str | None:
    """Resolve a Hyprland window record to an ext_foreign_toplevel_list identifier."""
    norm_addr = str(win.get("address") or "").removeprefix("address:").lower()
    if norm_addr:
        for tl in toplevels:
            tl_addr = str(tl.get("address") or "").removeprefix("address:").lower()
            if tl_addr and tl_addr == norm_addr and tl.get("identifier"):
                return str(tl["identifier"])

    classes = {
        str(win.get("class") or "").lower(),
        str(win.get("initialClass") or "").lower(),
    } - {""}
    title = str(win.get("title") or "")
    for tl in toplevels:
        if (
            tl.get("identifier")
            and str(tl.get("app_id") or "").lower() in classes
            and str(tl.get("title") or "") == title
        ):
            return str(tl["identifier"])

    if title:
        title_matches = [
            str(tl["identifier"])
            for tl in toplevels
            if tl.get("identifier") and str(tl.get("title") or "") == title
        ]
        if len(title_matches) == 1:
            return title_matches[0]
    return None


def _crop_image_to_global_region(
    img: Image.Image,
    origin_x: int,
    origin_y: int,
    logical_width: float,
    logical_height: float,
    region: list[int],
) -> tuple[Image.Image, int, int, int, int]:
    """Crop an image representing global logical bounds to an intersecting region."""
    if not isinstance(region, (list, tuple)) or len(region) != 4:
        raise ValueError("region must be a 4-element list [x, y, width, height]")
    rx, ry, rw, rh = (int(v) for v in region)
    if rw <= 0 or rh <= 0:
        raise ValueError("region width and height must be positive integers")

    ix0 = max(origin_x, rx)
    iy0 = max(origin_y, ry)
    ix1 = min(origin_x + logical_width, rx + rw)
    iy1 = min(origin_y + logical_height, ry + rh)
    if ix1 <= ix0 or iy1 <= iy0:
        raise ValueError(
            f"region {region} does not overlap captured bounds "
            f"[{origin_x}, {origin_y}, {logical_width}, {logical_height}]"
        )

    raw_w, raw_h = img.size
    px_per_logical_x = raw_w / logical_width
    px_per_logical_y = raw_h / logical_height
    left = max(0, min(raw_w - 1, round((ix0 - origin_x) * px_per_logical_x)))
    top = max(0, min(raw_h - 1, round((iy0 - origin_y) * px_per_logical_y)))
    right = max(left + 1, min(raw_w, round((ix1 - origin_x) * px_per_logical_x)))
    bottom = max(top + 1, min(raw_h, round((iy1 - origin_y) * px_per_logical_y)))

    cropped = img.crop((left, top, right, bottom))
    return cropped, int(round(ix0)), int(round(iy0)), int(round(ix1 - ix0)), int(round(iy1 - iy0))


def _capture_toplevel_image(ident: str) -> tuple[Image.Image, bytes]:
    """Capture a single foreign toplevel via `grim -T <ident> -`."""
    proc = _run_cmd(["grim", "-T", ident, "-"], binary=True)
    raw_png: bytes = proc.stdout
    if not raw_png:
        raise RuntimeError(f"grim -T {ident!r} returned empty output")
    with Image.open(io.BytesIO(raw_png)) as im:
        return im.copy(), raw_png


def _capture_raw_image(
    monitors: list[dict[str, Any]],
    monitor: str | None = None,
    region: list[int] | None = None,
    window: str | None = None,
    workspace: str | None = None,
    allow_manual_stop: bool = True,
) -> tuple[Image.Image, bytes | None, dict[str, Any]]:
    """Capture raw PIL image + metadata for monitor/region, window, or (in)active workspace."""
    clean_window = window.strip() if window is not None else None
    if window is not None and not clean_window:
        raise ValueError("window must not be empty")

    clean_workspace = str(workspace).strip() if workspace is not None else None
    if workspace is not None and not clean_workspace:
        raise ValueError("workspace must not be empty")

    if monitor is not None and (clean_window is not None or clean_workspace is not None):
        raise ValueError("monitor cannot be combined with window or workspace.")

    if region is not None:
        if not isinstance(region, (list, tuple)) or len(region) != 4:
            raise ValueError("region must be a 4-element list [x, y, width, height]")
        if int(region[2]) <= 0 or int(region[3]) <= 0:
            raise ValueError("region width and height must be positive integers")

    # Mode 1: standard monitor / all / global region capture
    if clean_window is None and clean_workspace is None:
        target = resolve_capture_target(monitors, monitor, region)
        lock_block = _check_suspended(fresh=False, allow_manual_stop=allow_manual_stop)
        if lock_block is not None:
            raise _SessionSuspendedError(lock_block)
        proc = _run_cmd(target["grim_args"], binary=True)
        raw_png: bytes = proc.stdout
        with Image.open(io.BytesIO(raw_png)) as img:
            pil_img = img.copy()
        target["capture_mode"] = "region" if region is not None else "monitor"
        return pil_img, raw_png, target

    # Mode 2: specific window capture via grim -T (works on inactive workspaces too)
    if clean_window is not None:
        windows = _list_normalized_windows()
        win = _match_window_selector(windows, clean_window, workspace=clean_workspace)
        toplevels = list_foreign_toplevels()
        ident = _match_toplevel_identifier(win, toplevels)
        if not ident:
            raise RuntimeError(
                f"Could not resolve foreign-toplevel capture handle for window {win['address']} "
                f"({win['class']!r} / {win['title']!r}). If it was spawned silently on an "
                f"unvisited workspace, visit that workspace once first."
            )

        lock_block = _check_suspended(fresh=False, allow_manual_stop=allow_manual_stop)
        if lock_block is not None:
            raise _SessionSuspendedError(lock_block)
        pil_img, raw_png = _capture_toplevel_image(ident)
        raw_or_none: bytes | None = raw_png
        at = win.get("at")
        size = win.get("size")
        origin_x = int(at[0]) if isinstance(at, (list, tuple)) and len(at) == 2 else 0
        origin_y = int(at[1]) if isinstance(at, (list, tuple)) and len(at) == 2 else 0
        logical_width = (
            int(size[0])
            if isinstance(size, (list, tuple)) and len(size) == 2 and int(size[0]) > 0
            else pil_img.width
        )
        logical_height = (
            int(size[1])
            if isinstance(size, (list, tuple)) and len(size) == 2 and int(size[1]) > 0
            else pil_img.height
        )
        ws_mon = next((m for m in monitors if m.get("id") == win.get("monitor")), None)
        workspace_active = bool(
            ws_mon is not None
            and str(ws_mon.get("active_workspace") or "") == str(win.get("workspace") or "")
        )
        effective_region: list[int] | None = None
        if region is not None:
            pil_img, origin_x, origin_y, logical_width, logical_height = (
                _crop_image_to_global_region(
                    pil_img, origin_x, origin_y, logical_width, logical_height, region
                )
            )
            effective_region = [origin_x, origin_y, logical_width, logical_height]
            raw_or_none = None

        return (
            pil_img,
            raw_or_none,
            {
                "capture_mode": "window",
                "monitor": ws_mon["name"] if ws_mon else None,
                "region": effective_region,
                "origin_x": origin_x,
                "origin_y": origin_y,
                "logical_width": logical_width,
                "logical_height": logical_height,
                "workspace": win.get("workspace"),
                "workspace_active": workspace_active,
                "window": win,
                "toplevel_identifier": ident,
            },
        )

    # Mode 3: workspace capture (active fast-path or inactive grim -T capture)
    assert clean_workspace is not None
    active_mon = next(
        (m for m in monitors if str(m.get("active_workspace") or "") == clean_workspace),
        None,
    )
    if active_mon is not None:
        target = resolve_capture_target(monitors, monitor=active_mon["name"], region=region)
        lock_block = _check_suspended(fresh=False, allow_manual_stop=allow_manual_stop)
        if lock_block is not None:
            raise _SessionSuspendedError(lock_block)
        proc = _run_cmd(target["grim_args"], binary=True)
        raw_png = proc.stdout
        with Image.open(io.BytesIO(raw_png)) as img:
            pil_img = img.copy()
        target["capture_mode"] = "workspace_active"
        target["monitor"] = active_mon["name"]
        target["workspace"] = clean_workspace
        target["workspace_active"] = True
        return pil_img, raw_png, target

    windows = _list_normalized_windows()
    ws_windows = [w for w in windows if str(w.get("workspace") or "") == clean_workspace]
    if not ws_windows:
        available_ws = sorted({str(w.get("workspace")) for w in windows if w.get("workspace") is not None})
        raise ValueError(
            f"No windows found on inactive workspace {clean_workspace!r}. "
            f"Workspaces with open windows: {', '.join(available_ws) or 'none'}"
        )

    toplevels = list_foreign_toplevels()
    if len(ws_windows) == 1:
        win = ws_windows[0]
        ident = _match_toplevel_identifier(win, toplevels)
        if not ident:
            raise RuntimeError(
                f"Could not resolve foreign-toplevel capture handle for window {win['address']} "
                f"on inactive workspace {clean_workspace!r}. If spawned silently, visit that "
                f"workspace once first."
            )
        lock_block = _check_suspended(fresh=False, allow_manual_stop=allow_manual_stop)
        if lock_block is not None:
            raise _SessionSuspendedError(lock_block)
        pil_img, raw_png = _capture_toplevel_image(ident)
        raw_or_none = raw_png
        at = win.get("at")
        size = win.get("size")
        origin_x = int(at[0]) if isinstance(at, (list, tuple)) and len(at) == 2 else 0
        origin_y = int(at[1]) if isinstance(at, (list, tuple)) and len(at) == 2 else 0
        logical_width = (
            int(size[0])
            if isinstance(size, (list, tuple)) and len(size) == 2 and int(size[0]) > 0
            else pil_img.width
        )
        logical_height = (
            int(size[1])
            if isinstance(size, (list, tuple)) and len(size) == 2 and int(size[1]) > 0
            else pil_img.height
        )
        ws_mon = next((m for m in monitors if m.get("id") == win.get("monitor")), None)
        effective_region = None
        if region is not None:
            pil_img, origin_x, origin_y, logical_width, logical_height = (
                _crop_image_to_global_region(
                    pil_img, origin_x, origin_y, logical_width, logical_height, region
                )
            )
            effective_region = [origin_x, origin_y, logical_width, logical_height]
            raw_or_none = None

        return (
            pil_img,
            raw_or_none,
            {
                "capture_mode": "workspace_inactive",
                "monitor": ws_mon["name"] if ws_mon else None,
                "region": effective_region,
                "origin_x": origin_x,
                "origin_y": origin_y,
                "logical_width": logical_width,
                "logical_height": logical_height,
                "workspace": clean_workspace,
                "workspace_active": False,
                "windows": [win],
                "captured_windows": 1,
                "toplevel_identifier": ident,
                "capture_warnings": [],
            },
        )

    # Multiple windows on inactive workspace: composite back-to-front on monitor canvas
    ws_mon = next((m for m in monitors if m.get("id") == ws_windows[0].get("monitor")), None)
    if ws_mon is not None:
        origin_x = int(ws_mon["x"])
        origin_y = int(ws_mon["y"])
        logical_width = int(ws_mon["logical_width"])
        logical_height = int(ws_mon["logical_height"])
        mon_scale = float(ws_mon.get("scale") or 1.0)
    else:
        boxes = [
            (int(w["at"][0]), int(w["at"][1]), int(w["size"][0]), int(w["size"][1]))
            for w in ws_windows
            if isinstance(w.get("at"), (list, tuple))
            and len(w["at"]) == 2
            and isinstance(w.get("size"), (list, tuple))
            and len(w["size"]) == 2
            and int(w["size"][0]) > 0
            and int(w["size"][1]) > 0
        ]
        if boxes:
            origin_x = min(bx for bx, _, _, _ in boxes)
            origin_y = min(by for _, by, _, _ in boxes)
            logical_width = max(bx + bw for bx, _, bw, _ in boxes) - origin_x
            logical_height = max(by + bh for _, by, _, bh in boxes) - origin_y
        else:
            origin_x, origin_y, logical_width, logical_height = 0, 0, 1920, 1080
        mon_scale = 1.0

    canvas_w = max(1, round(logical_width * mon_scale))
    canvas_h = max(1, round(logical_height * mon_scale))
    canvas = Image.new("RGB", (canvas_w, canvas_h), (18, 18, 22))

    ordered = sorted(
        ws_windows,
        key=lambda w: (1 if w.get("floating") else 0, -int(w.get("focusHistoryID", 999999))),
    )
    warnings: list[str] = []
    captured_windows: list[dict[str, Any]] = []
    for w in ordered:
        lock_block = _check_suspended(fresh=False, allow_manual_stop=allow_manual_stop)
        if lock_block is not None:
            raise _SessionSuspendedError(lock_block)
        ident = _match_toplevel_identifier(w, toplevels)
        if not ident:
            warnings.append(f"No toplevel handle for {w['address']} ({w['class']!r})")
            continue
        try:
            win_img, _ = _capture_toplevel_image(ident)
        except Exception as exc:
            warnings.append(f"Failed capturing {w['address']} ({w['class']!r}): {exc}")
            continue

        at = w.get("at")
        size = w.get("size")
        if (
            isinstance(at, (list, tuple))
            and len(at) == 2
            and isinstance(size, (list, tuple))
            and len(size) == 2
            and int(size[0]) > 0
            and int(size[1]) > 0
        ):
            dst_x = round((int(at[0]) - origin_x) * mon_scale)
            dst_y = round((int(at[1]) - origin_y) * mon_scale)
            dst_w = max(1, round(int(size[0]) * mon_scale))
            dst_h = max(1, round(int(size[1]) * mon_scale))
        else:
            dst_x, dst_y = 0, 0
            dst_w, dst_h = win_img.size

        if win_img.size != (dst_w, dst_h):
            win_img = win_img.resize((dst_w, dst_h), Image.Resampling.LANCZOS)

        if win_img.mode == "RGBA":
            canvas.paste(win_img, (dst_x, dst_y), mask=win_img.getchannel("A"))
        else:
            canvas.paste(win_img.convert("RGB"), (dst_x, dst_y))
        captured_windows.append(w)

    if not captured_windows:
        raise RuntimeError(
            f"Failed to capture any window on inactive workspace {clean_workspace!r} "
            f"({'; '.join(warnings)}). If windows were spawned silently, visit the workspace once first."
        )

    effective_region = None
    out_img = canvas
    if region is not None:
        out_img, origin_x, origin_y, logical_width, logical_height = (
            _crop_image_to_global_region(
                canvas, origin_x, origin_y, logical_width, logical_height, region
            )
        )
        effective_region = [origin_x, origin_y, logical_width, logical_height]

    return (
        out_img,
        None,
        {
            "capture_mode": "workspace_inactive_stitched",
            "monitor": ws_mon["name"] if ws_mon else None,
            "region": effective_region,
            "origin_x": origin_x,
            "origin_y": origin_y,
            "logical_width": logical_width,
            "logical_height": logical_height,
            "workspace": clean_workspace,
            "workspace_active": False,
            "windows": captured_windows,
            "captured_windows": len(captured_windows),
            "capture_warnings": warnings,
        },
    )


_SCREENSHOT_PRESETS = ("lean", "detail", "lossless")


_ALLOWED_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")


def _format_to_ext(fmt: str) -> str:
    """Return file extension for a normalized image format ('jpeg' -> 'jpg')."""
    return "jpg" if fmt == "jpeg" else fmt


def _infer_format_from_path(save_path: str | None) -> str | None:
    """Infer image format from file path extension, or return None if unrecognized."""
    if not save_path:
        return None
    suffix = Path(save_path).suffix.lower()
    if suffix == ".png":
        return "png"
    if suffix in (".jpg", ".jpeg"):
        return "jpeg"
    if suffix == ".webp":
        return "webp"
    return None


def _validate_filename_prefix(prefix: str) -> str:
    """Validate a safe filename prefix (no path separators or parent traversal)."""
    clean = str(prefix)
    if not clean or "/" in clean or "\\" in clean or ".." in clean:
        raise ValueError("filename_prefix must be a non-empty basename prefix without '/', '\\', or '..'")
    return clean


def _resolve_capture_root() -> Path:
    """Validate and resolve the user-configured CAPTURE_DIR root."""
    root_raw = CAPTURE_DIR.expanduser()
    if root_raw.is_symlink():
        raise ValueError(f"CAPTURE_DIR must not be a symlink: {root_raw}")
    if root_raw.exists() and not root_raw.is_dir():
        raise ValueError(f"CAPTURE_DIR exists and is not a directory: {root_raw}")
    return root_raw.resolve(strict=False)


def _confine_to_capture_root(raw_path_str: str, *, allow_root: bool, label: str) -> Path:
    """Confine a relative or absolute path strictly inside CAPTURE_DIR with zero symlink traversal."""
    clean = raw_path_str.strip()
    if not clean:
        raise ValueError(f"{label} must not be empty")
    raw_path = Path(clean).expanduser()
    if ".." in raw_path.parts:
        raise ValueError(f"{label} must not contain '..' path segments: {raw_path}")

    root_raw = CAPTURE_DIR.expanduser()
    root_resolved = _resolve_capture_root()

    if not raw_path.is_absolute():
        candidate = root_resolved / raw_path
    elif raw_path.is_relative_to(root_raw):
        candidate = root_resolved / raw_path.relative_to(root_raw)
    elif raw_path.is_relative_to(root_resolved):
        candidate = raw_path
    else:
        raise ValueError(
            f"{label} must stay inside the configured capture directory ({root_resolved}): {raw_path}"
        )

    rel = candidate.relative_to(root_resolved)
    cur = root_resolved
    for part in rel.parts:
        cur = cur / part
        if cur.is_symlink():
            raise ValueError(f"{label} must not traverse or target a symlink: {cur}")

    resolved = candidate.resolve(strict=False)
    if not resolved.is_relative_to(root_resolved):
        raise ValueError(
            f"{label} escapes the configured capture directory ({root_resolved}): {raw_path}"
        )
    if not allow_root and resolved == root_resolved:
        raise ValueError(f"{label} must name a file inside {root_resolved}, not the directory itself")
    return candidate


def _validate_save_path(path: str | Path) -> Path:
    """Validate a capture save_path (confined to CAPTURE_DIR, image extension, no overwrite unless authorized)."""
    dest = _confine_to_capture_root(str(path), allow_root=False, label="save_path")
    if dest.suffix.lower() not in _ALLOWED_IMAGE_SUFFIXES:
        raise ValueError(
            f"save_path must use an image extension ({', '.join(_ALLOWED_IMAGE_SUFFIXES)}): {dest}"
        )
    if dest.exists() and dest.is_dir():
        raise ValueError(f"save_path points to an existing directory: {dest}")
    if not _allow_overwrite() and (dest.exists() or dest.is_symlink()):
        raise FileExistsError(
            f"Refusing to overwrite existing file {dest}. "
            "Choose a new path or set AGENT_CONTROL_ALLOW_OVERWRITE=1 to authorize replacement."
        )
    return dest


def _validate_save_dir(save_dir: str) -> Path:
    """Validate a target output directory confined to CAPTURE_DIR without creating it."""
    dest = _confine_to_capture_root(str(save_dir), allow_root=True, label="save_dir")
    if dest.exists() and not dest.is_dir():
        raise ValueError(f"save_dir exists and is not a directory: {dest}")
    return dest


def _ensure_dir_0700(directory: Path, root: Path | None = None) -> None:
    """Create directory (and parents) if missing, securing newly created dirs with 0o700."""
    if root is not None and directory.is_relative_to(root):
        if not root.exists():
            root.mkdir(parents=True, exist_ok=True, mode=0o700)
            with contextlib.suppress(OSError):
                os.chmod(root, 0o700)
        cur = root
        for part in directory.relative_to(root).parts:
            cur = cur / part
            if not cur.exists():
                cur.mkdir(mode=0o700)
                with contextlib.suppress(OSError):
                    os.chmod(cur, 0o700)
        return

    existed = directory.exists()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not existed:
        with contextlib.suppress(OSError):
            os.chmod(directory, 0o700)


def _atomic_write_bytes(path: str | Path, data: bytes) -> str:
    """Atomically write image bytes inside CAPTURE_DIR, preserving existing files unless authorized."""
    dest = _validate_save_path(path)
    root = _resolve_capture_root()
    _ensure_dir_0700(dest.parent, root=root)
    if dest.is_symlink():
        raise ValueError(f"save_path must not be a symlink: {dest}")

    fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", dir=str(dest.parent))
    if _allow_overwrite():
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
            os.replace(tmp_name, dest)
        except Exception:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
            raise
        return str(dest.resolve())

    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        try:
            os.link(tmp_name, dest)
        except FileExistsError as exc:
            raise FileExistsError(
                f"Refusing to overwrite existing file {dest}. "
                "Choose a new path or set AGENT_CONTROL_ALLOW_OVERWRITE=1 to authorize replacement."
            ) from exc
        except OSError as exc:
            if exc.errno not in (errno.EPERM, errno.EOPNOTSUPP, errno.EXDEV):
                raise
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            try:
                out_fd = os.open(dest, flags, 0o600)
            except FileExistsError as f_exc:
                raise FileExistsError(
                    f"Refusing to overwrite existing file {dest}. "
                    "Choose a new path or set AGENT_CONTROL_ALLOW_OVERWRITE=1 to authorize replacement."
                ) from f_exc
            with os.fdopen(out_fd, "wb") as out_handle:
                out_handle.write(data)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
    return str(dest.resolve())


def _image_diff_ratio(
    img_a: Image.Image,
    img_b: Image.Image,
    pixel_delta: int = 10,
) -> float:
    """Return fraction of pixels differing by at least `pixel_delta` in downscaled grayscale."""
    thumb_w = max(1, min(320, img_a.width, img_b.width))
    thumb_h = max(1, round(img_a.height * (thumb_w / max(1, img_a.width))))
    gray_a = img_a.convert("L").resize((thumb_w, thumb_h), Image.Resampling.BILINEAR)
    gray_b = img_b.convert("L").resize((thumb_w, thumb_h), Image.Resampling.BILINEAR)
    hist = ImageChops.difference(gray_a, gray_b).histogram()
    total = sum(hist)
    if total <= 0:
        return 0.0
    delta = max(1, min(255, int(pixel_delta)))
    return sum(hist[delta:]) / total


def _resolve_screenshot_options(
    max_width: int = 1280,
    image_format: str | None = None,
    quality: int = 82,
    preset: str | None = None,
) -> tuple[int, str, int]:
    """Resolve effective (max_width, image_format, quality) from explicit options and preset."""
    preset_key: str | None = None
    if preset is not None:
        preset_key = preset.strip().lower()
        if preset_key not in _SCREENSHOT_PRESETS:
            raise ValueError("preset must be 'lean', 'detail', or 'lossless'")

    eff_max_width = int(max_width)
    eff_quality = int(quality)
    if preset_key == "lean":
        eff_max_width = min(eff_max_width, 1024) if eff_max_width > 0 else 1024
        eff_quality = min(eff_quality, 72)
        eff_format = image_format if image_format is not None else "webp"
    elif preset_key == "detail":
        if eff_max_width == 1280:
            eff_max_width = 1600
        eff_quality = max(eff_quality, 88)
        eff_format = image_format if image_format is not None else "jpeg"
    elif preset_key == "lossless":
        eff_max_width = 0
        eff_format = image_format if image_format is not None else "png"
    else:
        eff_format = (
            image_format
            if image_format is not None
            else ("jpeg" if eff_max_width > 0 else "png")
        )

    fmt = eff_format.strip().lower()
    if fmt == "jpg":
        fmt = "jpeg"
    if fmt not in ("png", "jpeg", "webp"):
        raise ValueError("image_format must be 'png', 'jpeg', or 'webp'")

    clamped_quality = max(30, min(95, eff_quality))
    return eff_max_width, fmt, clamped_quality


def _annotate_match_visual_hints(
    pil_img: Image.Image,
    matches: list[dict[str, Any]],
    origin_x: int,
    origin_y: int,
    scale_x: float,
    scale_y: float,
) -> list[dict[str, Any]]:
    """Annotate OCR matches with local grayscale contrast and disabled-state hint."""
    if not matches or scale_x <= 0 or scale_y <= 0:
        return matches

    gray = pil_img.convert("L")
    img_w, img_h = gray.size
    if img_w <= 0 or img_h <= 0:
        return matches

    for match in matches:
        bx, by, bw, bh = match["bbox"]
        left = max(0, min(img_w - 1, int(math.floor((bx - origin_x) / scale_x)) - 3))
        top = max(0, min(img_h - 1, int(math.floor((by - origin_y) / scale_y)) - 3))
        right = max(left + 1, min(img_w, int(math.ceil((bx + bw - origin_x) / scale_x)) + 3))
        bottom = max(top + 1, min(img_h, int(math.ceil((by + bh - origin_y) / scale_y)) + 3))
        crop = gray.crop((left, top, right, bottom))
        hist = crop.histogram()
        total = sum(hist)
        if total <= 0:
            contrast = 0
        else:
            low_target = max(1, int(total * 0.05))
            high_target = max(1, int(total * 0.95))
            cum = 0
            p5 = 0
            p95 = 255
            found_p5 = False
            for val, count in enumerate(hist):
                cum += count
                if not found_p5 and cum >= low_target:
                    p5 = val
                    found_p5 = True
                if cum >= high_target:
                    p95 = val
                    break
            contrast = max(0, p95 - p5)
        match["contrast"] = contrast
        match["likely_disabled"] = contrast < 75
    return matches


def _ocr_tsv_for_image(pil_img: Image.Image, raw_png: bytes | None = None) -> str:
    """Run tesseract TSV OCR on an in-memory image."""
    payload = raw_png
    if payload is None:
        buf = io.BytesIO()
        pil_img.save(buf, format="PNG")
        payload = buf.getvalue()
    tess_proc = _run_cmd(
        ["tesseract", "stdin", "stdout", "--oem", "1", "--psm", "6", "-l", "eng", "tsv"],
        binary=True,
        input_data=payload,
    )
    return tess_proc.stdout.decode("utf-8", errors="replace")


def _filter_and_annotate_ocr_matches(
    tsv_text: str,
    pil_img: Image.Image,
    target: dict[str, Any],
    query: str,
    case_sensitive: bool = False,
    match_mode: str = "contains",
    min_confidence: float = 30.0,
    near: list[int] | None = None,
    below_text: str | None = None,
    above_text: str | None = None,
    ocr_img: Image.Image | None = None,
    normalize_separators: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Parse OCR matches and apply optional spatial anchors, contrast hints, and distance sort."""
    coord_img = ocr_img if ocr_img is not None else pil_img
    ocr_w, ocr_h = coord_img.size
    ocr_scale_x = target["logical_width"] / ocr_w
    ocr_scale_y = target["logical_height"] / ocr_h

    orig_w, orig_h = pil_img.size
    orig_scale_x = target["logical_width"] / orig_w
    orig_scale_y = target["logical_height"] / orig_h

    near_pt: tuple[int, int] | None = None
    if near is not None:
        if not isinstance(near, (list, tuple)) or len(near) != 2:
            raise ValueError("near must be a 2-element list [x, y]")
        near_pt = (int(near[0]), int(near[1]))

    matches = parse_tesseract_tsv(
        tsv_text=tsv_text,
        query=query,
        origin_x=target["origin_x"],
        origin_y=target["origin_y"],
        scale_x=ocr_scale_x,
        scale_y=ocr_scale_y,
        case_sensitive=case_sensitive,
        match_mode=match_mode,
        min_confidence=min_confidence,
        normalize_separators=normalize_separators,
    )

    extra_meta: dict[str, Any] = {}
    if below_text is not None:
        clean_below = below_text.strip()
        if not clean_below:
            raise ValueError("below_text must not be empty")
        anchors = parse_tesseract_tsv(
            tsv_text=tsv_text,
            query=clean_below,
            origin_x=target["origin_x"],
            origin_y=target["origin_y"],
            scale_x=ocr_scale_x,
            scale_y=ocr_scale_y,
            case_sensitive=case_sensitive,
            match_mode="contains",
            min_confidence=min_confidence,
            normalize_separators=normalize_separators,
        )
        if not anchors:
            matches = []
            extra_meta["anchor_below"] = None
            extra_meta["anchor_missing"] = "below_text"
        else:
            anchor = anchors[0]
            extra_meta["anchor_below"] = anchor
            y_cutoff = anchor["y"] + max(4, anchor["bbox"][3] // 3)
            matches = [m for m in matches if m["y"] > y_cutoff]

    if above_text is not None:
        clean_above = above_text.strip()
        if not clean_above:
            raise ValueError("above_text must not be empty")
        anchors = parse_tesseract_tsv(
            tsv_text=tsv_text,
            query=clean_above,
            origin_x=target["origin_x"],
            origin_y=target["origin_y"],
            scale_x=ocr_scale_x,
            scale_y=ocr_scale_y,
            case_sensitive=case_sensitive,
            match_mode="contains",
            min_confidence=min_confidence,
            normalize_separators=normalize_separators,
        )
        if not anchors:
            matches = []
            extra_meta["anchor_above"] = None
            if "anchor_missing" in extra_meta:
                extra_meta["anchor_missing"] = "below_text, above_text"
            else:
                extra_meta["anchor_missing"] = "above_text"
        else:
            anchor = anchors[0]
            extra_meta["anchor_above"] = anchor
            y_cutoff = anchor["y"] - max(4, anchor["bbox"][3] // 3)
            matches = [m for m in matches if m["y"] < y_cutoff]

    _annotate_match_visual_hints(
        pil_img=pil_img,
        matches=matches,
        origin_x=target["origin_x"],
        origin_y=target["origin_y"],
        scale_x=orig_scale_x,
        scale_y=orig_scale_y,
    )

    if near_pt is not None:
        nx, ny = near_pt
        for m in matches:
            m["distance"] = round(math.hypot(m["x"] - nx, m["y"] - ny), 1)
        matches.sort(key=lambda m: (m["distance"], m["y"], m["x"]))

    return matches, extra_meta


def _find_text_matches(
    query: str,
    monitor: str | None = None,
    region: list[int] | None = None,
    case_sensitive: bool = False,
    match_mode: str = "contains",
    min_confidence: float = 30.0,
    window: str | None = None,
    workspace: str | None = None,
    near: list[int] | None = None,
    below_text: str | None = None,
    above_text: str | None = None,
    preprocess: str = "auto",
    normalize_separators: bool = True,
) -> dict[str, Any]:
    """Capture screen/window/workspace and run tesseract TSV OCR to locate text coordinates."""
    if near is not None and (not isinstance(near, (list, tuple)) or len(near) != 2):
        raise ValueError("near must be a 2-element list [x, y]")
    if below_text is not None and not below_text.strip():
        raise ValueError("below_text must not be empty")
    if above_text is not None and not above_text.strip():
        raise ValueError("above_text must not be empty")
    prep_mode = preprocess.strip().lower()
    if prep_mode not in _OCR_PREPROCESS_MODES:
        raise ValueError(
            "preprocess must be 'auto', 'none', 'invert', 'upscale', or 'invert+upscale'"
        )

    monitors = get_monitors()
    pil_img, raw_png, target = _capture_raw_image(
        monitors=monitors,
        monitor=monitor,
        region=region,
        window=window,
        workspace=workspace,
    )

    def _run_ocr_pass(pass_mode: str, allow_upscale: bool) -> tuple[list[dict[str, Any]], dict[str, Any], str]:
        ocr_img, _, used_label = _preprocess_image_for_ocr(
            pil_img, preprocess=pass_mode, allow_upscale=allow_upscale
        )
        tsv_text = _ocr_tsv_for_image(
            ocr_img, raw_png=raw_png if used_label == "none" else None
        )
        m_list, e_meta = _filter_and_annotate_ocr_matches(
            tsv_text=tsv_text,
            pil_img=pil_img,
            target=target,
            query=query,
            case_sensitive=case_sensitive,
            match_mode=match_mode,
            min_confidence=min_confidence,
            near=near,
            below_text=below_text,
            above_text=above_text,
            ocr_img=ocr_img,
            normalize_separators=normalize_separators,
        )
        return m_list, e_meta, used_label

    if prep_mode != "auto":
        matches, extra_meta, preprocess_used = _run_ocr_pass(prep_mode, allow_upscale=True)
    else:
        is_small_crop = pil_img.width < 500 or pil_img.height < 200
        if is_small_crop:
            matches, extra_meta, preprocess_used = _run_ocr_pass("auto", allow_upscale=True)
            if not matches and preprocess_used.startswith("invert"):
                fb_matches, fb_meta, fb_used = _run_ocr_pass("upscale", allow_upscale=True)
                if fb_matches:
                    matches, extra_meta, preprocess_used = fb_matches, fb_meta, fb_used
        else:
            matches, extra_meta, preprocess_used = _run_ocr_pass("auto", allow_upscale=False)
            if not matches:
                opposite = "none" if preprocess_used.startswith("invert") else "invert"
                fb_matches, fb_meta, fb_used = _run_ocr_pass(opposite, allow_upscale=False)
                if fb_matches:
                    matches, extra_meta, preprocess_used = fb_matches, fb_meta, fb_used
                elif pil_img.width <= 2048 and pil_img.height <= 1440:
                    up_mode = "invert+upscale" if preprocess_used.startswith("invert") else "upscale"
                    fb2_matches, fb2_meta, fb2_used = _run_ocr_pass(up_mode, allow_upscale=True)
                    if fb2_matches:
                        matches, extra_meta, preprocess_used = fb2_matches, fb2_meta, fb2_used

    capture_meta: dict[str, Any] = {
        "capture_mode": target.get("capture_mode", "monitor"),
        "monitor": target["monitor"],
        "region": target["region"],
        "origin_x": target["origin_x"],
        "origin_y": target["origin_y"],
        "logical_width": target["logical_width"],
        "logical_height": target["logical_height"],
    }
    for key in ("workspace", "workspace_active", "toplevel_identifier", "captured_windows", "capture_warnings"):
        if key in target:
            capture_meta[key] = target[key]
    if "window" in target:
        w = target["window"]
        capture_meta["window"] = {
            "address": w["address"],
            "class": w["class"],
            "title": w["title"],
            "workspace": w["workspace"],
        }

    out: dict[str, Any] = {
        "query": query,
        "count": len(matches),
        "matches": matches,
        "preprocess_used": preprocess_used,
        "capture": capture_meta,
    }
    out.update(extra_meta)
    return out


def _encode_screenshot_from_pil(
    img: Image.Image,
    target: dict[str, Any],
    monitors: list[dict[str, Any]],
    max_width: int = 1280,
    image_format: str | None = None,
    quality: int = 82,
    grid: bool = False,
    grid_step: int = 100,
    preset: str | None = None,
    save_path: str | None = None,
) -> tuple[FastMCPImage, dict[str, Any]]:
    """Resize, optionally overlay coordinate grid, encode, and optionally save atomically to disk."""
    eff_in_format = image_format
    if eff_in_format is None and preset is None and save_path is not None:
        eff_in_format = _infer_format_from_path(save_path)
    eff_max_width, fmt, clamped_quality = _resolve_screenshot_options(
        max_width=max_width,
        image_format=eff_in_format,
        quality=quality,
        preset=preset,
    )

    logical_width = target["logical_width"]
    logical_height = target["logical_height"]

    raw_width, raw_height = img.size
    if eff_max_width > 0 and raw_width > eff_max_width:
        new_height = max(1, round(raw_height * (eff_max_width / raw_width)))
        resized = img.resize((eff_max_width, new_height), Image.Resampling.LANCZOS)
    else:
        resized = img.copy()

    step = max(10, int(grid_step))
    if grid:
        resized = draw_coordinate_grid(
            resized,
            origin_x=target["origin_x"],
            origin_y=target["origin_y"],
            logical_width=logical_width,
            logical_height=logical_height,
            grid_step=step,
        )

    out_buf = io.BytesIO()
    if fmt == "jpeg":
        resized.convert("RGB").save(out_buf, format="JPEG", quality=clamped_quality, optimize=True)
    elif fmt == "webp":
        resized.convert("RGB").save(out_buf, format="WEBP", quality=clamped_quality, method=4)
    else:
        resized.save(out_buf, format="PNG", optimize=True)
    out_width, out_height = resized.size
    encoded_bytes = out_buf.getvalue()

    saved_resolved: str | None = None
    if save_path is not None:
        saved_resolved = _atomic_write_bytes(save_path, encoded_bytes)

    scale_x = logical_width / out_width
    scale_y = logical_height / out_height
    grid_substep: int | float | None = None
    if grid and step >= 50:
        grid_substep = step // 2 if step % 2 == 0 else step / 2

    metadata: dict[str, Any] = {
        "capture_mode": target.get("capture_mode", "monitor"),
        "monitor": target["monitor"],
        "region": target["region"],
        "origin_x": target["origin_x"],
        "origin_y": target["origin_y"],
        "original_width": logical_width,
        "original_height": logical_height,
        "raw_pixel_width": raw_width,
        "raw_pixel_height": raw_height,
        "image_width": out_width,
        "image_height": out_height,
        "image_format": fmt,
        "file_size_bytes": len(encoded_bytes),
        "preset": preset.strip().lower() if preset is not None else None,
        "grid": bool(grid),
        "grid_step": step if grid else None,
        "grid_substep": grid_substep,
        "scale_factor": scale_x,
        "scale_x": scale_x,
        "scale_y": scale_y,
        "coordinate_formula": (
            "global_x = round(origin_x + image_x * scale_x); "
            "global_y = round(origin_y + image_y * scale_y)"
        ),
        "monitors": monitors,
        "agent_stopped": is_stopped(),
    }
    if saved_resolved is not None:
        metadata["saved_path"] = saved_resolved
    for key in (
        "workspace",
        "workspace_active",
        "window",
        "windows",
        "captured_windows",
        "toplevel_identifier",
        "capture_warnings",
    ):
        if key in target:
            metadata[key] = target[key]

    return FastMCPImage(data=encoded_bytes, format=fmt), metadata


def _capture_screenshot_parts(
    max_width: int = 1280,
    monitor: str | None = None,
    region: list[int] | None = None,
    after_ms: int = 0,
    image_format: str | None = "png",
    quality: int = 82,
    grid: bool = False,
    grid_step: int = 100,
    interruptible: bool = False,
    window: str | None = None,
    workspace: str | None = None,
    preset: str | None = None,
    save_path: str | None = None,
) -> tuple[FastMCPImage, dict[str, Any]] | str:
    """Capture a screenshot, optionally wait, downscale, draw grid, encode, and save to disk."""
    pre_block = _check_suspended(fresh=True, allow_manual_stop=not interruptible)
    if pre_block is not None:
        return pre_block

    if save_path is not None:
        _validate_save_path(save_path)

    if after_ms > 0:
        delay = min(after_ms, 10000) / 1000.0
        if interruptible:
            if _interruptible_sleep(delay):
                return _abort_result()
        else:
            time.sleep(delay)
        post_block = _check_suspended(fresh=False, allow_manual_stop=not interruptible)
        if post_block is not None:
            return post_block

    eff_in_format = image_format
    if eff_in_format is None and preset is None and save_path is not None:
        eff_in_format = _infer_format_from_path(save_path)
    _resolve_screenshot_options(
        max_width=max_width,
        image_format=eff_in_format,
        quality=quality,
        preset=preset,
    )

    try:
        monitors = get_monitors()
        img, _, target = _capture_raw_image(
            monitors=monitors,
            monitor=monitor,
            region=region,
            window=window,
            workspace=workspace,
        )
    except _SessionSuspendedError as exc:
        return exc.reason_code

    return _encode_screenshot_from_pil(
        img=img,
        target=target,
        monitors=monitors,
        max_width=max_width,
        image_format=image_format,
        quality=quality,
        grid=grid,
        grid_step=grid_step,
        preset=preset,
        save_path=save_path,
    )


def _maybe_attach_post_screenshot(
    result_dict: dict[str, Any],
    screenshot_after_ms: int | None,
    monitor: str | None = None,
    region: list[int] | None = None,
    max_width: int = 1280,
    image_format: str | None = "jpeg",
    quality: int = 82,
    grid: bool = False,
    grid_step: int = 100,
    preset: str | None = None,
    save_path: str | None = None,
    return_image: bool | None = None,
) -> str | list[Any]:
    """Attach and/or save an optional post-action verification screenshot (JPEG/WebP/PNG)."""
    if screenshot_after_ms is None and save_path is None:
        return json.dumps(result_dict)

    captured = _capture_screenshot_parts(
        max_width=max_width,
        monitor=monitor,
        region=region,
        after_ms=0 if screenshot_after_ms is None else screenshot_after_ms,
        image_format=image_format,
        quality=quality,
        grid=grid,
        grid_step=grid_step,
        interruptible=True,
        preset=preset,
        save_path=save_path,
    )
    if isinstance(captured, str):
        return captured

    img_obj, meta = captured
    result_dict["screenshot"] = meta
    want_image = (save_path is None) if return_image is None else bool(return_image)
    if want_image:
        return [img_obj, json.dumps(result_dict, indent=2)]
    return json.dumps(result_dict, indent=2)


@mcp.tool(output_schema=None)
def screenshot(
    max_width: int = 1280,
    monitor: str | None = None,
    after_ms: int = 0,
    region: list[int] | None = None,
    image_format: str | None = None,
    quality: int = 82,
    grid: bool = False,
    grid_step: int = 100,
    window: str | None = None,
    workspace: str | None = None,
    preset: str | None = None,
    save_path: str | None = None,
    return_image: bool | None = None,
) -> str | list[Any]:
    """Capture the screen, a specific window, or an (in)active workspace without switching focus.

    Args:
        max_width: Maximum width in pixels for the returned image (default 1280). Set <= 0 to keep raw size.
        monitor: Optional Hyprland output name (e.g. 'eDP-1', 'HDMI-A-1'), or 'all' for full virtual desktop.
                 Defaults to the currently focused monitor. Cannot be combined with window or workspace.
        after_ms: Optional interruptible delay in milliseconds (capped at 10000ms) before capturing.
        region: Optional global logical crop box [x, y, width, height].
        image_format: Output format 'jpeg', 'webp', or 'png'. Defaults to 'jpeg' when max_width > 0
                      (or 'webp' for preset='lean'), and 'png' when max_width <= 0.
                      Inferred from save_path suffix if image_format and preset are omitted.
        quality: JPEG/WebP quality 30-95 (default 82).
        grid: Overlay subtle labeled global (x, y) grid lines (plus unlabeled half-step sub-grid) on the screenshot.
        grid_step: Major grid spacing in global logical pixels when grid=True (default 100).
        window: Optional window selector (address like '0x...', class, or title substring).
                Captures that window directly via `grim -T` even if on an inactive workspace
                (reflects its last rendered frame; silently spawned windows may need one visit first).
        workspace: Optional workspace name/ID (e.g. '1', '21'). Active workspaces capture directly via
                   their monitor output; inactive workspaces capture via `grim -T` (or stitch multi-window
                   layouts) without switching workspaces or moving focus.
        preset: Optional encoding preset: 'lean' (max_width<=1024, webp, quality<=72),
                'detail' (max_width 1600, jpeg, quality>=88), or 'lossless' (raw png).
        save_path: Optional file path on disk to write atomically (creates parent directories).
        return_image: Whether to attach the image in the MCP response. Defaults to False when
                      save_path is set, and True when save_path is omitted.
    """
    captured = _capture_screenshot_parts(
        max_width=max_width,
        monitor=monitor,
        region=region,
        after_ms=after_ms,
        image_format=image_format,
        quality=quality,
        grid=grid,
        grid_step=grid_step,
        interruptible=(after_ms > 0 or save_path is not None),
        window=window,
        workspace=workspace,
        preset=preset,
        save_path=save_path,
    )
    if isinstance(captured, str):
        return captured
    img_obj, metadata = captured
    want_image = (save_path is None) if return_image is None else bool(return_image)
    if want_image:
        return [img_obj, json.dumps(metadata, indent=2)]
    return json.dumps(metadata, indent=2)


@mcp.tool()
def find_text(
    query: str,
    monitor: str | None = None,
    region: list[int] | None = None,
    case_sensitive: bool = False,
    match_mode: str = "contains",
    min_confidence: float = 30.0,
    window: str | None = None,
    workspace: str | None = None,
    near: list[int] | None = None,
    below_text: str | None = None,
    above_text: str | None = None,
    preprocess: str = "auto",
    normalize_separators: bool = True,
) -> str:
    """Locate visible text via tesseract OCR on screen, window, or (in)active workspace.

    Supports optional `window`/`workspace` (including inactive workspaces without switching focus),
    spatial filters (`region`, `below_text`, `above_text`, and `near=[x, y]` distance sorting),
    dark-mode auto-inversion + small-crop 2x upscaling (`preprocess='auto'`), separator-normalized
    matching (`normalize_separators=True`), and `match_mode='contains'|'exact'|'fuzzy'`.
    Returns JSON matches with x, y, bbox, target_size, contrast, and likely_disabled hints.
    """
    pre_block = _check_suspended(fresh=True, allow_manual_stop=True)
    if pre_block is not None:
        return pre_block
    try:
        res = _find_text_matches(
            query=query,
            monitor=monitor,
            region=region,
            case_sensitive=case_sensitive,
            match_mode=match_mode,
            min_confidence=min_confidence,
            window=window,
            workspace=workspace,
            near=near,
            below_text=below_text,
            above_text=above_text,
            preprocess=preprocess,
            normalize_separators=normalize_separators,
        )
    except _SessionSuspendedError as exc:
        return exc.reason_code
    return json.dumps(res, indent=2)


@mcp.tool()
def read_text(
    region: list[int] | None = None,
    monitor: str | None = None,
    window: str | None = None,
    workspace: str | None = None,
    min_confidence: float = 30.0,
    preprocess: str = "auto",
) -> str:
    """Read visible text as plain JSON via tesseract OCR without returning an image payload.

    Supports region crops, inactive windows/workspaces via `grim -T`, and automatic
    dark-mode inversion + 2x small-crop upscaling (`preprocess='auto'`). Ideal for reading
    short UI indicators, slide counters, status bars, or headers without vision tokens.
    Enforces STOP_FILE (manual Halt) and session-lock checks before capture, before OCR,
    and before returning recognized text.
    """
    pre_block = _check_suspended(fresh=True)
    if pre_block is not None:
        return pre_block

    prep_mode = preprocess.strip().lower()
    if prep_mode not in _OCR_PREPROCESS_MODES:
        raise ValueError(
            "preprocess must be 'auto', 'none', 'invert', 'upscale', or 'invert+upscale'"
        )

    try:
        monitors = get_monitors()
        pil_img, raw_png, target = _capture_raw_image(
            monitors=monitors,
            monitor=monitor,
            region=region,
            window=window,
            workspace=workspace,
            allow_manual_stop=False,
        )
    except _SessionSuspendedError as exc:
        return exc.reason_code

    mid_block = _check_suspended(fresh=False)
    if mid_block is not None:
        return mid_block

    ocr_img, _, preprocess_used = _preprocess_image_for_ocr(
        pil_img, preprocess=prep_mode, allow_upscale=True
    )
    tsv_text = _ocr_tsv_for_image(
        ocr_img, raw_png=raw_png if preprocess_used == "none" else None
    )
    scale_x = target["logical_width"] / ocr_img.width
    scale_y = target["logical_height"] / ocr_img.height
    lines = parse_tesseract_tsv_lines(
        tsv_text=tsv_text,
        origin_x=target["origin_x"],
        origin_y=target["origin_y"],
        scale_x=scale_x,
        scale_y=scale_y,
        min_confidence=min_confidence,
    )
    full_text = "\n".join(ln["text"] for ln in lines)

    post_block = _check_suspended(fresh=False)
    if post_block is not None:
        return post_block

    capture_meta: dict[str, Any] = {
        "capture_mode": target.get("capture_mode", "monitor"),
        "monitor": target["monitor"],
        "region": target["region"],
        "origin_x": target["origin_x"],
        "origin_y": target["origin_y"],
        "logical_width": target["logical_width"],
        "logical_height": target["logical_height"],
    }
    for key in ("workspace", "workspace_active", "toplevel_identifier", "captured_windows", "capture_warnings"):
        if key in target:
            capture_meta[key] = target[key]
    if "window" in target:
        w = target["window"]
        capture_meta["window"] = {
            "address": w["address"],
            "class": w["class"],
            "title": w["title"],
            "workspace": w["workspace"],
        }

    return json.dumps(
        {
            "status": "ok",
            "text": full_text,
            "lines": lines,
            "region": target["region"],
            "capture": capture_meta,
            "preprocess_used": preprocess_used,
            "agent_stopped": is_stopped(),
        },
        indent=2,
    )


def _move_cursor_path(path: list[tuple[int, int, float]]) -> str | None:
    """Move cursor along a path via Hyprland IPC; returns suspension reason or None."""
    for px, py, dt in path:
        reason = _check_suspended(fresh=False)
        if reason is not None:
            return reason
        _hypr_dispatch(f"hl.dsp.cursor.move({{ x = {px}, y = {py} }})")
        if _interruptible_sleep(dt):
            return _abort_result()
    return None


@mcp.tool(output_schema=None)
def move_and_click(
    x: int,
    y: int,
    button: str = "left",
    double_click: bool = False,
    fast: bool = False,
    cadence: str | None = None,
    screenshot_after_ms: int | None = None,
    screenshot_region: list[int] | None = None,
    screenshot_max_width: int = 1280,
    screenshot_grid: bool = False,
) -> str | list[Any]:
    """Move cursor along a cubic Bézier curve to exact (x, y) via Hyprland IPC and click via ydotool.

    Args:
        x: Global X coordinate to click.
        y: Global Y coordinate to click.
        button: Mouse button ('left', 'right', or 'middle').
        double_click: Whether to click twice.
        fast: Shorthand for cadence='fast'.
        cadence: Optional timing cadence ('human', 'fast', or 'minimal'/'instant').
        screenshot_after_ms: Optional post-click wait (ms) to capture and attach a JPEG verification screenshot.
        screenshot_region: Optional [x, y, width, height] crop for the attached screenshot.
        screenshot_max_width: Max width for the attached screenshot (default 1280).
        screenshot_grid: Overlay coordinate grid on the attached screenshot.

    Checks STOP_FILE and session lock state before starting and before every step of the movement loop.
    """
    pre_block = _check_suspended(fresh=True)
    if pre_block is not None:
        return pre_block

    mode = resolve_cadence(cadence, fast)
    btn_key = button.strip().lower()
    if btn_key not in _BUTTON_CODES:
        raise ValueError(f"Unsupported button '{button}'. Choose from: left, right, middle.")
    btn_code = _BUTTON_CODES[btn_key]

    start = _read_cursor_pos()
    path = generate_bezier_path(start, (x, y), cadence=mode)
    target_mon = _try_monitor_at_point(x, y)
    detail = f"{'Double-click' if double_click else 'Click'} {btn_key} @ ({x}, {y})"

    with _active_action("move_and_click", detail, monitor=target_mon):
        move_err = _move_cursor_path(path)
        if move_err is not None:
            return move_err

        if mode == "minimal":
            pre_click_pause = random.uniform(0.010, 0.020)
        elif mode == "fast":
            pre_click_pause = random.uniform(0.025, 0.050)
        else:
            pre_click_pause = random.uniform(0.080, 0.200)
        if _interruptible_sleep(pre_click_pause):
            return _abort_result()

        reason = _check_suspended(fresh=False)
        if reason is not None:
            return reason
        _run_cmd(["ydotool", "click", btn_code])

        if double_click:
            if mode == "minimal":
                dbl_pause = random.uniform(0.020, 0.035)
            elif mode == "fast":
                dbl_pause = random.uniform(0.035, 0.065)
            else:
                dbl_pause = random.uniform(0.065, 0.130)
            if _interruptible_sleep(dbl_pause):
                return _abort_result()
            reason = _check_suspended(fresh=False)
            if reason is not None:
                return reason
            _run_cmd(["ydotool", "click", btn_code])

    result_dict: dict[str, Any] = {
        "status": "ok",
        "clicked": {"x": x, "y": y},
        "button": btn_key,
        "double_click": double_click,
        "fast": mode in ("fast", "minimal"),
        "cadence": mode,
        "steps": len(path),
        "monitor": target_mon,
    }
    return _maybe_attach_post_screenshot(
        result_dict,
        screenshot_after_ms=screenshot_after_ms,
        region=screenshot_region,
        max_width=screenshot_max_width,
        image_format="jpeg",
        grid=screenshot_grid,
    )


@mcp.tool(output_schema=None)
def drag(
    start_x: int,
    start_y: int,
    end_x: int,
    end_y: int,
    button: str = "left",
    fast: bool = False,
    cadence: str | None = None,
    hold_ms: int = 60,
    screenshot_after_ms: int | None = None,
    screenshot_region: list[int] | None = None,
    screenshot_max_width: int = 1280,
    screenshot_grid: bool = False,
) -> str | list[Any]:
    """Drag from (start_x, start_y) to (end_x, end_y) holding a mouse button safely via ydotool.

    Wraps the held mouse button in try/finally so kill-switch abort, session lock, or errors always release it.
    """
    pre_block = _check_suspended(fresh=True)
    if pre_block is not None:
        return pre_block

    mode = resolve_cadence(cadence, fast)
    btn_key = button.strip().lower()
    if btn_key not in _BUTTON_DOWN_CODES:
        raise ValueError(f"Unsupported button '{button}'. Choose from: left, right, middle.")
    down_code = _BUTTON_DOWN_CODES[btn_key]
    up_code = _BUTTON_UP_CODES[btn_key]

    cur = _read_cursor_pos()
    approach_path = generate_bezier_path(cur, (start_x, start_y), cadence=mode)
    drag_path = generate_bezier_path((start_x, start_y), (end_x, end_y), cadence=mode)
    target_mon = _try_monitor_at_point(end_x, end_y)
    detail = f"Drag {btn_key} ({start_x},{start_y})->({end_x},{end_y})"

    abort_reason: str | None = None
    button_held = False
    with _active_action("drag", detail, monitor=target_mon):
        move_err = _move_cursor_path(approach_path)
        if move_err is not None:
            return move_err

        settle = (
            random.uniform(0.015, 0.030)
            if mode == "minimal"
            else (random.uniform(0.025, 0.045) if mode == "fast" else random.uniform(0.050, 0.090))
        )
        if _interruptible_sleep(settle):
            return _abort_result()
        reason = _check_suspended(fresh=False)
        if reason is not None:
            return reason

        _run_cmd(["ydotool", "click", down_code])
        button_held = True
        try:
            hold_sec = min(max(0, int(hold_ms)), 1000) / 1000.0
            if _interruptible_sleep(hold_sec):
                abort_reason = _abort_result()
            else:
                drag_err = _move_cursor_path(drag_path)
                if drag_err is not None:
                    abort_reason = drag_err
                else:
                    pre_release = random.uniform(0.015, 0.030) if mode == "minimal" else random.uniform(0.025, 0.050)
                    if _interruptible_sleep(pre_release):
                        abort_reason = _abort_result()
        finally:
            if button_held:
                _run_cmd(["ydotool", "click", up_code], check=False)

    if abort_reason is not None:
        return abort_reason

    return _maybe_attach_post_screenshot(
        {
            "status": "ok",
            "start": {"x": start_x, "y": start_y},
            "end": {"x": end_x, "y": end_y},
            "button": btn_key,
            "cadence": mode,
            "fast": mode in ("fast", "minimal"),
            "approach_steps": len(approach_path),
            "drag_steps": len(drag_path),
            "monitor": target_mon,
        },
        screenshot_after_ms=screenshot_after_ms,
        region=screenshot_region,
        max_width=screenshot_max_width,
        image_format="jpeg",
        grid=screenshot_grid,
    )


@mcp.tool()
def type_text(text: str, fast: bool = False, cadence: str | None = None) -> str:
    """Type text character-by-character via ydotool uinput (wtype fallback for non-ASCII).

    Bypasses Wayland virtual-keyboard / fcitx5 punctuation drops while checking
    STOP_FILE and session lock state before every character. Supports cadence='human'|'fast'|'minimal'.
    """
    pre_block = _check_suspended(fresh=True)
    if pre_block is not None:
        return pre_block

    mode = resolve_cadence(cadence, fast)
    total = len(text)
    detail = f"Typing {total} char{'s' if total != 1 else ''}"
    with _active_action("type_text", detail):
        for idx, ch in enumerate(text):
            reason = _check_suspended(fresh=False)
            if reason is not None:
                return reason

            if ch in ("\n", "\r"):
                _run_cmd(["ydotool", "key", "28:1", "28:0"])
            elif ch == "\t":
                _run_cmd(["ydotool", "key", "15:1", "15:0"])
            elif ord(ch) < 128:
                _run_cmd(
                    ["ydotool", "type", "--key-delay=0", "--key-hold=12", "--file", "-"],
                    input_data=ch,
                )
            else:
                _run_cmd(["wtype", "--", ch])

            if idx < total - 1:
                if mode == "minimal":
                    delay = random.uniform(0.005, 0.012)
                elif mode == "fast":
                    delay = random.uniform(0.015, 0.035)
                else:
                    delay = random.uniform(0.045, 0.160)
                    if ch == " " and random.random() < 0.35:
                        delay += random.uniform(0.090, 0.240)
                if _interruptible_sleep(delay):
                    return _abort_result()

    return json.dumps(
        {
            "status": "ok",
            "characters_typed": total,
            "fast": mode in ("fast", "minimal"),
            "cadence": mode,
        }
    )


@mcp.tool()
def paste_text(text: str, restore_clipboard: bool = False) -> str:
    """Copy text to the Wayland clipboard with wl-copy and paste it via ydotool key.

    Automatically uses Ctrl+Shift+V inside terminal windows and Ctrl+V elsewhere.
    """
    pre_block = _check_suspended(fresh=True)
    if pre_block is not None:
        return pre_block

    previous_clipboard: str | None = None
    if restore_clipboard:
        try:
            prev = _run_cmd(["wl-paste", "--no-newline"], check=False)
            if prev.returncode == 0:
                previous_clipboard = str(prev.stdout)
        except Exception:
            previous_clipboard = None

    active_win = _try_get_active_window()
    is_term = _is_terminal_window(active_win)
    mod_codes = [_MOD_CODES["CTRL"], _MOD_CODES["SHIFT"]] if is_term else [_MOD_CODES["CTRL"]]
    paste_cmd = build_ydotool_key_args(_KEY_CODES["v"], mod_codes)

    detail = f"Pasting {len(text)} char{'s' if len(text) != 1 else ''}"
    with _active_action("paste_text", detail):
        reason = _check_suspended(fresh=False)
        if reason is not None:
            return reason
        _wl_copy(text)

        if _interruptible_sleep(0.04):
            return _abort_result()
        reason = _check_suspended(fresh=False)
        if reason is not None:
            return reason

        _run_cmd(paste_cmd)

        if restore_clipboard and previous_clipboard is not None:
            if _interruptible_sleep(0.06):
                return _abort_result()
            reason = _check_suspended(fresh=False)
            if reason is not None:
                return reason
            _wl_copy(previous_clipboard)

    return json.dumps(
        {
            "status": "ok",
            "characters_pasted": len(text),
            "terminal_paste": is_term,
            "clipboard_restored": restore_clipboard and previous_clipboard is not None,
        }
    )


@mcp.tool()
def press_key(key: str, modifiers: str = "", repeat: int = 1) -> str:
    """Press a single key or modifier chord via kernel uinput (`ydotool key`).

    Supports navigation/editing/punctuation names like Home, End, Delete, BackSpace,
    Return, Tab, Escape, minus, KP_Subtract, period, F1-F12, and letters/digits.
    """
    pre_block = _check_suspended(fresh=True)
    if pre_block is not None:
        return pre_block
    if repeat < 1:
        raise ValueError("repeat must be >= 1")

    key_code = resolve_evdev_key(key)
    if key_code is None:
        raise ValueError(
            f"Unsupported key {key!r} for press_key. Examples: Home, End, Delete, BackSpace, "
            "Return, Tab, Escape, minus, KP_Subtract, period, Up, Down, Left, Right, a-z, 0-9, F1-F12."
        )

    mod_codes = resolve_evdev_modifiers(modifiers)
    if mod_codes is None:
        raise ValueError(
            f"Unsupported modifiers {modifiers!r}. Supported: CTRL, SHIFT, ALT, SUPER."
        )

    cmd = build_ydotool_key_args(key_code, mod_codes)
    norm_mods = normalize_modifiers(modifiers)
    detail = f"Key {norm_mods + '+' if norm_mods else ''}{key.strip()}"

    with _active_action("press_key", detail):
        for idx in range(repeat):
            reason = _check_suspended(fresh=False)
            if reason is not None:
                return reason
            _run_cmd(cmd)
            if idx < repeat - 1:
                if _interruptible_sleep(random.uniform(0.040, 0.090)):
                    return _abort_result()

    return json.dumps(
        {
            "status": "ok",
            "key": key.strip(),
            "key_code": key_code,
            "modifiers": norm_mods,
            "mod_codes": mod_codes,
            "repeat": repeat,
        }
    )


@mcp.tool()
def hotkey(modifiers: str, key: str, window: str = "activewindow") -> str:
    """Send a keybind chord reliably via ydotool key (activewindow) or Hyprland send_key_state.

    Checks STOP_FILE and session lock state before dispatching.
    """
    pre_block = _check_suspended(fresh=True)
    if pre_block is not None:
        return pre_block

    clean_key = key.strip()
    if not clean_key:
        raise ValueError("key must not be empty")

    norm_mods = normalize_modifiers(modifiers)
    clean_window = window.strip()
    detail = f"Hotkey {norm_mods + '+' if norm_mods else ''}{clean_key}"

    if not clean_window or clean_window == "activewindow":
        key_code = resolve_evdev_key(clean_key)
        mod_codes = resolve_evdev_modifiers(modifiers)
        if key_code is not None and mod_codes is not None:
            cmd = build_ydotool_key_args(key_code, mod_codes)
            with _active_action("hotkey", detail):
                reason = _check_suspended(fresh=False)
                if reason is not None:
                    return reason
                _run_cmd(cmd)
            return json.dumps(
                {
                    "status": "ok",
                    "backend": "ydotool",
                    "modifiers": norm_mods,
                    "key": clean_key,
                    "window": window,
                }
            )

    base_fields = [f"mods = {_lua_str(norm_mods)}", f"key = {_lua_str(clean_key)}"]
    if clean_window and clean_window != "activewindow":
        base_fields.append(f"window = {_lua_str(clean_window)}")

    down_expr = f"hl.dsp.send_key_state({{ {', '.join(base_fields)}, state = \"down\" }})"
    up_expr = f"hl.dsp.send_key_state({{ {', '.join(base_fields)}, state = \"up\" }})"

    with _active_action("hotkey", detail):
        reason = _check_suspended(fresh=False)
        if reason is not None:
            return reason
        _hypr_dispatch(down_expr)
        try:
            if _interruptible_sleep(0.04):
                return _abort_result()
        finally:
            with contextlib.suppress(Exception):
                _hypr_dispatch(up_expr)

    return json.dumps(
        {
            "status": "ok",
            "backend": "hyprland_key_state",
            "modifiers": norm_mods,
            "key": clean_key,
            "window": window,
        }
    )


@mcp.tool(output_schema=None)
def scroll(
    direction: str,
    amount: int,
    x: int | None = None,
    y: int | None = None,
    fast: bool = False,
    cadence: str | None = None,
    screenshot_after_ms: int | None = None,
    screenshot_region: list[int] | None = None,
    screenshot_max_width: int = 1280,
    screenshot_grid: bool = False,
) -> str | list[Any]:
    """Scroll via ydotool with optional target positioning and cadence control.

    When (x, y) is given, moves the cursor there without clicking before scrolling so the
    intended pane receives wheel events without changing focus or triggering controls.
    Use cadence='minimal' for deterministic single-burst scrolling.
    """
    pre_block = _check_suspended(fresh=True)
    if pre_block is not None:
        return pre_block

    if (x is None) != (y is None):
        raise ValueError("x and y must be provided together")

    dir_key = direction.strip().lower()
    if dir_key not in _SCROLL_DIRS:
        raise ValueError(f"Unsupported direction '{direction}'. Choose from: up, down, left, right.")
    if amount <= 0:
        raise ValueError("amount must be a positive integer")

    mode = resolve_cadence(cadence, fast)
    dx, dy = _SCROLL_DIRS[dir_key]
    chunks = plan_scroll_chunks(amount, cadence=mode)
    target_mon = _try_monitor_at_point(int(x), int(y)) if x is not None and y is not None else ""
    detail = f"Scroll {dir_key} x{amount}" + (f" @ ({x},{y})" if x is not None else "")

    with _active_action("scroll", detail, monitor=target_mon):
        if x is not None and y is not None:
            path = generate_bezier_path(_read_cursor_pos(), (int(x), int(y)), cadence=mode)
            move_err = _move_cursor_path(path)
            if move_err is not None:
                return move_err
            hover_settle = (
                random.uniform(0.010, 0.020)
                if mode == "minimal"
                else (random.uniform(0.020, 0.035) if mode == "fast" else random.uniform(0.035, 0.065))
            )
            if _interruptible_sleep(hover_settle):
                return _abort_result()

        for idx, chunk in enumerate(chunks):
            reason = _check_suspended(fresh=False)
            if reason is not None:
                return reason
            _run_cmd(["ydotool", "mousemove", "--wheel", "--", str(dx * chunk), str(dy * chunk)])
            if idx < len(chunks) - 1:
                inter_delay = (
                    random.uniform(0.015, 0.040)
                    if mode == "fast"
                    else random.uniform(0.035, 0.115)
                )
                if _interruptible_sleep(inter_delay):
                    return _abort_result()

    return _maybe_attach_post_screenshot(
        {
            "status": "ok",
            "direction": dir_key,
            "amount": amount,
            "chunks": chunks,
            "cadence": mode,
            "fast": mode in ("fast", "minimal"),
            "position": {"x": int(x), "y": int(y)} if x is not None and y is not None else None,
        },
        screenshot_after_ms=screenshot_after_ms,
        region=screenshot_region,
        max_width=screenshot_max_width,
        image_format="jpeg",
        grid=screenshot_grid,
    )


def _perform_pointer_click(
    x: int,
    y: int,
    mode: str = "minimal",
) -> str | None:
    """Move cursor along Bezier path to exact (x, y) and fire a left click; returns suspension reason or None."""
    reason = _check_suspended(fresh=False)
    if reason is not None:
        return reason
    start = _read_cursor_pos()
    path = generate_bezier_path(start, (x, y), cadence=mode)
    move_err = _move_cursor_path(path)
    if move_err is not None:
        return move_err

    if mode == "minimal":
        pre_click_pause = random.uniform(0.010, 0.020)
    elif mode == "fast":
        pre_click_pause = random.uniform(0.025, 0.050)
    else:
        pre_click_pause = random.uniform(0.080, 0.200)
    if _interruptible_sleep(pre_click_pause):
        return _abort_result()

    reason = _check_suspended(fresh=False)
    if reason is not None:
        return reason
    _run_cmd(["ydotool", "click", _BUTTON_CODES["left"]])
    return None


@mcp.tool(output_schema=None)
def paginate_and_capture(
    key: str | None = None,
    modifiers: str = "",
    click: list[int] | None = None,
    click_text: str | None = None,
    click_region: list[int] | None = None,
    max_steps: Annotated[
        int,
        Field(
            ge=1,
            le=200,
            description="Maximum number of pagination advance steps (1..200).",
        ),
    ] = 30,
    include_initial: bool = True,
    wait_mode: str = "change_then_stable",
    timeout_ms: int = 6000,
    poll_ms: int = 200,
    stable_ms: int = 400,
    change_threshold: float = 0.002,
    settle_ms: int = 250,
    stop_when_unchanged: bool = True,
    consecutive_unchanged_to_stop: int = 1,
    cadence: str = "minimal",
    monitor: str | None = None,
    region: list[int] | None = None,
    max_width: int = 1280,
    image_format: str | None = None,
    quality: int = 82,
    preset: str | None = None,
    grid: bool = False,
    grid_step: int = 100,
    save_dir: str | None = None,
    filename_prefix: str = "frame_",
    return_images: bool | None = None,
) -> str | list[Any]:
    """Advance through paginated UIs (slide decks, PDF viewers, carousels, e-readers) and capture each page in one MCP turn.

    Provide exactly one advance trigger: `key` (+ optional `modifiers`), `click=[x, y]`, or
    `click_text` (+ optional `click_region`). Polls locally per page via `wait_mode`
    ('change_then_stable' | 'stable' | 'fixed'), stops cleanly when unchanged (`stop_when_unchanged=True`),
    optionally writes zero-padded frames atomically to `save_dir` with `return_images=False`,
    and checks STOP_FILE and session lock before every step and inside every poll.
    """
    triggers_set = sum(1 for v in (key, click, click_text) if v is not None)
    if triggers_set != 1:
        raise ValueError("Provide exactly one advance trigger: 'key', 'click', or 'click_text'")

    key_cmd: list[str] | None = None
    if key is not None:
        if not str(key).strip():
            raise ValueError("key must not be empty")
        key_code = resolve_evdev_key(str(key))
        if key_code is None:
            raise ValueError(f"Unsupported key {key!r} for paginate_and_capture")
        mod_codes = resolve_evdev_modifiers(modifiers)
        if mod_codes is None:
            raise ValueError(
                f"Unsupported modifiers {modifiers!r}. Supported: CTRL, SHIFT, ALT, SUPER."
            )
        key_cmd = build_ydotool_key_args(key_code, mod_codes)

    click_pt: tuple[int, int] | None = None
    if click is not None:
        if not isinstance(click, (list, tuple)) or len(click) != 2:
            raise ValueError("click must be a 2-element list [x, y]")
        click_pt = (int(click[0]), int(click[1]))

    clean_click_text: str | None = None
    if click_text is not None:
        clean_click_text = str(click_text).strip()
        if not clean_click_text:
            raise ValueError("click_text must not be empty")
    if click_region is not None:
        if not isinstance(click_region, (list, tuple)) or len(click_region) != 4:
            raise ValueError("click_region must be a 4-element list [x, y, width, height]")
        if int(click_region[2]) <= 0 or int(click_region[3]) <= 0:
            raise ValueError("click_region width and height must be positive integers")

    n_max_steps = int(max_steps)
    if n_max_steps < 1 or n_max_steps > 200:
        raise ValueError("max_steps must be between 1 and 200")

    eff_wait_mode = wait_mode.strip().lower()
    if eff_wait_mode not in ("change_then_stable", "stable", "fixed"):
        raise ValueError("wait_mode must be 'change_then_stable', 'stable', or 'fixed'")

    eff_timeout_ms = max(0, min(int(timeout_ms), 30000))
    eff_poll_ms = max(50, min(int(poll_ms), 2000))
    eff_stable_ms = max(0, min(int(stable_ms), 10000))
    eff_settle_ms = max(0, min(int(settle_ms), 10000))
    thresh = float(change_threshold)
    if thresh <= 0.0 or thresh > 1.0:
        raise ValueError("change_threshold must be in (0, 1]")
    req_unchanged = int(consecutive_unchanged_to_stop)
    if req_unchanged < 1:
        raise ValueError("consecutive_unchanged_to_stop must be >= 1")

    mode = resolve_cadence(cadence)
    _, eff_fmt, _ = _resolve_screenshot_options(
        max_width=max_width,
        image_format=image_format,
        quality=quality,
        preset=preset,
    )
    want_images = (save_dir is None) if return_images is None else bool(return_images)

    save_dir_path: Path | None = None
    clean_prefix = ""
    if save_dir is not None:
        clean_prefix = _validate_filename_prefix(filename_prefix)
        save_dir_path = _validate_save_dir(save_dir)

    ext = _format_to_ext(eff_fmt)
    if save_dir_path is not None and not _allow_overwrite():
        first_file = save_dir_path / f"{clean_prefix}0001.{ext}"
        if first_file.exists() or first_file.is_symlink():
            raise FileExistsError(
                f"Refusing to overwrite existing file {first_file}. "
                "Choose a new filename_prefix/save_dir or set AGENT_CONTROL_ALLOW_OVERWRITE=1 to authorize replacement."
            )

    pre_block = _check_suspended(fresh=True)
    if pre_block is not None:
        early_payload: dict[str, Any] = {
            "status": pre_block,
            "stopped_reason": "aborted" if pre_block == ABORTED_MSG else "session_locked",
            "frames_captured": 0,
            "steps_executed": 0,
            "step_diffs": [],
            "frames": [],
            "agent_stopped": is_stopped(),
        }
        if save_dir_path is not None:
            early_payload["saved_paths"] = []
        return json.dumps(early_payload, indent=2)

    if save_dir_path is not None:
        _ensure_dir_0700(save_dir_path, root=_resolve_capture_root())

    step = max(10, int(grid_step))
    img_objs: list[FastMCPImage] = []
    frame_metas: list[dict[str, Any]] = []
    saved_paths: list[str] = []
    step_diffs: list[float] = []
    steps_executed = 0
    unchanged_streak = 0
    abort_reason: str | None = None
    stopped_reason = "max_steps"

    def _record_frame(
        pil_f: Image.Image,
        tgt_f: dict[str, Any],
        mons_f: list[dict[str, Any]],
        page_step: int,
    ) -> None:
        frame_idx = len(frame_metas)
        frame_save_path = (
            str(save_dir_path / f"{clean_prefix}{frame_idx + 1:04d}.{ext}")
            if save_dir_path is not None
            else None
        )
        img_obj, meta = _encode_screenshot_from_pil(
            img=pil_f,
            target=tgt_f,
            monitors=mons_f,
            max_width=max_width,
            image_format=image_format,
            quality=quality,
            grid=grid,
            grid_step=step,
            preset=preset,
            save_path=frame_save_path,
        )
        meta["frame_index"] = frame_idx
        meta["pagination_step"] = page_step
        if "saved_path" in meta:
            saved_paths.append(str(meta["saved_path"]))
        if want_images:
            img_objs.append(img_obj)
        frame_metas.append(meta)

    target_mon = (
        _try_monitor_at_point(click_pt[0], click_pt[1])
        if click_pt is not None
        else (monitor or "")
    )
    detail = f"Paginate & capture (max {n_max_steps})"

    with _active_action("paginate_and_capture", detail, monitor=target_mon):
        try:
            # Always capture frame 0 as baseline for change/unchanged detection
            reason = _check_suspended(fresh=False)
            if reason is not None:
                abort_reason = reason
            else:
                mons_0 = get_monitors()
                pil_0, _, tgt_0 = _capture_raw_image(
                    monitors=mons_0, monitor=monitor, region=region
                )
                prev_img: Image.Image = pil_0
                if include_initial:
                    _record_frame(pil_0, tgt_0, mons_0, 0)

                for step_idx in range(1, n_max_steps + 1):
                    reason = _check_suspended(fresh=False)
                    if reason is not None:
                        abort_reason = reason
                        break

                    # 1) Fire advance trigger
                    if key_cmd is not None:
                        _run_cmd(key_cmd)
                    elif click_pt is not None:
                        click_err = _perform_pointer_click(
                            click_pt[0], click_pt[1], mode=mode
                        )
                        if click_err is not None:
                            abort_reason = click_err
                            break
                    else:
                        assert clean_click_text is not None
                        ocr_res = _find_text_matches(
                            query=clean_click_text,
                            monitor=monitor,
                            region=click_region if click_region is not None else region,
                        )
                        matches = ocr_res["matches"]
                        if not matches:
                            if step_idx == 1:
                                raise ValueError(
                                    f"paginate_and_capture could not find click_text {clean_click_text!r}"
                                )
                            stopped_reason = "unchanged"
                            break
                        m0 = matches[0]
                        click_err = _perform_pointer_click(
                            int(m0["x"]), int(m0["y"]), mode=mode
                        )
                        if click_err is not None:
                            abort_reason = click_err
                            break

                    steps_executed += 1

                    # 2) Wait / poll for page render & settle
                    cur_img: Image.Image | None = None
                    cur_tgt: dict[str, Any] | None = None
                    cur_mons: list[dict[str, Any]] | None = None

                    if eff_wait_mode == "fixed":
                        if eff_settle_ms > 0 and _interruptible_sleep(eff_settle_ms / 1000.0):
                            abort_reason = _abort_result()
                            break
                        reason = _check_suspended(fresh=False)
                        if reason is not None:
                            abort_reason = reason
                            break
                        cur_mons = get_monitors()
                        cur_img, _, cur_tgt = _capture_raw_image(
                            monitors=cur_mons, monitor=monitor, region=region
                        )
                    else:
                        step_start = time.monotonic()
                        step_deadline = step_start + (eff_timeout_ms / 1000.0)
                        saw_change = eff_wait_mode == "stable"
                        stable_since: float | None = None
                        local_prev: Image.Image | None = None

                        while True:
                            poll_block = _check_suspended(fresh=False)
                            if poll_block is not None:
                                abort_reason = poll_block
                                break
                            cur_mons = get_monitors()
                            cur_img, _, cur_tgt = _capture_raw_image(
                                monitors=cur_mons, monitor=monitor, region=region
                            )
                            now = time.monotonic()

                            poll_done = False
                            if eff_wait_mode == "stable":
                                if local_prev is None:
                                    local_prev = cur_img
                                    stable_since = now
                                    if eff_stable_ms == 0:
                                        poll_done = True
                                else:
                                    ldiff = _image_diff_ratio(local_prev, cur_img)
                                    local_prev = cur_img
                                    if ldiff <= thresh:
                                        if stable_since is None:
                                            stable_since = now
                                        if (now - stable_since) * 1000.0 >= eff_stable_ms:
                                            poll_done = True
                                    else:
                                        stable_since = now
                            else:  # change_then_stable
                                if not saw_change:
                                    bdiff = _image_diff_ratio(prev_img, cur_img)
                                    local_prev = cur_img
                                    if bdiff >= thresh:
                                        saw_change = True
                                        stable_since = now
                                        if eff_stable_ms == 0:
                                            poll_done = True
                                else:
                                    assert local_prev is not None
                                    ldiff = _image_diff_ratio(local_prev, cur_img)
                                    local_prev = cur_img
                                    if ldiff <= thresh:
                                        if stable_since is None:
                                            stable_since = now
                                        if (now - stable_since) * 1000.0 >= eff_stable_ms:
                                            poll_done = True
                                    else:
                                        stable_since = now

                            if poll_done:
                                break
                            remaining = step_deadline - time.monotonic()
                            if remaining <= 0:
                                break
                            if _interruptible_sleep(min(eff_poll_ms / 1000.0, remaining)):
                                abort_reason = _abort_result()
                                break

                        if abort_reason is not None:
                            break

                    assert cur_img is not None and cur_tgt is not None and cur_mons is not None
                    diff = _image_diff_ratio(prev_img, cur_img)
                    step_diffs.append(round(diff, 6))
                    if diff < thresh:
                        unchanged_streak += 1
                        if stop_when_unchanged and unchanged_streak >= req_unchanged:
                            stopped_reason = "unchanged"
                            break
                        if stop_when_unchanged:
                            continue
                    else:
                        unchanged_streak = 0

                    _record_frame(cur_img, cur_tgt, cur_mons, step_idx)
                    prev_img = cur_img
        except _SessionSuspendedError as exc:
            abort_reason = exc.reason_code

    if abort_reason is not None:
        status_str = abort_reason
        stopped_reason = "aborted" if abort_reason == ABORTED_MSG else "session_locked"
    else:
        status_str = "ok"

    payload: dict[str, Any] = {
        "status": status_str,
        "stopped_reason": stopped_reason,
        "frames_captured": len(frame_metas),
        "steps_executed": steps_executed,
        "step_diffs": step_diffs,
        "frames": frame_metas,
        "agent_stopped": is_stopped(),
    }
    if save_dir_path is not None:
        payload["saved_paths"] = saved_paths
    if want_images and img_objs:
        return [*img_objs, json.dumps(payload, indent=2)]
    return json.dumps(payload, indent=2)


@mcp.tool(output_schema=None)
def scroll_and_capture(
    direction: str = "down",
    amount: int = 5,
    steps: Annotated[
        int,
        Field(
            ge=1,
            le=50,
            description="Number of scroll steps (1..25 normally; 1..50 when save_dir is set with return_images=False).",
        ),
    ] = 3,
    x: int | None = None,
    y: int | None = None,
    settle_ms: int = 250,
    include_initial: bool = True,
    stop_when_unchanged: bool = True,
    change_threshold: float = 0.002,
    return_to_start: bool = False,
    stitch: bool = False,
    cadence: str = "minimal",
    monitor: str | None = None,
    region: list[int] | None = None,
    max_width: int = 1024,
    image_format: str | None = None,
    quality: int = 75,
    grid: bool = False,
    grid_step: int = 100,
    preset: str | None = None,
    save_dir: str | None = None,
    filename_prefix: str = "frame_",
    return_images: bool | None = None,
) -> str | list[Any]:
    """Scroll down/up/left/right across multiple steps and capture all frames in a single MCP turn.

    Moves cursor to (x, y) without clicking if provided, optionally captures the initial frame,
    scrolls `steps` times by `amount` (1..25 normally; 1..50 when `save_dir` is set with
    `return_images=False`), stops early when the pane hits its scroll boundary
    (`stop_when_unchanged=True`), optionally writes frames atomically to `save_dir`,
    and optionally stitches frames into one tall composite image.
    """
    pre_block = _check_suspended(fresh=True)
    if pre_block is not None:
        return pre_block

    if (x is None) != (y is None):
        raise ValueError("x and y must be provided together")

    dir_key = direction.strip().lower()
    if dir_key not in _SCROLL_DIRS:
        raise ValueError(f"Unsupported direction '{direction}'. Choose from: up, down, left, right.")
    opp_dir = {"down": "up", "up": "down", "left": "right", "right": "left"}[dir_key]

    amt = int(amount)
    if amt <= 0:
        raise ValueError("amount must be a positive integer")

    want_images = (save_dir is None) if return_images is None else bool(return_images)
    max_allowed_steps = 50 if (save_dir is not None and not want_images) else 25
    n_steps = int(steps)
    if n_steps < 1 or n_steps > max_allowed_steps:
        raise ValueError(
            f"steps must be between 1 and {max_allowed_steps} "
            "(1..25 normally; 1..50 when save_dir is set with return_images=False)"
        )
    settle = int(settle_ms)
    if settle < 0 or settle > 5000:
        raise ValueError("settle_ms must be between 0 and 5000")
    thresh = float(change_threshold)
    if thresh <= 0.0 or thresh > 1.0:
        raise ValueError("change_threshold must be in (0, 1]")

    mode = resolve_cadence(cadence)
    eff_max_width, eff_fmt, eff_quality = _resolve_screenshot_options(
        max_width=max_width,
        image_format=image_format,
        quality=quality,
        preset=preset,
    )
    ext = _format_to_ext(eff_fmt)

    save_dir_path: Path | None = None
    clean_prefix = ""
    if save_dir is not None:
        clean_prefix = _validate_filename_prefix(filename_prefix)
        save_dir_path = _validate_save_dir(save_dir)
        if not _allow_overwrite():
            first_name = f"{clean_prefix}stitched.{ext}" if stitch else f"{clean_prefix}0001.{ext}"
            first_file = save_dir_path / first_name
            if first_file.exists() or first_file.is_symlink():
                raise FileExistsError(
                    f"Refusing to overwrite existing file {first_file}. "
                    "Choose a new filename_prefix/save_dir or set AGENT_CONTROL_ALLOW_OVERWRITE=1 to authorize replacement."
                )
        _ensure_dir_0700(save_dir_path, root=_resolve_capture_root())

    dx, dy = _SCROLL_DIRS[dir_key]
    odx, ody = _SCROLL_DIRS[opp_dir]
    target_mon = _try_monitor_at_point(int(x), int(y)) if x is not None and y is not None else ""
    detail = f"Scroll & capture {dir_key} x{amt} ({n_steps} steps)"

    frames: list[tuple[Image.Image, dict[str, Any], list[dict[str, Any]], int]] = []
    step_diffs: list[float] = []
    executed_scrolls = 0
    stopped_early = False

    def _run_scroll_burst(step_dx: int, step_dy: int) -> str | None:
        chunks = plan_scroll_chunks(amt, cadence=mode)
        for c_idx, chunk in enumerate(chunks):
            reason = _check_suspended(fresh=False)
            if reason is not None:
                return reason
            _run_cmd(["ydotool", "mousemove", "--wheel", "--", str(step_dx * chunk), str(step_dy * chunk)])
            if c_idx < len(chunks) - 1:
                inter_delay = (
                    random.uniform(0.015, 0.040)
                    if mode == "fast"
                    else random.uniform(0.035, 0.115)
                )
                if _interruptible_sleep(inter_delay):
                    return _abort_result()
        return None

    with _active_action("scroll_and_capture", detail, monitor=target_mon):
        try:
            if x is not None and y is not None:
                path = generate_bezier_path(_read_cursor_pos(), (int(x), int(y)), cadence=mode)
                move_err = _move_cursor_path(path)
                if move_err is not None:
                    return move_err
                hover_settle = (
                    random.uniform(0.010, 0.020)
                    if mode == "minimal"
                    else (random.uniform(0.020, 0.035) if mode == "fast" else random.uniform(0.035, 0.065))
                )
                if _interruptible_sleep(hover_settle):
                    return _abort_result()

            if include_initial:
                reason = _check_suspended(fresh=False)
                if reason is not None:
                    return reason
                mons_0 = get_monitors()
                pil_0, _, tgt_0 = _capture_raw_image(monitors=mons_0, monitor=monitor, region=region)
                frames.append((pil_0, tgt_0, mons_0, 0))

            prev_img: Image.Image | None = frames[-1][0] if frames else None
            for step_idx in range(1, n_steps + 1):
                burst_err = _run_scroll_burst(dx, dy)
                if burst_err is not None:
                    return burst_err
                executed_scrolls += 1
                if settle > 0 and _interruptible_sleep(settle / 1000.0):
                    return _abort_result()
                reason = _check_suspended(fresh=False)
                if reason is not None:
                    return reason

                mons_i = get_monitors()
                pil_i, _, tgt_i = _capture_raw_image(monitors=mons_i, monitor=monitor, region=region)
                if prev_img is not None:
                    diff = _image_diff_ratio(prev_img, pil_i)
                    step_diffs.append(round(diff, 6))
                    if stop_when_unchanged and diff < thresh:
                        stopped_early = True
                        break
                frames.append((pil_i, tgt_i, mons_i, step_idx))
                prev_img = pil_i

            if return_to_start and executed_scrolls > 0:
                for r_idx in range(executed_scrolls):
                    burst_err = _run_scroll_burst(odx, ody)
                    if burst_err is not None:
                        return burst_err
                    if r_idx < executed_scrolls - 1 and _interruptible_sleep(0.03):
                        return _abort_result()
        except _SessionSuspendedError as exc:
            return exc.reason_code

    step = max(10, int(grid_step))
    ext = _format_to_ext(eff_fmt)
    if not stitch:
        img_objs: list[FastMCPImage] = []
        frame_metas: list[dict[str, Any]] = []
        saved_paths: list[str] = []
        for idx, (pil_f, tgt_f, mons_f, s_idx) in enumerate(frames):
            frame_save_path = (
                str(save_dir_path / f"{clean_prefix}{idx + 1:04d}.{ext}")
                if save_dir_path is not None
                else None
            )
            img_obj, meta = _encode_screenshot_from_pil(
                img=pil_f,
                target=tgt_f,
                monitors=mons_f,
                max_width=max_width,
                image_format=image_format,
                quality=quality,
                grid=grid,
                grid_step=step,
                preset=preset,
                save_path=frame_save_path,
            )
            meta["frame_index"] = idx
            meta["scroll_step"] = s_idx
            if "saved_path" in meta:
                saved_paths.append(str(meta["saved_path"]))
            if want_images:
                img_objs.append(img_obj)
            frame_metas.append(meta)

        summary: dict[str, Any] = {
            "status": "ok",
            "direction": dir_key,
            "amount": amt,
            "steps_requested": n_steps,
            "scrolls_executed": executed_scrolls,
            "frames_captured": len(frame_metas),
            "stopped_early": stopped_early,
            "returned_to_start": bool(return_to_start and executed_scrolls > 0),
            "stitched": False,
            "cadence": mode,
            "position": {"x": int(x), "y": int(y)} if x is not None and y is not None else None,
            "step_diffs": step_diffs,
            "total_bytes": sum(int(m["file_size_bytes"]) for m in frame_metas),
            "frames": frame_metas,
        }
        if save_dir_path is not None:
            summary["saved_paths"] = saved_paths
        if want_images:
            return [*img_objs, json.dumps(summary, indent=2)]
        return json.dumps(summary, indent=2)

    # Stitched mode: stack resized frames with header bars into one image
    header_h = 22
    font = ImageFont.load_default(size=12)
    base_w = frames[0][0].width
    target_w = eff_max_width if (eff_max_width > 0 and base_w > eff_max_width) else base_w

    rendered_panels: list[Image.Image] = []
    frame_offsets: list[dict[str, Any]] = []
    y_cursor = 0
    for idx, (pil_f, tgt_f, _mons_f, s_idx) in enumerate(frames):
        if pil_f.width != target_w:
            panel_h = max(1, round(pil_f.height * (target_w / pil_f.width)))
            panel = pil_f.resize((target_w, panel_h), Image.Resampling.LANCZOS)
        else:
            panel = pil_f.copy()
            panel_h = panel.height

        if grid:
            panel = draw_coordinate_grid(
                panel,
                origin_x=tgt_f["origin_x"],
                origin_y=tgt_f["origin_y"],
                logical_width=tgt_f["logical_width"],
                logical_height=tgt_f["logical_height"],
                grid_step=step,
            )

        header = Image.new("RGB", (target_w, header_h), (24, 26, 32))
        hdraw = ImageDraw.Draw(header)
        hdraw.text((8, 4), f"Frame {idx} (scroll step {s_idx})", fill=(240, 240, 245), font=font)
        rendered_panels.append(header)
        rendered_panels.append(panel.convert("RGB"))
        frame_offsets.append(
            {
                "frame_index": idx,
                "scroll_step": s_idx,
                "stitched_y": y_cursor + header_h,
                "panel_width": target_w,
                "panel_height": panel_h,
                "origin_x": tgt_f["origin_x"],
                "origin_y": tgt_f["origin_y"],
                "logical_width": tgt_f["logical_width"],
                "logical_height": tgt_f["logical_height"],
            }
        )
        y_cursor += header_h + panel_h

    canvas = Image.new("RGB", (target_w, max(1, y_cursor)), (18, 18, 22))
    paste_y = 0
    for part in rendered_panels:
        canvas.paste(part, (0, paste_y))
        paste_y += part.height

    out_buf = io.BytesIO()
    if eff_fmt == "jpeg":
        canvas.save(out_buf, format="JPEG", quality=eff_quality, optimize=True)
    elif eff_fmt == "webp":
        canvas.save(out_buf, format="WEBP", quality=eff_quality, method=4)
    else:
        canvas.save(out_buf, format="PNG", optimize=True)
    encoded = out_buf.getvalue()

    stitched_saved_path: str | None = None
    if save_dir_path is not None:
        stitched_saved_path = _atomic_write_bytes(
            save_dir_path / f"{clean_prefix}stitched.{ext}",
            encoded,
        )

    stitched_summary: dict[str, Any] = {
        "status": "ok",
        "direction": dir_key,
        "amount": amt,
        "steps_requested": n_steps,
        "scrolls_executed": executed_scrolls,
        "frames_captured": len(frames),
        "stopped_early": stopped_early,
        "returned_to_start": bool(return_to_start and executed_scrolls > 0),
        "stitched": True,
        "image_width": canvas.width,
        "image_height": canvas.height,
        "image_format": eff_fmt,
        "file_size_bytes": len(encoded),
        "cadence": mode,
        "position": {"x": int(x), "y": int(y)} if x is not None and y is not None else None,
        "step_diffs": step_diffs,
        "frames": frame_offsets,
    }
    if stitched_saved_path is not None:
        stitched_summary["saved_path"] = stitched_saved_path
        stitched_summary["saved_paths"] = [stitched_saved_path]
    if want_images:
        return [FastMCPImage(data=encoded, format=eff_fmt), json.dumps(stitched_summary, indent=2)]
    return json.dumps(stitched_summary, indent=2)


def _wait_for_impl(
    mode: str = "auto",
    text: str | None = None,
    any_of: list[str] | None = None,
    gone: bool = False,
    timeout_ms: int = 4000,
    poll_ms: int = 200,
    stable_ms: int = 400,
    change_threshold: float = 0.002,
    monitor: str | None = None,
    region: list[int] | None = None,
    window: str | None = None,
    workspace: str | None = None,
    case_sensitive: bool = False,
    match_mode: str = "contains",
    min_confidence: float = 30.0,
    return_screenshot: bool = False,
    screenshot_max_width: int = 1280,
    screenshot_format: str | None = None,
    screenshot_quality: int = 82,
    screenshot_grid: bool = False,
    screenshot_grid_step: int = 100,
    screenshot_preset: str | None = None,
    preprocess: str = "auto",
    normalize_separators: bool = True,
    screenshot_save_path: str | None = None,
) -> tuple[dict[str, Any], FastMCPImage | None] | str:
    """Poll locally for OCR text, pixel change, or UI settle; returns suspension reason string if halted/locked."""
    pre_block = _check_suspended(fresh=True)
    if pre_block is not None:
        return pre_block

    raw_mode = mode.strip().lower()
    if raw_mode not in ("auto", "text", "change", "stable", "change_then_stable"):
        raise ValueError("mode must be 'auto', 'text', 'change', 'stable', or 'change_then_stable'")
    prep_mode = preprocess.strip().lower()
    if prep_mode not in _OCR_PREPROCESS_MODES:
        raise ValueError(
            "preprocess must be 'auto', 'none', 'invert', 'upscale', or 'invert+upscale'"
        )
    if screenshot_save_path is not None:
        _validate_save_path(screenshot_save_path)

    queries: list[str] = []
    if text is not None:
        clean_t = text.strip()
        if not clean_t:
            raise ValueError("text must not be empty")
        queries.append(clean_t)
    if any_of is not None:
        if not isinstance(any_of, (list, tuple)):
            raise ValueError("any_of must be a list of strings")
        for item in any_of:
            clean_item = str(item).strip()
            if not clean_item:
                raise ValueError("any_of entries must not be empty")
            queries.append(clean_item)

    eff_mode = ("text" if queries else "stable") if raw_mode == "auto" else raw_mode
    if eff_mode == "text" and not queries:
        raise ValueError("wait_for(mode='text') requires text or non-empty any_of")

    eff_timeout_ms = max(0, min(int(timeout_ms), 30000))
    eff_poll_ms = max(50, min(int(poll_ms), 2000))
    eff_stable_ms = max(0, min(int(stable_ms), 10000))
    eff_thresh = float(change_threshold)
    if eff_thresh <= 0.0 or eff_thresh > 1.0:
        raise ValueError("change_threshold must be in (0, 1]")

    inferred_fmt = _infer_format_from_path(screenshot_save_path)
    if screenshot_format is not None:
        eff_ss_format: str | None = screenshot_format
    elif screenshot_preset is not None:
        eff_ss_format = None
    elif inferred_fmt is not None:
        eff_ss_format = inferred_fmt
    else:
        eff_ss_format = "jpeg"

    if return_screenshot or screenshot_save_path is not None:
        _resolve_screenshot_options(
            max_width=screenshot_max_width,
            image_format=eff_ss_format,
            quality=screenshot_quality,
            preset=screenshot_preset,
        )

    start_t = time.monotonic()
    deadline = start_t + (eff_timeout_ms / 1000.0)
    polls = 0
    ocr_runs = 0
    baseline_img: Image.Image | None = None
    prev_img: Image.Image | None = None
    last_ocr_raw_img: Image.Image | None = None
    last_ocr_proc_img: Image.Image | None = None
    last_tsv_text: str = ""
    saw_change = eff_mode != "change_then_stable"
    stable_since: float | None = None
    latest_img: Image.Image | None = None
    latest_tgt: dict[str, Any] | None = None
    latest_mons: list[dict[str, Any]] | None = None
    matched_query: str | None = None
    matched_items: list[dict[str, Any]] = []
    last_diff = 0.0
    timed_out = False

    while True:
        poll_block = _check_suspended(fresh=False)
        if poll_block is not None:
            return poll_block
        polls += 1
        now = time.monotonic()

        try:
            mons = get_monitors()
            pil_img, raw_png, tgt = _capture_raw_image(
                monitors=mons,
                monitor=monitor,
                region=region,
                window=window,
                workspace=workspace,
            )
        except _SessionSuspendedError as exc:
            return exc.reason_code
        latest_img, latest_tgt, latest_mons = pil_img, tgt, mons

        done = False
        if eff_mode == "text":
            if last_ocr_raw_img is not None and _image_diff_ratio(last_ocr_raw_img, pil_img, pixel_delta=4) == 0.0:
                tsv_text = last_tsv_text
                ocr_img = last_ocr_proc_img if last_ocr_proc_img is not None else pil_img
            else:
                ocr_img, _, used_label = _preprocess_image_for_ocr(
                    pil_img, preprocess=prep_mode, allow_upscale=True
                )
                tsv_text = _ocr_tsv_for_image(
                    ocr_img, raw_png=raw_png if used_label == "none" else None
                )
                last_ocr_raw_img = pil_img
                last_ocr_proc_img = ocr_img
                last_tsv_text = tsv_text
                ocr_runs += 1

            any_hit = False
            for q in queries:
                hits, _ = _filter_and_annotate_ocr_matches(
                    tsv_text=tsv_text,
                    pil_img=pil_img,
                    target=tgt,
                    query=q,
                    case_sensitive=case_sensitive,
                    match_mode=match_mode,
                    min_confidence=min_confidence,
                    ocr_img=ocr_img,
                    normalize_separators=normalize_separators,
                )
                if hits:
                    any_hit = True
                    if not gone:
                        matched_query = q
                        matched_items = hits
                        done = True
                        break
            if gone and not any_hit:
                done = True
        elif eff_mode == "change":
            if baseline_img is None:
                baseline_img = pil_img
            else:
                last_diff = _image_diff_ratio(baseline_img, pil_img)
                if last_diff >= eff_thresh:
                    done = True
        elif eff_mode == "stable":
            if prev_img is None:
                prev_img = pil_img
                stable_since = now
                if eff_stable_ms == 0:
                    done = True
            else:
                last_diff = _image_diff_ratio(prev_img, pil_img)
                prev_img = pil_img
                if last_diff <= eff_thresh:
                    if stable_since is None:
                        stable_since = now
                    if (now - stable_since) * 1000.0 >= eff_stable_ms:
                        done = True
                else:
                    stable_since = now
        else:  # change_then_stable
            if baseline_img is None:
                baseline_img = pil_img
                prev_img = pil_img
            elif not saw_change:
                last_diff = _image_diff_ratio(baseline_img, pil_img)
                prev_img = pil_img
                if last_diff >= eff_thresh:
                    saw_change = True
                    stable_since = now
                    if eff_stable_ms == 0:
                        done = True
            else:
                assert prev_img is not None
                last_diff = _image_diff_ratio(prev_img, pil_img)
                prev_img = pil_img
                if last_diff <= eff_thresh:
                    if stable_since is None:
                        stable_since = now
                    if (now - stable_since) * 1000.0 >= eff_stable_ms:
                        done = True
                else:
                    stable_since = now

        if done:
            break

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            timed_out = True
            break
        if _interruptible_sleep(min(eff_poll_ms / 1000.0, remaining)):
            return _abort_result()

    elapsed_ms = max(0, round((time.monotonic() - start_t) * 1000))
    result: dict[str, Any] = {
        "status": "timeout" if timed_out else "ok",
        "mode": eff_mode,
        "matched": not timed_out,
        "elapsed_ms": elapsed_ms,
        "polls": polls,
        "ocr_runs": ocr_runs,
        "last_diff_ratio": round(last_diff, 6),
    }
    if eff_mode == "text":
        result["queries"] = queries
        result["gone"] = bool(gone)
        result["matched_query"] = matched_query
        result["matches"] = matched_items
    elif eff_mode == "change_then_stable":
        result["saw_change"] = saw_change

    img_obj: FastMCPImage | None = None
    if (
        (return_screenshot or screenshot_save_path is not None)
        and latest_img is not None
        and latest_tgt is not None
        and latest_mons is not None
    ):
        encoded_img, ss_meta = _encode_screenshot_from_pil(
            img=latest_img,
            target=latest_tgt,
            monitors=latest_mons,
            max_width=screenshot_max_width,
            image_format=eff_ss_format,
            quality=screenshot_quality,
            grid=screenshot_grid,
            grid_step=screenshot_grid_step,
            preset=screenshot_preset,
            save_path=screenshot_save_path,
        )
        result["screenshot"] = ss_meta
        if return_screenshot:
            img_obj = encoded_img

    return result, img_obj


@mcp.tool(output_schema=None)
def wait_for(
    mode: str = "auto",
    text: str | None = None,
    any_of: list[str] | None = None,
    gone: bool = False,
    timeout_ms: int = 4000,
    poll_ms: int = 200,
    stable_ms: int = 400,
    change_threshold: float = 0.002,
    monitor: str | None = None,
    region: list[int] | None = None,
    window: str | None = None,
    workspace: str | None = None,
    case_sensitive: bool = False,
    match_mode: str = "contains",
    min_confidence: float = 30.0,
    return_screenshot: bool = False,
    screenshot_max_width: int = 1280,
    screenshot_format: str | None = None,
    screenshot_quality: int = 82,
    screenshot_grid: bool = False,
    screenshot_grid_step: int = 100,
    screenshot_preset: str | None = None,
    preprocess: str = "auto",
    normalize_separators: bool = True,
    screenshot_save_path: str | None = None,
) -> str | list[Any]:
    """Poll locally until OCR text appears/disappears, pixels change, or the UI settles.

    Replaces conservative fixed delays with immediate local polling inside the MCP server:
      - mode='auto': uses 'text' if text/any_of is provided, else 'stable'.
      - mode='text': waits for `text` or any entry in `any_of` (or absence when `gone=True`),
        skipping duplicate tesseract runs when consecutive frames are pixel-identical, and using
        `preprocess` ('auto' dark-mode inversion + small-crop 2x upscale) and `normalize_separators`.
      - mode='change': waits until diff ratio vs. initial baseline >= `change_threshold`.
      - mode='stable': waits until consecutive frames stay <= `change_threshold` for `stable_ms`.
      - mode='change_then_stable': waits for a UI transition and then for it to finish settling.
    Returns status='ok' or status='timeout' (never throws on timeout). Pass `screenshot_save_path`
    to write the final frame atomically to disk (omits the image attachment unless `return_screenshot=True`).
    """
    out = _wait_for_impl(
        mode=mode,
        text=text,
        any_of=any_of,
        gone=gone,
        timeout_ms=timeout_ms,
        poll_ms=poll_ms,
        stable_ms=stable_ms,
        change_threshold=change_threshold,
        monitor=monitor,
        region=region,
        window=window,
        workspace=workspace,
        case_sensitive=case_sensitive,
        match_mode=match_mode,
        min_confidence=min_confidence,
        return_screenshot=return_screenshot,
        screenshot_max_width=screenshot_max_width,
        screenshot_format=screenshot_format,
        screenshot_quality=screenshot_quality,
        screenshot_grid=screenshot_grid,
        screenshot_grid_step=screenshot_grid_step,
        screenshot_preset=screenshot_preset,
        preprocess=preprocess,
        normalize_separators=normalize_separators,
        screenshot_save_path=screenshot_save_path,
    )
    if isinstance(out, str):
        return out
    result, img_obj = out
    if img_obj is not None:
        return [img_obj, json.dumps(result, indent=2)]
    return json.dumps(result, indent=2)


@mcp.tool(output_schema=None)
def click_and_type(
    x: int,
    y: int,
    text: str,
    button: str = "left",
    double_click: bool = False,
    clear_existing: bool = False,
    submit: bool = False,
    use_paste: bool = False,
    fast: bool = False,
    cadence: str | None = None,
    screenshot_after_ms: int | None = None,
    screenshot_region: list[int] | None = None,
    screenshot_max_width: int = 1280,
    screenshot_grid: bool = False,
) -> str | list[Any]:
    """Click exact (x, y), optionally clear existing text, type or paste text, and optionally press Enter.

    Reduces multi-step form entry from 3-5 MCP round-trips into one interruptible call.
    """
    pre_block = _check_suspended(fresh=True)
    if pre_block is not None:
        return pre_block

    mode = resolve_cadence(cadence, fast)
    click_res = move_and_click(
        x=x,
        y=y,
        button=button,
        double_click=double_click,
        cadence=mode,
    )
    if click_res in _SUSPENDED_MSGS:
        return click_res

    assert isinstance(click_res, str)
    settle_pause = (
        random.uniform(0.012, 0.025)
        if mode == "minimal"
        else (random.uniform(0.025, 0.050) if mode == "fast" else random.uniform(0.050, 0.090))
    )
    if _interruptible_sleep(settle_pause):
        return _abort_result()

    if clear_existing:
        reason = _check_suspended(fresh=False)
        if reason is not None:
            return reason
        _run_cmd(build_ydotool_key_args(_KEY_CODES["a"], [_MOD_CODES["CTRL"]]))
        if _interruptible_sleep(random.uniform(0.015, 0.030) if mode == "minimal" else random.uniform(0.030, 0.060)):
            return _abort_result()
        reason = _check_suspended(fresh=False)
        if reason is not None:
            return reason
        _run_cmd(build_ydotool_key_args(_KEY_CODES["backspace"], []))
        if _interruptible_sleep(random.uniform(0.015, 0.030) if mode == "minimal" else random.uniform(0.030, 0.060)):
            return _abort_result()

    text_res = paste_text(text) if use_paste else type_text(text, cadence=mode)
    if text_res in _SUSPENDED_MSGS:
        return text_res

    if submit:
        submit_pause = (
            random.uniform(0.012, 0.025)
            if mode == "minimal"
            else (random.uniform(0.025, 0.050) if mode == "fast" else random.uniform(0.035, 0.075))
        )
        if _interruptible_sleep(submit_pause):
            return _abort_result()
        reason = _check_suspended(fresh=False)
        if reason is not None:
            return reason
        _run_cmd(build_ydotool_key_args(_KEY_CODES["enter"], []))

    return _maybe_attach_post_screenshot(
        {
            "status": "ok",
            "click": json.loads(click_res),
            "text_result": json.loads(text_res),
            "cleared_existing": clear_existing,
            "submitted": submit,
            "used_paste": use_paste,
            "fast": mode in ("fast", "minimal"),
            "cadence": mode,
        },
        screenshot_after_ms=screenshot_after_ms,
        region=screenshot_region,
        max_width=screenshot_max_width,
        image_format="jpeg",
        grid=screenshot_grid,
    )


_SUPPORTED_MACRO_ACTIONS = (
    "click",
    "click_text",
    "drag",
    "type",
    "paste",
    "key",
    "hotkey",
    "scroll",
    "sleep",
    "wait_for",
    "screenshot",
    "switch_workspace",
    "focus_window",
)


@mcp.tool(output_schema=None)
def run_actions(
    steps: list[dict[str, Any]],
    default_cadence: str | None = None,
    screenshot_after_ms: int | None = None,
    screenshot_monitor: str | None = None,
    screenshot_region: list[int] | None = None,
    screenshot_max_width: int = 1280,
    screenshot_format: str | None = None,
    screenshot_quality: int = 82,
    screenshot_grid: bool = False,
    screenshot_grid_step: int = 100,
    screenshot_preset: str | None = None,
    restore_workspace: bool = False,
    screenshot_save_path: str | None = None,
    return_screenshot: bool | None = None,
) -> str | list[Any]:
    """Execute a batch macro of desktop actions in a single MCP turn, checking STOP_FILE ($XDG_RUNTIME_DIR/agent-control/stop) before every step.

    Supported step dicts (keyed by "action"):
      - {"action": "click", "x": int, "y": int, ...optional button/double_click/fast/cadence}
      - {"action": "click_text", "query": str, ...optional region/monitor/near/below_text/above_text/occurrence/match_mode/case_sensitive/preprocess/normalize_separators/button/double_click/fast/cadence}
      - {"action": "drag", "start_x": int, "start_y": int, "end_x": int, "end_y": int, ...optional button/fast/cadence/hold_ms}
      - {"action": "type", "text": str, ...optional fast/cadence}
      - {"action": "paste", "text": str, ...optional restore_clipboard}
      - {"action": "key", "key": str, ...optional modifiers/repeat}
      - {"action": "hotkey", "modifiers": str, "key": str, ...optional window}
      - {"action": "scroll", "direction": str, "amount": int, ...optional x/y/fast/cadence}
      - {"action": "sleep", "ms": int}
      - {"action": "wait_for", ...optional mode/text/any_of/gone/timeout_ms/poll_ms/stable_ms/change_threshold/region/monitor/preprocess/normalize_separators/screenshot_save_path/fail_on_timeout}
      - {"action": "screenshot", ...optional region/monitor/window/workspace/after_ms/max_width/image_format/quality/preset/grid/grid_step/save_path/return_image}
      - {"action": "switch_workspace", "workspace": str, ...optional monitor}
      - {"action": "focus_window", ...optional address/window_class/title}

    Set `restore_workspace=True` to snapshot the active workspace/monitor before running, capture any
    post-action verification screenshot on the target workspace, and automatically restore the user's
    original workspace/monitor afterward (skipped if halted via kill-switch or session lock).
    Pass `screenshot_save_path` to save the post-action screenshot atomically to disk (omits the image
    attachment unless `return_screenshot=True`).
    """
    pre_block = _check_suspended(fresh=True)
    if pre_block is not None:
        return pre_block
    if not isinstance(steps, list) or not steps:
        raise ValueError("steps must be a non-empty list of action objects")
    if default_cadence is not None:
        resolve_cadence(default_cadence)
    if screenshot_save_path is not None:
        _validate_save_path(screenshot_save_path)

    restore_target: dict[str, str] | None = None
    if restore_workspace:
        pre_monitors = get_monitors()
        focused_mon = next((m for m in pre_monitors if m.get("focused")), pre_monitors[0])
        ws_val = focused_mon.get("active_workspace")
        if ws_val is not None and str(ws_val).strip():
            restore_target = {
                "monitor": str(focused_mon["name"]),
                "workspace": str(ws_val),
                "multi_monitor": "1" if len(pre_monitors) > 1 else "0",
            }

    step_results: list[dict[str, Any]] = []
    attached_images: list[FastMCPImage] = []
    abort_reason: str | None = None
    post_output: str | list[Any] | None = None

    try:
        for idx, step in enumerate(steps):
            step_block = _check_suspended(fresh=False)
            if step_block is not None:
                abort_reason = step_block
                break
            if not isinstance(step, dict) or not step.get("action"):
                raise ValueError(f"Step {idx} must be an object with an 'action' field")

            action = str(step["action"]).strip().lower()
            step_cadence = step.get("cadence", default_cadence)
            res_str: str | list[Any]
            if action == "click":
                res_str = move_and_click(
                    x=int(step["x"]),
                    y=int(step["y"]),
                    button=str(step.get("button", "left")),
                    double_click=bool(step.get("double_click", False)),
                    fast=bool(step.get("fast", False)),
                    cadence=step_cadence,
                )
            elif action == "click_text":
                try:
                    ocr = _find_text_matches(
                        query=str(step["query"]),
                        monitor=step.get("monitor"),
                        region=step.get("region"),
                        case_sensitive=bool(step.get("case_sensitive", False)),
                        match_mode=str(step.get("match_mode", "contains")),
                        min_confidence=float(step.get("min_confidence", 30.0)),
                        near=step.get("near"),
                        below_text=step.get("below_text"),
                        above_text=step.get("above_text"),
                        preprocess=str(step.get("preprocess", "auto")),
                        normalize_separators=bool(step.get("normalize_separators", True)),
                    )
                except _SessionSuspendedError as exc:
                    abort_reason = exc.reason_code
                    break
                occ = int(step.get("occurrence", 0))
                matches = ocr["matches"]
                if occ < 0 or occ >= len(matches):
                    anchor_hint = (
                        f" (missing anchor: {ocr['anchor_missing']})"
                        if ocr.get("anchor_missing")
                        else ""
                    )
                    raise ValueError(
                        f"click_text step {idx} could not find occurrence {occ} for {step['query']!r} "
                        f"(found {len(matches)} matches){anchor_hint}"
                    )
                match = matches[occ]
                res_str = move_and_click(
                    x=int(match["x"]),
                    y=int(match["y"]),
                    button=str(step.get("button", "left")),
                    double_click=bool(step.get("double_click", False)),
                    fast=bool(step.get("fast", False)),
                    cadence=step_cadence,
                )
                if res_str not in _SUSPENDED_MSGS:
                    assert isinstance(res_str, str)
                    click_data = json.loads(res_str)
                    click_data["matched"] = match
                    click_data["total_matches"] = len(matches)
                    res_str = json.dumps(click_data)
            elif action == "drag":
                res_str = drag(
                    start_x=int(step["start_x"]),
                    start_y=int(step["start_y"]),
                    end_x=int(step["end_x"]),
                    end_y=int(step["end_y"]),
                    button=str(step.get("button", "left")),
                    fast=bool(step.get("fast", False)),
                    cadence=step_cadence,
                    hold_ms=int(step.get("hold_ms", 60)),
                )
            elif action == "type":
                res_str = type_text(
                    text=str(step["text"]),
                    fast=bool(step.get("fast", False)),
                    cadence=step_cadence,
                )
            elif action == "paste":
                res_str = paste_text(
                    text=str(step["text"]),
                    restore_clipboard=bool(step.get("restore_clipboard", False)),
                )
            elif action == "key":
                res_str = press_key(
                    key=str(step["key"]),
                    modifiers=str(step.get("modifiers", "")),
                    repeat=int(step.get("repeat", 1)),
                )
            elif action == "hotkey":
                res_str = hotkey(
                    modifiers=str(step.get("modifiers", "")),
                    key=str(step["key"]),
                    window=str(step.get("window", "activewindow")),
                )
            elif action == "scroll":
                res_str = scroll(
                    direction=str(step["direction"]),
                    amount=int(step["amount"]),
                    x=int(step["x"]) if step.get("x") is not None else None,
                    y=int(step["y"]) if step.get("y") is not None else None,
                    fast=bool(step.get("fast", False)),
                    cadence=step_cadence,
                )
            elif action == "sleep":
                ms = min(max(0, int(step["ms"])), 10000)
                if _interruptible_sleep(ms / 1000.0):
                    abort_reason = _abort_result()
                    break
                res_str = json.dumps({"status": "ok", "slept_ms": ms})
            elif action == "wait_for":
                wf_out = _wait_for_impl(
                    mode=str(step.get("mode", "auto")),
                    text=step.get("text"),
                    any_of=step.get("any_of"),
                    gone=bool(step.get("gone", False)),
                    timeout_ms=int(step.get("timeout_ms", 4000)),
                    poll_ms=int(step.get("poll_ms", 200)),
                    stable_ms=int(step.get("stable_ms", 400)),
                    change_threshold=float(step.get("change_threshold", 0.002)),
                    monitor=step.get("monitor"),
                    region=step.get("region"),
                    window=step.get("window"),
                    workspace=step.get("workspace"),
                    case_sensitive=bool(step.get("case_sensitive", False)),
                    match_mode=str(step.get("match_mode", "contains")),
                    min_confidence=float(step.get("min_confidence", 30.0)),
                    return_screenshot=False,
                    preprocess=str(step.get("preprocess", "auto")),
                    normalize_separators=bool(step.get("normalize_separators", True)),
                    screenshot_save_path=step.get("screenshot_save_path"),
                )
                if isinstance(wf_out, str):
                    abort_reason = wf_out
                    break
                wf_dict, _ = wf_out
                if step.get("fail_on_timeout", False) and wf_dict.get("status") == "timeout":
                    raise RuntimeError(
                        f"wait_for step {idx} timed out after {wf_dict['elapsed_ms']}ms"
                    )
                res_str = json.dumps(wf_dict)
            elif action == "screenshot":
                step_save_path = step.get("save_path")
                step_fmt = step.get("image_format")
                step_preset = step.get("preset")
                if step_fmt is None and step_preset is None and step_save_path is not None:
                    step_fmt = _infer_format_from_path(str(step_save_path))
                ss_out = _capture_screenshot_parts(
                    max_width=int(step.get("max_width", 1280)),
                    monitor=step.get("monitor"),
                    region=step.get("region"),
                    after_ms=int(step.get("after_ms", 0)),
                    image_format=step_fmt,
                    quality=int(step.get("quality", 82)),
                    grid=bool(step.get("grid", False)),
                    grid_step=int(step.get("grid_step", 100)),
                    interruptible=True,
                    window=step.get("window"),
                    workspace=step.get("workspace"),
                    preset=step_preset,
                    save_path=str(step_save_path) if step_save_path is not None else None,
                )
                if isinstance(ss_out, str):
                    abort_reason = ss_out
                    break
                ss_img, ss_meta = ss_out
                step_want_img = (
                    (step_save_path is None)
                    if step.get("return_image") is None
                    else bool(step.get("return_image"))
                )
                if step_want_img:
                    attached_images.append(ss_img)
                res_str = json.dumps(ss_meta)
            elif action == "switch_workspace":
                res_str = switch_workspace(
                    workspace=str(step["workspace"]),
                    monitor=step.get("monitor"),
                )
            elif action == "focus_window":
                res_str = focus_window(
                    address=step.get("address"),
                    window_class=step.get("window_class"),
                    title=step.get("title"),
                )
            else:
                raise ValueError(
                    f"Unknown macro action {action!r} at step {idx}. "
                    f"Supported: {', '.join(_SUPPORTED_MACRO_ACTIONS)}"
                )

            if isinstance(res_str, str) and res_str in _SUSPENDED_MSGS:
                abort_reason = res_str
                break
            assert isinstance(res_str, str)
            step_results.append({"step": idx, "action": action, "result": json.loads(res_str)})

        if abort_reason is None:
            result_payload: dict[str, Any] = {
                "status": "ok",
                "steps_executed": len(step_results),
                "results": step_results,
            }
            if restore_target is not None:
                result_payload["workspace_restored"] = {
                    "monitor": restore_target["monitor"],
                    "workspace": restore_target["workspace"],
                }
            if screenshot_after_ms is not None or screenshot_save_path is not None:
                inferred_post_fmt = _infer_format_from_path(screenshot_save_path)
                if screenshot_format is not None:
                    eff_ss_format: str | None = screenshot_format
                elif screenshot_preset is not None:
                    eff_ss_format = None
                elif inferred_post_fmt is not None:
                    eff_ss_format = inferred_post_fmt
                else:
                    eff_ss_format = "jpeg"
                post_ss = _capture_screenshot_parts(
                    max_width=screenshot_max_width,
                    monitor=screenshot_monitor,
                    region=screenshot_region,
                    after_ms=0 if screenshot_after_ms is None else screenshot_after_ms,
                    image_format=eff_ss_format,
                    quality=screenshot_quality,
                    grid=screenshot_grid,
                    grid_step=screenshot_grid_step,
                    interruptible=True,
                    preset=screenshot_preset,
                    save_path=screenshot_save_path,
                )
                if isinstance(post_ss, str):
                    abort_reason = post_ss
                else:
                    post_img, post_meta = post_ss
                    result_payload["screenshot"] = post_meta
                    want_post_img = (
                        (screenshot_save_path is None)
                        if return_screenshot is None
                        else bool(return_screenshot)
                    )
                    if want_post_img:
                        attached_images.append(post_img)
            if abort_reason is None:
                payload_json = json.dumps(result_payload, indent=2)
                if attached_images:
                    post_output = [*attached_images, payload_json]
                else:
                    post_output = payload_json
    finally:
        if restore_target is not None and abort_reason is None and _check_suspended(fresh=False) is None:
            with contextlib.suppress(Exception):
                if restore_target["multi_monitor"] == "1":
                    _hypr_dispatch(
                        f"hl.dsp.focus({{ monitor = {_lua_str(restore_target['monitor'])} }})"
                    )
                _hypr_dispatch(
                    f"hl.dsp.focus({{ workspace = {_lua_str(restore_target['workspace'])} }})"
                )

    if abort_reason is not None:
        return abort_reason
    assert post_output is not None
    return post_output


@mcp.tool()
def get_desktop_state() -> str:
    """Return active window metadata, cursor coordinates, monitor geometry, stop/lock state, and server staleness."""
    win_raw = json.loads(_hypr_ipc("j/activewindow") or "{}")
    if not isinstance(win_raw, dict):
        win_raw = {}

    cursor_x, cursor_y = _read_cursor_pos()
    monitors = get_monitors()
    cursor_mon = monitor_at_point(monitors, cursor_x, cursor_y)
    session_lock = get_session_lock_state(fresh=True)

    ws = win_raw.get("workspace")
    ws_name = ws.get("name") if isinstance(ws, dict) else ws

    try:
        disk_mtime = SERVER_FILE.stat().st_mtime
    except OSError:
        disk_mtime = SERVER_LOADED_MTIME

    if is_stopped():
        overall_status = "halted"
    elif session_lock["state"] != "unlocked":
        overall_status = "locked"
    else:
        overall_status = "armed"

    state = {
        "active_window": {
            "title": win_raw.get("title", ""),
            "class": win_raw.get("class", ""),
            "initialTitle": win_raw.get("initialTitle", ""),
            "initialClass": win_raw.get("initialClass", ""),
            "workspace": ws_name,
            "monitor": win_raw.get("monitor"),
            "at": win_raw.get("at"),
            "size": win_raw.get("size"),
            "floating": win_raw.get("floating"),
            "fullscreen": win_raw.get("fullscreen"),
        },
        "cursor": {
            "x": cursor_x,
            "y": cursor_y,
            "monitor": cursor_mon,
        },
        "monitors": monitors,
        "agent_stopped": is_stopped(),
        "session_lock": session_lock,
        "status": overall_status,
        "server": {
            "version": SERVER_VERSION,
            "pid": os.getpid(),
            "started_at": SERVER_STARTED_AT,
            "loaded_mtime": SERVER_LOADED_MTIME,
            "disk_mtime": disk_mtime,
            "stale": disk_mtime > SERVER_LOADED_MTIME,
            "capture_dir": str(CAPTURE_DIR.expanduser().resolve(strict=False)),
            "allow_overwrite": _allow_overwrite(),
        },
    }
    return json.dumps(state, indent=2)


def _normalize_client(raw: dict[str, Any]) -> dict[str, Any]:
    """Normalize a Hyprland client JSON record."""
    ws = raw.get("workspace")
    ws_name = ws.get("name") if isinstance(ws, dict) else ws
    raw_focus_id = raw.get("focusHistoryID")
    focus_id = int(raw_focus_id) if raw_focus_id is not None else 999999
    return {
        "address": str(raw.get("address", "")),
        "title": str(raw.get("title", "")),
        "class": str(raw.get("class", "")),
        "initialTitle": str(raw.get("initialTitle", "")),
        "initialClass": str(raw.get("initialClass", "")),
        "workspace": ws_name,
        "monitor": raw.get("monitor"),
        "at": raw.get("at"),
        "size": raw.get("size"),
        "floating": bool(raw.get("floating", False)),
        "fullscreen": raw.get("fullscreen", 0),
        "focusHistoryID": focus_id,
        "pid": raw.get("pid"),
    }


def _list_normalized_windows() -> list[dict[str, Any]]:
    """Query Hyprland clients and sort by most recently focused."""
    raw_clients = json.loads(_hypr_ipc("j/clients") or "[]")
    if not isinstance(raw_clients, list):
        raise RuntimeError("hyprctl clients -j returned unexpected payload")
    windows = [_normalize_client(c) for c in raw_clients if isinstance(c, dict)]
    windows.sort(key=lambda w: int(w["focusHistoryID"]))
    return windows


@mcp.tool()
def list_windows() -> str:
    """List open Hyprland windows sorted by most recently focused."""
    windows = _list_normalized_windows()
    return json.dumps({"windows": windows, "count": len(windows)}, indent=2)


@mcp.tool()
def switch_workspace(workspace: str, monitor: str | None = None) -> str:
    """Switch Hyprland focus to the given workspace (and optional monitor) via Lua IPC."""
    pre_block = _check_suspended(fresh=True)
    if pre_block is not None:
        return pre_block

    target_ws = str(workspace).strip()
    if not target_ws:
        raise ValueError("workspace must not be empty")

    target_mon = monitor.strip() if monitor else ""
    detail = f"Workspace {target_ws}" + (f" ({target_mon})" if target_mon else "")

    with _active_action("switch_workspace", detail, monitor=target_mon):
        reason = _check_suspended(fresh=False)
        if reason is not None:
            return reason
        if target_mon:
            _hypr_dispatch(f"hl.dsp.focus({{ monitor = {_lua_str(target_mon)} }})")
        reason = _check_suspended(fresh=False)
        if reason is not None:
            return reason
        _hypr_dispatch(f"hl.dsp.focus({{ workspace = {_lua_str(target_ws)} }})")

    monitors = get_monitors()
    return json.dumps(
        {
            "status": "ok",
            "workspace": target_ws,
            "monitor": target_mon or None,
            "monitors": monitors,
        },
        indent=2,
    )


@mcp.tool()
def focus_window(
    address: str | None = None,
    window_class: str | None = None,
    title: str | None = None,
) -> str:
    """Focus an open Hyprland window by address, class substring, or title substring."""
    pre_block = _check_suspended(fresh=True)
    if pre_block is not None:
        return pre_block

    clean_addr = (address or "").strip()
    clean_class = (window_class or "").strip().lower()
    clean_title = (title or "").strip().lower()
    if not (clean_addr or clean_class or clean_title):
        raise ValueError("Provide at least one of: address, window_class, or title.")

    windows = _list_normalized_windows()

    candidates = windows
    if clean_addr:
        norm_addr = clean_addr.removeprefix("address:").lower()
        candidates = [
            w for w in candidates
            if w["address"].removeprefix("address:").lower() == norm_addr
        ]
    if clean_class:
        candidates = [
            w for w in candidates
            if clean_class in w["class"].lower() or clean_class in w["initialClass"].lower()
        ]
    if clean_title:
        candidates = [
            w for w in candidates
            if clean_title in w["title"].lower() or clean_title in w["initialTitle"].lower()
        ]

    if not candidates:
        available = ", ".join(f"{w['class']}:{w['title'][:30]!r}" for w in windows[:8])
        raise ValueError(
            f"No matching window found (address={address!r}, window_class={window_class!r}, title={title!r}). "
            f"Open windows: {available}"
        )

    target = candidates[0]
    raw_addr = target["address"].removeprefix("address:")
    selector = f"address:{raw_addr}"

    with _active_action("focus_window", f"Focus {target['class'] or raw_addr}"):
        reason = _check_suspended(fresh=False)
        if reason is not None:
            return reason
        _hypr_dispatch(f"hl.dsp.focus({{ window = {_lua_str(selector)} }})")

    return json.dumps({"status": "ok", "focused": target}, indent=2)


if __name__ == "__main__":
    mcp.run(transport="stdio")
