#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Installer control-flow checks; no real services, sessions or modules touched."""
import importlib.util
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
        return subprocess.CompletedProcess(args, 0, "", "")

    def test_waits_for_original_logout(self):
        with patch.object(installer, "session_properties", side_effect=[{"Class": "user"}, None]), \
                patch.object(installer.time, "sleep") as sleep, \
                patch.object(installer, "desktop_sessions", return_value=[]):
            installer.activate(self.stage)
        sleep.assert_called_once_with(2)
        self.assertEqual(self.states, ["activating", "active"])
        self.assertEqual(self.commands[0], ("systemctl", "stop", "display-manager.service"))
        self.assertIn("motion_reuse=Y", next(c for c in self.commands if c[0] == "insmod"))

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


if __name__ == "__main__":
    unittest.main()
