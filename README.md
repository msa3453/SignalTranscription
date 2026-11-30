# Signal Voice Message Transcriber

Turn Signal voice messages into text automatically right inside your Signal chats — **100% private, free, local, and open source**. Nothing is ever uploaded to any transcription service.

> **Do you even need to install this?**  
> If someone else in your Signal group chat already runs this tool, **you don't need to install anything.** Just react **📝** to any voice message and the transcript will appear in the chat!

---

## Good to Know Before You Start

- **Only runs while your device is on and awake:** Because everything happens privately on *your* device (not on a cloud server), transcription only happens while the computer or Android phone running it is powered on and awake.
  - If your device is asleep or turned off when someone reacts **📝**, nothing breaks — Signal queues it up and your device will catch up as soon as it wakes back up.
  - If **someone else in the chat** also runs this transcriber while your device is off, *their* device transcribes it right away — and yours will see the transcript when it wakes up and won't post a duplicate.
- **Only works on new voice messages:** Signal doesn't send old message history to newly linked devices, so it can only transcribe voice messages that arrive *after* you link it.
- **First transcription takes a minute:** The very first time it transcribes a message, it downloads the open-source Whisper speech model (~150 MB to 1.6 GB depending on your device) once. Every transcription after that takes just a few seconds and works completely offline from your local cache.

---

## How to Use It (Once Running)

- **Anyone in your chats** can react **📝** to a voice message to get a transcript.
- **You** can also reply directly to a voice message with `/t`.
- You'll briefly see a **⏳** reaction while it's working, then a reply appears quoting the voice message with the transcript (clearly labeled `🤖 Automatic transcript`).
- Your own **📝** reaction or `/t` message is cleaned up automatically afterwards.
- **Multiple people in a chat running it?** They coordinate automatically behind the scenes so every voice message is transcribed **only once**.

### Optional: Auto-Transcribe Every Audio Message (`--all-audio`)

By default, the bot waits for someone to react **📝** or reply `/t` so it doesn't clutter chats where nobody asked for a transcript. If you prefer to **automatically transcribe every voice note and audio message** as soon as it arrives, add the `--all-audio` flag (alias: `--auto`):

- **Windows (one-off in Command Prompt):**
  ```bat
  "Start Signal bot.bat" --all-audio
  ```
  *To make Windows always start this way:* right-click **`Start Signal bot.bat`** → **Create shortcut**, right-click the new shortcut → **Properties**, add ` --all-audio` to the end of the **Target** field, and use that shortcut to start the bot (or place it in `shell:startup`).
- **Mac / Linux:**
  ```bash
  .venv/bin/signal-transcriber bot --all-audio
  ```
- **Android (Termux):**
  ```bash
  ~/start-signal-transcriber.sh --all-audio
  ```
- **Docker:** set `SIGNAL_TRANSCRIBER_ALL_AUDIO=1` in `docker-compose.yml` (or set `command: ["bot", "--all-audio"]`).

> Multi-user deduplication still works in `--all-audio` mode — if two people in the same chat both enable `--all-audio`, only one transcript is posted.

---

## Setup — Pick Your Device

### Windows (PC or Laptop)

1. **Install 3 free prerequisites** (skip any you already have):
   - [Git for Windows](https://git-scm.com/downloads/win) — use default installer options.
   - [Python for Windows](https://www.python.org/downloads/windows/) — **important:** check the **"Add python.exe to PATH"** box at the bottom of the first installer screen!
   - [Java 25 (Eclipse Adoptium)](https://adoptium.net/temurin/releases/?version=25&os=windows) — download the **JRE `.msi`** installer.
2. **Download this project:**
   - Press the **Windows key**, type `cmd`, and press **Enter** to open Command Prompt.
   - Paste this line and press **Enter**:
     ```bat
     git clone https://github.com/msa3453/SignalTranscription.git
     ```
3. **Run setup (one time):**
   - Open File Explorer, go into the new `SignalTranscription` folder, and double-click **`setup.bat`**.
   - Wait until it says **`Setup done!`**, then press any key to close it.
4. **Link your Signal account (one time):**
   - In Command Prompt, paste these two lines (pressing Enter after each):
     ```bat
     cd SignalTranscription
     .venv\Scripts\signal-transcriber link
     ```
   - A QR code will pop up. On your phone, open **Signal → Settings → Linked devices → Link new device** and scan it.
5. **Start transcribing:**
   - Double-click **`Start Signal bot.bat`**.
   - Leave that window open (you can minimize it). Close the window anytime to stop it.

> **Start automatically when Windows turns on (optional):**  
> Press `Win + R`, type `shell:startup`, press **Enter**, and put a shortcut to `Start Signal bot.bat` in the folder that opens.

---

### Mac (macOS)

1. **Install 2 free prerequisites** (skip any you already have):
   - [Python for macOS](https://www.python.org/downloads/macos/)
   - [Java 25 for macOS (Eclipse Adoptium)](https://adoptium.net/temurin/releases/?version=25&os=mac) — download the **JRE `.pkg`** installer (choose **aarch64** for Apple Silicon M1/M2/M3/M4 Macs, or **x64** for older Intel Macs).
2. **Download and set up (one time):**
   - Press **`Cmd + Space`**, type `Terminal`, and press **Enter**.
   - Paste these commands and press **Enter** (if macOS asks to install Apple Command Line Developer Tools so `git` can run, click **Install** and re-run once it finishes):
     ```bash
     git clone https://github.com/msa3453/SignalTranscription.git
     cd SignalTranscription
     ./setup.sh
     ```
3. **Link your Signal account (one time):**
   ```bash
   .venv/bin/signal-transcriber link
   ```
   Scan the QR code shown in Terminal using **Signal → Settings → Linked devices → Link new device** on your phone.
4. **Start transcribing:**
   ```bash
   .venv/bin/signal-transcriber bot
   ```
   Leave the Terminal window open (you can minimize it). Press `Ctrl + C` or close the window to stop.

---

### iPhone / iPad

Apple does not allow iPhones to run background services like this directly on the phone.

- **How to use it from an iPhone:** Set it up on your **Windows PC**, **Mac**, or a small always-on device (like a Raspberry Pi or home server using Docker below). Once it's running there, use it **natively inside the Signal iPhone app** by reacting **📝** or replying `/t` to any voice message.
- Remember that it only responds while the computer hosting it is powered on and awake (otherwise Signal queues your request until the computer wakes up).

---

### Android Phone

You have two options:

- **Option A (Easiest):** Set it up on your computer (Windows or Mac steps above) and react **📝** from Signal on your Android phone.
- **Option B (Run directly on your Android phone — no computer needed, more technical):**
  1. Install [Termux from F-Droid](https://f-droid.org/packages/com.termux/) (do **not** use the outdated Google Play Store version).
  2. Open Termux and paste:
     ```bash
     pkg update && pkg install -y git
     git clone https://github.com/msa3453/SignalTranscription.git ~/signal-transcriber
     bash ~/signal-transcriber/scripts/install-termux.sh
     ```
  3. Link your Signal account once (scan the QR code from another device, or pass `--show-uri`):
     ```bash
     ~/link-signal-transcriber.sh
     ```
  4. Start the transcriber:
     ```bash
     ~/start-signal-transcriber.sh
     ```
  - Uses lightweight phone-friendly settings (`base` model, frees memory after 2 minutes idle) and holds a Termux wake-lock while running. It only transcribes while Termux is running on your phone.

---

### Linux / Raspberry Pi

Requires Python 3.10+, Git, and Java 25+ ([Eclipse Temurin 25 JRE](https://adoptium.net) or OpenJDK 25).

```bash
git clone https://github.com/msa3453/SignalTranscription.git
cd SignalTranscription
./setup.sh
.venv/bin/signal-transcriber link
.venv/bin/signal-transcriber bot
```

---

## How to Pause, Stop, or Completely Remove It

- **Pause / stop temporarily:** Just close the bot window (or press `Ctrl + C`). Your computer's GPU/RAM is completely freed when stopped (and automatically freed after 5 minutes of inactivity even while running).
- **Completely unlink & remove:**
  1. On your phone, open **Signal → Settings → Linked devices** and unlink **"Voice transcriber"**.
  2. Delete the `signal-data` folder (run `signal-transcriber doctor` to see its exact path).

---

## Bonus: Transcribe Audio Files Without Linking Signal

Don't want to link a Signal device? You can still transcribe voice messages locally after downloading them from Signal Desktop (`...` → **Download**):

- **Windows:** Double-click **`Start watcher.bat`** (auto-transcribes new audio files in `Downloads` and copies the text to your clipboard), or drag audio files onto **`Transcribe file.bat`**.
- **Mac / Linux:** Run `.venv/bin/signal-transcriber watch` (watches `~/Downloads`) or `.venv/bin/signal-transcriber transcribe file1.aac file2.opus`.

---

## Advanced & Technical Details

### Direct `pip install` from Git

```bash
pip install "git+https://github.com/msa3453/SignalTranscription.git"
# Windows/Linux with NVIDIA GPU (CUDA 12):
pip install "signal-transcriber[cuda] @ git+https://github.com/msa3453/SignalTranscription.git"

signal-transcriber setup    # downloads open-source signal-cli
signal-transcriber doctor   # checks Python, Java 25+, signal-cli, GPU/RAM
signal-transcriber link     # links Signal account
signal-transcriber bot      # runs the bot
```

### Always-On Docker Setup (Home Server / NAS / Raspberry Pi)

Great if you want 24/7 transcription without leaving a laptop awake. Works on both `amd64` and `arm64`, storing Signal keys and cached models in a Docker volume outside the repo:

```bash
git clone https://github.com/msa3453/SignalTranscription.git
cd SignalTranscription
docker compose run --rm signal-transcriber link
docker compose up -d
```

### Command-Line Options

| Option | Command | What it does |
| --- | --- | --- |
| `--model auto` | `bot`, `watch`, `transcribe` | Auto-picks `large-v3-turbo` (NVIDIA GPU), `small` (desktop CPU), or `base` (phone / <6 GB RAM). Override with `tiny`, `base`, `small`, `medium`, `large-v3-turbo`, or a `.bin` path for `whisper-cpp`. |
| `--device auto\|cuda\|cpu` | `bot`, `watch`, `transcribe` | Choose GPU or CPU execution. |
| `--backend auto\|faster-whisper\|whisper-cpp` | `bot`, `watch`, `transcribe` | Select the local open-source Whisper backend. |
| `--language en` | `bot`, `watch`, `transcribe` | Skip language auto-detection for faster transcription. |
| `--offline` (`--local-only`) | `bot`, `watch`, `transcribe` | Strictly disable even one-time model downloads (once cached, models are **already** loaded 100% offline with zero Hugging Face pings by default). |
| `--idle-unload 300` | `bot` | Unload Whisper after N idle seconds to free GPU/RAM (`-1` keeps loaded). |
| `--all-audio` (`--auto`) | `bot` | Automatically transcribe every incoming voice/audio message without waiting for 📝 or `/t` (still deduplicated; also `SIGNAL_TRANSCRIBER_ALL_AUDIO=1`). |
| `--emoji 🎙️` | `bot` | Change the trigger reaction emoji (default `📝`). |
| `--claim-emoji ⏳` / `--no-claim-emoji` | `bot` | Configure or disable the temporary coordination claim reaction. |
| `--data-dir PATH` | `bot`, `link`, `watch`, `doctor` | Override where Signal keys, attachments, and logs are stored (also `SIGNAL_TRANSCRIBER_DATA_DIR`). |

### How Multi-User Deduplication Works

With zero central servers, all coordination happens directly over Signal:

1. **Trigger-owner priority & staggered backoff:** If you trigger transcription yourself, your bot claims in `0–0.4s`. Other bots in the chat wait `1.5–4.5s` (deterministically spread per message via SHA-256 hash).
2. **Temporary `⏳` claim reaction:** Before loading Whisper, the winning bot reacts `⏳`. Other bots see `⏳` and back off without spending CPU/GPU. The `⏳` reaction is removed as soon as the transcript is posted.
3. **Deterministic tie-breaker:** If two bots claim within the same network round-trip, both compute the same SHA-256 tie rank on `(account_id, timestamp)` — the loser yields, removes its `⏳`, and aborts publishing.
4. **Passive transcript observation:** Any quoted reply starting with `🤖 Automatic transcript` immediately marks that voice message done (even from older bot versions or with `--no-claim-emoji`).
5. **Automatic failover & offline catch-up:** If a claiming bot crashes or removes `⏳` without posting, another bot takes over after `--claim-timeout` seconds (default `90s`). Queued backlog triggers received on startup wait a short drain grace period before claiming.

### Privacy, Open Source & Secret Protection

- **Open-source stack:** Uses [OpenAI Whisper](https://github.com/openai/whisper) open weights via [faster-whisper](https://github.com/SYSTRAN/faster-whisper) (MIT / CTranslate2) or optional [whisper.cpp](https://github.com/ggml-org/whisper.cpp) (MIT), and [signal-cli](https://github.com/AsamK/signal-cli) (GPL-3.0).
- **Network traffic:** Connects only to official Signal servers (`*.signal.org`) for Signal messaging. Open-source Whisper model weights are downloaded **once** from Hugging Face Hub on first use; every load after that (including after idle-unload) reads strictly from the local cache with zero Hugging Face metadata pings and telemetry disabled (`HF_HUB_DISABLE_TELEMETRY=1`). Pass `--offline` to forbid even the first-time download.
- **Where Signal keys live:** Fresh installs store `signal-data/` in your OS user data directory (`%LOCALAPPDATA%\signal-transcriber\signal-data` on Windows, `~/Library/Application Support/signal-transcriber/signal-data` on macOS, `~/.local/share/signal-transcriber/signal-data` on Linux/Termux) with `0700` permissions on POSIX — completely outside any git repository. If a `signal-data/` folder already exists inside a cloned repo, it continues to be used and is ignored by `.gitignore`.
- **Pre-commit secret guard:** Contributors can run `./scripts/install-hooks.sh` to block accidentally staging `signal-data/`, QR codes (`link-qr-*.png`), logs, audio files, `sgnl://linkdevice` URIs, or private keys.

---

## License

MIT — see [LICENSE](LICENSE).
