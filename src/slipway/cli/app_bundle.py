"""Build ~/Applications/Slipway.app (macOS), a Dock/Spotlight launcher for Slipway.

Clicking Slipway.app runs `slipway-dashboard open`, starting the LaunchAgent if needed
and opening the authenticated launch link in the default browser.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

BUNDLE_ID_APP = "dev.slipway.app"


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[3]


def _resolve_dashboard_exec(repo_root: Path) -> str:
    """Resolve the best executable invocation for `slipway-dashboard open`."""
    candidates = [
        Path.home() / ".local" / "bin" / "slipway-dashboard",
        repo_root / ".venv" / "bin" / "slipway-dashboard",
    ]
    for cand in candidates:
        if cand.exists() and os.access(cand, os.X_OK):
            return f'exec "{cand}" open'
    which = shutil.which("slipway-dashboard")
    if which:
        return f'exec "{which}" open'
    return f'exec "{sys.executable}" -m slipway.cli.dashboard open'


def _generate_icns(svg_path: Path, output_icns: Path) -> bool:
    """Rasterize an SVG into a macOS .icns icon using qlmanage + sips + iconutil."""
    if not svg_path.is_file():
        return False
    for tool in ("qlmanage", "sips", "iconutil"):
        if shutil.which(tool) is None:
            return False

    with tempfile.TemporaryDirectory(prefix="slipway-icon-") as tmp:
        tmp_dir = Path(tmp)
        res = subprocess.run(
            ["qlmanage", "-t", "-s", "1024", "-o", str(tmp_dir), str(svg_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if res.returncode != 0:
            return False
        png = tmp_dir / f"{svg_path.name}.png"
        if not png.is_file():
            return False

        iconset = tmp_dir / "AppIcon.iconset"
        iconset.mkdir(parents=True, exist_ok=True)
        for size in (16, 32, 128, 256, 512):
            for scale, suffix in ((1, ""), (2, "@2x")):
                px = size * scale
                out_png = iconset / f"icon_{size}x{size}{suffix}.png"
                r = subprocess.run(
                    ["sips", "-z", str(px), str(px), str(png), "--out", str(out_png)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
                if r.returncode != 0:
                    return False

        r = subprocess.run(
            ["iconutil", "-c", "icns", str(iconset), "-o", str(output_icns)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return r.returncode == 0 and output_icns.is_file() and output_icns.stat().st_size > 0


def build_app_bundle(
    app_dir: Path | None = None,
    repo_root: Path | None = None,
) -> Path | None:
    """Build ~/Applications/Slipway.app (or SLIPWAY_APP_DIR/Slipway.app) on macOS."""
    if sys.platform != "darwin":
        print("slipway app-install: macOS only", file=sys.stderr)
        return None

    root = repo_root or _repo_root()
    target_dir = app_dir or Path(os.environ.get("SLIPWAY_APP_DIR", str(Path.home() / "Applications")))
    app_path = target_dir / "Slipway.app"

    if app_path.exists():
        shutil.rmtree(app_path)

    macos_dir = app_path / "Contents" / "MacOS"
    resources_dir = app_path / "Contents" / "Resources"
    macos_dir.mkdir(parents=True, exist_ok=True)
    resources_dir.mkdir(parents=True, exist_ok=True)

    plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Slipway</string>
  <key>CFBundleDisplayName</key><string>Slipway</string>
  <key>CFBundleIdentifier</key><string>{BUNDLE_ID_APP}</string>
  <key>CFBundleExecutable</key><string>slipway-ui</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSUIElement</key><true/>
</dict>
</plist>
"""
    (app_path / "Contents" / "Info.plist").write_text(plist, encoding="utf-8")

    launcher = macos_dir / "slipway-ui"
    exec_line = _resolve_dashboard_exec(root)
    launcher.write_text(
        f"#!/bin/bash\nexport PATH=\"$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH\"\n{exec_line}\n",
        encoding="utf-8",
    )
    launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    icns_dst = resources_dir / "AppIcon.icns"
    icns_src = root / "assets" / "icons" / "AppIcon.icns"
    if icns_src.is_file() and icns_src.stat().st_size > 0:
        shutil.copy2(icns_src, icns_dst)
    else:
        svg_src = root / "assets" / "icons" / "slipway-mark.svg"
        if not svg_src.is_file():
            svg_src = root / "dashboard" / "ui" / "public" / "favicon.svg"
        if not _generate_icns(svg_src, icns_dst):
            print("slipway app-install: icon skipped (app still works)", file=sys.stderr)

    os.utime(app_path, None)
    return app_path
