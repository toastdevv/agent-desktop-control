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
    "paste_text",
    "press_key",
    "run_actions",
    "screenshot",
    "scroll",
    "switch_workspace",
    "type_text",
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
    def test_click_offset_bounds(self) -> None:
        for _ in range(50):
            tx, ty = server.pick_click_offset(100, 200)
            dist = math.hypot(tx - 100, ty - 200)
            self.assertGreaterEqual(dist, 2.0)
            self.assertLessEqual(dist, 5.0)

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

    def test_should_apply_click_offset_rules(self) -> None:
        brave = {"class": "brave-origin", "initialClass": "brave-origin", "at": [12, 42], "size": [1896, 1026]}
        non_browser = {"class": "antigravity", "initialClass": "antigravity", "at": [12, 42], "size": [1896, 1026]}

        self.assertEqual(server.should_apply_click_offset(100, 100, True, None, non_browser), (True, "explicitly_enabled"))
        self.assertEqual(server.should_apply_click_offset(500, 500, False, 80, brave), (False, "explicitly_disabled"))

        self.assertEqual(server.should_apply_click_offset(500, 500, None, 80, non_browser), (False, "non_browser_window"))
        self.assertEqual(server.should_apply_click_offset(99, 13, None, 40, brave), (False, "outside_browser_window"))
        self.assertEqual(server.should_apply_click_offset(500, 500, None, None, brave), (False, "target_size_unspecified"))
        self.assertEqual(
            server.should_apply_click_offset(500, 500, None, 20, brave),
            (False, f"target_below_threshold_{server.SAFE_OFFSET_THRESHOLD_PX}px"),
        )
        self.assertEqual(server.should_apply_click_offset(500, 500, None, 28, brave), (True, "browser_safe_target"))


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

    def test_move_and_click_buttons_and_offset_gating(self) -> None:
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
                if args[:3] == ["hyprctl", "activewindow", "-j"]:
                    return SimpleNamespace(stdout="{}", stderr="", returncode=0)
                return SimpleNamespace(stdout="ok", stderr="", returncode=0)

            with mock.patch.object(server, "_run_cmd", side_effect=fake_run):
                res = json.loads(server.move_and_click(500, 400, button=btn, double_click=True))

            self.assertEqual(res["status"], "ok")
            click_cmds = [c for c in cmds if c[0] == "ydotool"]
            self.assertEqual(click_cmds, [["ydotool", "click", hex_code], ["ydotool", "click", hex_code]])

        brave_win = {"class": "brave-origin", "initialClass": "brave-origin", "at": [12, 42], "size": [1896, 1026]}
        non_browser_win = {"class": "com.mitchellh.ghostty", "initialClass": "com.mitchellh.ghostty", "at": [12, 42], "size": [1896, 1026]}

        def make_fake_run(win_payload: dict):
            def fake_run(
                args: list[str], binary: bool = False, check: bool = True, input_data: object = None
            ) -> SimpleNamespace:
                if args[:3] == ["hyprctl", "cursorpos", "-j"]:
                    return SimpleNamespace(stdout='{"x": 100, "y": 100}', stderr="", returncode=0)
                if args[:3] == ["hyprctl", "activewindow", "-j"]:
                    return SimpleNamespace(stdout=json.dumps(win_payload), stderr="", returncode=0)
                if args[:3] == ["hyprctl", "monitors", "-j"]:
                    return SimpleNamespace(stdout=json.dumps(SAMPLE_MONITORS_RAW), stderr="", returncode=0)
                return SimpleNamespace(stdout="ok", stderr="", returncode=0)
            return fake_run

        with mock.patch.object(server, "_run_cmd", side_effect=make_fake_run(brave_win)):
            res = json.loads(server.move_and_click(500, 400, target_size=40))
        self.assertTrue(res["click_offset_applied"])
        self.assertEqual(res["click_offset_reason"], "browser_safe_target")

        with mock.patch.object(server, "_run_cmd", side_effect=make_fake_run(brave_win)):
            res = json.loads(server.move_and_click(99, 13, target_size=40))
        self.assertFalse(res["click_offset_applied"])
        self.assertEqual(res["clicked"], {"x": 99, "y": 13})

        with mock.patch.object(server, "_run_cmd", side_effect=make_fake_run(non_browser_win)):
            res = json.loads(server.move_and_click(500, 400, target_size=60))
        self.assertFalse(res["click_offset_applied"])
        self.assertEqual(res["clicked"], {"x": 500, "y": 400})

        with mock.patch.object(server, "_run_cmd", side_effect=make_fake_run(brave_win)):
            res = json.loads(server.move_and_click(500, 400, click_offset=False, target_size=80))
        self.assertFalse(res["click_offset_applied"])

        with mock.patch.object(server, "_run_cmd", side_effect=make_fake_run(non_browser_win)):
            res = json.loads(server.move_and_click(500, 400, click_offset=True))
        self.assertTrue(res["click_offset_applied"])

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

        with Image.open(io.BytesIO(img_obj.data)) as out_img:
            self.assertEqual(out_img.format, "JPEG")
            self.assertEqual(out_img.size, (800, 600))
            # Grid line at x=200 global -> ix=100 should alter pixels from plain (24, 32, 48)
            self.assertNotEqual(out_img.getpixel((100, 300)), (24, 32, 48))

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


class TestFastMCPRegistrationAndStdio(unittest.TestCase):
    def test_in_memory_tool_list(self) -> None:
        async def _list() -> list[str]:
            async with Client(server.mcp) as client:
                tools = await client.list_tools()
                return sorted(t.name for t in tools)

        names = asyncio.run(_list())
        self.assertEqual(names, ALL_TOOL_NAMES)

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

        with tempfile.TemporaryDirectory() as tmp:
            stop_f = Path(tmp) / "stop"
            state_f = Path(tmp) / "state.json"
            with (
                mock.patch.object(server, "STOP_FILE", stop_f),
                mock.patch.object(server, "STATE_FILE", state_f),
                mock.patch.object(server, "_hypr_socket_path", return_value=None),
                mock.patch.object(server, "_notify_shell"),
                mock.patch.object(server.time, "sleep"),
                mock.patch.object(
                    server,
                    "list_foreign_toplevels",
                    return_value=[{"identifier": "id-aaa", "app_id": "antigravity", "title": "Antigravity", "address": "0xaaa111"}],
                ),
                mock.patch.object(server, "_run_cmd", side_effect=fake_run),
            ):
                asyncio.run(_exercise())

                # Verify screenshot(after_ms=...) returning ABORTED_BY_USER string also serializes cleanly
                stop_f.touch()

                async def _aborted() -> str:
                    async with Client(server.mcp) as client:
                        res = await client.call_tool("screenshot", {"after_ms": 200})
                        return res.content[0].text

                self.assertEqual(asyncio.run(_aborted()), "ABORTED_BY_USER")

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


if __name__ == "__main__":
    unittest.main()
