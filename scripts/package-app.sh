#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
APP_PKG_DIR="$REPO_ROOT/app"
DIST_DIR="$REPO_ROOT/dist"
APP_BUNDLE="$DIST_DIR/OpenSkydive.app"
CONTENTS_DIR="$APP_BUNDLE/Contents"
MACOS_DIR="$CONTENTS_DIR/MacOS"
RESOURCES_DIR="$CONTENTS_DIR/Resources"

DEV_ID_HASH="E3A3296AEA27C632EC59C35F420A7004AB9DD1D2"
BUNDLE_ID="com.openskydive.app"

echo "==> [1/5] Building OpenSkydive (release, -j 2)..."
if command -v heavy >/dev/null 2>&1; then
  heavy swift build --package-path "$APP_PKG_DIR" -c release -j 2
else
  swift build --package-path "$APP_PKG_DIR" -c release -j 2
fi

BIN_DIR="$(swift build --package-path "$APP_PKG_DIR" -c release --show-bin-path)"
BUILT_BINARY="$BIN_DIR/OpenSkydive"

if [[ ! -x "$BUILT_BINARY" ]]; then
  echo "ERROR: Expected compiled binary at $BUILT_BINARY" >&2
  exit 1
fi

echo "==> [2/5] Assembling bundle layout at $APP_BUNDLE..."
rm -rf "$APP_BUNDLE"
mkdir -p "$MACOS_DIR" "$RESOURCES_DIR"

cp "$BUILT_BINARY" "$MACOS_DIR/OpenSkydive"
chmod 755 "$MACOS_DIR/OpenSkydive"

# Embedded daemon launcher resolving repo bin/openskydive with all paid API keys stripped ($0.00 fail-closed)
cat > "$RESOURCES_DIR/openskydive-daemon" <<EOF
#!/bin/sh
set -eu
unset OPENAI_API_KEY ANTHROPIC_API_KEY ANTHROPIC_AUTH_TOKEN CLAUDE_API_KEY GEMINI_API_KEY GOOGLE_API_KEY OPENROUTER_API_KEY AI_GATEWAY_API_KEY CODEX_API_KEY DEEPSEEK_API_KEY AZURE_OPENAI_API_KEY XAI_API_KEY MISTRAL_API_KEY GROQ_API_KEY TOGETHER_API_KEY

if [ -n "\${OPENSKYDIVE_DAEMON_BIN:-}" ] && [ -x "\${OPENSKYDIVE_DAEMON_BIN}" ]; then
  exec "\${OPENSKYDIVE_DAEMON_BIN}" "\$@"
fi

REPO_DAEMON="$REPO_ROOT/bin/openskydive"
if [ -x "\$REPO_DAEMON" ]; then
  exec "\$REPO_DAEMON" "\$@"
fi

echo "openskydive-daemon: repo bin/openskydive not found at \$REPO_DAEMON" >&2
exit 127
EOF
chmod 755 "$RESOURCES_DIR/openskydive-daemon"

echo "==> [3/5] Generating AppIcon.icns cleanly in /tmp/openskydive-iconset-*..."
TMP_ICON_ROOT="/tmp/openskydive-iconset-$$"
ICONSET_DIR="$TMP_ICON_ROOT/AppIcon.iconset"
mkdir -p "$ICONSET_DIR"
trap 'rm -rf "$TMP_ICON_ROOT"' EXIT

python3 - "$ICONSET_DIR" <<'PY'
import math
import struct
import sys
import zlib
from pathlib import Path

iconset = Path(sys.argv[1])

def write_icon_png(path: Path, size: int) -> None:
    # Crisp 4-way symmetric rounded squircle (#dc2626) + white "O" ring matching assets/icon.svg
    bg_r, bg_g, bg_b = 0xDC, 0x26, 0x26
    corner = size * (14.0 / 64.0)
    cx = (size - 1) / 2.0
    cy = (size - 1) / 2.0
    half_box = size / 2.0 - corner
    outer_r = size * 0.27
    inner_r = size * 0.165
    aa = 1.15
    half = size // 2

    top_rows = []
    for y in range(half):
        qy = abs(y - cy) - half_box
        dy2 = (y - cy) * (y - cy)
        left_pixels = []
        for x in range(half):
            qx = abs(x - cx) - half_box
            outside_dist = math.hypot(max(qx, 0.0), max(qy, 0.0)) + min(max(qx, qy), 0.0) - corner
            alpha_cov = max(0.0, min(1.0, 0.5 - outside_dist / aa))
            if alpha_cov <= 0.0:
                left_pixels.append(b"\x00\x00\x00\x00")
                continue

            d = math.sqrt((x - cx) * (x - cx) + dy2)
            ring_dist = max(inner_r - d, d - outer_r)
            white_cov = max(0.0, min(1.0, 0.5 - ring_dist / aa))

            r = int(round(bg_r * (1.0 - white_cov) + 255.0 * white_cov))
            g = int(round(bg_g * (1.0 - white_cov) + 255.0 * white_cov))
            b = int(round(bg_b * (1.0 - white_cov) + 255.0 * white_cov))
            a = int(round(255.0 * alpha_cov))
            left_pixels.append(bytes((r, g, b, a)))

        full_row = b"\x00" + b"".join(left_pixels) + b"".join(reversed(left_pixels))
        top_rows.append(full_row)

    raw = b"".join(top_rows) + b"".join(reversed(top_rows))

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return (
            struct.pack(">I", len(payload))
            + tag
            + payload
            + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")
    path.write_bytes(png)

specs = [
    ("icon_16x16.png", 16),
    ("icon_16x16@2x.png", 32),
    ("icon_32x32.png", 32),
    ("icon_32x32@2x.png", 64),
    ("icon_128x128.png", 128),
    ("icon_128x128@2x.png", 256),
    ("icon_256x256.png", 256),
    ("icon_256x256@2x.png", 512),
    ("icon_512x512.png", 512),
    ("icon_512x512@2x.png", 1024),
]

for filename, px in specs:
    write_icon_png(iconset / filename, px)
PY

/usr/bin/iconutil -c icns "$ICONSET_DIR" -o "$RESOURCES_DIR/AppIcon.icns"

echo "==> [4/5] Writing Contents/Info.plist ($BUNDLE_ID)..."
cat > "$CONTENTS_DIR/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleDevelopmentRegion</key>
    <string>en</string>
    <key>CFBundleDisplayName</key>
    <string>OpenSkydive</string>
    <key>CFBundleExecutable</key>
    <string>OpenSkydive</string>
    <key>CFBundleIconFile</key>
    <string>AppIcon</string>
    <key>CFBundleIdentifier</key>
    <string>com.openskydive.app</string>
    <key>CFBundleInfoDictionaryVersion</key>
    <string>6.0</string>
    <key>CFBundleName</key>
    <string>OpenSkydive</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleShortVersionString</key>
    <string>0.1.0</string>
    <key>CFBundleVersion</key>
    <string>1</string>
    <key>LSMinimumSystemVersion</key>
    <string>14.0</string>
    <key>LSUIElement</key>
    <true/>
    <key>NSHighResolutionCapable</key>
    <true/>
    <key>NSScreenCaptureUsageDescription</key>
    <string>OpenSkydive captures on-demand screen snapshots only when you ask it to inspect or guide you through a visible workflow, excluding password managers.</string>
    <key>NSMicrophoneUsageDescription</key>
    <string>OpenSkydive listens to your voice commands only during Push-to-Talk or when you enable Hands-Free voice mode.</string>
    <key>NSSpeechRecognitionUsageDescription</key>
    <string>OpenSkydive transcribes your voice commands on-device to execute local reflexes and desktop actions at $0.00 extra API cost.</string>
    <key>NSAppleEventsUsageDescription</key>
    <string>OpenSkydive sends targeted Apple Events only when an explicit user command requests application automation.</string>
</dict>
</plist>
PLIST

xattr -cr "$APP_BUNDLE" 2>/dev/null || true

echo "==> [5/5] Signing $APP_BUNDLE (non-hanging 5s Developer ID attempt -> ad-hoc fallback)..."
python3 - "$APP_BUNDLE" "$DEV_ID_HASH" "$BUNDLE_ID" <<'PY'
import os
import signal
import subprocess
import sys

app_path, dev_id_hash, bundle_id = sys.argv[1], sys.argv[2], sys.argv[3]

signed_with_dev_id = False
try:
    proc = subprocess.Popen(
        [
            "codesign",
            "--force",
            "--deep",
            "--options",
            "runtime",
            "--sign",
            dev_id_hash,
            app_path,
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        _, stderr_bytes = proc.communicate(timeout=5)
        if proc.returncode == 0:
            signed_with_dev_id = True
            print(f"Signed with Developer ID ({dev_id_hash}).")
        else:
            msg = stderr_bytes.decode("utf-8", errors="replace").strip()
            print(f"Developer ID sign returned {proc.returncode} ({msg}); falling back to ad-hoc signing.")
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()
        print("Developer ID sign timed out after 5s (locked keychain); falling back to ad-hoc signing.")
except Exception as exc:
    print(f"Developer ID sign unavailable ({exc}); falling back to ad-hoc signing.")

if not signed_with_dev_id:
    subprocess.run(
        [
            "codesign",
            "--force",
            "--deep",
            "--sign",
            "-",
            "--identifier",
            bundle_id,
            app_path,
        ],
        stdin=subprocess.DEVNULL,
        check=True,
    )
    print(f"Signed deterministically with ad-hoc identifier ({bundle_id}).")
PY

codesign --verify --deep --strict "$APP_BUNDLE"
echo "==> Verified signature cleanly: $APP_BUNDLE"
