#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

PYTHON_BIN=""
for candidate in python3.12 python3.11 python3.10 python3; do
  if command -v "$candidate" >/dev/null 2>&1; then
    PYTHON_BIN="$candidate"
    break
  fi
done

if [ -z "$PYTHON_BIN" ]; then
  echo "Error: Python 3.10+ is required." >&2
  exit 1
fi

echo "Creating virtual environment with $PYTHON_BIN ..."
"$PYTHON_BIN" -m venv .venv
.venv/bin/python -m pip install --upgrade pip

if [ "$(uname -s)" = "Linux" ] && command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1; then
  echo "NVIDIA GPU detected; installing with CUDA support..."
  .venv/bin/python -m pip install -e ".[cuda]"
else
  echo "Installing cross-platform local CPU version..."
  .venv/bin/python -m pip install -e .
fi

echo
echo "Checking / installing open-source signal-cli..."
.venv/bin/signal-transcriber setup

echo
echo "Running environment check..."
.venv/bin/signal-transcriber doctor || true

cat <<'EOF'

Setup complete! Next steps:
  1. Link your Signal account once:  .venv/bin/signal-transcriber link
  2. Start the Signal bot:           .venv/bin/signal-transcriber bot
  3. Or watch a folder:              .venv/bin/signal-transcriber watch
EOF
