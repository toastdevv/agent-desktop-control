#!/usr/bin/env python3
"""Unit and MCP stdio protocol tests for hyprland-desktop-mcp (no live desktop input)."""

from __future__ import annotations

import asyncio
import inspect
import io
import json
import math
import os
import re
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastmcp import Client
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import server


def _make_png(width: int, height: int) -> bytes:
    buf = io.BytesIO()
    img = Image.new("RGB", (width, height), color=(24, 32, 48))
    img.save(buf, format="PNG")
    return buf.getvalue()


SAMPLE_MONITORS_RAW = [
    {
        "id": 0,
        "name": "eDP-1",
        "width": 1920,
        "height": 1080,
        "x": 0,
        "y": 0,
        "scale": 1.0,
        "transform": 0,
        "focused": False,
        "solitaryBlockedBy": ["WINDOWED"],
        "activeWorkspace": {"id": 1, "name": "1"},
    },
    {
        "id": 1,
        "name": "HDMI-A-1",
        "width": 2560,
        "height": 1440,
        "x": 1920,
        "y": 0,
        "scale": 1.0,
        "transform": 0,
        "focused": True,
        "solitaryBlockedBy": ["WINDOWED"],
        "activeWorkspace": {"id": 2, "name": "2"},
    },
]

SAMPLE_CLIENTS_RAW = [
    {
        "address": "0xaaa111",
        "title": "Antigravity",
        "class": "antigravity",
        "initialTitle": "Antigravity",
        "initialClass": "antigravity",
        "workspace": {"id": 4, "name": "4"},
        "monitor": 0,
        "at": [12, 42],
        "size": [1896, 1026],
        "floating": False,
        "fullscreen": 0,
        "focusHistoryID": 2,
        "pid": 1001,
    },
    {
        "address": "0xbbb222",
        "title": "Overleaf - Brave Origin",
        "class": "brave-origin",
        "initialTitle": "Brave",
        "initialClass": "brave-origin",
        "workspace": {"id": 1, "name": "1"},
        "monitor": 0,
        "at": [12, 42],
        "size": [1896, 1026],
        "floating": False,
        "fullscreen": 0,
        "focusHistoryID": 0,
        "pid": 1002,
    },
]

ALL_TOOL_NAMES = [
    "click_and_type",
    "drag",
    "find_text",
    "focus_window",
    "get_desktop_state",
    "hotkey",
    "list_windows",
    "move_and_click",
    "paginate_and_capture",
    "paste_text",
    "press_key",
    "read_text",
    "run_actions",
    "screenshot",
    "scroll",
    "scroll_and_capture",
    "switch_workspace",
    "type_text",
    "wait_for",
]


class TestMultiMonitorAndGeometry(unittest.TestCase):
    def test_hidpi_and_rotated_monitors(self) -> None:
        raw = [
            {
                "id": 0,
                "name": "eDP-1",
                "width": 2880,
                "height": 1800,
                "x": 0,
                "y": 0,
                "scale": 1.5,
                "transform": 0,
                "focused": True,
                "activeWorkspace": {"id": 1, "name": "1"},
            },
            {
                "id": 1,
                "name": "DP-2",
                "width": 2560,
                "height": 1440,
                "x": 1920,
                "y": 0,
                "scale": 1.0,
                "transform": 1,
                "focused": False,
                "activeWorkspace": {"id": 2, "name": "2"},
            },
        ]
        with mock.patch.object(server, "_hypr_ipc", return_value=json.dumps(raw)):
            mons = server.get_monitors()

        self.assertEqual(mons[0]["logical_width"], 1920)
        self.assertEqual(mons[0]["logical_height"], 1200)
        self.assertEqual(mons[1]["logical_width"], 1440)
        self.assertEqual(mons[1]["logical_height"], 2560)

        self.assertEqual(server.monitor_at_point(mons, 500, 500), "eDP-1")
        self.assertEqual(server.monitor_at_point(mons, 2000, 2000), "DP-2")
        self.assertIsNone(server.monitor_at_point(mons, 9999, 9999))

    def test_resolve_capture_target_modes(self) -> None:
        with mock.patch.object(server, "_hypr_ipc", return_value=json.dumps(SAMPLE_MONITORS_RAW)):
            mons = server.get_monitors()

        focused = server.resolve_capture_target(mons, None)
        self.assertEqual(focused["monitor"], "HDMI-A-1")
        self.assertEqual(focused["grim_args"], ["grim", "-o", "HDMI-A-1", "-"])
        self.assertEqual((focused["origin_x"], focused["origin_y"]), (1920, 0))

        named = server.resolve_capture_target(mons, "eDP-1")
        self.assertEqual(named["monitor"], "eDP-1")
        self.assertEqual(named["grim_args"], ["grim", "-o", "eDP-1", "-"])

        all_mons = server.resolve_capture_target(mons, "all")
        self.assertEqual(all_mons["monitor"], "all")
        self.assertEqual(all_mons["grim_args"], ["grim", "-"])
        self.assertEqual(all_mons["logical_width"], 4480)
        self.assertEqual(all_mons["logical_height"], 1440)

        with self.assertRaises(ValueError):
            server.resolve_capture_target(mons, "DP-99")


class TestPhysicsAndKeyHelpers(unittest.TestCase):
    def test_bezier_path_endpoints_and_timing(self) -> None:
        path = server.generate_bezier_path((10, 20), (810, 620))
        self.assertGreaterEqual(len(path), 12)
        self.assertEqual((path[-1][0], path[-1][1]), (810, 620))
        self.assertTrue(all(dt > 0 for _, _, dt in path))

    def test_scroll_chunks_and_modifiers(self) -> None:
        for amount in (1, 2, 3, 5, 10):
            chunks = server.plan_scroll_chunks(amount)
            self.assertEqual(sum(chunks), amount)
            self.assertTrue(all(c > 0 for c in chunks))
            if amount >= 3:
                self.assertGreaterEqual(len(chunks), 2)
            self.assertEqual(server.plan_scroll_chunks(amount, cadence="minimal"), [amount])

        self.assertEqual(server.normalize_modifiers("Ctrl + Shift"), "CTRL SHIFT")
        self.assertEqual(server.normalize_modifiers("super,alt"), "SUPER ALT")

    def test_evdev_key_resolution(self) -> None:
        self.assertEqual(server.resolve_evdev_key("Home"), 102)
        self.assertEqual(server.resolve_evdev_key("home"), 102)
        self.assertEqual(server.resolve_evdev_key("minus"), 12)
        self.assertEqual(server.resolve_evdev_key("KP_Subtract"), 74)
        self.assertEqual(server.resolve_evdev_key("period"), 52)
        self.assertEqual(server.resolve_evdev_key("KEY_DELETE"), 111)
        self.assertIsNone(server.resolve_evdev_key("XF86NonExistent"))

        self.assertEqual(server.resolve_evdev_modifiers("Ctrl+Shift"), [29, 42])
        self.assertEqual(server.resolve_evdev_modifiers(""), [])
        self.assertIsNone(server.resolve_evdev_modifiers("HYPER"))

        self.assertEqual(
            server.build_ydotool_key_args(47, [29, 42]),
            ["ydotool", "key", "29:1", "42:1", "47:1", "47:0", "42:0", "29:0"],
        )


class TestHyprlandSocketIPCAndErrors(unittest.TestCase):
    def test_unix_socket_ipc_and_dispatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = Path(tmp) / ".socket.sock"
            received: list[str] = []

            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(str(sock_path))
            srv.listen(4)

            def serve() -> None:
                for _ in range(3):
                    conn, _ = srv.accept()
                    with conn:
                        cmd = conn.recv(4096).decode("utf-8")
                        received.append(cmd)
                        if cmd == "j/cursorpos":
                            conn.sendall(b'{"x": 123, "y": 456}')
                        elif cmd.startswith("dispatch hl.dsp.cursor.move"):
                            conn.sendall(b"ok")
                        else:
                            conn.sendall(b"error: bad dispatcher")

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            try:
                with mock.patch.object(server, "_hypr_socket_path", return_value=sock_path):
                    pos = server._read_cursor_pos()
                    self.assertEqual(pos, (123, 456))
                    self.assertEqual(server._hypr_dispatch("hl.dsp.cursor.move({ x = 1, y = 2 })"), "ok")
                    with self.assertRaises(RuntimeError) as ctx:
                        server._hypr_dispatch("bad")
                    self.assertIn("bad dispatcher", str(ctx.exception))
            finally:
                srv.close()
                thread.join(timeout=2)

            self.assertEqual(
                received,
                ["j/cursorpos", "dispatch hl.dsp.cursor.move({ x = 1, y = 2 })", "dispatch bad"],
            )

    def test_run_cmd_surfaces_stderr_on_failure(self) -> None:
        with self.assertRaises(RuntimeError) as ctx:
            server._run_cmd([sys.executable, "-c", "import sys; sys.stderr.write('boom err\\n'); sys.exit(7)"])
        self.assertIn("exit status 7", str(ctx.exception))
        self.assertIn("boom err", str(ctx.exception))

    def test_wayland_foreign_toplevel_wire_client(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sock_path = Path(tmp) / "wayland-test"
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(str(sock_path))
            srv.listen(1)

            def _pack_msg(obj_id: int, opcode: int, payload: bytes = b"") -> bytes:
                return struct.pack("<II", obj_id, ((8 + len(payload)) << 16) | opcode) + payload

            def _read_msg(conn: socket.socket, buf: bytearray) -> tuple[int, int, bytes]:
                while True:
                    if len(buf) >= 8:
                        obj_id, size_op = struct.unpack_from("<II", buf, 0)
                        size = size_op >> 16
                        op = size_op & 0xFFFF
                        if len(buf) >= size:
                            payload = bytes(buf[8:size])
                            del buf[:size]
                            return obj_id, op, payload
                    chunk = conn.recv(4096)
                    if not chunk:
                        raise EOFError("client closed")
                    buf.extend(chunk)

            seen_alloc_ids: list[int] = []

            def serve() -> None:
                conn, _ = srv.accept()
                buf = bytearray()
                reg_id = 0
                ft_id = 0
                tm_id = 0
                toplevel_ids = [0xFF000001, 0xFF000002]
                mapping_handles: list[tuple[int, int]] = []
                with conn:
                    while True:
                        try:
                            obj_id, op, payload = _read_msg(conn, buf)
                        except EOFError:
                            break
                        if obj_id == 1 and op == 1:  # get_registry(new_id)
                            (reg_id,) = struct.unpack_from("<I", payload, 0)
                            seen_alloc_ids.append(reg_id)
                        elif obj_id == 1 and op == 0:  # sync(cb)
                            (cb_id,) = struct.unpack_from("<I", payload, 0)
                            seen_alloc_ids.append(cb_id)
                            if reg_id and not ft_id and cb_id == seen_alloc_ids[1]:
                                conn.sendall(
                                    _pack_msg(
                                        reg_id,
                                        0,
                                        struct.pack("<I", 10)
                                        + server._wl_pack_string("ext_foreign_toplevel_list_v1")
                                        + struct.pack("<I", 1),
                                    )
                                    + _pack_msg(
                                        reg_id,
                                        0,
                                        struct.pack("<I", 11)
                                        + server._wl_pack_string("hyprland_toplevel_mapping_manager_v1")
                                        + struct.pack("<I", 1),
                                    )
                                )
                            elif ft_id and not mapping_handles:
                                conn.sendall(
                                    _pack_msg(ft_id, 0, struct.pack("<I", toplevel_ids[0]))
                                    + _pack_msg(toplevel_ids[0], 2, server._wl_pack_string("draw.io"))
                                    + _pack_msg(toplevel_ids[0], 3, server._wl_pack_string("brave-origin"))
                                    + _pack_msg(toplevel_ids[0], 4, server._wl_pack_string("18000010"))
                                    + _pack_msg(ft_id, 0, struct.pack("<I", toplevel_ids[1]))
                                    + _pack_msg(toplevel_ids[1], 2, server._wl_pack_string("Unmapped"))
                                    + _pack_msg(toplevel_ids[1], 3, server._wl_pack_string("app2"))
                                    + _pack_msg(toplevel_ids[1], 4, server._wl_pack_string("18000011"))
                                )
                            elif mapping_handles:
                                hid1, _ = mapping_handles[0]
                                hid2, _ = mapping_handles[1]
                                addr = 0x55DACFC78030
                                high = (addr >> 32) & 0xFFFFFFFF
                                low = addr & 0xFFFFFFFF
                                conn.sendall(
                                    _pack_msg(hid1, 0, struct.pack("<II", high, low))
                                    + _pack_msg(hid2, 1)  # failed()
                                )
                            conn.sendall(_pack_msg(cb_id, 0, struct.pack("<I", 0)))
                        elif obj_id == reg_id and op == 0:  # wl_registry.bind
                            (gname,) = struct.unpack_from("<I", payload, 0)
                            iface, next_off = server._wl_unpack_string(payload, 4)
                            _, new_id = struct.unpack_from("<II", payload, next_off)
                            seen_alloc_ids.append(new_id)
                            if iface == "ext_foreign_toplevel_list_v1":
                                ft_id = new_id
                            elif iface == "hyprland_toplevel_mapping_manager_v1":
                                tm_id = new_id
                        elif obj_id == tm_id and op == 0:  # get_window_for_toplevel
                            hid, tid = struct.unpack_from("<II", payload, 0)
                            seen_alloc_ids.append(hid)
                            mapping_handles.append((hid, tid))

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            try:
                with mock.patch.object(server, "_wayland_socket_path", return_value=sock_path):
                    tls = server.list_foreign_toplevels()
            finally:
                srv.close()
                thread.join(timeout=2)

            # All client IDs allocated strictly sequentially without gaps starting at 2
            self.assertEqual(seen_alloc_ids, list(range(2, 2 + len(seen_alloc_ids))))
            self.assertEqual(len(tls), 2)
            self.assertEqual(tls[0]["identifier"], "18000010")
            self.assertEqual(tls[0]["address"], "0x55dacfc78030")
            self.assertEqual(tls[1]["identifier"], "18000011")
            self.assertIsNone(tls[1]["address"])


class TestToolsWithMocks(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.stop_file = Path(self.tmp_dir.name) / "stop"
        self.state_file = Path(self.tmp_dir.name) / "state.json"
        self.capture_dir = Path(self.tmp_dir.name) / "captures"
        clean_env = {k: v for k, v in os.environ.items() if k != "AGENT_CONTROL_ALLOW_OVERWRITE"}

        server._LOGIND_UNLOCKED_CACHE_UNTIL = 0.0
        self.patches = [
            mock.patch.dict(os.environ, clean_env, clear=True),
            mock.patch.object(server, "STOP_FILE", self.stop_file),
            mock.patch.object(server, "STATE_FILE", self.state_file),
            mock.patch.object(server, "CAPTURE_DIR", self.capture_dir),
            mock.patch.object(server, "_hypr_socket_path", return_value=None),
            mock.patch.object(server, "_notify_shell"),
            mock.patch.object(server.time, "sleep"),
            mock.patch.object(
                server,
                "_check_hyprland_lock_state",
                return_value=("unlocked", "compositor_unlocked"),
            ),
            mock.patch.object(
                server,
                "_check_logind_lock_state",
                return_value=("unlocked", "logind_unlocked"),
            ),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self) -> None:
        for p in reversed(self.patches):
            p.stop()
        self.tmp_dir.cleanup()

    def test_screenshot_downscale_and_after_ms(self) -> None:
        raw_png = _make_png(2560, 1440)

        def fake_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            if args[0] == "grim":
                self.assertEqual(args, ["grim", "-o", "HDMI-A-1", "-"])
                return SimpleNamespace(stdout=raw_png, stderr=b"", returncode=0)
            raise AssertionError(f"Unexpected command: {args}")

        with (
            mock.patch.object(server, "_run_cmd", side_effect=fake_run),
            mock.patch.object(server, "_interruptible_sleep", return_value=False) as sleep_mock,
        ):
            result = server.screenshot(max_width=1280, after_ms=250)

        sleep_mock.assert_called_once_with(0.25)
        self.assertEqual(len(result), 2)
        img_obj, meta_json = result
        meta = json.loads(meta_json)
        self.assertEqual(meta["monitor"], "HDMI-A-1")
        self.assertEqual(meta["origin_x"], 1920)
        self.assertEqual(meta["origin_y"], 0)
        self.assertEqual(meta["original_width"], 2560)
        self.assertEqual(meta["original_height"], 1440)
        self.assertEqual(meta["image_width"], 1280)
        self.assertEqual(meta["image_height"], 720)
        self.assertEqual(meta["image_format"], "jpeg")
        self.assertAlmostEqual(meta["scale_factor"], 2.0)
        self.assertFalse(meta["agent_stopped"])

        with Image.open(io.BytesIO(img_obj.data)) as out_img:
            self.assertEqual(out_img.format, "JPEG")
            self.assertEqual(out_img.size, (1280, 720))

    def test_precheck_kill_switch_on_all_input_tools(self) -> None:
        self.stop_file.touch()
        with mock.patch.object(server, "_run_cmd") as run_mock:
            self.assertEqual(server.move_and_click(100, 200), "ABORTED_BY_USER")
            self.assertEqual(server.drag(100, 200, 300, 400), "ABORTED_BY_USER")
            self.assertEqual(server.type_text("hello"), "ABORTED_BY_USER")
            self.assertEqual(server.paste_text("-0.0115"), "ABORTED_BY_USER")
            self.assertEqual(server.press_key("Home"), "ABORTED_BY_USER")
            self.assertEqual(server.hotkey("SUPER", "K"), "ABORTED_BY_USER")
            self.assertEqual(server.scroll("down", 5), "ABORTED_BY_USER")
            self.assertEqual(server.scroll_and_capture("down", 5, steps=2), "ABORTED_BY_USER")
            self.assertEqual(server.read_text(), "ABORTED_BY_USER")
            pag_abort = json.loads(server.paginate_and_capture(key="Down"))
            self.assertEqual(pag_abort["status"], "ABORTED_BY_USER")
            self.assertEqual(pag_abort["stopped_reason"], "aborted")
            self.assertEqual(pag_abort["frames_captured"], 0)
            self.assertEqual(server.wait_for(mode="stable"), "ABORTED_BY_USER")
            self.assertEqual(server.click_and_type(100, 200, "hi"), "ABORTED_BY_USER")
            self.assertEqual(server.switch_workspace("1"), "ABORTED_BY_USER")
            self.assertEqual(server.focus_window(window_class="brave"), "ABORTED_BY_USER")
            self.assertEqual(server.run_actions([{"action": "click", "x": 10, "y": 10}]), "ABORTED_BY_USER")
            run_mock.assert_not_called()

    def test_mid_loop_abort_move_and_click(self) -> None:
        move_calls = 0
        clicks = 0

        def fake_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            nonlocal move_calls, clicks
            if args[:3] == ["hyprctl", "cursorpos", "-j"]:
                return SimpleNamespace(stdout='{"x": 0, "y": 0}', stderr="", returncode=0)
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            if args[:3] == ["hyprctl", "activewindow", "-j"]:
                return SimpleNamespace(stdout="{}", stderr="", returncode=0)
            if args[:2] == ["hyprctl", "dispatch"] and args[2].startswith("hl.dsp.cursor.move("):
                move_calls += 1
                if move_calls == 3:
                    self.stop_file.touch()
                return SimpleNamespace(stdout="ok", stderr="", returncode=0)
            if args[0] == "ydotool":
                clicks += 1
                return SimpleNamespace(stdout="", stderr="", returncode=0)
            raise AssertionError(f"Unexpected command: {args}")

        with mock.patch.object(server, "_run_cmd", side_effect=fake_run):
            res = server.move_and_click(900, 700)

        self.assertEqual(res, "ABORTED_BY_USER")
        self.assertEqual(move_calls, 3)
        self.assertEqual(clicks, 0)
        state = json.loads(self.state_file.read_text(encoding="utf-8"))
        self.assertEqual(state["status"], "halted")

    def test_mid_loop_abort_type_text(self) -> None:
        typed: list[tuple[list[str], object]] = []

        def fake_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            typed.append((args, input_data))
            if len(typed) == 3:
                self.stop_file.touch()
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        with mock.patch.object(server, "_run_cmd", side_effect=fake_run):
            res = server.type_text("-0.0115")

        self.assertEqual(res, "ABORTED_BY_USER")
        self.assertEqual(len(typed), 3)

    def test_mid_loop_abort_scroll(self) -> None:
        scroll_calls = 0

        def fake_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            nonlocal scroll_calls
            scroll_calls += 1
            if scroll_calls == 2:
                self.stop_file.touch()
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        with mock.patch.object(server, "_run_cmd", side_effect=fake_run):
            res = server.scroll("down", 10)

        self.assertEqual(res, "ABORTED_BY_USER")
        self.assertEqual(scroll_calls, 2)

    def test_move_and_click_buttons_and_exact_coordinates(self) -> None:
        for btn, hex_code in (("left", "0xC0"), ("right", "0xC1"), ("middle", "0xC2")):
            cmds: list[list[str]] = []

            def fake_run(
                args: list[str], binary: bool = False, check: bool = True, input_data: object = None
            ) -> SimpleNamespace:
                cmds.append(args)
                if args[:3] == ["hyprctl", "cursorpos", "-j"]:
                    return SimpleNamespace(stdout='{"x": 100, "y": 100}', stderr="", returncode=0)
                if args[:3] == ["hyprctl", "monitors", "-j"]:
                    return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
                return SimpleNamespace(stdout="ok", stderr="", returncode=0)

            with mock.patch.object(server, "_run_cmd", side_effect=fake_run):
                res = json.loads(server.move_and_click(500, 400, button=btn, double_click=True))

            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["clicked"], {"x": 500, "y": 400})
            self.assertNotIn("click_offset_applied", res)
            click_cmds = [c for c in cmds if c[0] == "ydotool"]
            self.assertEqual(click_cmds, [["ydotool", "click", hex_code], ["ydotool", "click", hex_code]])
            move_cmds = [c for c in cmds if c[:2] == ["hyprctl", "dispatch"] and "cursor.move" in c[2]]
            self.assertIn("500", move_cmds[-1][2])
            self.assertIn("400", move_cmds[-1][2])

        with self.assertRaises(TypeError):
            server.move_and_click(500, 400, click_offset=True)  # type: ignore[call-arg]
        with self.assertRaises(TypeError):
            server.move_and_click(500, 400, target_size=40)  # type: ignore[call-arg]

    def test_type_text_ydotool_punctuation_and_non_ascii(self) -> None:
        calls: list[tuple[list[str], object]] = []

        def fake_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            calls.append((args, input_data))
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        with mock.patch.object(server, "_run_cmd", side_effect=fake_run):
            res = json.loads(server.type_text("-0.\t\né"))

        self.assertEqual(res["characters_typed"], 6)
        self.assertEqual(
            calls,
            [
                (["ydotool", "type", "--key-delay=0", "--key-hold=12", "--file", "-"], "-"),
                (["ydotool", "type", "--key-delay=0", "--key-hold=12", "--file", "-"], "0"),
                (["ydotool", "type", "--key-delay=0", "--key-hold=12", "--file", "-"], "."),
                (["ydotool", "key", "15:1", "15:0"], None),
                (["ydotool", "key", "28:1", "28:0"], None),
                (["wtype", "--", "é"], None),
            ],
        )

    def test_press_key_and_hotkey_backends(self) -> None:
        cmds: list[list[str]] = []

        def fake_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            cmds.append(args)
            return SimpleNamespace(stdout="ok", stderr="", returncode=0)

        with mock.patch.object(server, "_run_cmd", side_effect=fake_run):
            pk = json.loads(server.press_key("Home", repeat=2))
            self.assertEqual(pk["key_code"], 102)
            self.assertEqual(cmds, [["ydotool", "key", "102:1", "102:0"], ["ydotool", "key", "102:1", "102:0"]])

            cmds.clear()
            hk_active = json.loads(server.hotkey("Ctrl", "v"))
            self.assertEqual(hk_active["backend"], "ydotool")
            self.assertEqual(cmds, [["ydotool", "key", "29:1", "47:1", "47:0", "29:0"]])

            cmds.clear()
            hk_win = json.loads(server.hotkey("CTRL", "L", window="class:chromium"))
            self.assertEqual(hk_win["backend"], "hyprland_key_state")
            self.assertEqual(
                cmds,
                [
                    ["hyprctl", "dispatch", 'hl.dsp.send_key_state({ mods = "CTRL", key = "L", window = "class:chromium", state = "down" })'],
                    ["hyprctl", "dispatch", 'hl.dsp.send_key_state({ mods = "CTRL", key = "L", window = "class:chromium", state = "up" })'],
                ],
            )

            with self.assertRaises(ValueError):
                server.press_key("UnknownKey")

    def test_paste_text_browser_and_terminal_and_restore(self) -> None:
        copied: list[str] = []
        cmds: list[list[str]] = []

        def fake_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            cmds.append(args)
            if args == ["wl-paste", "--no-newline"]:
                return SimpleNamespace(stdout="old-clip", stderr="", returncode=0)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        with (
            mock.patch.object(server, "_wl_copy", side_effect=lambda txt: copied.append(txt)),
            mock.patch.object(server, "_run_cmd", side_effect=fake_run),
            mock.patch.object(server, "_try_get_active_window", return_value={"class": "brave-origin"}),
        ):
            res = json.loads(server.paste_text("-0.0115", restore_clipboard=True))

        self.assertEqual(copied, ["-0.0115", "old-clip"])
        self.assertFalse(res["terminal_paste"])
        self.assertTrue(res["clipboard_restored"])
        self.assertIn(["ydotool", "key", "29:1", "47:1", "47:0", "29:0"], cmds)

        cmds.clear()
        copied.clear()
        with (
            mock.patch.object(server, "_wl_copy", side_effect=lambda txt: copied.append(txt)),
            mock.patch.object(server, "_run_cmd", side_effect=fake_run),
            mock.patch.object(server, "_try_get_active_window", return_value={"class": "com.mitchellh.ghostty"}),
        ):
            res_term = json.loads(server.paste_text("ls -la"))

        self.assertTrue(res_term["terminal_paste"])
        self.assertIn(["ydotool", "key", "29:1", "42:1", "47:1", "47:0", "42:0", "29:0"], cmds)

    def test_click_and_type_composite(self) -> None:
        cmds: list[tuple[list[str], object]] = []

        def fake_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            cmds.append((args, input_data))
            if args[:3] == ["hyprctl", "cursorpos", "-j"]:
                return SimpleNamespace(stdout='{"x": 100, "y": 100}', stderr="", returncode=0)
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            if args[:3] == ["hyprctl", "activewindow", "-j"]:
                return SimpleNamespace(stdout='{"class": "brave-origin"}', stderr="", returncode=0)
            return SimpleNamespace(stdout="ok", stderr="", returncode=0)

        with mock.patch.object(server, "_run_cmd", side_effect=fake_run):
            res = json.loads(
                server.click_and_type(500, 400, "-1", clear_existing=True, submit=True)
            )

        self.assertEqual(res["status"], "ok")
        self.assertTrue(res["cleared_existing"])
        self.assertTrue(res["submitted"])
        ydotool_seq = [a for a, _ in cmds if a[0] == "ydotool"]
        self.assertIn(["ydotool", "click", "0xC0"], ydotool_seq)
        self.assertIn(["ydotool", "key", "29:1", "30:1", "30:0", "29:0"], ydotool_seq)
        self.assertIn(["ydotool", "key", "14:1", "14:0"], ydotool_seq)
        self.assertIn(["ydotool", "key", "28:1", "28:0"], ydotool_seq)

    def test_window_and_workspace_tools(self) -> None:
        dispatched: list[str] = []

        def fake_ipc(command: str, timeout: float = 2.0) -> str:
            if command == "j/clients":
                return json.dumps(SAMPLE_CLIENTS_RAW)
            if command == "j/monitors":
                return json.dumps(SAMPLE_MONITORS_RAW)
            if command.startswith("dispatch "):
                dispatched.append(command[len("dispatch "):])
                return "ok"
            raise AssertionError(f"Unexpected IPC: {command}")

        with mock.patch.object(server, "_hypr_ipc", side_effect=fake_ipc):
            listed = json.loads(server.list_windows())
            self.assertEqual(listed["count"], 2)
            self.assertEqual(listed["windows"][0]["class"], "brave-origin")

            sw = json.loads(server.switch_workspace("1", monitor="eDP-1"))
            self.assertEqual(sw["workspace"], "1")
            self.assertEqual(
                dispatched,
                ['hl.dsp.focus({ monitor = "eDP-1" })', 'hl.dsp.focus({ workspace = "1" })'],
            )

            dispatched.clear()
            fw = json.loads(server.focus_window(title="overleaf"))
            self.assertEqual(fw["focused"]["address"], "0xbbb222")
            self.assertEqual(dispatched, ['hl.dsp.focus({ window = "address:0xbbb222" })'])

            with self.assertRaises(ValueError):
                server.focus_window(title="nonexistent-app")

    def test_scroll_directions_and_get_desktop_state_server_meta(self) -> None:
        cmds: list[list[str]] = []

        def fake_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            cmds.append(args)
            if args[:3] == ["hyprctl", "activewindow", "-j"]:
                return SimpleNamespace(
                    stdout=json.dumps(
                        {
                            "title": "Ghostty",
                            "class": "com.mitchellh.ghostty",
                            "initialTitle": "Ghostty",
                            "initialClass": "com.mitchellh.ghostty",
                            "workspace": {"id": 2, "name": "2"},
                            "monitor": 1,
                            "at": [1940, 40],
                            "size": [1200, 800],
                            "floating": False,
                            "fullscreen": 0,
                        }
                    ),
                    stderr="",
                    returncode=0,
                )
            if args[:3] == ["hyprctl", "cursorpos", "-j"]:
                return SimpleNamespace(stdout='{"x": 2100, "y": 300}', stderr="", returncode=0)
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        with mock.patch.object(server, "_run_cmd", side_effect=fake_run):
            server.scroll("up", 1)
            self.assertEqual(cmds[-1], ["ydotool", "mousemove", "--wheel", "--", "0", "1"])
            server.scroll("down", 1)
            self.assertEqual(cmds[-1], ["ydotool", "mousemove", "--wheel", "--", "0", "-1"])
            server.scroll("left", 1)
            self.assertEqual(cmds[-1], ["ydotool", "mousemove", "--wheel", "--", "-1", "0"])
            server.scroll("right", 1)
            self.assertEqual(cmds[-1], ["ydotool", "mousemove", "--wheel", "--", "1", "0"])

            state = json.loads(server.get_desktop_state())

        self.assertEqual(state["active_window"]["title"], "Ghostty")
        self.assertEqual(state["cursor"], {"x": 2100, "y": 300, "monitor": "HDMI-A-1"})
        self.assertEqual(state["status"], "armed")
        self.assertFalse(state["agent_stopped"])
        self.assertEqual(state["server"]["version"], server.SERVER_VERSION)
        self.assertFalse(state["server"]["stale"])
        self.assertEqual(state["server"]["capture_dir"], str(self.capture_dir.resolve()))
        self.assertFalse(state["server"]["allow_overwrite"])
        self.assertIn("pid", state["server"])

    def test_screenshot_region_jpeg_and_grid(self) -> None:
        raw_png = _make_png(800, 600)
        grim_calls: list[list[str]] = []

        def fake_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            if args[0] == "grim":
                grim_calls.append(args)
                return SimpleNamespace(stdout=raw_png, stderr=b"", returncode=0)
            raise AssertionError(f"Unexpected command: {args}")

        with mock.patch.object(server, "_run_cmd", side_effect=fake_run):
            img_obj, meta_json = server.screenshot(
                max_width=800,
                region=[100, 200, 800, 600],
                image_format="jpeg",
                quality=80,
                grid=True,
                grid_step=100,
            )

        self.assertEqual(grim_calls, [["grim", "-g", "100,200 800x600", "-"]])
        meta = json.loads(meta_json)
        self.assertEqual(meta["region"], [100, 200, 800, 600])
        self.assertEqual(meta["origin_x"], 100)
        self.assertEqual(meta["origin_y"], 200)
        self.assertEqual(meta["image_format"], "jpeg")
        self.assertTrue(meta["grid"])
        self.assertEqual(meta["grid_step"], 100)
        self.assertEqual(meta["grid_substep"], 50)
        self.assertGreater(meta["file_size_bytes"], 0)
        self.assertEqual(meta["file_size_bytes"], len(img_obj.data))

        with Image.open(io.BytesIO(img_obj.data)) as out_img:
            self.assertEqual(out_img.format, "JPEG")
            self.assertEqual(out_img.size, (800, 600))
            # Major grid line at x=200 global -> ix=100, and 50px subgrid line at x=150 global -> ix=50
            self.assertNotEqual(out_img.getpixel((100, 300)), (24, 32, 48))
            self.assertNotEqual(out_img.getpixel((50, 300)), (24, 32, 48))

    def test_screenshot_webp_and_presets(self) -> None:
        raw_png = _make_png(2560, 1440)

        def fake_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            if args[0] == "grim":
                return SimpleNamespace(stdout=raw_png, stderr=b"", returncode=0)
            raise AssertionError(f"Unexpected command: {args}")

        with mock.patch.object(server, "_run_cmd", side_effect=fake_run):
            img_lean, meta_lean_s = server.screenshot(preset="lean")
            meta_lean = json.loads(meta_lean_s)
            self.assertEqual(meta_lean["preset"], "lean")
            self.assertEqual(meta_lean["image_format"], "webp")
            self.assertEqual(meta_lean["image_width"], 1024)
            self.assertEqual(meta_lean["file_size_bytes"], len(img_lean.data))
            with Image.open(io.BytesIO(img_lean.data)) as im:
                self.assertEqual(im.format, "WEBP")

            img_detail, meta_detail_s = server.screenshot(preset="detail")
            meta_detail = json.loads(meta_detail_s)
            self.assertEqual(meta_detail["image_format"], "jpeg")
            self.assertEqual(meta_detail["image_width"], 1600)
            _ = img_detail

            img_lossless, meta_lossless_s = server.screenshot(preset="lossless")
            meta_lossless = json.loads(meta_lossless_s)
            self.assertEqual(meta_lossless["image_format"], "png")
            self.assertEqual(meta_lossless["image_width"], 2560)
            _ = img_lossless

            with self.assertRaises(ValueError):
                server.screenshot(preset="ultra")
            with self.assertRaises(ValueError):
                server.screenshot(image_format="bmp")

    def test_find_text_with_real_tesseract_and_synthetic_image(self) -> None:
        from PIL import ImageDraw, ImageFont

        img = Image.new("RGB", (600, 240), "white")
        draw = ImageDraw.Draw(img)
        font = ImageFont.load_default(size=28)
        draw.text((40, 40), "Submit Answer", fill="black", font=font)
        draw.text((40, 140), "Cancel", fill="black", font=font)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        synthetic_png = buf.getvalue()

        real_run = server._run_cmd

        def fake_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            if args[0] == "grim":
                return SimpleNamespace(stdout=synthetic_png, stderr=b"", returncode=0)
            if args[0] == "tesseract":
                return real_run(args, binary=binary, check=check, input_data=input_data)
            raise AssertionError(f"Unexpected command: {args}")

        with mock.patch.object(server, "_run_cmd", side_effect=fake_run):
            res_single = json.loads(server.find_text("cancel", region=[1000, 500, 600, 240]))
            res_phrase = json.loads(server.find_text("Submit Answer", region=[1000, 500, 600, 240]))

        self.assertGreaterEqual(res_single["count"], 1)
        m_cancel = res_single["matches"][0]
        self.assertGreater(m_cancel["x"], 1040)
        self.assertGreater(m_cancel["y"], 640)
        self.assertGreater(m_cancel["target_size"], 10)

        self.assertGreaterEqual(res_phrase["count"], 1)
        m_sub = res_phrase["matches"][0]
        self.assertIn("submit", m_sub["text"].lower())
        self.assertIn("answer", m_sub["text"].lower())
        self.assertGreater(m_sub["x"], 1040)
        self.assertLess(m_sub["y"], 600)

    def test_fast_mode_and_post_action_screenshots(self) -> None:
        raw_png = _make_png(1920, 1080)
        cmds: list[list[str]] = []

        def fake_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            cmds.append(args)
            if args[:3] == ["hyprctl", "cursorpos", "-j"]:
                return SimpleNamespace(stdout='{"x": 0, "y": 0}', stderr="", returncode=0)
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            if args[:3] == ["hyprctl", "activewindow", "-j"]:
                return SimpleNamespace(stdout='{"class": "brave-origin"}', stderr="", returncode=0)
            if args[0] == "grim":
                return SimpleNamespace(stdout=raw_png, stderr=b"", returncode=0)
            return SimpleNamespace(stdout="ok", stderr="", returncode=0)

        with mock.patch.object(server, "_run_cmd", side_effect=fake_run):
            click_out = server.move_and_click(900, 700, fast=True, screenshot_after_ms=50)
            self.assertIsInstance(click_out, list)
            img1, json1 = click_out
            meta1 = json.loads(json1)
            self.assertTrue(meta1["fast"])
            self.assertLessEqual(meta1["steps"], 9)
            self.assertEqual(meta1["screenshot"]["image_format"], "jpeg")

            cat_out = server.click_and_type(500, 400, "42", fast=True, screenshot_after_ms=50)
            self.assertIsInstance(cat_out, list)
            _, json2 = cat_out
            self.assertEqual(json.loads(json2)["screenshot"]["image_format"], "jpeg")

            scroll_out = server.scroll("down", 2, screenshot_after_ms=50)
            self.assertIsInstance(scroll_out, list)
            _, json3 = scroll_out
            self.assertEqual(json.loads(json3)["screenshot"]["image_format"], "jpeg")

    def test_run_actions_macro_and_mid_abort(self) -> None:
        raw_png = _make_png(800, 600)
        from PIL import ImageDraw, ImageFont

        ocr_img = Image.new("RGB", (400, 120), "white")
        draw = ImageDraw.Draw(ocr_img)
        draw.text((40, 40), "Submit", fill="black", font=ImageFont.load_default(size=28))
        ocr_buf = io.BytesIO()
        ocr_img.save(ocr_buf, format="PNG")
        ocr_png = ocr_buf.getvalue()

        real_run = server._run_cmd
        recorded: list[list[str]] = []

        def fake_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            recorded.append(args)
            if args[:3] == ["hyprctl", "cursorpos", "-j"]:
                return SimpleNamespace(stdout='{"x": 50, "y": 50}', stderr="", returncode=0)
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            if args[:3] == ["hyprctl", "activewindow", "-j"]:
                return SimpleNamespace(stdout='{"class": "brave-origin"}', stderr="", returncode=0)
            if args[:3] == ["hyprctl", "clients", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_CLIENTS_RAW), stderr="", returncode=0)
            if args[0] == "grim":
                if "-g" in args and "100,200 400x120" in args:
                    return SimpleNamespace(stdout=ocr_png, stderr=b"", returncode=0)
                return SimpleNamespace(stdout=raw_png, stderr=b"", returncode=0)
            if args[0] == "tesseract":
                return real_run(args, binary=binary, check=check, input_data=input_data)
            return SimpleNamespace(stdout="ok", stderr="", returncode=0)

        with (
            mock.patch.object(server, "_run_cmd", side_effect=fake_run),
            mock.patch.object(server, "_wl_copy"),
        ):
            macro_res = server.run_actions(
                steps=[
                    {"action": "switch_workspace", "workspace": "1"},
                    {"action": "focus_window", "title": "overleaf"},
                    {"action": "click", "x": 300, "y": 250},
                    {"action": "drag", "start_x": 300, "start_y": 250, "end_x": 500, "end_y": 350},
                    {"action": "type", "text": "-1.5"},
                    {"action": "key", "key": "Right"},
                    {"action": "paste", "text": "x"},
                    {"action": "hotkey", "modifiers": "CTRL", "key": "a"},
                    {"action": "scroll", "direction": "down", "amount": 1},
                    {"action": "sleep", "ms": 20},
                    {"action": "click_text", "query": "Submit", "region": [100, 200, 400, 120]},
                ],
                default_cadence="minimal",
                screenshot_after_ms=100,
                screenshot_grid=True,
            )

        self.assertIsInstance(macro_res, list)
        img_obj, summary_json = macro_res
        summary = json.loads(summary_json)
        self.assertEqual(summary["steps_executed"], 11)
        self.assertLessEqual(summary["results"][2]["result"]["steps"], 2)
        self.assertEqual(summary["results"][2]["result"]["cadence"], "minimal")
        self.assertEqual(summary["results"][3]["action"], "drag")
        self.assertEqual(summary["screenshot"]["image_format"], "jpeg")
        self.assertTrue(summary["screenshot"]["grid"])

        with self.assertRaises(ValueError):
            server.run_actions([{"action": "unknown_op"}])

        # Mid-macro abort must stop before later steps execute
        executed_types: list[object] = []
        aborted_cmds: list[list[str]] = []

        def abort_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            aborted_cmds.append(args)
            if args[0] == "ydotool" and "type" in args:
                executed_types.append(input_data)
                self.stop_file.touch()
            return SimpleNamespace(stdout="ok", stderr="", returncode=0)

        with mock.patch.object(server, "_run_cmd", side_effect=abort_run):
            aborted = server.run_actions(
                [
                    {"action": "type", "text": "a"},
                    {"action": "key", "key": "Return"},
                ]
            )
        self.assertEqual(aborted, "ABORTED_BY_USER")
        self.assertEqual(executed_types, ["a"])
        self.assertFalse(any(a[0] == "ydotool" and "key" in a for a in aborted_cmds))

    def test_drag_buttons_cadence_and_finally_release(self) -> None:
        for btn, down_hex, up_hex in (
            ("left", "0x40", "0x80"),
            ("right", "0x41", "0x81"),
            ("middle", "0x42", "0x82"),
        ):
            cmds: list[list[str]] = []

            def fake_run(
                args: list[str], binary: bool = False, check: bool = True, input_data: object = None
            ) -> SimpleNamespace:
                cmds.append(args)
                if args[:3] == ["hyprctl", "cursorpos", "-j"]:
                    return SimpleNamespace(stdout='{"x": 10, "y": 10}', stderr="", returncode=0)
                if args[:3] == ["hyprctl", "monitors", "-j"]:
                    return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
                return SimpleNamespace(stdout="ok", stderr="", returncode=0)

            with mock.patch.object(server, "_run_cmd", side_effect=fake_run):
                res = json.loads(server.drag(100, 100, 400, 300, button=btn, cadence="minimal"))

            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["cadence"], "minimal")
            self.assertLessEqual(res["approach_steps"], 2)
            self.assertLessEqual(res["drag_steps"], 2)
            yd_cmds = [c for c in cmds if c[0] == "ydotool"]
            self.assertEqual(yd_cmds, [["ydotool", "click", down_hex], ["ydotool", "click", up_hex]])

        # Mid-drag abort after button down MUST still release the button in finally
        mid_cmds: list[list[str]] = []
        moved_after_down = 0
        held = False

        def mid_abort_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            nonlocal moved_after_down, held
            mid_cmds.append(args)
            if args[:3] == ["hyprctl", "cursorpos", "-j"]:
                return SimpleNamespace(stdout='{"x": 10, "y": 10}', stderr="", returncode=0)
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            if args == ["ydotool", "click", "0x40"]:
                held = True
            if held and args[:2] == ["hyprctl", "dispatch"] and args[2].startswith("hl.dsp.cursor.move("):
                moved_after_down += 1
                if moved_after_down == 2:
                    self.stop_file.touch()
            return SimpleNamespace(stdout="ok", stderr="", returncode=0)

        with mock.patch.object(server, "_run_cmd", side_effect=mid_abort_run):
            aborted = server.drag(100, 100, 600, 500)

        self.assertEqual(aborted, "ABORTED_BY_USER")
        yd_mid = [c for c in mid_cmds if c[0] == "ydotool"]
        self.assertEqual(yd_mid, [["ydotool", "click", "0x40"], ["ydotool", "click", "0x80"]])

    def test_screenshot_interruptible_and_format_defaults(self) -> None:
        raw_png = _make_png(1920, 1080)

        def fake_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            if args[0] == "grim":
                return SimpleNamespace(stdout=raw_png, stderr=b"", returncode=0)
            raise AssertionError(f"Unexpected command: {args}")

        # Default formats: max_width>0 -> jpeg, max_width<=0 -> png, explicit -> honored
        with mock.patch.object(server, "_run_cmd", side_effect=fake_run):
            _, m_jpg = server.screenshot(max_width=1280)
            _, m_raw = server.screenshot(max_width=0)
            _, m_png = server.screenshot(max_width=1280, image_format="png")

        self.assertEqual(json.loads(m_jpg)["image_format"], "jpeg")
        self.assertEqual(json.loads(m_raw)["image_format"], "png")
        self.assertEqual(json.loads(m_png)["image_format"], "png")

        # Kill-switch engaged: after_ms > 0 aborts immediately without running grim; after_ms == 0 still captures read-only
        self.stop_file.touch()
        with mock.patch.object(server, "_run_cmd", side_effect=fake_run) as run_mock:
            self.assertEqual(server.screenshot(after_ms=500), "ABORTED_BY_USER")
            run_mock.assert_not_called()

            res_ro = server.screenshot(after_ms=0)
            self.assertIsInstance(res_ro, list)
            self.assertTrue(json.loads(res_ro[1])["agent_stopped"])

    def test_window_and_inactive_workspace_capture(self) -> None:
        from PIL import ImageDraw, ImageFont

        # Build distinct images for windows across inactive workspaces
        def _solid_png(w: int, h: int, color: tuple[int, int, int]) -> bytes:
            buf = io.BytesIO()
            Image.new("RGB", (w, h), color=color).save(buf, format="PNG")
            return buf.getvalue()

        win_single_png = _solid_png(1896, 1026, (20, 40, 80))
        tile_png = _solid_png(940, 1026, (30, 120, 40))
        float_png = _solid_png(400, 300, (200, 50, 50))
        active_ws_png = _solid_png(2560, 1440, (60, 60, 60))

        # OCR test image for inactive workspace 21
        ocr_img = Image.new("RGB", (800, 400), "white")
        draw = ImageDraw.Draw(ocr_img)
        draw.text((80, 120), "Submit", fill="black", font=ImageFont.load_default(size=32))
        ocr_buf = io.BytesIO()
        ocr_img.save(ocr_buf, format="PNG")
        ocr_png = ocr_buf.getvalue()

        clients_multi = [
            {
                "address": "0x1111",
                "title": "Sample Document.pdf",
                "class": "org.gnome.Papers",
                "initialTitle": "Papers",
                "initialClass": "org.gnome.Papers",
                "workspace": {"id": 21, "name": "21"},
                "monitor": 1,
                "at": [1932, 42],
                "size": [800, 400],
                "floating": False,
                "fullscreen": 0,
                "focusHistoryID": 3,
                "pid": 2001,
            },
            {
                "address": "0x2222",
                "title": "Tiled Left",
                "class": "brave-origin",
                "initialTitle": "Brave",
                "initialClass": "brave-origin",
                "workspace": {"id": 4, "name": "4"},
                "monitor": 0,
                "at": [12, 42],
                "size": [940, 1026],
                "floating": False,
                "fullscreen": 0,
                "focusHistoryID": 2,
                "pid": 2002,
            },
            {
                "address": "0x3333",
                "title": "Floating Popup",
                "class": "kitty",
                "initialTitle": "kitty",
                "initialClass": "kitty",
                "workspace": {"id": 4, "name": "4"},
                "monitor": 0,
                "at": [200, 200],
                "size": [400, 300],
                "floating": True,
                "fullscreen": 0,
                "focusHistoryID": 1,
                "pid": 2003,
            },
            {
                "address": "0x4444",
                "title": "Active Doc",
                "class": "code",
                "initialTitle": "code",
                "initialClass": "code",
                "workspace": {"id": 2, "name": "2"},
                "monitor": 1,
                "at": [1932, 42],
                "size": [2500, 1400],
                "floating": False,
                "fullscreen": 0,
                "focusHistoryID": 0,
                "pid": 2004,
            },
        ]
        fake_toplevels = [
            {"identifier": "id-21", "app_id": "org.gnome.Papers", "title": "Sample Document.pdf", "address": "0x1111"},
            {"identifier": "id-4a", "app_id": "brave-origin", "title": "Tiled Left", "address": "0x2222"},
            {"identifier": "id-4b", "app_id": "kitty", "title": "Floating Popup", "address": "0x3333"},
        ]

        grim_calls: list[list[str]] = []
        real_run = server._run_cmd

        def fake_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            if args[:3] == ["hyprctl", "clients", "-j"]:
                return SimpleNamespace(stdout=json.dumps(clients_multi), stderr="", returncode=0)
            if args[0] == "grim":
                grim_calls.append(args)
                if args == ["grim", "-T", "id-21", "-"]:
                    return SimpleNamespace(stdout=ocr_png, stderr=b"", returncode=0)
                if args == ["grim", "-T", "id-4a", "-"]:
                    return SimpleNamespace(stdout=tile_png, stderr=b"", returncode=0)
                if args == ["grim", "-T", "id-4b", "-"]:
                    return SimpleNamespace(stdout=float_png, stderr=b"", returncode=0)
                if args == ["grim", "-o", "HDMI-A-1", "-"]:
                    return SimpleNamespace(stdout=active_ws_png, stderr=b"", returncode=0)
                raise AssertionError(f"Unexpected grim args: {args}")
            if args[0] == "tesseract":
                return real_run(args, binary=binary, check=check, input_data=input_data)
            raise AssertionError(f"Unexpected command: {args}")

        with (
            mock.patch.object(server, "_run_cmd", side_effect=fake_run),
            mock.patch.object(server, "list_foreign_toplevels", return_value=fake_toplevels) as tl_mock,
        ):
            # 1) Specific inactive window capture + region crop
            img_w, meta_w_s = server.screenshot(
                window="Sample Document",
                region=[1932, 42, 400, 200],
                max_width=0,
            )
            meta_w = json.loads(meta_w_s)
            self.assertEqual(meta_w["capture_mode"], "window")
            self.assertEqual(meta_w["toplevel_identifier"], "id-21")
            self.assertFalse(meta_w["workspace_active"])
            self.assertEqual((meta_w["origin_x"], meta_w["origin_y"]), (1932, 42))
            self.assertEqual((meta_w["image_width"], meta_w["image_height"]), (400, 200))
            self.assertEqual(meta_w["image_format"], "png")
            self.assertEqual(tl_mock.call_count, 1)

            # 2) Single-window inactive workspace 21 capture
            _, meta_ws21_s = server.screenshot(workspace="21", max_width=800)
            meta_ws21 = json.loads(meta_ws21_s)
            self.assertEqual(meta_ws21["capture_mode"], "workspace_inactive")
            self.assertEqual(meta_ws21["workspace"], "21")
            self.assertFalse(meta_ws21["workspace_active"])
            self.assertEqual(meta_ws21["captured_windows"], 1)

            # 3) Multi-window inactive workspace 4 stitching (floating paints over tiled)
            img_ws4, meta_ws4_s = server.screenshot(workspace="4", max_width=0, image_format="png")
            meta_ws4 = json.loads(meta_ws4_s)
            self.assertEqual(meta_ws4["capture_mode"], "workspace_inactive_stitched")
            self.assertEqual(meta_ws4["captured_windows"], 2)
            self.assertEqual((meta_ws4["origin_x"], meta_ws4["origin_y"]), (0, 0))
            self.assertEqual((meta_ws4["image_width"], meta_ws4["image_height"]), (1920, 1080))
            with Image.open(io.BytesIO(img_ws4.data)) as stitched:
                # Tile area (100, 100) should be green; overlapping floating area (300, 300) should be red
                self.assertEqual(stitched.getpixel((100, 100)), (30, 120, 40))
                self.assertEqual(stitched.getpixel((300, 300)), (200, 50, 50))

            # 4) Active workspace 2 fast-path uses grim -o HDMI-A-1 without hitting toplevel protocol
            tl_before = tl_mock.call_count
            _, meta_ws2_s = server.screenshot(workspace="2")
            meta_ws2 = json.loads(meta_ws2_s)
            self.assertEqual(meta_ws2["capture_mode"], "workspace_active")
            self.assertTrue(meta_ws2["workspace_active"])
            self.assertEqual(tl_mock.call_count, tl_before)
            self.assertEqual(grim_calls[-1], ["grim", "-o", "HDMI-A-1", "-"])

            # 5) find_text OCR directly on inactive workspace 21 maps to global coordinates
            ocr_res = json.loads(server.find_text("Submit", workspace="21"))
            self.assertGreaterEqual(ocr_res["count"], 1)
            self.assertEqual(ocr_res["capture"]["capture_mode"], "workspace_inactive")
            self.assertFalse(ocr_res["capture"]["workspace_active"])
            self.assertGreater(ocr_res["matches"][0]["x"], 1932 + 60)
            self.assertGreater(ocr_res["matches"][0]["y"], 42 + 100)

            # 6) Validation errors
            with self.assertRaises(ValueError):
                server.screenshot(monitor="eDP-1", workspace="21")
            with self.assertRaises(ValueError):
                server.screenshot(workspace="99")
            with self.assertRaises(ValueError):
                server.screenshot(window="NoSuchWindow")
            with self.assertRaises(ValueError):
                server.screenshot(window="0x1111", region=[0, 0, 100, 100])

        _ = win_single_png

    def test_find_text_spatial_filters_and_contrast_hints(self) -> None:
        from PIL import ImageDraw, ImageFont

        img = Image.new("RGB", (800, 420), "white")
        draw = ImageDraw.Draw(img)
        font = ImageFont.load_default(size=32)
        draw.text((40, 30), "Section B", fill="black", font=font)
        draw.text((40, 100), "Submit", fill="black", font=font)
        draw.text((40, 180), "Section C", fill="black", font=font)
        draw.text((40, 260), "Submit", fill="black", font=font)
        draw.text((520, 260), "Submit", fill="black", font=font)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        synthetic_png = buf.getvalue()

        disabled_img = Image.new("RGB", (400, 120), (235, 235, 235))
        ImageDraw.Draw(disabled_img).text((40, 40), "Submit", fill=(175, 175, 175), font=font)
        dis_buf = io.BytesIO()
        disabled_img.save(dis_buf, format="PNG")
        disabled_png = dis_buf.getvalue()

        real_run = server._run_cmd
        active_png = {"bytes": synthetic_png}

        def fake_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            if args[0] == "grim":
                return SimpleNamespace(stdout=active_png["bytes"], stderr=b"", returncode=0)
            if args[0] == "tesseract":
                return real_run(args, binary=binary, check=check, input_data=input_data)
            raise AssertionError(f"Unexpected command: {args}")

        with mock.patch.object(server, "_run_cmd", side_effect=fake_run):
            all_res = json.loads(server.find_text("Submit", region=[100, 100, 800, 420]))
            below_c = json.loads(
                server.find_text("Submit", region=[100, 100, 800, 420], below_text="Section C")
            )
            above_c = json.loads(
                server.find_text("Submit", region=[100, 100, 800, 420], above_text="Section C")
            )
            near_right = json.loads(
                server.find_text("Submit", region=[100, 100, 800, 420], near=[660, 370])
            )
            missing_anchor = json.loads(
                server.find_text("Submit", region=[100, 100, 800, 420], below_text="Section Z")
            )
            active_png["bytes"] = disabled_png
            disabled_res = json.loads(server.find_text("Submit", region=[100, 100, 400, 120]))

        self.assertEqual(all_res["count"], 3)
        self.assertEqual(below_c["count"], 2)
        self.assertTrue(all(not m["likely_disabled"] and m["contrast"] >= 200 for m in below_c["matches"]))

        # above_text="Section C" only keeps the Submit above Section C
        self.assertEqual(above_c["count"], 1)
        self.assertLess(above_c["matches"][0]["y"], 100 + 180)

        # near=[660, 370] puts the right-side Submit first
        self.assertGreater(near_right["matches"][0]["x"], 500)
        self.assertIn("distance", near_right["matches"][0])

        # Missing anchor returns 0 matches and records anchor_missing
        self.assertEqual(missing_anchor["count"], 0)
        self.assertEqual(missing_anchor["anchor_missing"], "below_text")

        # Low-contrast gray-on-light-gray Submit is flagged likely_disabled=True
        self.assertEqual(disabled_res["count"], 1)
        self.assertTrue(disabled_res["matches"][0]["likely_disabled"])
        self.assertLess(disabled_res["matches"][0]["contrast"], 75)

    def test_scroll_positioning_and_minimal_cadence(self) -> None:
        cmds: list[list[str]] = []

        def fake_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            cmds.append(args)
            if args[:3] == ["hyprctl", "cursorpos", "-j"]:
                return SimpleNamespace(stdout='{"x": 100, "y": 100}', stderr="", returncode=0)
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            return SimpleNamespace(stdout="ok", stderr="", returncode=0)

        with mock.patch.object(server, "_run_cmd", side_effect=fake_run):
            res = json.loads(server.scroll("down", 6, x=1500, y=300, cadence="minimal"))
            with self.assertRaises(ValueError):
                server.scroll("down", 3, x=1500)

        self.assertEqual(res["chunks"], [6])
        self.assertEqual(res["cadence"], "minimal")
        self.assertEqual(res["position"], {"x": 1500, "y": 300})
        move_cmds = [c for c in cmds if c[:2] == ["hyprctl", "dispatch"] and "cursor.move" in c[2]]
        self.assertGreaterEqual(len(move_cmds), 1)
        self.assertIn("1500", move_cmds[-1][2])
        self.assertIn("300", move_cmds[-1][2])
        self.assertFalse(any(c[:2] == ["ydotool", "click"] for c in cmds))
        wheel_cmds = [c for c in cmds if c[:3] == ["ydotool", "mousemove", "--wheel"]]
        self.assertEqual(wheel_cmds, [["ydotool", "mousemove", "--wheel", "--", "0", "-6"]])

    def test_scroll_and_capture_multi_stitched_early_stop_and_abort(self) -> None:
        from PIL import ImageDraw

        def _panel(color: tuple[int, int, int], box_y: int) -> bytes:
            im = Image.new("RGB", (600, 400), color)
            ImageDraw.Draw(im).rectangle([40, box_y, 560, box_y + 80], fill=(240, 240, 240))
            b = io.BytesIO()
            im.save(b, format="PNG")
            return b.getvalue()

        frame_seq = [
            _panel((20, 40, 80), 40),
            _panel((20, 40, 80), 160),
            _panel((20, 40, 80), 280),
            _panel((20, 40, 80), 280),  # identical to previous -> triggers stop_when_unchanged
        ]
        idx_ref = {"i": 0}
        wheel_cmds: list[list[str]] = []

        def fake_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            if args[:3] == ["hyprctl", "cursorpos", "-j"]:
                return SimpleNamespace(stdout='{"x": 50, "y": 50}', stderr="", returncode=0)
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            if args[0] == "grim":
                pos = min(idx_ref["i"], len(frame_seq) - 1)
                idx_ref["i"] += 1
                return SimpleNamespace(stdout=frame_seq[pos], stderr=b"", returncode=0)
            if args[:3] == ["ydotool", "mousemove", "--wheel"]:
                wheel_cmds.append(args)
                return SimpleNamespace(stdout="", stderr="", returncode=0)
            return SimpleNamespace(stdout="ok", stderr="", returncode=0)

        with mock.patch.object(server, "_run_cmd", side_effect=fake_run):
            out = server.scroll_and_capture(
                direction="down",
                amount=4,
                steps=5,
                x=400,
                y=300,
                return_to_start=True,
                stitch=False,
                preset="lean",
            )

        self.assertIsInstance(out, list)
        *imgs, summary_s = out
        summary = json.loads(summary_s)
        self.assertEqual(len(imgs), 3)
        self.assertEqual(summary["frames_captured"], 3)
        self.assertTrue(summary["stopped_early"])
        self.assertEqual(summary["scrolls_executed"], 3)
        self.assertTrue(summary["returned_to_start"])
        self.assertEqual(
            wheel_cmds,
            [
                ["ydotool", "mousemove", "--wheel", "--", "0", "-4"],
                ["ydotool", "mousemove", "--wheel", "--", "0", "-4"],
                ["ydotool", "mousemove", "--wheel", "--", "0", "-4"],
                ["ydotool", "mousemove", "--wheel", "--", "0", "4"],
                ["ydotool", "mousemove", "--wheel", "--", "0", "4"],
                ["ydotool", "mousemove", "--wheel", "--", "0", "4"],
            ],
        )

        # Stitched mode with grid
        idx_ref["i"] = 0
        wheel_cmds.clear()
        with mock.patch.object(server, "_run_cmd", side_effect=fake_run):
            stitched_out = server.scroll_and_capture(
                direction="down",
                amount=4,
                steps=2,
                stitch=True,
                grid=True,
                image_format="webp",
            )
        self.assertEqual(len(stitched_out), 2)
        stitched_img, stitched_meta_s = stitched_out
        stitched_meta = json.loads(stitched_meta_s)
        self.assertTrue(stitched_meta["stitched"])
        self.assertEqual(stitched_meta["frames_captured"], 3)
        self.assertEqual(stitched_meta["image_format"], "webp")
        with Image.open(io.BytesIO(stitched_img.data)) as composite:
            self.assertEqual(composite.format, "WEBP")
            self.assertEqual(composite.height, 3 * (400 + 22))

        # Mid-loop kill-switch abort
        def abort_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            if args[0] == "grim":
                return SimpleNamespace(stdout=frame_seq[0], stderr=b"", returncode=0)
            if args[:3] == ["ydotool", "mousemove", "--wheel"]:
                self.stop_file.touch()
                return SimpleNamespace(stdout="", stderr="", returncode=0)
            return SimpleNamespace(stdout="ok", stderr="", returncode=0)

        with mock.patch.object(server, "_run_cmd", side_effect=abort_run):
            aborted = server.scroll_and_capture(steps=3)
        self.assertEqual(aborted, "ABORTED_BY_USER")

    def test_wait_for_modes_timeout_and_abort(self) -> None:
        from PIL import ImageDraw, ImageFont

        def _text_png(label: str) -> bytes:
            im = Image.new("RGB", (500, 160), "white")
            ImageDraw.Draw(im).text((40, 50), label, fill="black", font=ImageFont.load_default(size=32))
            b = io.BytesIO()
            im.save(b, format="PNG")
            return b.getvalue()

        loading_png = _text_png("Loading")
        correct_png = _text_png("Correct")
        solid_a = _make_png(400, 300)
        solid_b_im = Image.new("RGB", (400, 300), (220, 220, 220))
        b_buf = io.BytesIO()
        solid_b_im.save(b_buf, format="PNG")
        solid_b = b_buf.getvalue()

        real_run = server._run_cmd
        frames: list[bytes] = []
        poll_idx = {"i": 0}
        clock = {"t": 0.0}

        def fake_monotonic() -> float:
            clock["t"] += 0.25
            return clock["t"]

        def fake_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            if args[0] == "grim":
                pos = min(poll_idx["i"], len(frames) - 1)
                poll_idx["i"] += 1
                return SimpleNamespace(stdout=frames[pos], stderr=b"", returncode=0)
            if args[0] == "tesseract":
                return real_run(args, binary=binary, check=check, input_data=input_data)
            raise AssertionError(f"Unexpected command: {args}")

        # 1) mode="text" with any_of: skips duplicate OCR on identical frame, succeeds on frame 3
        frames = [loading_png, loading_png, correct_png]
        poll_idx["i"] = 0
        clock["t"] = 0.0
        with (
            mock.patch.object(server, "_run_cmd", side_effect=fake_run),
            mock.patch.object(server.time, "monotonic", side_effect=fake_monotonic),
        ):
            res_text = json.loads(
                server.wait_for(any_of=["Correct", "Incorrect"], timeout_ms=5000, poll_ms=200)
            )
        self.assertEqual(res_text["status"], "ok")
        self.assertEqual(res_text["mode"], "text")
        self.assertTrue(res_text["matched"])
        self.assertEqual(res_text["polls"], 3)
        self.assertEqual(res_text["ocr_runs"], 2)
        self.assertEqual(res_text["matched_query"], "Correct")

        # 2) mode="text" with gone=True: succeeds once Loading disappears
        frames = [loading_png, correct_png]
        poll_idx["i"] = 0
        clock["t"] = 0.0
        with (
            mock.patch.object(server, "_run_cmd", side_effect=fake_run),
            mock.patch.object(server.time, "monotonic", side_effect=fake_monotonic),
        ):
            res_gone = json.loads(
                server.wait_for(text="Loading", gone=True, timeout_ms=5000, poll_ms=200)
            )
        self.assertEqual(res_gone["status"], "ok")
        self.assertTrue(res_gone["gone"])
        self.assertEqual(res_gone["polls"], 2)

        # 3) mode="change" and mode="change_then_stable"
        frames = [solid_a, solid_b, solid_b, solid_b]
        poll_idx["i"] = 0
        clock["t"] = 0.0
        with (
            mock.patch.object(server, "_run_cmd", side_effect=fake_run),
            mock.patch.object(server.time, "monotonic", side_effect=fake_monotonic),
        ):
            res_change = json.loads(server.wait_for(mode="change", timeout_ms=5000, poll_ms=200))
        self.assertEqual(res_change["status"], "ok")
        self.assertEqual(res_change["polls"], 2)

        poll_idx["i"] = 0
        clock["t"] = 0.0
        with (
            mock.patch.object(server, "_run_cmd", side_effect=fake_run),
            mock.patch.object(server.time, "monotonic", side_effect=fake_monotonic),
        ):
            res_cts = json.loads(
                server.wait_for(mode="change_then_stable", timeout_ms=5000, poll_ms=200, stable_ms=200)
            )
        self.assertEqual(res_cts["status"], "ok")
        self.assertTrue(res_cts["saw_change"])

        # 4) Timeout with return_screenshot=True returns status="timeout" + image (does not raise)
        frames = [solid_a]
        poll_idx["i"] = 0
        clock["t"] = 0.0
        with (
            mock.patch.object(server, "_run_cmd", side_effect=fake_run),
            mock.patch.object(server.time, "monotonic", side_effect=fake_monotonic),
        ):
            timeout_out = server.wait_for(
                mode="change",
                timeout_ms=600,
                poll_ms=200,
                return_screenshot=True,
                screenshot_preset="lean",
            )
        self.assertIsInstance(timeout_out, list)
        t_img, t_json = timeout_out
        t_meta = json.loads(t_json)
        self.assertEqual(t_meta["status"], "timeout")
        self.assertFalse(t_meta["matched"])
        self.assertEqual(t_meta["screenshot"]["image_format"], "webp")
        _ = t_img

        # 5) Mid-poll kill-switch abort
        frames = [solid_a, solid_a]
        poll_idx["i"] = 0

        def abort_sleep(_sec: float) -> bool:
            self.stop_file.touch()
            return True

        with (
            mock.patch.object(server, "_run_cmd", side_effect=fake_run),
            mock.patch.object(server, "_interruptible_sleep", side_effect=abort_sleep),
        ):
            self.assertEqual(server.wait_for(mode="change", timeout_ms=3000), "ABORTED_BY_USER")

    def test_run_actions_wait_for_spatial_scroll_and_restore_workspace(self) -> None:
        from PIL import ImageDraw, ImageFont

        ocr_img = Image.new("RGB", (600, 260), "white")
        draw = ImageDraw.Draw(ocr_img)
        font = ImageFont.load_default(size=32)
        draw.text((40, 30), "Section C", fill="black", font=font)
        draw.text((40, 140), "Submit", fill="black", font=font)
        ocr_buf = io.BytesIO()
        ocr_img.save(ocr_buf, format="PNG")
        ocr_png = ocr_buf.getvalue()

        real_run = server._run_cmd
        events: list[str] = []

        def fake_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            if args[:3] == ["hyprctl", "cursorpos", "-j"]:
                return SimpleNamespace(stdout='{"x": 100, "y": 100}', stderr="", returncode=0)
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            if args[:3] == ["hyprctl", "activewindow", "-j"]:
                return SimpleNamespace(stdout='{"class": "brave-origin"}', stderr="", returncode=0)
            if args[:2] == ["hyprctl", "dispatch"]:
                events.append(f"dispatch:{args[2]}")
                return SimpleNamespace(stdout="ok", stderr="", returncode=0)
            if args[0] == "grim":
                events.append("grim")
                return SimpleNamespace(stdout=ocr_png, stderr=b"", returncode=0)
            if args[0] == "tesseract":
                return real_run(args, binary=binary, check=check, input_data=input_data)
            if args[0] == "ydotool":
                events.append(f"ydotool:{' '.join(args[1:])}")
                return SimpleNamespace(stdout="", stderr="", returncode=0)
            raise AssertionError(f"Unexpected command: {args}")

        with mock.patch.object(server, "_run_cmd", side_effect=fake_run):
            out = server.run_actions(
                steps=[
                    {"action": "switch_workspace", "workspace": "1", "monitor": "eDP-1"},
                    {"action": "scroll", "direction": "down", "amount": 4, "x": 1500, "y": 300},
                    {"action": "click_text", "query": "Submit", "below_text": "Section C"},
                    {"action": "wait_for", "text": "Submit", "timeout_ms": 1000, "fail_on_timeout": True},
                ],
                default_cadence="minimal",
                screenshot_after_ms=10,
                screenshot_preset="lean",
                restore_workspace=True,
            )

        self.assertIsInstance(out, list)
        ss_img, summary_s = out
        summary = json.loads(summary_s)
        self.assertEqual(summary["steps_executed"], 4)
        self.assertEqual(summary["workspace_restored"], {"monitor": "HDMI-A-1", "workspace": "2"})
        self.assertEqual(summary["screenshot"]["image_format"], "webp")
        self.assertEqual(summary["results"][1]["result"]["chunks"], [4])
        self.assertIn("matched", summary["results"][2]["result"])
        _ = ss_img

        # Post-action screenshot (last grim) MUST occur before restoring original HDMI-A-1 / workspace 2
        last_grim_idx = max(i for i, e in enumerate(events) if e == "grim")
        restore_ws_idx = events.index('dispatch:hl.dsp.focus({ workspace = "2" })')
        self.assertLess(last_grim_idx, restore_ws_idx)

        # Workspace restore also fires on step error (e.g. wait_for fail_on_timeout)
        events.clear()
        with mock.patch.object(server, "_run_cmd", side_effect=fake_run):
            with self.assertRaises(RuntimeError):
                server.run_actions(
                    steps=[
                        {"action": "switch_workspace", "workspace": "1"},
                        {"action": "wait_for", "text": "NeverAppears", "timeout_ms": 0, "fail_on_timeout": True},
                    ],
                    restore_workspace=True,
                )
        self.assertIn('dispatch:hl.dsp.focus({ workspace = "2" })', events)

        # Workspace restore MUST NOT fire when aborted by kill-switch
        events.clear()

        def abort_on_switch(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            if args[:2] == ["hyprctl", "dispatch"]:
                events.append(f"dispatch:{args[2]}")
                self.stop_file.touch()
                return SimpleNamespace(stdout="ok", stderr="", returncode=0)
            return SimpleNamespace(stdout="ok", stderr="", returncode=0)

        with mock.patch.object(server, "_run_cmd", side_effect=abort_on_switch):
            aborted = server.run_actions(
                steps=[
                    {"action": "switch_workspace", "workspace": "1"},
                    {"action": "click", "x": 100, "y": 100},
                ],
                restore_workspace=True,
            )
        self.assertEqual(aborted, "ABORTED_BY_USER")
        self.assertNotIn('dispatch:hl.dsp.focus({ workspace = "2" })', events)

    def test_dark_mode_ocr_upscale_separator_and_fuzzy_matching(self) -> None:
        from PIL import ImageDraw, ImageFont

        dark_bg = (28, 30, 36)
        light_fg = (220, 224, 232)

        def _dark_png(w: int, h: int, text: str, font_size: int = 16) -> bytes:
            im = Image.new("RGB", (w, h), dark_bg)
            ImageDraw.Draw(im).text((16, 14), text, fill=light_fg, font=ImageFont.load_default(size=font_size))
            b = io.BytesIO()
            im.save(b, format="PNG")
            return b.getvalue()

        small_file_png = _dark_png(420, 48, "Quarterly_Report_2026_Final.pptx", font_size=16)
        # Large dark-mode frame with small light text -> triggers full-screen fallback
        large_im = Image.new("RGB", (800, 300), dark_bg)
        ImageDraw.Draw(large_im).text(
            (40, 120), "Architecture_Notes.pptx", fill=(180, 185, 195), font=ImageFont.load_default(size=18)
        )
        large_buf = io.BytesIO()
        large_im.save(large_buf, format="PNG")
        large_dark_png = large_buf.getvalue()

        active_png = {"bytes": small_file_png}
        real_run = server._run_cmd

        def fake_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            if args[0] == "grim":
                return SimpleNamespace(stdout=active_png["bytes"], stderr=b"", returncode=0)
            if args[0] == "tesseract":
                return real_run(args, binary=binary, check=check, input_data=input_data)
            raise AssertionError(f"Unexpected command: {args}")

        with mock.patch.object(server, "_run_cmd", side_effect=fake_run):
            res_small = json.loads(
                server.find_text(
                    "Quarterly_Report_2026_Final.pptx",
                    region=[100, 500, 420, 48],
                    preprocess="auto",
                )
            )
            active_png["bytes"] = large_dark_png
            res_large = json.loads(
                server.find_text(
                    "Architecture_Notes.pptx",
                    region=[0, 0, 800, 300],
                    preprocess="auto",
                )
            )

        self.assertEqual(res_small["preprocess_used"], "invert+upscale2x")
        self.assertGreaterEqual(res_small["count"], 1)
        m0 = res_small["matches"][0]
        # Rescaled back by 2x into global coordinates inside [100..520, 500..548]
        self.assertGreaterEqual(m0["x"], 100)
        self.assertLessEqual(m0["x"], 520)
        self.assertGreaterEqual(m0["y"], 500)
        self.assertLessEqual(m0["y"], 548)
        self.assertLess(m0["bbox"][2], 420)
        self.assertLess(m0["bbox"][3], 48)

        self.assertGreaterEqual(res_large["count"], 1)
        self.assertGreaterEqual(res_large["matches"][0]["x"], 40)
        self.assertLess(res_large["matches"][0]["x"], 800)

        # Synthetic TSV unit tests for separator normalization and fuzzy confusable matching
        tsv_header = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
        tsv_split = (
            tsv_header
            + "5\t1\t1\t1\t1\t1\t20\t40\t80\t16\t92\tQuarterly\n"
            + "5\t1\t1\t1\t1\t2\t104\t40\t60\t16\t90\tReport\n"
            + "5\t1\t1\t1\t1\t3\t168\t40\t40\t16\t91\t2026\n"
            + "5\t1\t1\t1\t1\t4\t212\t40\t45\t16\t89\tFinal\n"
            + "5\t1\t1\t1\t1\t5\t260\t40\t36\t16\t88\tpptx\n"
        )
        norm_hits = server.parse_tesseract_tsv(
            tsv_split,
            query="Quarterly_Report_2026_Final.pptx",
            origin_x=100,
            origin_y=200,
            scale_x=0.5,
            scale_y=0.5,
            normalize_separators=True,
        )
        self.assertEqual(len(norm_hits), 1)
        self.assertEqual(norm_hits[0]["bbox"], [110, 220, 138, 8])

        no_norm_hits = server.parse_tesseract_tsv(
            tsv_split,
            query="Quarterly_Report_2026_Final.pptx",
            origin_x=100,
            origin_y=200,
            scale_x=0.5,
            scale_y=0.5,
            normalize_separators=False,
        )
        self.assertEqual(no_norm_hits, [])

        tsv_fuzzy = (
            tsv_header
            + "5\t1\t1\t1\t1\t1\t10\t10\t40\t14\t85\tSIide\n"
            + "5\t1\t1\t1\t1\t2\t55\t10\t18\t14\t88\t12\n"
            + "5\t1\t1\t1\t1\t3\t78\t10\t16\t14\t90\tof\n"
            + "5\t1\t1\t1\t1\t4\t98\t10\t20\t14\t87\t24\n"
            + "5\t1\t1\t1\t2\t1\t10\t40\t38\t14\t80\tltem\n"
            + "5\t1\t1\t1\t2\t2\t52\t40\t22\t14\t82\tIO\n"
        )
        fuzzy_slide = server.parse_tesseract_tsv(
            tsv_fuzzy,
            query="Slide 12 of 24",
            origin_x=0,
            origin_y=0,
            scale_x=1.0,
            scale_y=1.0,
            match_mode="fuzzy",
        )
        self.assertEqual(len(fuzzy_slide), 1)
        self.assertGreaterEqual(fuzzy_slide[0]["similarity"], 0.9)

        fuzzy_item = server.parse_tesseract_tsv(
            tsv_fuzzy,
            query="Item 10",
            origin_x=0,
            origin_y=0,
            scale_x=1.0,
            scale_y=1.0,
            match_mode="fuzzy",
        )
        self.assertEqual(len(fuzzy_item), 1)
        self.assertEqual(fuzzy_item[0]["text"], "ltem IO")

    def test_read_text_json_and_coordinates(self) -> None:
        from PIL import ImageDraw, ImageFont

        im = Image.new("RGB", (300, 60), (28, 30, 36))
        ImageDraw.Draw(im).text((30, 18), "Page 3 of 10", fill=(225, 228, 234), font=ImageFont.load_default(size=18))
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        slide_png = buf.getvalue()

        real_run = server._run_cmd
        fake_toplevels = [
            {"identifier": "id-21", "app_id": "brave-origin", "title": "Slides", "address": "0x2222"}
        ]
        clients = [
            {
                "address": "0x2222",
                "title": "Slides",
                "class": "brave-origin",
                "initialTitle": "Brave",
                "initialClass": "brave-origin",
                "workspace": {"id": 21, "name": "21"},
                "monitor": 0,
                "at": [0, 0],
                "size": [1920, 1080],
                "floating": False,
                "fullscreen": 0,
                "focusHistoryID": 1,
                "pid": 2002,
            }
        ]

        def fake_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            if args[:3] == ["hyprctl", "clients", "-j"]:
                return SimpleNamespace(stdout=json.dumps(clients), stderr="", returncode=0)
            if args[0] == "grim":
                if args == ["grim", "-T", "id-21", "-"]:
                    full = Image.new("RGB", (1920, 1080), (28, 30, 36))
                    full.paste(im, (0, 1020))
                    fb = io.BytesIO()
                    full.save(fb, format="PNG")
                    return SimpleNamespace(stdout=fb.getvalue(), stderr=b"", returncode=0)
                return SimpleNamespace(stdout=slide_png, stderr=b"", returncode=0)
            if args[0] == "tesseract":
                return real_run(args, binary=binary, check=check, input_data=input_data)
            raise AssertionError(f"Unexpected command: {args}")

        with (
            mock.patch.object(server, "_run_cmd", side_effect=fake_run),
            mock.patch.object(server, "list_foreign_toplevels", return_value=fake_toplevels),
        ):
            res = json.loads(server.read_text(region=[0, 1020, 300, 60]))
            res_ws = json.loads(server.read_text(region=[0, 1020, 300, 60], workspace="21"))

        for payload in (res, res_ws):
            self.assertEqual(payload["status"], "ok")
            self.assertEqual(payload["preprocess_used"], "invert+upscale2x")
            self.assertIn("3", payload["text"])
            self.assertIn("10", payload["text"])
            self.assertEqual(payload["region"], [0, 1020, 300, 60])
            self.assertGreaterEqual(len(payload["lines"]), 1)
            ln0 = payload["lines"][0]
            self.assertGreaterEqual(ln0["x"], 0)
            self.assertLessEqual(ln0["x"], 300)
            self.assertGreaterEqual(ln0["y"], 1020)
            self.assertLessEqual(ln0["y"], 1080)
            self.assertFalse(payload["agent_stopped"])

    def test_read_text_enforces_halt_before_capture_and_before_return(self) -> None:
        from PIL import ImageDraw, ImageFont

        im = Image.new("RGB", (300, 60), (28, 30, 36))
        ImageDraw.Draw(im).text((30, 18), "Secret Banner", fill=(225, 228, 234), font=ImageFont.load_default(size=18))
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        text_png = buf.getvalue()
        real_run = server._run_cmd

        # 1) Pre-capture Halt on an unlocked desktop: refuses immediately before grim/tesseract
        self.stop_file.touch()
        with mock.patch.object(server, "_run_cmd") as run_mock:
            self.assertEqual(server.read_text(region=[0, 0, 300, 60]), "ABORTED_BY_USER")
            self.assertEqual(server.read_text(window="0xbbb222"), "ABORTED_BY_USER")
            run_mock.assert_not_called()
        self.stop_file.unlink()

        # 2) Halt engaged during grim capture -> aborts before running tesseract
        tess_calls = {"n": 0}

        def halt_during_grim(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            if args[0] == "grim":
                self.stop_file.touch()
                return SimpleNamespace(stdout=text_png, stderr=b"", returncode=0)
            if args[0] == "tesseract":
                tess_calls["n"] += 1
                return real_run(args, binary=binary, check=check, input_data=input_data)
            raise AssertionError(f"Unexpected command: {args}")

        with mock.patch.object(server, "_run_cmd", side_effect=halt_during_grim):
            mid_res = server.read_text(region=[0, 0, 300, 60])
        self.assertEqual(mid_res, "ABORTED_BY_USER")
        self.assertEqual(tess_calls["n"], 0)
        self.stop_file.unlink()

        # 3) Halt engaged during tesseract OCR -> aborts before returning recognized desktop text
        def halt_during_tesseract(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            if args[0] == "grim":
                return SimpleNamespace(stdout=text_png, stderr=b"", returncode=0)
            if args[0] == "tesseract":
                self.stop_file.touch()
                return real_run(args, binary=binary, check=check, input_data=input_data)
            raise AssertionError(f"Unexpected command: {args}")

        with mock.patch.object(server, "_run_cmd", side_effect=halt_during_tesseract):
            post_res = server.read_text(region=[0, 0, 300, 60])
        self.assertEqual(post_res, "ABORTED_BY_USER")
        self.assertNotIn("Secret", post_res)

    def test_direct_disk_save_path_and_save_dir(self) -> None:
        raw_png = _make_png(640, 480)

        def fake_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            if args[0] == "grim":
                return SimpleNamespace(stdout=raw_png, stderr=b"", returncode=0)
            if args[:3] == ["ydotool", "mousemove", "--wheel"]:
                return SimpleNamespace(stdout="", stderr="", returncode=0)
            raise AssertionError(f"Unexpected command: {args}")

        out_dir = self.capture_dir / "nested" / "shots"
        p_webp = out_dir / "cap.webp"
        p_png = out_dir / "cap_with_img.png"
        p_wait = out_dir / "wait_done.jpg"
        scroll_dir = self.capture_dir / "scroll_frames"

        with mock.patch.object(server, "_run_cmd", side_effect=fake_run):
            # 1) screenshot(save_path=...) omits image by default, creates dirs, infers webp
            ss_str = server.screenshot(save_path=str(p_webp))
            self.assertIsInstance(ss_str, str)
            ss_meta = json.loads(ss_str)
            self.assertEqual(ss_meta["saved_path"], str(p_webp.resolve()))
            self.assertEqual(ss_meta["image_format"], "webp")
            self.assertTrue(p_webp.is_file())
            with Image.open(p_webp) as im:
                self.assertEqual(im.format, "WEBP")

            # 1b) Relative save_path resolves cleanly inside CAPTURE_DIR
            rel_str = server.screenshot(save_path="rel/shot.webp")
            rel_meta = json.loads(rel_str)
            self.assertEqual(rel_meta["saved_path"], str((self.capture_dir / "rel" / "shot.webp").resolve()))
            self.assertTrue((self.capture_dir / "rel" / "shot.webp").is_file())

            # 2) screenshot(save_path=..., return_image=True) both writes file and returns image
            ss_both = server.screenshot(save_path=str(p_png), return_image=True)
            self.assertIsInstance(ss_both, list)
            img_obj, meta_both_s = ss_both
            meta_both = json.loads(meta_both_s)
            self.assertEqual(meta_both["image_format"], "png")
            self.assertEqual(p_png.read_bytes(), img_obj.data)

            # 3) wait_for(screenshot_save_path=...) omits image unless return_screenshot=True
            wf_str = server.wait_for(mode="stable", stable_ms=0, screenshot_save_path=str(p_wait))
            self.assertIsInstance(wf_str, str)
            wf_meta = json.loads(wf_str)
            self.assertEqual(wf_meta["screenshot"]["saved_path"], str(p_wait.resolve()))
            self.assertTrue(p_wait.is_file())

            # 4) scroll_and_capture(save_dir=...) writes zero-padded frames and returns plain JSON
            sc_str = server.scroll_and_capture(
                direction="down",
                amount=2,
                steps=2,
                stop_when_unchanged=False,
                save_dir="scroll_frames",
                filename_prefix="page_",
                image_format="png",
            )
            self.assertIsInstance(sc_str, str)
            sc_meta = json.loads(sc_str)
            self.assertEqual(len(sc_meta["saved_paths"]), 3)
            self.assertTrue((scroll_dir / "page_0001.png").is_file())
            self.assertTrue((scroll_dir / "page_0003.png").is_file())

            # 5) scroll_and_capture(stitch=True, save_dir=...) writes stitched file
            sc_stitch_str = server.scroll_and_capture(
                direction="down",
                amount=2,
                steps=1,
                stitch=True,
                stop_when_unchanged=False,
                save_dir=str(scroll_dir),
                filename_prefix="panel_",
                image_format="webp",
            )
            self.assertIsInstance(sc_stitch_str, str)
            sc_stitch_meta = json.loads(sc_stitch_str)
            self.assertTrue((scroll_dir / "panel_stitched.webp").is_file())
            self.assertEqual(sc_stitch_meta["saved_paths"], [str((scroll_dir / "panel_stitched.webp").resolve())])

    def test_paginate_and_capture_triggers_stop_and_abort(self) -> None:
        from PIL import ImageDraw, ImageFont

        def _slide_png(label: str, idx: int) -> bytes:
            im = Image.new("RGB", (600, 360), (245, 246, 250))
            draw = ImageDraw.Draw(im)
            draw.rectangle([40, 40, 560, 280], fill=(30, 60, 120))
            # Distinct visual content per slide so _image_diff_ratio exceeds 0.002
            draw.rectangle([60, 180, 160 + idx * 90, 250], fill=(220, 140 + idx * 25, 60))
            draw.text((80, 90), label, fill=(255, 255, 255), font=ImageFont.load_default(size=32))
            draw.text((480, 310), "Next", fill=(20, 20, 20), font=ImageFont.load_default(size=24))
            b = io.BytesIO()
            im.save(b, format="PNG")
            return b.getvalue()

        s1 = _slide_png("Page 1", 1)
        s2 = _slide_png("Page 2", 2)
        s3 = _slide_png("Page 3", 3)
        # 3 distinct slides + unchanged trailing frame
        frames_seq = [s1, s2, s2, s3, s3, s3, s3]
        idx_ref = {"i": 0}
        cmds: list[list[str]] = []
        clock = {"t": 0.0}
        real_run = server._run_cmd

        def fake_monotonic() -> float:
            clock["t"] += 0.25
            return clock["t"]

        def fake_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            cmds.append(args)
            if args[:3] == ["hyprctl", "cursorpos", "-j"]:
                return SimpleNamespace(stdout='{"x": 100, "y": 100}', stderr="", returncode=0)
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            if args[0] == "grim":
                pos = min(idx_ref["i"], len(frames_seq) - 1)
                idx_ref["i"] += 1
                return SimpleNamespace(stdout=frames_seq[pos], stderr=b"", returncode=0)
            if args[0] == "tesseract":
                return real_run(args, binary=binary, check=check, input_data=input_data)
            return SimpleNamespace(stdout="ok", stderr="", returncode=0)

        pag_root = self.capture_dir / "pag"
        deck_dir = pag_root / "deck1"
        # 1) key="Down", include_initial=True, stop_when_unchanged=True -> 3 frames (no trailing duplicate)
        frames_seq = [s1, s2, s2, s2, s3, s3, s3, s3, s3]
        idx_ref["i"] = 0
        clock["t"] = 0.0
        cmds.clear()
        with (
            mock.patch.object(server, "_run_cmd", side_effect=fake_run),
            mock.patch.object(server.time, "monotonic", side_effect=fake_monotonic),
        ):
            out_s = server.paginate_and_capture(
                key="Down",
                max_steps=10,
                include_initial=True,
                wait_mode="change_then_stable",
                stable_ms=200,
                stop_when_unchanged=True,
                save_dir=str(deck_dir),
                filename_prefix="slide_",
                image_format="png",
            )
        self.assertIsInstance(out_s, str)
        out = json.loads(out_s)
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["stopped_reason"], "unchanged")
        self.assertEqual(out["frames_captured"], 3)
        self.assertEqual(out["steps_executed"], 3)
        self.assertEqual(len(out["saved_paths"]), 3)
        self.assertTrue((deck_dir / "slide_0001.png").is_file())
        self.assertTrue((deck_dir / "slide_0003.png").is_file())
        self.assertFalse((deck_dir / "slide_0004.png").exists())

        # 2) include_initial=False and max_steps stop
        deck_dir2 = pag_root / "deck2"
        frames_seq = [s1, s2, s3]
        idx_ref["i"] = 0
        with mock.patch.object(server, "_run_cmd", side_effect=fake_run):
            out2 = json.loads(
                server.paginate_and_capture(
                    click=[500, 320],
                    max_steps=2,
                    include_initial=False,
                    wait_mode="fixed",
                    settle_ms=10,
                    save_dir=str(deck_dir2),
                )
            )
        self.assertEqual(out2["stopped_reason"], "max_steps")
        self.assertEqual(out2["frames_captured"], 2)
        self.assertEqual(out2["steps_executed"], 2)
        self.assertEqual(out2["frames"][0]["pagination_step"], 1)

        # 3) click_text trigger + trigger validation
        frames_seq = [s1, s2]
        idx_ref["i"] = 0
        with mock.patch.object(server, "_run_cmd", side_effect=fake_run):
            out3 = json.loads(
                server.paginate_and_capture(
                    click_text="Next",
                    max_steps=1,
                    wait_mode="fixed",
                    settle_ms=10,
                    save_dir=str(pag_root / "deck3"),
                )
            )
        self.assertEqual(out3["status"], "ok")
        self.assertEqual(out3["frames_captured"], 2)

        with self.assertRaises(ValueError):
            server.paginate_and_capture()
        with self.assertRaises(ValueError):
            server.paginate_and_capture(key="Down", click=[10, 20])
        with self.assertRaises(ValueError):
            server.paginate_and_capture(key="Down", max_steps=201)

        # 4) Mid-loop abort on STOP_FILE after 2 frames returns partial saved_paths
        abort_dir = pag_root / "deck_abort"
        frames_seq = [s1, s2, s3]
        idx_ref["i"] = 0
        key_count = {"n": 0}

        def abort_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            if args[:2] == ["ydotool", "key"]:
                key_count["n"] += 1
                if key_count["n"] == 2:
                    self.stop_file.touch()
            return fake_run(args, binary=binary, check=check, input_data=input_data)

        with mock.patch.object(server, "_run_cmd", side_effect=abort_run):
            out_abort = json.loads(
                server.paginate_and_capture(
                    key="Right",
                    max_steps=5,
                    wait_mode="fixed",
                    settle_ms=10,
                    save_dir=str(abort_dir),
                )
            )
        self.assertEqual(out_abort["status"], "ABORTED_BY_USER")
        self.assertEqual(out_abort["stopped_reason"], "aborted")
        self.assertEqual(out_abort["frames_captured"], 2)
        self.assertEqual(len(out_abort["saved_paths"]), 2)
        self.assertTrue(Path(out_abort["saved_paths"][0]).is_file())
        self.assertTrue(Path(out_abort["saved_paths"][1]).is_file())
        self.stop_file.unlink()

        # 5) Mid-poll session lock returns partial saved_paths and status="SESSION_LOCKED"
        lock_dir = pag_root / "deck_lock"
        frames_seq = [s1, s2]
        idx_ref["i"] = 0
        lock_state = {"locked": False}

        def lock_check() -> tuple[str, str]:
            return ("locked", "compositor_session_lock") if lock_state["locked"] else ("unlocked", "compositor_unlocked")

        def lock_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            if args[:2] == ["ydotool", "key"]:
                lock_state["locked"] = True
            return fake_run(args, binary=binary, check=check, input_data=input_data)

        with (
            mock.patch.object(server, "_check_hyprland_lock_state", side_effect=lock_check),
            mock.patch.object(server, "_run_cmd", side_effect=lock_run),
        ):
            out_lock = json.loads(
                server.paginate_and_capture(
                    key="Down",
                    max_steps=5,
                    wait_mode="stable",
                    save_dir=str(lock_dir),
                )
            )
        self.assertEqual(out_lock["status"], "SESSION_LOCKED")
        self.assertEqual(out_lock["stopped_reason"], "session_locked")
        self.assertEqual(out_lock["frames_captured"], 1)
        self.assertEqual(len(out_lock["saved_paths"]), 1)

    def test_run_actions_mid_macro_screenshot_and_save_path(self) -> None:
        raw_png = _make_png(800, 600)

        def fake_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            if args[0] == "grim":
                return SimpleNamespace(stdout=raw_png, stderr=b"", returncode=0)
            return SimpleNamespace(stdout="ok", stderr="", returncode=0)

        macro_dir = self.capture_dir / "macro"
        p1 = macro_dir / "step1.png"
        p1_img = macro_dir / "step1_img.png"
        p2 = macro_dir / "step2.webp"
        p_post = macro_dir / "post.jpg"

        with mock.patch.object(server, "_run_cmd", side_effect=fake_run):
            res_plain = server.run_actions(
                steps=[
                    {"action": "key", "key": "Down"},
                    {"action": "screenshot", "save_path": str(p1), "region": [10, 20, 400, 300]},
                    {"action": "key", "key": "Down"},
                    {"action": "screenshot", "save_path": str(p2), "preset": "lean"},
                ],
                screenshot_save_path=str(p_post),
            )
            self.assertIsInstance(res_plain, str)
            data = json.loads(res_plain)
            self.assertEqual(data["steps_executed"], 4)
            self.assertEqual(data["results"][1]["action"], "screenshot")
            self.assertEqual(data["results"][1]["result"]["saved_path"], str(p1.resolve()))
            self.assertGreater(data["results"][1]["result"]["file_size_bytes"], 0)
            self.assertEqual(data["results"][3]["result"]["saved_path"], str(p2.resolve()))
            self.assertEqual(data["screenshot"]["saved_path"], str(p_post.resolve()))
            self.assertTrue(p1.is_file() and p2.is_file() and p_post.is_file())

            res_with_img = server.run_actions(
                steps=[{"action": "screenshot", "save_path": str(p1_img), "return_image": True}],
            )
            self.assertIsInstance(res_with_img, list)
            self.assertEqual(len(res_with_img), 2)

    def test_small_region_grid_and_scroll_steps_bounds(self) -> None:
        small_img = Image.new("RGB", (120, 100), (24, 32, 48))
        gridded = server.draw_coordinate_grid(
            small_img,
            origin_x=100,
            origin_y=200,
            logical_width=120,
            logical_height=100,
            grid_step=25,
        )
        self.assertEqual(gridded.size, (120, 100))
        # Corner interior pixel (2, 2) near (0, 0) must remain untouched (no stacked label pill covering it)
        self.assertEqual(gridded.getpixel((2, 2)), (24, 32, 48))

        raw_png = _make_png(400, 300)

        def fake_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            if args[0] == "grim":
                return SimpleNamespace(stdout=raw_png, stderr=b"", returncode=0)
            if args[:3] == ["ydotool", "mousemove", "--wheel"]:
                return SimpleNamespace(stdout="", stderr="", returncode=0)
            return SimpleNamespace(stdout="ok", stderr="", returncode=0)

        sc50_dir = self.capture_dir / "sc50"
        with mock.patch.object(server, "_run_cmd", side_effect=fake_run):
            # 25 allowed without save_dir; 26 rejected
            r25 = server.scroll_and_capture(steps=25, stop_when_unchanged=True)
            self.assertIsInstance(r25, list)
            with self.assertRaises(ValueError) as ctx26:
                server.scroll_and_capture(steps=26)
            self.assertIn("25", str(ctx26.exception))

            # 50 allowed with save_dir + return_images=False (default); 51 rejected
            r50 = json.loads(
                server.scroll_and_capture(
                    steps=50,
                    stop_when_unchanged=True,
                    save_dir=str(sc50_dir),
                )
            )
            self.assertEqual(r50["status"], "ok")
            with self.assertRaises(ValueError) as ctx51:
                server.scroll_and_capture(steps=51, save_dir=str(sc50_dir))
            self.assertIn("50", str(ctx51.exception))

    def test_disk_output_security_hardening(self) -> None:
        raw_png = _make_png(320, 240)

        def ok_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            if args[0] == "grim":
                return SimpleNamespace(stdout=raw_png, stderr=b"", returncode=0)
            return SimpleNamespace(stdout="ok", stderr="", returncode=0)

        self.capture_dir.mkdir(parents=True, exist_ok=True)
        outside_dir = Path(self.tmp_dir.name) / "outside_user_files"
        outside_dir.mkdir()
        outside_target = outside_dir / "keep.png"
        outside_target.write_bytes(b"user-outside-data")

        real_target = self.capture_dir / "real.png"
        real_target.write_bytes(b"original-inside-data")
        symlink_file = self.capture_dir / "link.png"
        symlink_file.symlink_to(real_target)

        real_dir = self.capture_dir / "real_dir"
        real_dir.mkdir()
        symlink_dir = self.capture_dir / "link_dir"
        symlink_dir.symlink_to(real_dir)

        # 1) Reject paths outside CAPTURE_DIR, '..' traversal, non-image extensions, and symlinks
        with mock.patch.object(server, "_run_cmd") as run_mock:
            for bad_path in (
                str(outside_dir / "escaped.png"),
                str(outside_target),
                "../escaped.png",
                str(self.capture_dir / "sub" / ".." / ".." / "escaped.png"),
                str(self.capture_dir / "bindings.lua"),
                str(symlink_file),
                str(symlink_dir / "out.png"),
            ):
                with self.assertRaises(ValueError, msg=f"Expected ValueError for save_path={bad_path}"):
                    server.screenshot(save_path=bad_path)
            for bad_dir in (
                str(outside_dir),
                "../outside_user_files",
                str(symlink_dir),
            ):
                with self.assertRaises(ValueError, msg=f"Expected ValueError for save_dir={bad_dir}"):
                    server.paginate_and_capture(key="Down", save_dir=bad_dir)
                with self.assertRaises(ValueError, msg=f"Expected ValueError for save_dir={bad_dir}"):
                    server.scroll_and_capture(steps=1, save_dir=bad_dir)
            run_mock.assert_not_called()
        self.assertEqual(outside_target.read_bytes(), b"user-outside-data")
        self.assertEqual(real_target.read_bytes(), b"original-inside-data")

        # 2) Preserve existing files by default (FileExistsError, original bytes intact)
        existing_pag_dir = self.capture_dir / "existing_pag"
        existing_pag_dir.mkdir()
        existing_frame = existing_pag_dir / "frame_0001.jpg"
        existing_frame.write_bytes(b"keep-frame-1")

        with mock.patch.object(server, "_run_cmd", side_effect=ok_run):
            with self.assertRaises(FileExistsError):
                server.screenshot(save_path=str(real_target))
            with self.assertRaises(FileExistsError):
                server.wait_for(mode="stable", stable_ms=0, screenshot_save_path=str(real_target))
            with self.assertRaises(FileExistsError):
                server.run_actions(steps=[{"action": "screenshot", "save_path": str(real_target)}])
            with self.assertRaises(FileExistsError):
                server.paginate_and_capture(key="Down", save_dir=str(existing_pag_dir))
            with self.assertRaises(FileExistsError):
                server.scroll_and_capture(steps=1, save_dir=str(existing_pag_dir))
        self.assertEqual(real_target.read_bytes(), b"original-inside-data")
        self.assertEqual(existing_frame.read_bytes(), b"keep-frame-1")

        # 3) AGENT_CONTROL_ALLOW_OVERWRITE=1 authorizes replacement inside CAPTURE_DIR only
        with (
            mock.patch.dict(os.environ, {"AGENT_CONTROL_ALLOW_OVERWRITE": "1"}, clear=False),
            mock.patch.object(server, "_run_cmd", side_effect=ok_run),
        ):
            replaced_meta = json.loads(server.screenshot(save_path=str(real_target)))
            self.assertEqual(replaced_meta["saved_path"], str(real_target.resolve()))
            self.assertNotEqual(real_target.read_bytes(), b"original-inside-data")
            # Still blocks outside paths and symlinks even when overwrite is enabled
            with self.assertRaises(ValueError):
                server.screenshot(save_path=str(outside_target))
            with self.assertRaises(ValueError):
                server.screenshot(save_path=str(symlink_file))
        self.assertEqual(outside_target.read_bytes(), b"user-outside-data")

        # 4) Stopped / locked paginate_and_capture must NOT create save_dir
        nonexistent_dir = self.capture_dir / "should_not_exist"
        self.stop_file.touch()
        with mock.patch.object(server, "_run_cmd") as run_mock:
            pag_stopped = json.loads(
                server.paginate_and_capture(key="Down", save_dir=str(nonexistent_dir))
            )
            self.assertEqual(pag_stopped["status"], "ABORTED_BY_USER")
            self.assertFalse(nonexistent_dir.exists())

            # 5) screenshot(save_path=...) blocks disk writes when kill-switch is active
            disk_shot = self.capture_dir / "blocked.png"
            self.assertEqual(server.screenshot(save_path=str(disk_shot)), "ABORTED_BY_USER")
            self.assertFalse(disk_shot.exists())
            run_mock.assert_not_called()

            # Read-only in-memory screenshot(after_ms=0) still works while stopped
            with mock.patch.object(server, "_run_cmd", side_effect=ok_run):
                ro_res = server.screenshot(after_ms=0)
                self.assertIsInstance(ro_res, list)
        self.stop_file.unlink()

        with mock.patch.object(
            server,
            "_check_hyprland_lock_state",
            return_value=("locked", "compositor_session_lock"),
        ):
            pag_locked = json.loads(
                server.paginate_and_capture(key="Down", save_dir=str(nonexistent_dir))
            )
            self.assertEqual(pag_locked["status"], "SESSION_LOCKED")
            self.assertFalse(nonexistent_dir.exists())

        # 6) Newly created save_dir gets 0o700 permissions
        secured_dir = self.capture_dir / "secure_out" / "nested"
        with mock.patch.object(server, "_run_cmd", side_effect=ok_run):
            server.paginate_and_capture(
                key="Down",
                max_steps=1,
                wait_mode="fixed",
                settle_ms=0,
                stop_when_unchanged=False,
                save_dir=str(secured_dir),
            )
        self.assertEqual(stat.S_IMODE(secured_dir.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(secured_dir.stat().st_mode), 0o700)


class TestFastMCPRegistrationAndStdio(unittest.TestCase):
    def test_in_memory_tool_list_and_schema_bounds(self) -> None:
        async def _list():
            async with Client(server.mcp) as client:
                return await client.list_tools()

        tools = asyncio.run(_list())
        names = sorted(t.name for t in tools)
        self.assertEqual(names, ALL_TOOL_NAMES)
        by_name = {t.name: t for t in tools}
        sc_steps_schema = by_name["scroll_and_capture"].inputSchema["properties"]["steps"]
        self.assertEqual(sc_steps_schema.get("minimum"), 1)
        self.assertEqual(sc_steps_schema.get("maximum"), 50)
        pag_steps_schema = by_name["paginate_and_capture"].inputSchema["properties"]["max_steps"]
        self.assertEqual(pag_steps_schema.get("minimum"), 1)
        self.assertEqual(pag_steps_schema.get("maximum"), 200)

    def test_fastmcp_client_dual_return_serialization(self) -> None:
        raw_png = _make_png(1280, 720)

        def fake_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            if args[:3] == ["hyprctl", "cursorpos", "-j"]:
                return SimpleNamespace(stdout='{"x": 100, "y": 100}', stderr="", returncode=0)
            if args[:3] == ["hyprctl", "monitors", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
            if args[:3] == ["hyprctl", "activewindow", "-j"]:
                return SimpleNamespace(stdout='{"class": "brave-origin"}', stderr="", returncode=0)
            if args[:3] == ["hyprctl", "clients", "-j"]:
                return SimpleNamespace(stdout=json.dumps(SAMPLE_CLIENTS_RAW), stderr="", returncode=0)
            if args[0] == "grim":
                return SimpleNamespace(stdout=raw_png, stderr=b"", returncode=0)
            return SimpleNamespace(stdout="ok", stderr="", returncode=0)

        async def _exercise() -> None:
            async with Client(server.mcp) as client:
                # Without screenshot_after_ms -> TextContent only
                r_click = await client.call_tool("move_and_click", {"x": 200, "y": 200, "cadence": "minimal"})
                self.assertEqual([type(c).__name__ for c in r_click.content], ["TextContent"])

                # With screenshot_after_ms -> ImageContent + TextContent (P0 regression check)
                for tool_name, params in (
                    ("move_and_click", {"x": 200, "y": 200, "cadence": "minimal", "screenshot_after_ms": 10}),
                    ("drag", {"start_x": 100, "start_y": 100, "end_x": 300, "end_y": 300, "cadence": "minimal", "screenshot_after_ms": 10}),
                    ("scroll", {"direction": "down", "amount": 1, "screenshot_after_ms": 10}),
                    ("click_and_type", {"x": 200, "y": 200, "text": "ok", "cadence": "minimal", "screenshot_after_ms": 10}),
                    ("run_actions", {"steps": [{"action": "click", "x": 200, "y": 200}], "default_cadence": "minimal", "screenshot_after_ms": 10}),
                    ("screenshot", {"max_width": 640}),
                    ("screenshot", {"window": "0xaaa111", "max_width": 640}),
                ):
                    res = await client.call_tool(tool_name, params)
                    self.assertEqual(
                        [type(c).__name__ for c in res.content],
                        ["ImageContent", "TextContent"],
                        msg=f"Unexpected content types for {tool_name}",
                    )
                    self.assertEqual(res.content[0].mime_type, "image/jpeg")

                # New v1.7.0 dual-return and multi-image tools
                r_lean = await client.call_tool("screenshot", {"preset": "lean"})
                self.assertEqual([type(c).__name__ for c in r_lean.content], ["ImageContent", "TextContent"])
                self.assertEqual(r_lean.content[0].mime_type, "image/webp")

                r_wf_text = await client.call_tool("wait_for", {"mode": "stable", "stable_ms": 0, "return_screenshot": False})
                self.assertEqual([type(c).__name__ for c in r_wf_text.content], ["TextContent"])

                r_wf_img = await client.call_tool("wait_for", {"mode": "stable", "stable_ms": 0, "return_screenshot": True})
                self.assertEqual([type(c).__name__ for c in r_wf_img.content], ["ImageContent", "TextContent"])
                self.assertEqual(r_wf_img.content[0].mime_type, "image/jpeg")

                r_sc_multi = await client.call_tool(
                    "scroll_and_capture",
                    {"direction": "down", "amount": 2, "steps": 2, "stop_when_unchanged": False, "image_format": "webp"},
                )
                self.assertEqual(
                    [type(c).__name__ for c in r_sc_multi.content],
                    ["ImageContent", "ImageContent", "ImageContent", "TextContent"],
                )
                self.assertEqual(r_sc_multi.content[0].mime_type, "image/webp")

                r_sc_stitch = await client.call_tool(
                    "scroll_and_capture",
                    {"direction": "down", "amount": 2, "steps": 1, "stitch": True, "preset": "lean"},
                )
                self.assertEqual([type(c).__name__ for c in r_sc_stitch.content], ["ImageContent", "TextContent"])
                self.assertEqual(r_sc_stitch.content[0].mime_type, "image/webp")

                # New v1.8.0 tools and disk-output serialization
                r_read = await client.call_tool("read_text", {})
                self.assertEqual([type(c).__name__ for c in r_read.content], ["TextContent"])

                disk_dir = Path(tmp) / "captures" / "client_disk"
                r_ss_disk = await client.call_tool(
                    "screenshot",
                    {"save_path": str(disk_dir / "shot.jpg")},
                )
                self.assertEqual([type(c).__name__ for c in r_ss_disk.content], ["TextContent"])
                self.assertTrue((disk_dir / "shot.jpg").is_file())

                r_ss_disk_img = await client.call_tool(
                    "screenshot",
                    {"save_path": str(disk_dir / "shot2.jpg"), "return_image": True},
                )
                self.assertEqual([type(c).__name__ for c in r_ss_disk_img.content], ["ImageContent", "TextContent"])

                r_wf_disk = await client.call_tool(
                    "wait_for",
                    {"mode": "stable", "stable_ms": 0, "screenshot_save_path": str(disk_dir / "wf.png")},
                )
                self.assertEqual([type(c).__name__ for c in r_wf_disk.content], ["TextContent"])
                self.assertTrue((disk_dir / "wf.png").is_file())

                r_ra_ss = await client.call_tool(
                    "run_actions",
                    {"steps": [{"action": "screenshot", "save_path": str(disk_dir / "mid.webp")}]},
                )
                self.assertEqual([type(c).__name__ for c in r_ra_ss.content], ["TextContent"])
                self.assertTrue((disk_dir / "mid.webp").is_file())

                r_sc_disk = await client.call_tool(
                    "scroll_and_capture",
                    {"direction": "down", "amount": 2, "steps": 1, "stop_when_unchanged": False, "save_dir": str(disk_dir / "sc")},
                )
                self.assertEqual([type(c).__name__ for c in r_sc_disk.content], ["TextContent"])

                r_pag_disk = await client.call_tool(
                    "paginate_and_capture",
                    {"key": "Down", "max_steps": 1, "wait_mode": "fixed", "settle_ms": 0, "stop_when_unchanged": False, "save_dir": str(disk_dir / "pag")},
                )
                self.assertEqual([type(c).__name__ for c in r_pag_disk.content], ["TextContent"])

                r_pag_imgs = await client.call_tool(
                    "paginate_and_capture",
                    {"key": "Down", "max_steps": 1, "wait_mode": "fixed", "settle_ms": 0, "stop_when_unchanged": False, "return_images": True},
                )
                self.assertEqual(
                    [type(c).__name__ for c in r_pag_imgs.content],
                    ["ImageContent", "ImageContent", "TextContent"],
                )

        with tempfile.TemporaryDirectory() as tmp:
            stop_f = Path(tmp) / "stop"
            state_f = Path(tmp) / "state.json"
            cap_f = Path(tmp) / "captures"
            fake_run_with_tess = fake_run
            real_run_fn = server._run_cmd

            def fake_run_tess(
                args: list[str], binary: bool = False, check: bool = True, input_data: object = None
            ) -> SimpleNamespace:
                if args[0] == "tesseract":
                    return real_run_fn(args, binary=binary, check=check, input_data=input_data)
                return fake_run_with_tess(args, binary=binary, check=check, input_data=input_data)

            with (
                mock.patch.object(server, "STOP_FILE", stop_f),
                mock.patch.object(server, "STATE_FILE", state_f),
                mock.patch.object(server, "CAPTURE_DIR", cap_f),
                mock.patch.object(server, "_hypr_socket_path", return_value=None),
                mock.patch.object(server, "_notify_shell"),
                mock.patch.object(server.time, "sleep"),
                mock.patch.object(
                    server,
                    "list_foreign_toplevels",
                    return_value=[{"identifier": "id-aaa", "app_id": "antigravity", "title": "Antigravity", "address": "0xaaa111"}],
                ),
                mock.patch.object(
                    server,
                    "_check_logind_lock_state",
                    return_value=("unlocked", "logind_unlocked"),
                ),
                mock.patch.object(server, "_run_cmd", side_effect=fake_run_tess),
            ):
                server._LOGIND_UNLOCKED_CACHE_UNTIL = 0.0
                asyncio.run(_exercise())

                # Verify screenshot(after_ms=...) and read_text() returning ABORTED_BY_USER serialize cleanly
                stop_f.touch()

                async def _aborted() -> tuple[str, str]:
                    async with Client(server.mcp) as client:
                        res_ss = await client.call_tool("screenshot", {"after_ms": 200})
                        res_rt = await client.call_tool("read_text", {})
                        return res_ss.content[0].text, res_rt.content[0].text

                self.assertEqual(asyncio.run(_aborted()), ("ABORTED_BY_USER", "ABORTED_BY_USER"))

                # Verify SESSION_LOCKED and SESSION_LOCK_UNVERIFIABLE serialize cleanly across dual-return tools
                stop_f.unlink()
                async def _check_lock_msgs(expected: str) -> None:
                    async with Client(server.mcp) as client:
                        for tname, tparams in (
                            ("screenshot", {}),
                            ("read_text", {}),
                            ("move_and_click", {"x": 200, "y": 200}),
                            ("wait_for", {"mode": "stable"}),
                            ("scroll_and_capture", {"direction": "down", "amount": 1, "steps": 1}),
                        ):
                            res = await client.call_tool(tname, tparams)
                            self.assertEqual([type(c).__name__ for c in res.content], ["TextContent"])
                            self.assertEqual(res.content[0].text, expected)
                        res_pag = await client.call_tool("paginate_and_capture", {"key": "Down"})
                        self.assertEqual([type(c).__name__ for c in res_pag.content], ["TextContent"])
                        self.assertEqual(json.loads(res_pag.content[0].text)["status"], expected)

                with mock.patch.object(
                    server,
                    "_check_logind_lock_state",
                    return_value=("locked", "logind_locked_hint"),
                ):
                    asyncio.run(_check_lock_msgs("SESSION_LOCKED"))

                with mock.patch.object(
                    server,
                    "_check_logind_lock_state",
                    return_value=("unverifiable", "loginctl_exit_1"),
                ):
                    asyncio.run(_check_lock_msgs("SESSION_LOCK_UNVERIFIABLE"))

    def test_stdio_jsonrpc_handshake(self) -> None:
        server_path = Path(__file__).resolve().with_name("server.py")
        proc = subprocess.Popen(
            [sys.executable, str(server_path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert proc.stdin is not None and proc.stdout is not None
            init_req = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "test-client", "version": "1.0"},
                },
            }
            proc.stdin.write(json.dumps(init_req) + "\n")
            proc.stdin.flush()
            init_resp = json.loads(proc.stdout.readline())
            self.assertEqual(init_resp["id"], 1)
            self.assertIn("result", init_resp)

            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}) + "\n")
            proc.stdin.flush()

            list_resp = json.loads(proc.stdout.readline())
            self.assertEqual(list_resp["id"], 2)
            tool_names = sorted(t["name"] for t in list_resp["result"]["tools"])
            self.assertEqual(tool_names, ALL_TOOL_NAMES)
        finally:
            proc.terminate()
            proc.wait(timeout=5)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()


REPO_ROOT = Path(__file__).resolve().parent.parent


class TestRuntimeDirPluginIdAndStateSecurity(unittest.TestCase):
    def test_default_runtime_dir_and_plugin_id_resolution(self) -> None:
        with mock.patch.dict(
            os.environ,
            {"AGENT_CONTROL_RUNTIME_DIR": "/tmp/custom-agent-rt", "XDG_RUNTIME_DIR": "/run/user/999"},
            clear=False,
        ):
            self.assertEqual(server._default_runtime_dir(), Path("/tmp/custom-agent-rt"))

        env_no_override = {k: v for k, v in os.environ.items() if k != "AGENT_CONTROL_RUNTIME_DIR"}
        env_no_override["XDG_RUNTIME_DIR"] = "/run/user/1234"
        with mock.patch.dict(os.environ, env_no_override, clear=True):
            self.assertEqual(server._default_runtime_dir(), Path("/run/user/1234/agent-control"))

        env_fallback = {k: v for k, v in env_no_override.items() if k != "XDG_RUNTIME_DIR"}
        with mock.patch.dict(os.environ, env_fallback, clear=True):
            self.assertEqual(server._default_runtime_dir(), Path("/tmp/agent-control"))

        with mock.patch.dict(os.environ, {"AGENT_CONTROL_PLUGIN_ID": "custom.widget"}, clear=False):
            self.assertEqual(server._default_plugin_id(), "custom.widget")
        env_no_pid = {k: v for k, v in os.environ.items() if k != "AGENT_CONTROL_PLUGIN_ID"}
        with mock.patch.dict(os.environ, env_no_pid, clear=True):
            self.assertEqual(server._default_plugin_id(), "toastdevv.agent-desktop-control")

        with mock.patch.dict(
            os.environ,
            {"AGENT_CONTROL_CAPTURE_DIR": "/tmp/custom-captures", "XDG_CACHE_HOME": "/tmp/cache"},
            clear=False,
        ):
            self.assertEqual(server._default_capture_dir(), Path("/tmp/custom-captures"))

        with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": "/tmp/xdg-cache"}, clear=True):
            self.assertEqual(
                server._default_capture_dir(),
                Path("/tmp/xdg-cache/agent-desktop-control/captures"),
            )

        with mock.patch.dict(os.environ, {"HOME": "/tmp/fakehome"}, clear=True):
            self.assertEqual(
                server._default_capture_dir(),
                Path("/tmp/fakehome/.cache/agent-desktop-control/captures"),
            )

        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(server._allow_overwrite())
        for truthy in ("1", "true", "TRUE", "yes"):
            with mock.patch.dict(os.environ, {"AGENT_CONTROL_ALLOW_OVERWRITE": truthy}, clear=True):
                self.assertTrue(server._allow_overwrite())
        for falsy in ("0", "false", "no", ""):
            with mock.patch.dict(os.environ, {"AGENT_CONTROL_ALLOW_OVERWRITE": falsy}, clear=True):
                self.assertFalse(server._allow_overwrite())

    def test_sanitize_and_atomic_state_dir_mode(self) -> None:
        sanitized = server._sanitize_state_text('Click <img src="x">\n\t\x07OK', max_len=32)
        self.assertNotIn("<", sanitized)
        self.assertNotIn(">", sanitized)
        self.assertEqual(sanitized, 'Click \u2039img src="x"\u203a OK')

        truncated = server._sanitize_state_text("a" * 50, max_len=10)
        self.assertEqual(len(truncated), 10)
        self.assertTrue(truncated.endswith("\u2026"))

        with tempfile.TemporaryDirectory() as tmp:
            rt_dir = Path(tmp) / "rt"
            stop_f = rt_dir / "stop"
            state_f = rt_dir / "state.json"
            with (
                mock.patch.object(server, "RUNTIME_DIR", rt_dir),
                mock.patch.object(server, "STOP_FILE", stop_f),
                mock.patch.object(server, "STATE_FILE", state_f),
                mock.patch.object(server, "PLUGIN_ID", "toastdevv.agent-desktop-control"),
                mock.patch.object(server.subprocess, "Popen") as popen_mock,
            ):
                server._update_state("active", "click", "<script>alert(1)</script>", monitor="<b>DP-1</b>")
                mode = stat.S_IMODE(rt_dir.stat().st_mode)
                self.assertEqual(mode, 0o700)
                payload = json.loads(state_f.read_text(encoding="utf-8"))
                self.assertEqual(payload["status"], "active")
                self.assertNotIn("<", payload["detail"])
                self.assertNotIn(">", payload["monitor"])
                popen_mock.assert_called_once()
                self.assertEqual(
                    popen_mock.call_args.args[0],
                    ["omarchy-shell", "-q", "toastdevv.agent-desktop-control", "refresh"],
                )


class TestStateModelAndQMLAudit(unittest.TestCase):
    def test_state_model_js_parsing_and_ui_safety(self) -> None:
        node = shutil.which("node")
        self.assertIsNotNone(node, "node is required to test StateModel.js")
        js_path = REPO_ROOT / "StateModel.js"
        script = r"""
const assert = require("assert");
const m = require(process.argv[1]);

// Markup neutralization (tracker img, script, control chars)
const clean = m.neutralizeMarkup('<img src="https://example.invalid/tracker">\n\x07hi');
assert(!clean.includes("<") && !clean.includes(">"), "angles must be neutralized");
assert(!/[\u0000-\u001F\u007F]/.test(clean), "control chars must be stripped");

// Length bounding
const bounded = m.sanitizePlain("x".repeat(120), 40);
assert.strictEqual(bounded.length, 40);
assert(bounded.endsWith("…"));

// URL to local path
assert.strictEqual(m.urlToLocalPath("file:///home/u/my%20plugin/scripts/stop_agent.sh"), "/home/u/my plugin/scripts/stop_agent.sh");

// parseStateOutput states + READY/UNCONFIGURED
const active = m.parseStateOutput('OK\nREADY\n' + JSON.stringify({
  status: "active",
  detail: '<script>bad</script>',
  monitor: '<i>eDP-1</i>'
}));
assert.strictEqual(active.agentState, "active");
assert.strictEqual(active.runtimeReady, true);
assert(!active.lastDetail.includes("<") && !active.lastDetail.includes(">"));
assert(!active.activeMonitor.includes("<") && !active.activeMonitor.includes(">"));

const halted = m.parseStateOutput('HALTED\nUNCONFIGURED\n{"status":"armed","detail":"ignored"}');
assert.strictEqual(halted.agentState, "halted");
assert.strictEqual(halted.runtimeReady, false);

// Oversized JSON (>4096 bytes) safely falls back
const oversized = m.parseStateOutput('OK\nREADY\n' + JSON.stringify({status: "active", detail: "a".repeat(5000)}));
assert.strictEqual(oversized.agentState, "armed");
assert.strictEqual(oversized.lastDetail, "");

// Malformed JSON safely falls back
const badJson = m.parseStateOutput('OK\nREADY\n{not valid json');
assert.strictEqual(badJson.agentState, "armed");
assert.strictEqual(badJson.lastDetail, "");
"""
        res = subprocess.run(
            [node, "-e", script, str(js_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, msg=res.stderr or res.stdout)

    def test_panel_qml_static_safety_and_i18n(self) -> None:
        qml_text = (REPO_ROOT / "Panel.qml").read_text(encoding="utf-8")
        en_json = json.loads((REPO_ROOT / "i18n" / "en.json").read_text(encoding="utf-8"))

        # No legacy references or idle always-on timer
        for forbidden in ("/tmp/agent_stop", "/tmp/agent_control_state.json", "local.agent-control", "running: true"):
            self.assertNotIn(forbidden, qml_text)
        self.assertIsNone(re.search(r"/home/[A-Za-z0-9._-]+", qml_text))

        # Every Text { ... } item specifies textFormat: Text.PlainText
        text_blocks = list(re.finditer(r"\bText\s*\{", qml_text))
        self.assertGreaterEqual(len(text_blocks), 5)
        for match in text_blocks:
            snippet = qml_text[match.start() : match.start() + 300]
            self.assertIn("textFormat: Text.PlainText", snippet, msg=f"Missing PlainText near: {snippet[:80]}")

        # Every strings.t("...") key exists in i18n/en.json
        keys = set(re.findall(r'strings\.t\("([^"]+)"\)', qml_text))
        self.assertGreater(len(keys), 0)
        for key in keys:
            self.assertIn(key, en_json, msg=f"Missing i18n key in en.json: {key}")


class TestShellScriptsAndPackagingParity(unittest.TestCase):
    def test_stop_and_reset_scripts_isolated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            rt_dir = tmp_path / "rt"
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            ipc_log = tmp_path / "ipc.log"
            osd_log = tmp_path / "osd.log"

            omarchy_shell = bin_dir / "omarchy-shell"
            omarchy_shell.write_text(
                f"#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" >> {json.dumps(str(ipc_log))}\n",
                encoding="utf-8",
            )
            omarchy_shell.chmod(0o755)

            omarchy_osd = bin_dir / "omarchy-osd"
            omarchy_osd.write_text(
                f"#!/usr/bin/env bash\nprintf '%s\\n' \"$*\" >> {json.dumps(str(osd_log))}\n",
                encoding="utf-8",
            )
            omarchy_osd.chmod(0o755)

            env = os.environ.copy()
            env["AGENT_CONTROL_RUNTIME_DIR"] = str(rt_dir)
            env["AGENT_CONTROL_PLUGIN_ID"] = "toastdevv.agent-desktop-control"
            env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"

            # Mock pkill inside bin_dir so we never touch any unrelated processes
            pkill_stub = bin_dir / "pkill"
            pkill_stub.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
            pkill_stub.chmod(0o755)

            stop_res = subprocess.run([str(REPO_ROOT / "scripts" / "stop_agent.sh")], env=env, capture_output=True, text=True)
            self.assertEqual(stop_res.returncode, 0, msg=stop_res.stderr)
            self.assertEqual(stat.S_IMODE(rt_dir.stat().st_mode), 0o700)
            self.assertTrue((rt_dir / "stop").exists())
            stop_state = json.loads((rt_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(stop_state["status"], "halted")

            reset_res = subprocess.run([str(REPO_ROOT / "scripts" / "reset_agent.sh")], env=env, capture_output=True, text=True)
            self.assertEqual(reset_res.returncode, 0, msg=reset_res.stderr)
            self.assertFalse((rt_dir / "stop").exists())
            reset_state = json.loads((rt_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(reset_state["status"], "armed")

            self.assertEqual(
                ipc_log.read_text(encoding="utf-8").splitlines(),
                [
                    "-q toastdevv.agent-desktop-control refresh",
                    "-q toastdevv.agent-desktop-control refresh",
                ],
            )
            self.assertEqual(len(osd_log.read_text(encoding="utf-8").splitlines()), 2)

    def test_run_mcp_fails_clearly_when_venv_missing(self) -> None:
        env = os.environ.copy()
        env["AGENT_CONTROL_VENV_DIR"] = "/nonexistent/agent-control-venv"
        res = subprocess.run([str(REPO_ROOT / "scripts" / "run_mcp.sh")], env=env, capture_output=True, text=True)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("setup.sh", res.stderr)

    def test_manifests_skill_and_server_parity(self) -> None:
        manifest = json.loads((REPO_ROOT / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["schemaVersion"], 1)
        self.assertEqual(manifest["id"], "toastdevv.agent-desktop-control")
        self.assertEqual(manifest["version"], server.SERVER_VERSION)
        self.assertEqual(manifest["license"], "MIT")
        for ep in manifest["entryPoints"].values():
            self.assertTrue((REPO_ROOT / ep).is_file(), msg=f"Missing entrypoint {ep}")

        agy_plugin = json.loads((REPO_ROOT / "antigravity" / "plugin.json").read_text(encoding="utf-8"))
        allowed_fields = {"name", "description", "logo", "suggestedPrompts", "displayName", "version", "author", "homepage", "repository", "disabled"}
        self.assertTrue(set(agy_plugin.keys()).issubset(allowed_fields))
        self.assertEqual(agy_plugin["version"], server.SERVER_VERSION)
        self.assertLessEqual(len(agy_plugin.get("suggestedPrompts", [])), 3)
        self.assertTrue((REPO_ROOT / "antigravity" / agy_plugin["logo"]).is_file())

        pkgbuild_text = (REPO_ROOT / "packaging" / "PKGBUILD").read_text(encoding="utf-8")
        self.assertIn(f"pkgver={server.SERVER_VERSION}", pkgbuild_text)

        skill_text = (REPO_ROOT / "skills" / "hyprland-desktop" / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn(f"(v{server.SERVER_VERSION})", skill_text)
        self.assertIn(f"## 6. Tool Signatures (v{server.SERVER_VERSION})", skill_text)

        # Extract Section 6 signatures and verify parity with mcp/server.py
        sec6_match = re.search(r"## 6\. Tool Signatures.*?\n```python\n(.*?)\n```", skill_text, re.DOTALL)
        self.assertIsNotNone(sec6_match, "Section 6 python block missing in SKILL.md")
        sig_lines = [line.strip() for line in sec6_match.group(1).splitlines() if line.strip()]
        self.assertEqual(len(sig_lines), len(ALL_TOOL_NAMES))

        parsed_tools: dict[str, list[str]] = {}
        for line in sig_lines:
            m = re.match(r"^([a-zA-Z_][a-zA-Z0-9_]*)\((.*)\)$", line)
            self.assertIsNotNone(m, msg=f"Unparseable signature line: {line}")
            tname, params_str = m.group(1), m.group(2).strip()
            if not params_str:
                parsed_params: list[str] = []
            else:
                # Split top-level commas (outside brackets)
                parts: list[str] = []
                depth = 0
                cur: list[str] = []
                for ch in params_str:
                    if ch in "([":
                        depth += 1
                    elif ch in ")]":
                        depth -= 1
                    if ch == "," and depth == 0:
                        parts.append("".join(cur).strip())
                        cur = []
                    else:
                        cur.append(ch)
                if cur:
                    parts.append("".join(cur).strip())
                parsed_params = [p.split(":")[0].split("=")[0].strip() for p in parts]
            parsed_tools[tname] = parsed_params

        self.assertEqual(sorted(parsed_tools.keys()), ALL_TOOL_NAMES)
        for tname, skill_params in parsed_tools.items():
            fn = getattr(server, tname)
            actual_params = list(inspect.signature(fn).parameters.keys())
            self.assertEqual(skill_params, actual_params, msg=f"Signature parameter mismatch for {tname}")

    def test_guides_separation_and_setup_uninstall_migration(self) -> None:
        skill_text = (REPO_ROOT / "skills" / "hyprland-desktop" / "SKILL.md").read_text(encoding="utf-8")
        authoring_text = (
            REPO_ROOT / "skills" / "hyprland-desktop" / "guides" / "_AUTHORING.md"
        ).read_text(encoding="utf-8")

        self.assertIn("~/.config/agent-desktop-control/guides/INDEX.md", skill_text)
        self.assertIn("never edit `SKILL.md`", skill_text)
        self.assertIn("~/.config/agent-desktop-control/guides/INDEX.md", authoring_text)
        self.assertIn("never edit `SKILL.md`", authoring_text)

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            home_dir = tmp_path / "home"
            xdg_cfg = tmp_path / "xdg_config"
            venv_dir = tmp_path / "venv"
            rt_dir = tmp_path / "rt"
            (venv_dir / "bin").mkdir(parents=True)
            fake_py = venv_dir / "bin" / "python"
            fake_py.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
            fake_py.chmod(0o755)
            req_stamp = venv_dir / ".req_stamp"
            req_stamp.touch()
            req_mtime = (REPO_ROOT / "mcp" / "requirements.txt").stat().st_mtime + 10.0
            os.utime(req_stamp, (req_mtime, req_mtime))

            legacy_standalone_guides = home_dir / ".gemini" / "config" / "skills" / "hyprland-desktop" / "guides"
            legacy_plugin_guides = (
                home_dir
                / ".gemini"
                / "config"
                / "plugins"
                / "agent-desktop-control"
                / "skills"
                / "hyprland-desktop"
                / "guides"
            )
            legacy_standalone_guides.mkdir(parents=True)
            legacy_plugin_guides.mkdir(parents=True)

            old_guide = legacy_standalone_guides / "example-app.md"
            old_guide.write_text("# Example App\n- **Match:** `old.example`\nOld content\n", encoding="utf-8")
            os.utime(old_guide, (1700000000, 1700000000))

            new_guide = legacy_plugin_guides / "example-app.md"
            new_guide.write_text("# Example App\n- **Match:** `new.example`\nNew content\n", encoding="utf-8")
            os.utime(new_guide, (1750000000, 1750000000))

            env = os.environ.copy()
            env["HOME"] = str(home_dir)
            env["XDG_CONFIG_HOME"] = str(xdg_cfg)
            env["XDG_DATA_HOME"] = str(tmp_path / "xdg_data")
            env["XDG_RUNTIME_DIR"] = str(tmp_path / "xdg_rt")
            env["AGENT_CONTROL_VENV_DIR"] = str(venv_dir)
            env["AGENT_CONTROL_RUNTIME_DIR"] = str(rt_dir)

            setup_cmd = [
                str(REPO_ROOT / "setup.sh"),
                "--yes",
                "--antigravity-mode=plugin",
                "--skip-deps",
                "--skip-systemd",
                "--skip-keybinds",
                "--skip-hyprctl",
            ]
            res1 = subprocess.run(setup_cmd, env=env, capture_output=True, text=True)
            self.assertEqual(res1.returncode, 0, msg=res1.stderr or res1.stdout)

            user_guides = xdg_cfg / "agent-desktop-control" / "guides"
            migrated = user_guides / "example-app.md"
            index_file = user_guides / "INDEX.md"
            self.assertTrue(migrated.is_file())
            self.assertIn("New content", migrated.read_text(encoding="utf-8"))
            self.assertTrue(index_file.is_file())
            idx_text = index_file.read_text(encoding="utf-8")
            self.assertIn("example-app.md", idx_text)
            self.assertIn("`new.example`", idx_text)

            # Re-running setup.sh must preserve user-customized INDEX.md and guide edits
            custom_idx = idx_text + "| [`custom.md`](custom.md) | `custom` | User row |\n"
            index_file.write_text(custom_idx, encoding="utf-8")
            migrated.write_text("# Example App\nUser edited\n", encoding="utf-8")

            res2 = subprocess.run(setup_cmd, env=env, capture_output=True, text=True)
            self.assertEqual(res2.returncode, 0, msg=res2.stderr or res2.stdout)
            self.assertEqual(index_file.read_text(encoding="utf-8"), custom_idx)
            self.assertIn("User edited", migrated.read_text(encoding="utf-8"))

            # Seed an extra legacy guide to verify uninstall rescues it without --purge
            extra_legacy = legacy_plugin_guides / "rescued.md"
            extra_legacy.write_text("# Rescued\n", encoding="utf-8")

            uninst_res = subprocess.run(
                [str(REPO_ROOT / "uninstall.sh"), "--yes", "--skip-hyprctl"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(uninst_res.returncode, 0, msg=uninst_res.stderr or uninst_res.stdout)
            self.assertFalse((home_dir / ".gemini" / "config" / "plugins" / "agent-desktop-control").exists())
            self.assertTrue(migrated.is_file())
            self.assertTrue((user_guides / "rescued.md").is_file())

            # With --purge, user_guides is removed
            purge_res = subprocess.run(
                [str(REPO_ROOT / "uninstall.sh"), "--yes", "--purge", "--skip-hyprctl"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertEqual(purge_res.returncode, 0, msg=purge_res.stderr or purge_res.stdout)
            self.assertFalse(user_guides.exists())

    def test_requirements_lock_and_setup_hash_enforcement(self) -> None:
        req_text = (REPO_ROOT / "mcp" / "requirements.txt").read_text(encoding="utf-8")
        entries: list[str] = []
        buf = ""
        for raw_line in req_text.splitlines():
            stripped = raw_line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if stripped.endswith("\\"):
                buf += stripped[:-1] + " "
            else:
                buf += stripped
                if buf.strip():
                    entries.append(buf.strip())
                buf = ""
        if buf.strip():
            entries.append(buf.strip())

        self.assertGreater(len(entries), 10)
        pkgs: set[str] = set()
        for entry in entries:
            m = re.match(r"^([A-Za-z0-9_.-]+)==([^\s;]+)", entry)
            self.assertIsNotNone(m, msg=f"Unpinned requirement entry: {entry[:120]}")
            assert m is not None
            pkgs.add(m.group(1).lower())
            hashes = re.findall(r"--hash=sha256:[0-9a-f]{64}\b", entry)
            self.assertGreaterEqual(len(hashes), 1, msg=f"Missing sha256 hash on {m.group(1)}")

        self.assertIn("fastmcp", pkgs)
        self.assertIn("pillow", pkgs)

        setup_text = (REPO_ROOT / "setup.sh").read_text(encoding="utf-8")
        pip_lines = [ln.strip() for ln in setup_text.splitlines() if "pip install" in ln]
        self.assertGreaterEqual(len(pip_lines), 2)
        for ln in pip_lines:
            self.assertIn("--require-hashes", ln, msg=f"Missing --require-hashes in: {ln}")
            self.assertIn("--no-deps", ln, msg=f"Missing --no-deps in: {ln}")

        pkgbuild_text = (REPO_ROOT / "packaging" / "PKGBUILD").read_text(encoding="utf-8")
        self.assertNotIn("'SKIP'", pkgbuild_text)
        self.assertRegex(pkgbuild_text, r"sha256sums=\('[0-9a-f]{64}'\)")


class TestSessionLockEnforcement(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.stop_file = Path(self.tmp_dir.name) / "stop"
        self.state_file = Path(self.tmp_dir.name) / "state.json"
        server._LOGIND_UNLOCKED_CACHE_UNTIL = 0.0
        self.patches = [
            mock.patch.object(server, "STOP_FILE", self.stop_file),
            mock.patch.object(server, "STATE_FILE", self.state_file),
            mock.patch.object(server, "_hypr_socket_path", return_value=None),
            mock.patch.object(server, "_notify_shell"),
            mock.patch.object(server.time, "sleep"),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self) -> None:
        for p in reversed(self.patches):
            p.stop()
        self.tmp_dir.cleanup()

    def test_check_hyprland_lock_state_cases(self) -> None:
        with mock.patch.object(
            server,
            "_hypr_ipc",
            return_value=json.dumps([{"name": "eDP-1", "solitaryBlockedBy": ["WINDOWED", "LOCK"]}]),
        ):
            self.assertEqual(server._check_hyprland_lock_state(), ("locked", "compositor_session_lock"))

        with mock.patch.object(
            server,
            "_hypr_ipc",
            return_value=json.dumps([{"name": "eDP-1", "solitaryBlockedBy": ["WINDOWED"]}]),
        ):
            self.assertEqual(server._check_hyprland_lock_state(), ("unlocked", "compositor_unlocked"))

        with mock.patch.object(
            server,
            "_hypr_ipc",
            return_value=json.dumps([{"name": "eDP-1", "solitaryBlockedBy": ["WORKSPACE"]}]),
        ):
            state, _ = server._check_hyprland_lock_state()
            self.assertEqual(state, "unverifiable")

        with mock.patch.object(
            server,
            "_hypr_ipc",
            return_value=json.dumps([{"name": "eDP-1"}]),
        ):
            state, _ = server._check_hyprland_lock_state()
            self.assertEqual(state, "unverifiable")

        with mock.patch.object(server, "_hypr_ipc", return_value="[]"):
            state, _ = server._check_hyprland_lock_state()
            self.assertEqual(state, "unverifiable")

        with mock.patch.object(server, "_hypr_ipc", side_effect=OSError("socket down")):
            state, _ = server._check_hyprland_lock_state()
            self.assertEqual(state, "unverifiable")

    def test_check_logind_lock_state_cases(self) -> None:
        with mock.patch.dict(os.environ, {"XDG_SESSION_ID": "1"}, clear=False):
            with mock.patch.object(
                server.subprocess,
                "run",
                return_value=SimpleNamespace(
                    returncode=0,
                    stdout="LockedHint=yes\nActive=yes\nState=active\n",
                    stderr="",
                ),
            ):
                self.assertEqual(server._check_logind_lock_state(), ("locked", "logind_locked_hint"))

            with mock.patch.object(
                server.subprocess,
                "run",
                return_value=SimpleNamespace(
                    returncode=0,
                    stdout="LockedHint=no\nActive=no\nState=closing\n",
                    stderr="",
                ),
            ):
                state, _ = server._check_logind_lock_state()
                self.assertEqual(state, "locked")

            with mock.patch.object(
                server.subprocess,
                "run",
                return_value=SimpleNamespace(
                    returncode=0,
                    stdout="LockedHint=no\nActive=yes\nState=active\n",
                    stderr="",
                ),
            ):
                self.assertEqual(server._check_logind_lock_state(), ("unlocked", "logind_unlocked"))

            with mock.patch.object(
                server.subprocess,
                "run",
                return_value=SimpleNamespace(returncode=1, stdout="", stderr="not found"),
            ):
                state, _ = server._check_logind_lock_state()
                self.assertEqual(state, "unverifiable")

            with mock.patch.object(
                server.subprocess,
                "run",
                return_value=SimpleNamespace(returncode=0, stdout="LockedHint=no\n", stderr=""),
            ):
                state, _ = server._check_logind_lock_state()
                self.assertEqual(state, "unverifiable")

            with mock.patch.object(server.subprocess, "run", side_effect=FileNotFoundError("no loginctl")):
                state, _ = server._check_logind_lock_state()
                self.assertEqual(state, "unverifiable")

            with mock.patch.object(server.subprocess, "run", side_effect=subprocess.TimeoutExpired("loginctl", 2)):
                state, _ = server._check_logind_lock_state()
                self.assertEqual(state, "unverifiable")

    def test_precheck_blocks_all_input_and_capture_tools_when_locked_or_unverifiable(self) -> None:
        for mode_label, comp_res, log_res, expected in (
            ("locked_compositor", ("locked", "compositor_session_lock"), ("unlocked", "logind_unlocked"), "SESSION_LOCKED"),
            ("locked_logind", ("unlocked", "compositor_unlocked"), ("locked", "logind_locked_hint"), "SESSION_LOCKED"),
            ("unverifiable_compositor", ("unverifiable", "compositor_lock_field_missing"), ("unlocked", "logind_unlocked"), "SESSION_LOCK_UNVERIFIABLE"),
            ("unverifiable_logind", ("unlocked", "compositor_unlocked"), ("unverifiable", "loginctl_exit_1"), "SESSION_LOCK_UNVERIFIABLE"),
        ):
            with (
                mock.patch.object(server, "_check_hyprland_lock_state", return_value=comp_res),
                mock.patch.object(server, "_check_logind_lock_state", return_value=log_res),
                mock.patch.object(server, "_run_cmd") as run_mock,
                mock.patch.object(server, "_wl_copy") as wl_copy_mock,
            ):
                server._LOGIND_UNLOCKED_CACHE_UNTIL = 0.0
                self.assertEqual(server.screenshot(after_ms=0), expected, msg=mode_label)
                self.assertEqual(server.screenshot(window="0xaaa111"), expected, msg=mode_label)
                self.assertEqual(server.read_text(), expected, msg=mode_label)
                self.assertEqual(server.find_text("Submit"), expected, msg=mode_label)
                self.assertEqual(server.wait_for(mode="stable"), expected, msg=mode_label)
                self.assertEqual(server.move_and_click(100, 200), expected, msg=mode_label)
                self.assertEqual(server.drag(100, 200, 300, 400), expected, msg=mode_label)
                self.assertEqual(server.type_text("hello"), expected, msg=mode_label)
                self.assertEqual(server.paste_text("hello", restore_clipboard=True), expected, msg=mode_label)
                self.assertEqual(server.press_key("Home"), expected, msg=mode_label)
                self.assertEqual(server.hotkey("SUPER", "K"), expected, msg=mode_label)
                self.assertEqual(server.scroll("down", 5), expected, msg=mode_label)
                self.assertEqual(server.scroll_and_capture("down", 5, steps=2), expected, msg=mode_label)
                pag_lock = json.loads(server.paginate_and_capture(key="Down"))
                self.assertEqual(pag_lock["status"], expected, msg=mode_label)
                self.assertEqual(pag_lock["stopped_reason"], "session_locked", msg=mode_label)
                self.assertEqual(server.click_and_type(100, 200, "hi"), expected, msg=mode_label)
                self.assertEqual(server.switch_workspace("1"), expected, msg=mode_label)
                self.assertEqual(server.focus_window(window_class="brave"), expected, msg=mode_label)
                self.assertEqual(server.run_actions([{"action": "click", "x": 10, "y": 10}]), expected, msg=mode_label)
                run_mock.assert_not_called()
                wl_copy_mock.assert_not_called()

    def test_mid_operation_session_lock_suspends_and_releases_held_buttons(self) -> None:
        # 1) move_and_click locks mid-bezier -> zero ydotool clicks fired
        lock_state = {"locked": False}

        def fake_hypr_ipc(cmd: str, timeout: float = 2.0) -> str:
            if cmd == "j/monitors":
                if lock_state["locked"]:
                    return json.dumps([{"name": "eDP-1", "solitaryBlockedBy": ["WINDOWED", "LOCK"]}])
                return json.dumps(SAMPLE_MONITORS_RAW)
            if cmd == "j/cursorpos":
                return '{"x": 0, "y": 0}'
            if cmd == "j/activewindow":
                return "{}"
            if cmd.startswith("dispatch hl.dsp.cursor.move"):
                return "ok"
            raise AssertionError(f"Unexpected IPC: {cmd}")

        move_count = 0

        def move_lock_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            nonlocal move_count
            if args[:2] == ["hyprctl", "dispatch"] and "cursor.move" in args[2]:
                move_count += 1
                if move_count == 2:
                    lock_state["locked"] = True
                return SimpleNamespace(stdout="ok", stderr="", returncode=0)
            if args[0] == "ydotool":
                raise AssertionError(f"ydotool must not run after lock: {args}")
            return SimpleNamespace(stdout=fake_hypr_ipc("j/monitors" if "monitors" in args else "j/cursorpos"), stderr="", returncode=0)

        # Route _hypr_ipc directly via fake_hypr_ipc while locking on move 2
        def fake_hypr_move_lock(cmd: str, timeout: float = 2.0) -> str:
            nonlocal move_count
            if cmd.startswith("dispatch hl.dsp.cursor.move"):
                move_count += 1
                if move_count == 2:
                    lock_state["locked"] = True
                return "ok"
            return fake_hypr_ipc(cmd, timeout=timeout)

        with (
            mock.patch.object(server, "_hypr_ipc", side_effect=fake_hypr_move_lock),
            mock.patch.object(server, "_check_logind_lock_state", return_value=("unlocked", "logind_unlocked")),
            mock.patch.object(server, "_run_cmd", side_effect=move_lock_run),
        ):
            res = server.move_and_click(900, 700)
        self.assertEqual(res, "SESSION_LOCKED")
        self.assertEqual(move_count, 2)

        # 2) drag locks mid-drag after button down -> MUST release button up in finally
        lock_state["locked"] = False
        held = False
        drag_moves = 0
        yd_cmds: list[list[str]] = []

        def fake_hypr_drag_lock(cmd: str, timeout: float = 2.0) -> str:
            nonlocal drag_moves
            if cmd.startswith("dispatch hl.dsp.cursor.move"):
                if held:
                    drag_moves += 1
                    if drag_moves == 2:
                        lock_state["locked"] = True
                return "ok"
            return fake_hypr_ipc(cmd, timeout=timeout)

        def drag_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            nonlocal held
            if args[0] == "ydotool":
                yd_cmds.append(args)
                if args == ["ydotool", "click", "0x40"]:
                    held = True
                return SimpleNamespace(stdout="", stderr="", returncode=0)
            raise AssertionError(f"Unexpected cmd: {args}")

        with (
            mock.patch.object(server, "_hypr_ipc", side_effect=fake_hypr_drag_lock),
            mock.patch.object(server, "_check_logind_lock_state", return_value=("unlocked", "logind_unlocked")),
            mock.patch.object(server, "_run_cmd", side_effect=drag_run),
        ):
            drag_res = server.drag(100, 100, 600, 500)
        self.assertEqual(drag_res, "SESSION_LOCKED")
        self.assertEqual(yd_cmds, [["ydotool", "click", "0x40"], ["ydotool", "click", "0x80"]])

        # 3) type_text locks after 2 characters -> stops typing immediately
        lock_state["locked"] = False
        typed_chars: list[object] = []

        def type_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            typed_chars.append(input_data)
            if len(typed_chars) == 2:
                lock_state["locked"] = True
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        with (
            mock.patch.object(server, "_hypr_ipc", side_effect=fake_hypr_ipc),
            mock.patch.object(server, "_check_logind_lock_state", return_value=("unlocked", "logind_unlocked")),
            mock.patch.object(server, "_run_cmd", side_effect=type_run),
        ):
            type_res = server.type_text("abcdef")
        self.assertEqual(type_res, "SESSION_LOCKED")
        self.assertEqual(typed_chars, ["a", "b"])

        # 4) scroll_and_capture & wait_for & run_actions(restore_workspace=True) mid-operation locks
        lock_state["locked"] = False
        raw_png = _make_png(400, 300)
        grim_count = 0

        def sc_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            nonlocal grim_count
            if args[0] == "grim":
                grim_count += 1
                return SimpleNamespace(stdout=raw_png, stderr=b"", returncode=0)
            if args[:3] == ["ydotool", "mousemove", "--wheel"]:
                lock_state["locked"] = True
                return SimpleNamespace(stdout="", stderr="", returncode=0)
            return SimpleNamespace(stdout="ok", stderr="", returncode=0)

        with (
            mock.patch.object(server, "_hypr_ipc", side_effect=fake_hypr_ipc),
            mock.patch.object(server, "_check_logind_lock_state", return_value=("unlocked", "logind_unlocked")),
            mock.patch.object(server, "_run_cmd", side_effect=sc_run),
        ):
            sc_res = server.scroll_and_capture(steps=3)
        self.assertEqual(sc_res, "SESSION_LOCKED")
        self.assertEqual(grim_count, 1)

        # wait_for locks after first poll
        lock_state["locked"] = False
        wf_polls = 0

        def wf_run(
            args: list[str], binary: bool = False, check: bool = True, input_data: object = None
        ) -> SimpleNamespace:
            nonlocal wf_polls
            if args[0] == "grim":
                wf_polls += 1
                if wf_polls == 1:
                    lock_state["locked"] = True
                return SimpleNamespace(stdout=raw_png, stderr=b"", returncode=0)
            return SimpleNamespace(stdout="ok", stderr="", returncode=0)

        with (
            mock.patch.object(server, "_hypr_ipc", side_effect=fake_hypr_ipc),
            mock.patch.object(server, "_check_logind_lock_state", return_value=("unlocked", "logind_unlocked")),
            mock.patch.object(server, "_run_cmd", side_effect=wf_run),
        ):
            wf_res = server.wait_for(mode="change", timeout_ms=3000)
        self.assertEqual(wf_res, "SESSION_LOCKED")
        self.assertEqual(wf_polls, 1)

        # run_actions(restore_workspace=True) locks mid-macro -> aborts AND does NOT restore workspace
        lock_state["locked"] = False
        dispatches: list[str] = []

        def ra_hypr(cmd: str, timeout: float = 2.0) -> str:
            if cmd.startswith("dispatch "):
                dispatches.append(cmd[len("dispatch "):])
                if 'workspace = "1"' in cmd:
                    lock_state["locked"] = True
                return "ok"
            return fake_hypr_ipc(cmd, timeout=timeout)

        with (
            mock.patch.object(server, "_hypr_ipc", side_effect=ra_hypr),
            mock.patch.object(server, "_check_logind_lock_state", return_value=("unlocked", "logind_unlocked")),
            mock.patch.object(server, "_run_cmd") as ra_run_mock,
        ):
            ra_res = server.run_actions(
                steps=[
                    {"action": "switch_workspace", "workspace": "1"},
                    {"action": "click", "x": 100, "y": 100},
                ],
                restore_workspace=True,
            )
        self.assertEqual(ra_res, "SESSION_LOCKED")
        self.assertNotIn('hl.dsp.focus({ workspace = "2" })', dispatches)
        ra_run_mock.assert_not_called()

        # screenshot(after_ms=200) locks during sleep -> aborts before grim
        lock_state["locked"] = False

        def lock_during_sleep(_secs: float) -> bool:
            lock_state["locked"] = True
            return True

        with (
            mock.patch.object(server, "_hypr_ipc", side_effect=fake_hypr_ipc),
            mock.patch.object(server, "_check_logind_lock_state", return_value=("unlocked", "logind_unlocked")),
            mock.patch.object(server, "_interruptible_sleep", side_effect=lock_during_sleep),
            mock.patch.object(server, "_run_cmd") as ss_run_mock,
        ):
            ss_res = server.screenshot(after_ms=200)
        self.assertEqual(ss_res, "SESSION_LOCKED")
        ss_run_mock.assert_not_called()

    def test_get_desktop_state_reports_session_lock(self) -> None:
        with (
            mock.patch.object(
                server,
                "_hypr_ipc",
                side_effect=lambda cmd, timeout=2.0: (
                    json.dumps([{"name": "eDP-1", "x": 0, "y": 0, "width": 1920, "height": 1080, "scale": 1.0, "transform": 0, "focused": True, "solitaryBlockedBy": ["WINDOWED", "LOCK"], "activeWorkspace": {"id": 1, "name": "1"}}])
                    if cmd == "j/monitors"
                    else ('{"x": 10, "y": 20}' if cmd == "j/cursorpos" else "{}")
                ),
            ),
            mock.patch.object(server, "_check_logind_lock_state", return_value=("unlocked", "logind_unlocked")),
        ):
            st = json.loads(server.get_desktop_state())

        self.assertEqual(st["status"], "locked")
        self.assertEqual(st["session_lock"]["state"], "locked")
        self.assertTrue(st["session_lock"]["locked"])
        self.assertTrue(st["session_lock"]["verified"])
        self.assertEqual(st["session_lock"]["reason"], "compositor_session_lock")


if __name__ == "__main__":
    unittest.main()
