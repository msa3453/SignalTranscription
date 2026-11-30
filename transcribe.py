"""Backward-compatible entrypoint for `python transcribe.py`."""

from signal_transcriber.transcribe import main

if __name__ == "__main__":
    main()
