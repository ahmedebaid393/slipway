#!/usr/bin/env bash
# slipway-app-install.sh: build ~/Applications/Slipway.app (macOS), a Dock/Spotlight launcher for slipway-ui.
# Clicking it runs `slipway-dashboard open`: starts the LaunchAgent if needed and opens the unlocked link in the browser.
# Re-runnable. SLIPWAY_APP_DIR overrides the target folder.
set -euo pipefail
[ "$(uname)" = Darwin ] || { echo "slipway-app-install: macOS only" >&2; exit 0; }

REPO=$(cd "$(dirname "$(realpath "${BASH_SOURCE[0]}")")/../../.." && pwd)
APP="${SLIPWAY_APP_DIR:-$HOME/Applications}/Slipway.app"
SVG="$REPO/dashboard/ui/public/favicon.svg"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

cat > "$APP/Contents/Info.plist" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Slipway</string>
  <key>CFBundleDisplayName</key><string>Slipway</string>
  <key>CFBundleIdentifier</key><string>io.github.ahmedebaid393.slipway-ui</string>
  <key>CFBundleExecutable</key><string>slipway-ui</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSUIElement</key><true/>
</dict>
</plist>
EOF

cat > "$APP/Contents/MacOS/slipway-ui" <<EOF
#!/bin/bash
exec "$REPO/bin/slipway-dashboard" open
EOF
chmod +x "$APP/Contents/MacOS/slipway-ui"

# Icon from the dashboard favicon; the app works without it, so any failure only skips the icon.
icon() {
  command -v qlmanage >/dev/null && command -v sips >/dev/null && command -v iconutil >/dev/null || return 1
  local t; t=$(mktemp -d); trap 'rm -rf "$t"' RETURN
  qlmanage -t -s 1024 -o "$t" "$SVG" >/dev/null 2>&1 || return 1
  [ -f "$t/favicon.svg.png" ] || return 1
  mkdir "$t/AppIcon.iconset"
  local s
  for s in 16 32 128 256 512; do
    sips -z $s $s "$t/favicon.svg.png" --out "$t/AppIcon.iconset/icon_${s}x${s}.png" >/dev/null || return 1
    sips -z $((s * 2)) $((s * 2)) "$t/favicon.svg.png" --out "$t/AppIcon.iconset/icon_${s}x${s}@2x.png" >/dev/null || return 1
  done
  iconutil -c icns "$t/AppIcon.iconset" -o "$APP/Contents/Resources/AppIcon.icns"
}
icon || echo "slipway-app-install: icon skipped (app still works)" >&2

touch "$APP"
echo "Slipway.app installed: $APP"
