#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Installer control-flow checks; no real services, sessions or modules touched."""
import importlib.util
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.dont_write_bytecode = True
SOURCE = Path(__file__).resolve().parents[1] / "tools/install-on-logout.py"
spec = importlib.util.spec_from_file_location("installer", SOURCE)
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.stage = MagicMock()
        self.metadata = dict(kernel="test-kernel", session="original", device="0000:06:00.0",
                             parameters=["sharpen=Y", "dma_batch_rows=16"], original_srcversion="original")
        self.stage.joinpath.return_value.read_text.return_value = json.dumps(self.metadata)
        self.commands = []
        self.states = []
        self.device = MagicMock()
        self.device.name = self.metadata["device"]
        self.patches = [
            patch.object(installer.os, "uname", return_value=MagicMock(release="test-kernel")),
            patch.object(installer, "run", side_effect=self.command),
            patch.object(installer, "status", side_effect=lambda _, state, detail: self.states.append(state)),
            patch.object(installer, "device_path", return_value=self.device),
            patch.object(installer, "restore_files"),
            patch.object(installer, "unload"),
            patch.object(installer, "verify_candidate"),
        ]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)

    def command(self, *args, **kwargs):
        self.commands.append(args)
        output = "running\n" if args == ("systemctl", "show", "--property=SystemState", "--value") else ""
        if args[:3] == ("modinfo", "-F", "depends"):
            output = "drm_ttm_helper,drm_vram_helper\n"
        return subprocess.CompletedProcess(args, 0, output, "")

    def test_waits_for_original_logout(self):
        with patch.object(installer, "session_properties", side_effect=[{"Class": "user"}, None]), \
                patch.object(installer.time, "sleep") as sleep, \
                patch.object(installer, "desktop_sessions", return_value=[]):
            installer.activate(self.stage)
        sleep.assert_called_once_with(2)
        self.assertEqual(self.states, ["activating", "active"])
        self.assertIn(("systemctl", "stop", "display-manager.service"), self.commands)
        self.assertIn("motion_reuse=Y", next(c for c in self.commands if c[0] == "insmod"))
        # Unloading drops helper modules, so they must be back before insmod.
        names = [c[0] for c in self.commands]
        self.assertEqual(self.commands[names.index("insmod") - 1],
                         ("modprobe", "-a", "drm_ttm_helper", "drm_vram_helper"))

    def test_replacement_session_is_not_interrupted(self):
        with patch.object(installer, "session_properties", return_value=None), \
                patch.object(installer, "desktop_sessions", return_value=["replacement"]):
            installer.activate(self.stage)
        self.assertEqual(self.states, ["deferred"])
        self.assertFalse(self.commands)
        installer.unload.assert_not_called()

    def test_failed_activation_uses_original_backup(self):
        installer.verify_candidate.side_effect = RuntimeError("offscreen check failed")
        with patch.object(installer, "session_properties", return_value=None), \
                patch.object(installer, "desktop_sessions", return_value=[]), \
                patch.object(installer, "Path") as paths:
            paths.return_value.exists.return_value = False
            with self.assertRaisesRegex(RuntimeError, "offscreen check failed"):
                installer.activate(self.stage)
        installer.restore_files.assert_called_once_with(self.stage, self.metadata)
        self.assertIn(("modprobe", installer.MODULE, *self.metadata["parameters"]), self.commands)
        self.assertEqual(self.commands[-1], ("systemctl", "start", "display-manager.service"))
        self.assertEqual(self.states[-1], "rolled-back")

    def test_new_login_blocks_disruptive_rollback(self):
        installer.verify_candidate.side_effect = RuntimeError("verification failed")
        with patch.object(installer, "session_properties", return_value=None), \
                patch.object(installer, "desktop_sessions", side_effect=[[], ["new-login"]]):
            with self.assertRaises(RuntimeError):
                installer.activate(self.stage)
        installer.restore_files.assert_not_called()
        self.assertEqual(self.states[-1], "needs-review")
        self.assertEqual(sum(c == ("systemctl", "stop", "display-manager.service") for c in self.commands), 1)

    def test_kernel_change_blocks_activation(self):
        self.metadata["kernel"] = "different-kernel"
        self.stage.joinpath.return_value.read_text.return_value = json.dumps(self.metadata)
        with self.assertRaisesRegex(RuntimeError, "Kernel changed"):
            installer.activate(self.stage)
        self.assertFalse(self.commands)

    def test_closing_session_does_not_block_logout(self):
        with patch.object(installer, "session_properties", return_value={"State": "closing", "Active": "no"}), \
                patch.object(installer.time, "sleep") as sleep, \
                patch.object(installer, "desktop_sessions", return_value=[]):
            installer.activate(self.stage)
        sleep.assert_not_called()
        self.assertEqual(self.states[-1], "active")

    def test_closing_session_still_active_is_waited_for(self):
        with patch.object(installer, "session_properties", side_effect=[
                {"State": "closing", "Active": "yes"}, {"State": "closing", "Active": "no"}]), \
                patch.object(installer.time, "sleep") as sleep, \
                patch.object(installer, "desktop_sessions", return_value=[]):
            installer.activate(self.stage)
        sleep.assert_called_once_with(2)
        self.assertEqual(self.states[-1], "active")

    def test_background_closing_sessions_are_not_desktops(self):
        result = subprocess.CompletedProcess([], 0, "c2 1000 user seat0 tty7\nc4 1000 user seat0 tty7\n", "")
        with patch.object(installer, "run", return_value=result), \
                patch.object(installer, "session_properties", side_effect=[
                    {"State": "closing", "Active": "no", "Seat": "seat0", "Class": "user"},
                    {"State": "active", "Active": "yes", "Seat": "seat0", "Class": "user"}]):
            self.assertEqual(installer.desktop_sessions(), ["c4"])

    def test_shutdown_does_not_restart_display_manager(self):
        with patch.object(installer, "session_properties", return_value=None), \
                patch.object(installer, "desktop_sessions", return_value=[]), \
                patch.object(installer, "run", return_value=subprocess.CompletedProcess([], 0, "stopping\n", "")):
            installer.activate(self.stage)
        installer.unload.assert_not_called()
        self.assertEqual(self.states[-1], "deferred")
        self.assertFalse(self.commands)

    def test_rearm_stops_only_the_matching_waiting_service(self):
        stage = Path("/var/lib/sm750-motion-reuse/example")
        with patch.object(installer, "run", side_effect=[
                subprocess.CompletedProcess([], 0, "activating\n", ""),
                subprocess.CompletedProcess([], 0, str(stage / "installer.py"), ""),
                subprocess.CompletedProcess([], 0, "", ""),
                subprocess.CompletedProcess([], 0, "", "")]) as commands:
            installer.stop_waiting_worker(stage)
        called = [call.args for call in commands.call_args_list]
        self.assertIn(("systemctl", "stop", installer.UNIT + ".service"), called)
        self.assertNotIn(("systemctl", "stop", "display-manager.service"), called)

    def test_rearm_refuses_a_different_pending_service(self):
        with patch.object(installer, "run", side_effect=[
                subprocess.CompletedProcess([], 0, "activating\n", ""),
                subprocess.CompletedProcess([], 0, "different-snapshot", "")]) as commands:
            with self.assertRaisesRegex(RuntimeError, "different activation"):
                installer.stop_waiting_worker(Path("/var/lib/sm750-motion-reuse/example"))
        self.assertEqual(commands.call_count, 2)

    def test_logged_out_rearm_preserves_verified_backup(self):
        payload = b"validated candidate"
        metadata = dict(self.metadata, uid=1000, installed="installed.ko",
                        candidate_srcversion="candidate", candidate_sha256=hashlib.sha256(payload).hexdigest())
        files = {name: MagicMock() for name in ("metadata.json", "status.json", "candidate.ko", "original-module")}
        files["metadata.json"].read_text.return_value = json.dumps(metadata)
        files["status.json"].read_text.return_value = json.dumps({"state": "armed"})
        files["candidate.ko"].read_bytes.return_value = payload
        for item in files.values():
            item.is_symlink.return_value = False
            item.is_file.return_value = True
            item.stat.return_value = MagicMock(st_uid=0, st_mode=0o600)
        stage = MagicMock()
        stage.joinpath.side_effect = lambda name: files[name]
        stage.__truediv__.side_effect = lambda name: files[name]
        properties = dict(User="1000", Seat="seat0", Class="user", Type="x11", State="closing", Active="no")
        with patch.object(installer, "session_properties", return_value=properties), \
                patch.object(installer, "desktop_sessions", return_value=[]), \
                patch.object(installer, "Path") as paths, \
                patch.object(installer, "run", return_value=subprocess.CompletedProcess([], 0, "candidate\n", "")):
            paths.return_value.read_text.return_value = "original"
            self.assertEqual(installer.rearm_preflight(stage, 1000, "closing-session", logged_out=True), metadata)
            with self.assertRaisesRegex(RuntimeError, "graphical session"):
                installer.rearm_preflight(stage, 1000, "closing-session")
            files["original-module"].stat.return_value.st_uid = 1000
            with self.assertRaisesRegex(RuntimeError, "immutable root-owned"):
                installer.rearm_preflight(stage, 1000, "closing-session", logged_out=True)

    def test_logged_out_rearm_refuses_a_new_active_desktop(self):
        self.metadata.update(uid=1000)
        files = {name: MagicMock() for name in ("metadata.json", "status.json")}
        files["metadata.json"].read_text.return_value = json.dumps(self.metadata)
        files["status.json"].read_text.return_value = json.dumps({"state": "armed"})
        self.stage.joinpath.side_effect = lambda name: files[name]
        with patch.object(installer, "session_properties", return_value=None), \
                patch.object(installer, "desktop_sessions", return_value=["new-desktop"]):
            with self.assertRaisesRegex(RuntimeError, "desktop is still present"):
                installer.rearm_preflight(self.stage, 1000, "gone-session", logged_out=True)


if __name__ == "__main__":
    unittest.main()
