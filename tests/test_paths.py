"""Unit tests for cross-platform paths, hardware defaults, and safe archive extraction."""

from __future__ import annotations

import io
import os
import tarfile
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from signal_transcriber import paths, setup_signal_cli


class TestPathsAndSetup(unittest.TestCase):
    def test_explicit_data_dir_overrides_env_and_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            custom = Path(tmp) / "custom-data"
            with mock.patch.dict(os.environ, {"SIGNAL_TRANSCRIBER_DATA_DIR": str(Path(tmp) / "env-data")}):
                resolved = paths.get_data_dir(custom)
            self.assertEqual(resolved, custom.resolve())

    def test_env_data_dir_used_when_no_explicit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_dir = Path(tmp) / "env-data"
            with mock.patch.dict(os.environ, {"SIGNAL_TRANSCRIBER_DATA_DIR": str(env_dir)}):
                resolved = paths.get_data_dir()
            self.assertEqual(resolved, env_dir.resolve())

    def test_recommended_model_adapts_to_hardware(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SIGNAL_TRANSCRIBER_MODEL", None)
            with mock.patch.object(paths, "has_nvidia_gpu", return_value=True):
                self.assertEqual(paths.recommended_model("auto"), "large-v3-turbo")

            with (
                mock.patch.object(paths, "has_nvidia_gpu", return_value=False),
                mock.patch.object(paths, "is_android_environment", return_value=True),
            ):
                self.assertEqual(paths.recommended_model("auto"), "base")

            with (
                mock.patch.object(paths, "has_nvidia_gpu", return_value=False),
                mock.patch.object(paths, "is_android_environment", return_value=False),
                mock.patch.object(paths, "total_memory_gb", return_value=4.0),
            ):
                self.assertEqual(paths.recommended_model("auto"), "base")

            with (
                mock.patch.object(paths, "has_nvidia_gpu", return_value=False),
                mock.patch.object(paths, "is_android_environment", return_value=False),
                mock.patch.object(paths, "total_memory_gb", return_value=16.0),
                mock.patch("platform.machine", return_value="x86_64"),
            ):
                self.assertEqual(paths.recommended_model("auto"), "small")

    def test_safe_tar_extract_blocks_path_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            tar_path = tmp_path / "evil.tar.gz"
            with tarfile.open(tar_path, "w:gz") as tf:
                info = tarfile.TarInfo(name="../escape.txt")
                payload = b"bad"
                info.size = len(payload)
                tf.addfile(info, io.BytesIO(payload))
            dest = tmp_path / "out"
            dest.mkdir()
            with self.assertRaises(ValueError):
                setup_signal_cli._safe_extract_tar(tar_path, dest)

    def test_disable_windows_quick_edit_clears_and_restores_mode(self) -> None:
        set_calls: list[tuple[int, int]] = []

        class _FakeKernel32:
            def GetStdHandle(self, _std_id: int) -> int:
                return 42

            def GetConsoleMode(self, _handle: int, mode_ptr) -> int:
                # Simulate QuickEdit (0x0040) + standard console flags enabled
                mode_ptr._obj.value = 0x01F7
                return 1

            def SetConsoleMode(self, handle: int, mode: int) -> int:
                set_calls.append((handle, mode))
                return 1

        fake_windll = types.SimpleNamespace(kernel32=_FakeKernel32())
        with (
            mock.patch.object(paths.sys, "platform", "win32"),
            mock.patch.object(paths.ctypes, "windll", fake_windll, create=True),
        ):
            with paths.disable_windows_quick_edit():
                self.assertEqual(len(set_calls), 1)
                handle, disabled_mode = set_calls[0]
                self.assertEqual(handle, 42)
                self.assertEqual(disabled_mode & 0x0040, 0)
                self.assertNotEqual(disabled_mode & 0x0080, 0)

        # Restored original mode on exit
        self.assertEqual(len(set_calls), 2)
        self.assertEqual(set_calls[1], (42, 0x01F7))

    def test_disable_windows_quick_edit_noop_on_non_windows(self) -> None:
        with mock.patch.object(paths.sys, "platform", "linux"):
            with paths.disable_windows_quick_edit():
                pass


if __name__ == "__main__":
    unittest.main()
