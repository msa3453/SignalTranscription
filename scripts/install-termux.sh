#!/usr/bin/env bash
# Install and configure signal-transcriber directly on an Android phone via Termux.
#
# Prerequisites on Android:
#   1. Install Termux from F-Droid (NOT the outdated Play Store version):
#      https://f-droid.org/packages/com.termux/
#   2. (Optional) Install Termux:API from F-Droid for clipboard / URL helpers.
#   3. Open Termux and run:
#        pkg update && pkg install -y git
#        git clone https://github.com/msa3453/SignalTranscription.git ~/signal-transcriber
#        bash ~/signal-transcriber/scripts/install-termux.sh
#
# Why proot-distro Ubuntu?
#   signal-cli bundles native libsignal_jni.so compiled for glibc Linux arm64,
#   and Eclipse Temurin Java 25 arm64 targets glibc. Running Ubuntu inside
#   Termux's proot-distro keeps everything 100% local, open-source, and unrooted!

set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
DISTRO="ubuntu"

if [ -z "${TERMUX_VERSION:-}" ] && [ ! -d "/data/data/com.termux" ]; then
  echo "Warning: This script is designed for Termux on Android."
  echo "On macOS/Linux desktops, run ./setup.sh instead."
  exit 1
fi

echo "==> Installing Termux prerequisites (proot-distro, curl)..."
pkg update -y
pkg install -y proot-distro curl

if ! proot-distro list 2>/dev/null | grep -qE "^\s*${DISTRO}\s+.*installed"; then
  echo "==> Installing lightweight Ubuntu rootfs inside Termux..."
  proot-distro install "$DISTRO"
fi

echo "==> Configuring Java 25, Python, ffmpeg, and signal-transcriber inside Ubuntu..."
proot-distro login "$DISTRO" --bind "${REPO_DIR}:/opt/signal-transcriber" -- bash -euo pipefail -c '
  export DEBIAN_FRONTEND=noninteractive
  apt-get update
  apt-get install -y --no-install-recommends \
    ca-certificates curl gnupg python3 python3-venv python3-pip ffmpeg

  # Install Eclipse Temurin 25 JRE (official open-source OpenJDK build for arm64/amd64)
  if ! command -v java >/dev/null 2>&1 || [ "$(java -version 2>&1 | head -n1 | sed -E "s/.*\"([0-9]+).*/\1/")" -lt 25 ]; then
    mkdir -p /etc/apt/keyrings
    curl -fsSL https://packages.adoptium.net/artifactory/api/gpg/key/public \
      | gpg --dearmor -o /etc/apt/keyrings/adoptium.gpg
    . /etc/os-release
    echo "deb [signed-by=/etc/apt/keyrings/adoptium.gpg] https://packages.adoptium.net/artifactory/deb ${VERSION_CODENAME} main" \
      > /etc/apt/sources.list.d/adoptium.list
    apt-get update
    apt-get install -y --no-install-recommends temurin-25-jre
  fi

  python3 -m venv /opt/signal-transcriber-venv
  /opt/signal-transcriber-venv/bin/python -m pip install --upgrade pip
  /opt/signal-transcriber-venv/bin/python -m pip install -e /opt/signal-transcriber
  /opt/signal-transcriber-venv/bin/signal-transcriber setup
'

cat > "$HOME/link-signal-transcriber.sh" <<EOF
#!/usr/bin/env bash
set -euo pipefail
echo "Linking Signal account..."
echo "Tip: Scan the terminal QR code from another device, OR pass --show-uri and open the link."
proot-distro login ${DISTRO} --bind "${REPO_DIR}:/opt/signal-transcriber" -- \
  env SIGNAL_TRANSCRIBER_MOBILE=1 \
  /opt/signal-transcriber-venv/bin/signal-transcriber link --device-name "Phone transcriber" "\$@"
EOF

cat > "$HOME/start-signal-transcriber.sh" <<EOF
#!/usr/bin/env bash
set -euo pipefail
# Hold a wake lock so Android doesn't pause the bot while the screen is off
command -v termux-wake-lock >/dev/null 2>&1 && termux-wake-lock || true
trap 'command -v termux-wake-unlock >/dev/null 2>&1 && termux-wake-unlock || true' EXIT

echo "Starting signal-transcriber on Android (model: base, idle-unload: 120s)..."
proot-distro login ${DISTRO} --bind "${REPO_DIR}:/opt/signal-transcriber" -- \
  env SIGNAL_TRANSCRIBER_MOBILE=1 \
  /opt/signal-transcriber-venv/bin/signal-transcriber bot \
  --model base --device cpu --idle-unload 120 "\$@"
EOF

chmod +x "$HOME/link-signal-transcriber.sh" "$HOME/start-signal-transcriber.sh"

cat <<'EOF'

Android (Termux) setup complete!
  1. Link Signal once:  ~/link-signal-transcriber.sh
  2. Start the bot:     ~/start-signal-transcriber.sh

Tip: To auto-start when your phone boots, install Termux:Boot from F-Droid
and symlink ~/start-signal-transcriber.sh into ~/.termux/boot/.
EOF
