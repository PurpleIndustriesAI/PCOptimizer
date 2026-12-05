"""Cross-platform release packager for Linux and macOS distributions."""
import hashlib
import os
import shutil
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RELEASES = ROOT / "releases"
VERSION = "1.5.4"

LINUX_RUN_SH = """#!/usr/bin/env bash
# PC Optimizer - Linux Portable Entry Point
set -e
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
cd "$DIR"

# Check Python 3
if ! command -v python3 &>/dev/null; then
    echo "⚡ PC Optimizer requires Python 3. Please install python3 (e.g. sudo apt install python3 python3-pip python3-tk)."
    exit 1
fi

# Initialize virtualenv if needed
if [ ! -d ".venv" ]; then
    echo "⚡ Initializing PC Optimizer portable environment..."
    python3 -m venv .venv 2>/dev/null || python3 -m virtualenv .venv 2>/dev/null || true
fi

if [ -f ".venv/bin/activate" ]; then
    source .venv/bin/activate
fi

# Ensure dependencies
if ! python3 -c "import psutil, PIL, pystray" 2>/dev/null; then
    echo "Installing required dependencies (psutil, pystray, pillow)..."
    pip install -q -r requirements.txt 2>/dev/null || pip3 install --user -q -r requirements.txt 2>/dev/null || true
fi

# Execute PC Optimizer
exec python3 "PC Optimizer.pyw" "$@"
"""

LINUX_SETUP_SH = """#!/usr/bin/env bash
# PC Optimizer - Linux Desktop & Application Menu Installer
set -e
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
APP_DIR="$HOME/.local/share/pc-optimizer"
BIN_DIR="$HOME/.local/bin"
DESKTOP_DIR="$HOME/.local/share/applications"
ICON_DIR="$HOME/.local/share/icons/hicolor/256x256/apps"

echo "⚡ Installing PC Optimizer for Linux..."
mkdir -p "$APP_DIR" "$BIN_DIR" "$DESKTOP_DIR" "$ICON_DIR"

# Copy files
cp -r "$DIR"/* "$APP_DIR/"
chmod +x "$APP_DIR/run.sh"

# Symlink to ~/.local/bin
ln -sf "$APP_DIR/run.sh" "$BIN_DIR/pc-optimizer"

# Install icon
if [ -f "$APP_DIR/assets/pc-optimizer.png" ]; then
    cp "$APP_DIR/assets/pc-optimizer.png" "$ICON_DIR/pc-optimizer.png"
fi

# Create Desktop entry
cat <<EOF > "$DESKTOP_DIR/pc-optimizer.desktop"
[Desktop Entry]
Name=PC Optimizer
Comment=Gaming Resource Allocator, Hardware Power Safety & Benchmark Suite
Exec=$APP_DIR/run.sh
Icon=pc-optimizer
Terminal=false
Type=Application
Categories=System;Utility;Game;
Keywords=game;optimize;power;vram;ram;fps;benchmark;
EOF
chmod +x "$DESKTOP_DIR/pc-optimizer.desktop"

echo "✓ Installation complete!"
echo "• Launch from your Application Menu (under System / Games)"
echo "• Or run 'pc-optimizer' from your terminal."
"""

LINUX_DESKTOP = """[Desktop Entry]
Name=PC Optimizer
Comment=Gaming Resource Allocator, Hardware Power Safety & Benchmark Suite
Exec=bash -c "$(dirname %k)/run.sh"
Icon=assets/pc-optimizer.png
Terminal=false
Type=Application
Categories=System;Utility;Game;
Keywords=game;optimize;power;vram;ram;fps;benchmark;
"""

LINUX_INSTALL_MD = """# PC Optimizer - Linux Quick Start Guide ⚡

### Compatibility:
* Ubuntu / Debian / Pop!_OS / Linux Mint
* Fedora / RHEL / AlmaLinux
* Arch Linux / Manjaro / EndeavourOS
* SteamOS (Steam Deck desktop mode)

---

## 🚀 Quick Launch (Portable)
1. Extract the archive:
   ```bash
   tar -xzf PCOptimizer-v1.3.0-linux-x86_64.tar.gz
   cd PCOptimizer-v1.3.0-linux-x86_64
   ```
2. Make `run.sh` executable and launch:
   ```bash
   chmod +x run.sh
   ./run.sh
   ```

---

## 📦 1-Click Desktop & App Menu Installation
To install PC Optimizer permanently into your application launcher:
```bash
chmod +x setup_linux.sh
./setup_linux.sh
```
You can now launch PC Optimizer directly from your GNOME, KDE, or XFCE app menu, or run `pc-optimizer` from anywhere in your shell.

---

## ⚡ Headless CLI for Scripts & Agents
```bash
./run.sh bench status
./run.sh bench start --name "Raid Session"
./run.sh bench stop
./run.sh flush-non-game
```
"""

MAC_RUN_COMMAND = """#!/usr/bin/env bash
# PC Optimizer - macOS Double-Clickable Launcher
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"

# Check Python 3
if ! command -v python3 &>/dev/null; then
    osascript -e 'display dialog "Python 3 is required. Please install python3 (e.g. via brew install python3 or python.org)." buttons {"OK"} default button "OK" with icon stop'
    exit 1
fi

if [ ! -d ".venv" ]; then
    echo "⚡ Initializing PC Optimizer portable environment..."
    python3 -m venv .venv 2>/dev/null || true
fi

if [ -f ".venv/bin/activate" ]; then
    source .venv/bin/activate
fi

if ! python3 -c "import psutil, PIL, pystray" 2>/dev/null; then
    echo "Installing required dependencies..."
    pip install -q -r requirements.txt 2>/dev/null || true
fi

exec python3 "PC Optimizer.pyw" "$@"
"""

MAC_SETUP_SH = """#!/usr/bin/env bash
# PC Optimizer - macOS App & LaunchAgent Installer
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
APP_DIR="$HOME/Applications/PC Optimizer"
BIN_DIR="/usr/local/bin"
[ ! -w "$BIN_DIR" ] && BIN_DIR="$HOME/.local/bin"

echo "⚡ Installing PC Optimizer for macOS..."
mkdir -p "$APP_DIR" "$BIN_DIR"

cp -r "$DIR"/* "$APP_DIR/"
chmod +x "$APP_DIR/run.command"

ln -sf "$APP_DIR/run.command" "$BIN_DIR/pc-optimizer"

echo "✓ Installed successfully into $APP_DIR"
echo "• Double-click 'run.command' in $APP_DIR to launch the GUI."
echo "• Run 'pc-optimizer' from Terminal for headless CLI mode."
"""

MAC_INSTALL_MD = """# PC Optimizer - macOS Quick Start Guide ⚡

### Compatibility:
* Apple Silicon (M1 / M2 / M3 / M4)
* Intel Macs
* macOS Monterey (12), Ventura (13), Sonoma (14), Sequoia (15)

---

## 🚀 Quick Launch
1. Extract the archive:
   ```bash
   tar -xzf PCOptimizer-v1.3.0-macos-universal.tar.gz
   cd PCOptimizer-v1.3.0-macos-universal
   ```
2. Double-click **`run.command`** in Finder (or run `./run.command` in Terminal).

---

## 📦 1-Click Applications Installation
Run the installer:
```bash
chmod +x setup_mac.sh
./setup_mac.sh
```
This installs PC Optimizer into `~/Applications/PC Optimizer` and links `pc-optimizer` to your Terminal PATH.

---

## ⚡ Headless CLI Mode
```bash
./run.command bench status
./run.command bench start --name "Mac Gaming Session"
./run.command bench stop
./run.command flush-non-game
```
"""


def build_package(platform_name: str, out_archive: Path, run_script: str, run_name: str, setup_script: str, install_md: str, is_linux: bool = False):
    staging = ROOT / "build_staging" / platform_name
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)

    # Copy core application files
    shutil.copytree(ROOT / "pc_optimizer", staging / "pc_optimizer")
    shutil.copytree(ROOT / "assets", staging / "assets")
    shutil.copy2(ROOT / "PC Optimizer.pyw", staging / "PC Optimizer.pyw")
    shutil.copy2(ROOT / "requirements.txt", staging / "requirements.txt")
    shutil.copy2(ROOT / "README.md", staging / "README.md")
    shutil.copy2(ROOT / "setup.py", staging / "setup.py")

    # Scripts
    (staging / run_name).write_text(run_script, encoding="utf-8", newline="\n")
    (staging / "setup.sh").write_text(setup_script, encoding="utf-8", newline="\n")
    (staging / f"INSTALL_{'LINUX' if is_linux else 'MAC'}.md").write_text(install_md, encoding="utf-8", newline="\n")

    if is_linux:
        (staging / "pc-optimizer.desktop").write_text(LINUX_DESKTOP, encoding="utf-8", newline="\n")

    # Tar.gz archive
    print(f"Creating {out_archive.name}...")
    with tarfile.open(out_archive, "w:gz") as tar:
        tar.add(staging, arcname=platform_name)

    print(f"[OK] Created {out_archive} ({out_archive.stat().st_size:,} bytes)")


def compute_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest().upper()


def build_kiro_hermes_bundle(out_zip: Path):
    print(f"Creating {out_zip.name}...")
    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as z:
        for p in (ROOT / "pc_optimizer").rglob("*"):
            if "__pycache__" not in p.parts and not p.suffix == ".pyc":
                z.write(p, arcname=p.relative_to(ROOT))
        for p in (ROOT / "assets").rglob("*"):
            z.write(p, arcname=p.relative_to(ROOT))
        if (ROOT / "skills").exists():
            for p in (ROOT / "skills").rglob("*"):
                z.write(p, arcname=p.relative_to(ROOT))
        for f in ["plugin.json", "requirements.txt", "README.md", "SECURITY.md", "setup.py", "PC Optimizer.pyw"]:
            target_file = ROOT / f
            if target_file.exists():
                z.write(target_file, arcname=f)
    print(f"[OK] Created {out_zip} ({out_zip.stat().st_size:,} bytes)")


def build_windows_zip(out_zip: Path):
    win_dir = RELEASES / "PCOptimizer"
    if not win_dir.exists():
        return
    print(f"Creating {out_zip.name}...")
    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED) as z:
        for p in win_dir.rglob("*"):
            if p.is_file():
                z.write(p, arcname=p.relative_to(RELEASES))
    print(f"[OK] Created {out_zip} ({out_zip.stat().st_size:,} bytes)")


def main():
    RELEASES.mkdir(parents=True, exist_ok=True)

    # 1. Linux
    linux_pkg = f"PCOptimizer-v{VERSION}-linux-x86_64"
    linux_tar = RELEASES / f"{linux_pkg}.tar.gz"
    build_package(linux_pkg, linux_tar, LINUX_RUN_SH, "run.sh", LINUX_SETUP_SH, LINUX_INSTALL_MD, is_linux=True)

    # 2. macOS
    mac_pkg = f"PCOptimizer-v{VERSION}-macos-universal"
    mac_tar = RELEASES / f"{mac_pkg}.tar.gz"
    build_package(mac_pkg, mac_tar, MAC_RUN_COMMAND, "run.command", MAC_SETUP_SH, MAC_INSTALL_MD, is_linux=False)

    # 3. Kiro & Hermes bundle
    kiro_hermes_zip = RELEASES / f"PCOptimizer-v{VERSION}-kiro-crew-hermes.zip"
    build_kiro_hermes_bundle(kiro_hermes_zip)

    # 4. Windows zip
    win_zip = RELEASES / f"PCOptimizer-v{VERSION}-windows-x64.zip"
    build_windows_zip(win_zip)

    # Clean staging
    if (ROOT / "build_staging").exists():
        shutil.rmtree(ROOT / "build_staging")

    # Generate SHA256SUMS.txt for current version files
    manifest_lines = []
    for f in sorted(RELEASES.glob(f"*{VERSION}*")):
        if f.is_file() and not f.name.endswith(".sha256"):
            cksum = compute_sha256(f)
            manifest_lines.append(f"{cksum}  {f.name}")
            (f.parent / f"{f.name}.sha256").write_text(f"{cksum.lower()}  {f.name}\n", encoding="ascii")

    sums_file = RELEASES / "SHA256SUMS.txt"
    sums_file.write_text("\n".join(manifest_lines) + "\n", encoding="utf-8")
    print(f"[OK] Generated {sums_file}")


if __name__ == "__main__":
    main()
