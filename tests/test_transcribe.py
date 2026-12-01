"""Unit tests for local-cache-first Whisper loading and offline enforcement."""

from __future__ import annotations

import os
import sys
import types
import unittest
from unittest import mock

from signal_transcriber import transcribe


class _FakeModel:
    def transcribe(self, _audio, **_kw):
        return iter([]), types.SimpleNamespace(language="en")


class _FakeLocalEntryNotFoundError(Exception):
    pass


_FakeLocalEntryNotFoundError.__name__ = "LocalEntryNotFoundError"


def _install_fake_ml_modules(whisper_cls):
    fake_np = types.ModuleType("numpy")
    fake_np.float32 = "float32"
    fake_np.zeros = lambda n, dtype=None: [0.0] * n
    fake_fw = types.ModuleType("faster_whisper")
    fake_fw.WhisperModel = whisper_cls
    return mock.patch.dict(sys.modules, {"numpy": fake_np, "faster_whisper": fake_fw})


class TestLocalCacheFirst(unittest.TestCase):
    def test_telemetry_disabled_by_default(self) -> None:
        self.assertEqual(os.environ.get("HF_HUB_DISABLE_TELEMETRY"), "1")

    def test_cached_model_never_contacts_huggingface(self) -> None:
        calls: list[tuple[str, str, bool]] = []

        def fake_whisper(name, device, compute_type, local_files_only=False):
            calls.append((name, device, local_files_only))
            if device == "cuda":
                raise RuntimeError("CUDA driver unavailable")
            return _FakeModel()

        with _install_fake_ml_modules(fake_whisper):
            backend = transcribe.FasterWhisperBackend("small", "auto", local_only=False)

        self.assertEqual(backend.device, "cpu")
        # Both cuda attempt and cpu fallback MUST stay local_files_only=True
        self.assertEqual(calls, [("small", "cuda", True), ("small", "cpu", True)])

    def test_missing_cache_downloads_once_when_allowed(self) -> None:
        calls: list[tuple[str, str, bool]] = []

        def fake_whisper(name, device, compute_type, local_files_only=False):
            calls.append((name, device, local_files_only))
            if local_files_only:
                raise _FakeLocalEntryNotFoundError("Cannot find an appropriate cached snapshot")
            return _FakeModel()

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("HF_HUB_OFFLINE", None)
            with _install_fake_ml_modules(fake_whisper):
                backend = transcribe.FasterWhisperBackend("small", "cpu", local_only=False)

        self.assertEqual(backend.device, "cpu")
        self.assertEqual(calls, [("small", "cpu", True), ("small", "cpu", False)])

    def test_offline_flag_blocks_download_when_cache_missing(self) -> None:
        calls: list[tuple[str, str, bool]] = []

        def fake_whisper(name, device, compute_type, local_files_only=False):
            calls.append((name, device, local_files_only))
            raise _FakeLocalEntryNotFoundError("Cannot find an appropriate cached snapshot")

        with _install_fake_ml_modules(fake_whisper):
            with self.assertRaises(SystemExit):
                transcribe.FasterWhisperBackend("small", "cpu", local_only=True)

        # Never attempted a network download
        self.assertEqual(calls, [("small", "cpu", True)])

    def test_check_backend_available_reports_missing_backend(self) -> None:
        with (
            mock.patch.object(transcribe, "has_faster_whisper", return_value=False),
            mock.patch("shutil.which", return_value=None),
        ):
            err = transcribe.check_backend_available("auto")
        self.assertIsNotNone(err)
        assert err is not None
        self.assertIn("No local Whisper backend found", err)

    def test_check_backend_available_passes_when_faster_whisper_present(self) -> None:
        with mock.patch.object(transcribe, "has_faster_whisper", return_value=True):
            self.assertIsNone(transcribe.check_backend_available("auto"))


if __name__ == "__main__":
    unittest.main()
