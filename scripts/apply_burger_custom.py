#!/usr/bin/env python3
"""Apply Burger Remote v1.5.11 customizations to RustDesk 1.5.5 before building:
1. Bump version to 1.5.11 (Cargo.toml, Cargo.lock, pubspec.yaml, portable) for clean semver auto-updates.
2. Hardcode self-hosted Rendezvous server and public key in hbb_common.
3. Raise FPS cap to 144 Hz, out-of-the-box default 60 Hz, 30/60/120/144 segmented selector
   on Windows & Android, preserve last user FPS across all image quality presets and sessions,
   keep full settings compatibility.
4. Wire RustDesk's native Ed25519+SHA-256 signed auto-updater to self-hosted Aliyun update
   endpoint for both Windows (in-app download + verified self-upgrade) and Android (in-app
   download + native APK installer), plus deterministic on-demand update checks.
5. Apply gui-craft restraint-first Burger Remote GUI redesign & pixel-art Burger icon suite
   (aligned with BURGER P2P obsidian/amber palette) across Windows x64 and Android arm64-v8a.
6. Fix FPS game (CS2/Source/DirectX/SDL) cursor hiding across Windows host and Desktop/Mobile
   clients, plus 125 Hz relative mouse polling for 120/144 Hz gaming.
7. Complete Burger Remote rebranding across all UI translations, Windows Control Panel,
   Start Menu / Desktop shortcuts, Windows Service display name, portable EXE metadata,
   and MSI installer ("Burger Remote Setup") while preserving ID/password/auto-update compatibility.
8. Fix Windows fullscreen (handle maximized-before-fullscreen WS_MAXIMIZE quirk + 1-click topbar &
   display menu buttons) and add native Win32 WM_INPUT 3D FPS mouse + 1x1 ClipCursor lock +
   Parsec-style automatic 3D game relative mouse mode + simultaneous multi-button chords.
9. Gaming high-bitrate & anti-stutter overhaul (10–25+ Mbps bitrate tiers, 60Hz HW encoder VBV
   calibration, fast ABR recovery, Windows 1ms timeBeginPeriod frame pacing, persistent video
   Tokio runtime, 2MB TCP buffers, smooth client auto-FPS, multi-thread decode) + out-of-the-box
   configurable Ctrl+Alt+F fullscreen shortcut editable in Settings -> Keyboard Shortcuts.
10. GPUI desktop home, peer management and quick settings in an isolated Windows x64 crate.
11. Opt-in iOS arm64 controller for iPhone and iPad, packaged for local signing.
"""

import math
import os
import pathlib
import struct
import sys
import zlib
from urllib.parse import urlparse


def replace_exact(path: pathlib.Path, old: str, new: str, label: str) -> None:
    text = path.read_text(encoding="utf-8")
    count = text.count(old)
    if count != 1:
        raise RuntimeError(
            f"[{label}] expected exactly 1 match in {path}, found {count}"
        )
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    print(f"[OK] Patched {label} in {path}")


# =============================================================================
# Pixel-Art Burger Icon Suite (derived directly from BURGER P2P burger.svg)
# Pure-Python PNG & Windows ICO generator (zero external dependencies)
# =============================================================================

BURGER_SVG_BADGE = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 44 44">'
    '<rect x="1" y="1" width="42" height="42" rx="10" fill="#1b1b23" '
    'stroke="#353440" stroke-width="1.5"/>'
    '<g transform="translate(6 6)">'
    '<path fill="#ff843d" d="M2 13V9h3V6h4V3h14v3h4v3h3v4zM2 23h28v4h-4v2H6v-2H2z"/>'
    '<path fill="#ffcc65" d="M1 16h30v4h-9v2h-4v-2H1z"/>'
    '<path stroke="#fff5cd" stroke-width="2" d="M10 9h3m2-2h2m3 3h3"/>'
    "</g></svg>\n"
)


def _burger_grid_32() -> list[list[tuple[int, int, int, int]]]:
    """Build exact 32x32 RGBA pixel matrix matching BURGER P2P/public/burger.svg."""
    empty = (0, 0, 0, 0)
    bun = (255, 132, 61, 255)      # #ff843d
    cheese = (255, 204, 101, 255)  # #ffcc65
    sesame = (255, 245, 205, 255)  # #fff5cd
    grid = [[empty for _ in range(32)] for _ in range(32)]

    def fill(x0: int, y0: int, x1: int, y1: int, col: tuple[int, int, int, int]) -> None:
        for y in range(y0, y1):
            row = grid[y]
            for x in range(x0, x1):
                row[x] = col

    # Top bun: M2 13 V9 h3 V6 h4 V3 h14 v3 h4 v3 h3 v4 z
    fill(9, 3, 23, 6, bun)
    fill(5, 6, 27, 9, bun)
    fill(2, 9, 30, 13, bun)
    # Bottom bun: M2 23 h28 v4 h-4 v2 H6 v-2 H2 z
    fill(2, 23, 30, 27, bun)
    fill(6, 27, 26, 29, bun)
    # Cheese/patty: M1 16 h30 v4 h-9 v2 h-4 v-2 H1 z
    fill(1, 16, 31, 20, cheese)
    fill(18, 20, 22, 22, cheese)
    # Sesame seeds: stroke-width=2 on M10 9h3 m2-2h2 m3 3h3
    fill(10, 8, 13, 10, sesame)
    fill(15, 6, 17, 8, sesame)
    fill(20, 9, 23, 11, sesame)
    return grid


def _blend(dst: tuple[int, int, int, int], src: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    sa = src[3] / 255.0
    if sa <= 0.0:
        return dst
    if sa >= 1.0:
        return src
    da = dst[3] / 255.0
    oa = sa + da * (1.0 - sa)
    if oa <= 0.0:
        return (0, 0, 0, 0)
    r = int(round((src[0] * sa + dst[0] * da * (1.0 - sa)) / oa))
    g = int(round((src[1] * sa + dst[1] * da * (1.0 - sa)) / oa))
    b = int(round((src[2] * sa + dst[2] * da * (1.0 - sa)) / oa))
    return (max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b)), max(0, min(255, int(round(oa * 255)))))


def _render_burger_rgba(size: int, mode: str = "squircle") -> bytes:
    """Render crisp RGBA buffer of size x size.
    Modes:
      - 'squircle': rounded dark #1B1B23 badge with #353440 hairline rim + centered pixel burger
      - 'circle': circular dark #1B1B23 badge with #353440 hairline rim + centered pixel burger
      - 'adaptive_fg': transparent background, burger scaled to 56% safe zone for Android adaptive icons
      - 'ios': opaque, edge-to-edge square for the system icon mask
      - 'mono': transparent background, pure white burger silhouette for Android status bar
    """
    grid = _burger_grid_32()
    bg_col = (27, 27, 35, 255)      # #1b1b23
    rim_col = (58, 57, 70, 255)     # #3a3946
    out = bytearray(size * size * 4)

    # Compute centered pixel-art burger bounds
    if mode == "adaptive_fg":
        burger_px = size * 0.56
    elif mode == "mono":
        burger_px = size * 0.84
    else:
        burger_px = size * 0.72
    offset = (size - burger_px) / 2.0

    # Geometry parameters for badge background
    half = size / 2.0
    pad = max(0.5, size * 0.03)
    border_w = max(1.0, size * 0.032)
    corner_r = size * 0.22
    inner_half = half - pad - corner_r
    circle_r = half - pad

    for y in range(size):
        cy = y + 0.5
        row_off = y * size * 4
        for x in range(size):
            cx = x + 0.5
            px = bg_col if mode == "ios" else (0, 0, 0, 0)

            if mode == "squircle":
                dx = max(abs(cx - half) - inner_half, 0.0)
                dy = max(abs(cy - half) - inner_half, 0.0)
                dist = math.hypot(dx, dy) - corner_r
                if dist < 0.75:
                    cov = max(0.0, min(1.0, 0.75 - dist))
                    if dist > -border_w:
                        px = (rim_col[0], rim_col[1], rim_col[2], int(round(255 * cov)))
                    else:
                        px = (bg_col[0], bg_col[1], bg_col[2], int(round(255 * cov)))
            elif mode == "circle":
                dist = math.hypot(cx - half, cy - half) - circle_r
                if dist < 0.75:
                    cov = max(0.0, min(1.0, 0.75 - dist))
                    if dist > -border_w:
                        px = (rim_col[0], rim_col[1], rim_col[2], int(round(255 * cov)))
                    else:
                        px = (bg_col[0], bg_col[1], bg_col[2], int(round(255 * cov)))

            # Nearest-neighbor sample of 32x32 pixel-art burger for razor-sharp edges
            gx = int(math.floor((cx - offset) * 32.0 / burger_px))
            gy = int(math.floor((cy - offset) * 32.0 / burger_px))
            if 0 <= gx < 32 and 0 <= gy < 32:
                bcol = grid[gy][gx]
                if bcol[3] > 0:
                    if mode == "mono":
                        bcol = (255, 255, 255, 255)
                    px = _blend(px, bcol)

            i = row_off + x * 4
            out[i] = px[0]
            out[i + 1] = px[1]
            out[i + 2] = px[2]
            out[i + 3] = px[3]

    return bytes(out)


def _encode_png(width: int, height: int, rgba: bytes, *, opaque: bool = False) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    raw = bytearray()
    stride = width * 4
    for y in range(height):
        raw.append(0)  # Filter type 0 (None)
        row = rgba[y * stride : (y + 1) * stride]
        if opaque:
            rgb = bytearray(width * 3)
            for channel in range(3):
                rgb[channel::3] = row[channel::4]
            row = rgb
        raw.extend(row)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2 if opaque else 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
        + chunk(b"IEND", b"")
    )


def _encode_ico_bmp_frame(size: int, rgba: bytes) -> bytes:
    """Encode 32-bit BGRA DIB + 1-bit AND mask for maximum Windows & Rust image-crate compatibility."""
    header = struct.pack(
        "<IIIHHIIIIII",
        40,              # biSize
        size,            # biWidth
        size * 2,        # biHeight (XOR + AND)
        1,               # biPlanes
        32,              # biBitCount
        0,               # biCompression (BI_RGB)
        size * size * 4, # biSizeImage
        0, 0, 0, 0,
    )
    xor_buf = bytearray(size * size * 4)
    stride = size * 4
    # DIB rows are bottom-up, BGRA byte order
    for y in range(size):
        src_row = (size - 1 - y) * stride
        dst_row = y * stride
        for x in range(size):
            si = src_row + x * 4
            di = dst_row + x * 4
            xor_buf[di] = rgba[si + 2]      # B
            xor_buf[di + 1] = rgba[si + 1]  # G
            xor_buf[di + 2] = rgba[si]      # R
            xor_buf[di + 3] = rgba[si + 3]  # A

    and_row_bytes = ((size + 31) // 32) * 4
    and_buf = bytearray(and_row_bytes * size)
    for y in range(size):
        src_row = (size - 1 - y) * stride
        dst_row = y * and_row_bytes
        for x in range(size):
            if rgba[src_row + x * 4 + 3] == 0:
                and_buf[dst_row + (x >> 3)] |= 0x80 >> (x & 7)

    return header + bytes(xor_buf) + bytes(and_buf)


def _encode_ico(sizes: list[int], png_threshold: int = 128) -> bytes:
    frames: list[tuple[int, bytes]] = []
    for sz in sizes:
        rgba = _render_burger_rgba(sz, "squircle")
        if sz >= png_threshold:
            data = _encode_png(sz, sz, rgba)
        else:
            data = _encode_ico_bmp_frame(sz, rgba)
        frames.append((sz, data))

    out = bytearray(struct.pack("<HHH", 0, 1, len(frames)))
    offset = 6 + 16 * len(frames)
    for sz, data in frames:
        dim = 0 if sz >= 256 else sz
        out.extend(struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset))
        offset += len(data)
    for _, data in frames:
        out.extend(data)
    return bytes(out)


def generate_burger_icons() -> None:
    """Replace RustDesk icons across Flutter, Windows, MSI, tray, and Android with Burger Remote icons."""
    def write_bytes(rel: str, data: bytes) -> None:
        p = pathlib.Path(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        print(f"[OK] Generated icon {rel} ({len(data)} bytes)")

    # 1. Flutter inline SVG icon (used by Desktop titlebar, Home brand header, Mobile AppBar, About)
    svg_path = pathlib.Path("flutter/assets/icon.svg")
    svg_path.parent.mkdir(parents=True, exist_ok=True)
    svg_path.write_text(BURGER_SVG_BADGE, encoding="utf-8")
    print(f"[OK] Generated {svg_path}")

    # 2. Desktop / MSI / Portable / Tray PNG & ICO assets
    for rel, sz in [
        ("res/icon.png", 512),
        ("res/32x32.png", 32),
        ("res/64x64.png", 64),
        ("res/128x128.png", 128),
        ("res/128x128@2x.png", 256),
    ]:
        write_bytes(rel, _encode_png(sz, sz, _render_burger_rgba(sz, "squircle")))

    app_ico = _encode_ico([16, 24, 32, 48, 64, 128, 256], png_threshold=128)
    write_bytes("res/icon.ico", app_ico)
    write_bytes("flutter/windows/runner/resources/app_icon.ico", app_ico)

    # Tray icon: pure 32-bit BMP-in-ICO frames for universal Rust image::load_from_memory decoding
    tray_ico = _encode_ico([32, 48], png_threshold=999)
    write_bytes("res/tray-icon.ico", tray_ico)

    # 3. Android launcher, adaptive foreground, round, and monochrome status icons
    android_res = pathlib.Path("flutter/android/app/src/main/res")
    mipmaps = [
        ("mipmap-mdpi", 48, 108, 24),
        ("mipmap-hdpi", 72, 162, 36),
        ("mipmap-xhdpi", 96, 216, 48),
        ("mipmap-xxhdpi", 144, 324, 72),
        ("mipmap-xxxhdpi", 192, 432, 96),
    ]
    for folder, legacy_sz, fg_sz, stat_sz in mipmaps:
        base = f"{android_res}/{folder}"
        write_bytes(f"{base}/ic_launcher.png", _encode_png(legacy_sz, legacy_sz, _render_burger_rgba(legacy_sz, "squircle")))
        write_bytes(f"{base}/ic_launcher_round.png", _encode_png(legacy_sz, legacy_sz, _render_burger_rgba(legacy_sz, "circle")))
        write_bytes(f"{base}/ic_launcher_foreground.png", _encode_png(fg_sz, fg_sz, _render_burger_rgba(fg_sz, "adaptive_fg")))
        write_bytes(f"{base}/ic_stat_logo.png", _encode_png(stat_sz, stat_sz, _render_burger_rgba(stat_sz, "mono")))

    # Adaptive icon background (#1b1b23 obsidian slate)
    ic_bg = android_res / "values/ic_launcher_background.xml"
    ic_bg.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<resources>\n"
        '    <color name="ic_launcher_background">#1b1b23</color>\n'
        "</resources>\n",
        encoding="utf-8",
    )
    print(f"[OK] Updated {ic_bg}")

    # Splash screen backgrounds (avoid blinding white flash in dark mode)
    launch_bg = android_res / "drawable/launch_background.xml"
    launch_bg.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<layer-list xmlns:android="http://schemas.android.com/apk/res/android">\n'
        "    <item>\n"
        '        <color android:color="#FAF8F5" />\n'
        "    </item>\n"
        "</layer-list>\n",
        encoding="utf-8",
    )
    launch_bg_v21 = android_res / "drawable-v21/launch_background.xml"
    launch_bg_v21.parent.mkdir(parents=True, exist_ok=True)
    launch_bg_v21.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<layer-list xmlns:android="http://schemas.android.com/apk/res/android">\n'
        "    <item>\n"
        '        <color android:color="#101015" />\n'
        "    </item>\n"
        "</layer-list>\n",
        encoding="utf-8",
    )
    print(f"[OK] Updated Android launch backgrounds")


def apply_gui_craft_overhaul(version: str) -> None:
    """Apply gui-craft restraint-first Burger Remote GUI redesign across Desktop & Mobile."""

    # -------------------------------------------------------------------------
    # A. Windows native window title, metadata, and tray tooltip
    # -------------------------------------------------------------------------
    replace_exact(
        pathlib.Path("src/tray.rs"),
        """    let tooltip = |count: usize| {
        if count == 0 {
            format!(
                "{} {}",
                crate::get_app_name(),
                translate("Service is running".to_owned()),
            )
        } else {
            format!(
                "{} - {}\\n{}",
                crate::get_app_name(),
                translate("Ready".to_owned()),
                translate("{".to_string() + &format!("{count}") + "} sessions"),
            )
        }
    };""",
        """    let tooltip = |count: usize| {
        if count == 0 {
            format!(
                "Burger Remote {}",
                translate("Service is running".to_owned()),
            )
        } else {
            format!(
                "Burger Remote - {}\\n{}",
                translate("Ready".to_owned()),
                translate("{".to_string() + &format!("{count}") + "} sessions"),
            )
        }
    };""",
        "tray_tooltip_burger_branding",
    )

    replace_exact(
        pathlib.Path("flutter/windows/runner/main.cpp"),
        """  std::wstring app_name = L"RustDesk";
  FUNC_RUSTDESK_GET_APP_NAME get_rustdesk_app_name = (FUNC_RUSTDESK_GET_APP_NAME)GetProcAddress(hInstance, "get_rustdesk_app_name");
  if (get_rustdesk_app_name) {
    wchar_t app_name_buffer[512] = {0};
    if (get_rustdesk_app_name(app_name_buffer, 512) == 0) {
      app_name = std::wstring(app_name_buffer);
    }
  }""",
        """  std::wstring app_name = L"Burger Remote";""",
        "win_main_cpp_window_title",
    )

    replace_exact(
        pathlib.Path("flutter/windows/runner/Runner.rc"),
        """            VALUE "CompanyName", "Purslane Tech Pte. Ltd." "\\0"
            VALUE "FileDescription", "RustDesk Remote Desktop" "\\0"
            VALUE "FileVersion", VERSION_AS_STRING "\\0"
            VALUE "InternalName", "rustdesk" "\\0"
            VALUE "LegalCopyright", "Copyright © 2026 Purslane Tech Pte. Ltd. All rights reserved." "\\0"
            VALUE "OriginalFilename", "rustdesk.exe" "\\0"
            VALUE "ProductName", "RustDesk" "\\0\"""",
        """            VALUE "CompanyName", "Burger Remote" "\\0"
            VALUE "FileDescription", "Burger Remote Desktop" "\\0"
            VALUE "FileVersion", VERSION_AS_STRING "\\0"
            VALUE "InternalName", "rustdesk" "\\0"
            VALUE "LegalCopyright", "Copyright © 2026 Burger Remote." "\\0"
            VALUE "OriginalFilename", "rustdesk.exe" "\\0"
            VALUE "ProductName", "Burger Remote" "\\0\"""",
        "win_runner_rc_metadata",
    )

    # -------------------------------------------------------------------------
    # B. Core Theme Engine, Palette, Window Name & Manual Update Helper
    # -------------------------------------------------------------------------
    common_dart = pathlib.Path("flutter/lib/common.dart")
    replace_exact(
        common_dart,
        """  static final light = ColorThemeExtension(
    border: Color(0xFFCCCCCC),
    border2: Color(0xFFBBBBBB),
    border3: Colors.black26,
    highlight: Color(0xFFE5E5E5),
    drag_indicator: Colors.grey[800],
    shadow: Colors.black,
    errorBannerBg: Color(0xFFFDEEEB),
    me: Colors.green,
    toastBg: Colors.black.withOpacity(0.6),
    toastText: Colors.white,
    divider: Colors.black38,
  );

  static final dark = ColorThemeExtension(
    border: Color(0xFF555555),
    border2: Color(0xFFE5E5E5),
    border3: Colors.white24,
    highlight: Color(0xFF3F3F3F),
    drag_indicator: Colors.grey,
    shadow: Colors.grey,
    errorBannerBg: Color(0xFF470F2D),
    me: Colors.greenAccent,
    toastBg: Colors.white.withOpacity(0.6),
    toastText: Colors.black,
    divider: Colors.white38,
  );""",
        """  static final light = ColorThemeExtension(
    border: Color(0xFFE2DAD0),
    border2: Color(0xFFD0C6B9),
    border3: Colors.black12,
    highlight: Color(0xFFEDE6DC),
    drag_indicator: Color(0xFF6B6878),
    shadow: Colors.black26,
    errorBannerBg: Color(0xFFFDF0ED),
    me: Color(0xFF1F9D78),
    toastBg: Color(0xE61B1B23),
    toastText: Color(0xFFF5F4FB),
    divider: Color(0xFFE5DED4),
  );

  static final dark = ColorThemeExtension(
    border: Color(0xFF2E2E3B),
    border2: Color(0xFF444456),
    border3: Colors.white12,
    highlight: Color(0xFF252532),
    drag_indicator: Color(0xFF8B8A9C),
    shadow: Colors.black54,
    errorBannerBg: Color(0xFF331B20),
    me: Color(0xFF38C99D),
    toastBg: Color(0xF0252532),
    toastText: Color(0xFFF5F4FB),
    divider: Color(0xFF2B2B37),
  );""",
        "common_color_theme_extension",
    )

    replace_exact(
        common_dart,
        """  static const Color grayBg = Color(0xFFEFEFF2);
  static const Color accent = Color(0xFF0071FF);
  static const Color accent50 = Color(0x770071FF);
  static const Color accent80 = Color(0xAA0071FF);
  static const Color canvasColor = Color(0xFF212121);
  static const Color border = Color(0xFFCCCCCC);
  static const Color idColor = Color(0xFF00B6F0);
  static const Color darkGray = Color.fromARGB(255, 148, 148, 148);
  static const Color cmIdColor = Color(0xFF21790B);
  static const Color dark = Colors.black87;
  static const Color button = Color(0xFF2C8CFF);
  static const Color hoverBorder = Color(0xFF999999);""",
        """  static const Color grayBg = Color(0xFFF2EDE6);
  static const Color accent = Color(0xFFFF8A4C);
  static const Color accentLight = Color(0xFFDF6322);
  static const Color accent50 = Color(0x80FF8A4C);
  static const Color accent80 = Color(0xCCFF8A4C);
  static const Color canvasColor = Color(0xFF101015);
  static const Color border = Color(0xFFE2DAD0);
  static const Color idColor = Color(0xFFFF9256);
  static const Color darkGray = Color(0xFF8F8E9F);
  static const Color cmIdColor = Color(0xFF21790B);
  static const Color dark = Color(0xFF1C1A22);
  static const Color button = Color(0xFFFF804A);
  static const Color hoverBorder = Color(0xFF525165);""",
        "common_mytheme_colors",
    )

    replace_exact(
        common_dart,
        """  static SwitchThemeData switchTheme() {
    return SwitchThemeData(
        splashRadius: (isDesktop || isWebDesktop) ? 0 : kRadialReactionRadius);
  }

  static RadioThemeData radioTheme() {
    return RadioThemeData(
        splashRadius: (isDesktop || isWebDesktop) ? 0 : kRadialReactionRadius);
  }

  // Checkbox
  static const CheckboxThemeData checkboxTheme = CheckboxThemeData(
    splashRadius: 0,
    shape: RoundedRectangleBorder(
      borderRadius: BorderRadius.all(
        Radius.circular(5),
      ),
    ),
  );""",
        """  static SwitchThemeData switchTheme() {
    return SwitchThemeData(
      splashRadius: (isDesktop || isWebDesktop) ? 0 : kRadialReactionRadius,
      thumbColor: MaterialStateProperty.resolveWith((states) {
        if (states.contains(MaterialState.selected)) return MyTheme.accent;
        return null;
      }),
      trackColor: MaterialStateProperty.resolveWith((states) {
        if (states.contains(MaterialState.selected)) {
          return MyTheme.accent.withOpacity(0.38);
        }
        return null;
      }),
    );
  }

  static RadioThemeData radioTheme() {
    return RadioThemeData(
      splashRadius: (isDesktop || isWebDesktop) ? 0 : kRadialReactionRadius,
      fillColor: MaterialStateProperty.resolveWith((states) {
        if (states.contains(MaterialState.selected)) return MyTheme.accent;
        return null;
      }),
    );
  }

  // Checkbox
  static final CheckboxThemeData checkboxTheme = CheckboxThemeData(
    splashRadius: 0,
    fillColor: MaterialStateProperty.resolveWith((states) {
      if (states.contains(MaterialState.selected)) return MyTheme.accent;
      return null;
    }),
    checkColor: MaterialStateProperty.all(const Color(0xFF1F1107)),
    shape: const RoundedRectangleBorder(
      borderRadius: BorderRadius.all(
        Radius.circular(5),
      ),
    ),
  );""",
        "common_control_themes",
    )

    replace_exact(
        common_dart,
        """  static ThemeData lightTheme = ThemeData(
    // https://stackoverflow.com/questions/77537315/after-upgrading-to-flutter-3-16-the-app-bar-background-color-button-size-and
    useMaterial3: false,
    brightness: Brightness.light,
    hoverColor: Color.fromARGB(255, 224, 224, 224),
    scaffoldBackgroundColor: Colors.white,
    dialogBackgroundColor: Colors.white,
    appBarTheme: AppBarTheme(
      shadowColor: Colors.transparent,
    ),
    dialogTheme: DialogTheme(
      elevation: 15,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(18.0),
        side: BorderSide(
          width: 1,
          color: grayBg,
        ),
      ),
    ),
    scrollbarTheme: scrollbarTheme,
    inputDecorationTheme: isDesktop
        ? InputDecorationTheme(
            fillColor: grayBg,
            filled: true,
            isDense: true,
            border: OutlineInputBorder(
              borderRadius: BorderRadius.circular(8),
            ),
          )
        : null,
    textTheme: const TextTheme(
        titleLarge: TextStyle(fontSize: 19, color: Colors.black87),
        titleSmall: TextStyle(fontSize: 14, color: Colors.black87),
        bodySmall: TextStyle(fontSize: 12, color: Colors.black87, height: 1.25),
        bodyMedium:
            TextStyle(fontSize: 14, color: Colors.black87, height: 1.25),
        labelLarge: TextStyle(fontSize: 16.0, color: MyTheme.accent80)),
    cardColor: grayBg,
    hintColor: Color(0xFFAAAAAA),
    visualDensity: VisualDensity.adaptivePlatformDensity,
    tabBarTheme: const TabBarTheme(
      labelColor: Colors.black87,
    ),
    tooltipTheme: tooltipTheme(),
    splashColor: (isDesktop || isWebDesktop) ? Colors.transparent : null,
    highlightColor: (isDesktop || isWebDesktop) ? Colors.transparent : null,
    splashFactory: (isDesktop || isWebDesktop) ? NoSplash.splashFactory : null,
    textButtonTheme: (isDesktop || isWebDesktop)
        ? TextButtonThemeData(
            style: TextButton.styleFrom(
              splashFactory: NoSplash.splashFactory,
              shape: RoundedRectangleBorder(
                borderRadius: BorderRadius.circular(18.0),
              ),
            ),
          )
        : mobileTextButtonTheme,
    elevatedButtonTheme: ElevatedButtonThemeData(
      style: ElevatedButton.styleFrom(
        backgroundColor: MyTheme.accent,
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(8.0),
        ),
      ),
    ),
    outlinedButtonTheme: OutlinedButtonThemeData(
      style: OutlinedButton.styleFrom(
        backgroundColor: grayBg,
        foregroundColor: Colors.black87,
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(8.0),
        ),
      ),
    ),
    switchTheme: switchTheme(),
    radioTheme: radioTheme(),
    checkboxTheme: checkboxTheme,
    listTileTheme: listTileTheme,
    menuBarTheme: MenuBarThemeData(
        style:
            MenuStyle(backgroundColor: MaterialStatePropertyAll(Colors.white))),
    colorScheme: ColorScheme.light(
        primary: Colors.blue, secondary: accent, background: grayBg),
    popupMenuTheme: PopupMenuThemeData(
        color: Colors.white,
        shape: RoundedRectangleBorder(
          side: BorderSide(
              color: (isDesktop || isWebDesktop)
                  ? Color(0xFFECECEC)
                  : Colors.transparent),
          borderRadius: BorderRadius.all(Radius.circular(8.0)),
        )),
  ).copyWith(
    extensions: <ThemeExtension<dynamic>>[
      ColorThemeExtension.light,
      TabbarTheme.light,
    ],
  );
  static ThemeData darkTheme = ThemeData(
    useMaterial3: false,
    brightness: Brightness.dark,
    hoverColor: Color.fromARGB(255, 45, 46, 53),
    scaffoldBackgroundColor: Color(0xFF18191E),
    dialogBackgroundColor: Color(0xFF18191E),
    appBarTheme: AppBarTheme(
      shadowColor: Colors.transparent,
    ),
    dialogTheme: DialogTheme(
      elevation: 15,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(18.0),
        side: BorderSide(
          width: 1,
          color: Color(0xFF24252B),
        ),
      ),
    ),
    scrollbarTheme: scrollbarThemeDark,
    inputDecorationTheme: (isDesktop || isWebDesktop)
        ? InputDecorationTheme(
            fillColor: Color(0xFF24252B),
            filled: true,
            isDense: true,
            border: OutlineInputBorder(
              borderRadius: BorderRadius.circular(8),
            ),
          )
        : null,
    textTheme: const TextTheme(
      titleLarge: TextStyle(fontSize: 19),
      titleSmall: TextStyle(fontSize: 14),
      bodySmall: TextStyle(fontSize: 12, height: 1.25),
      bodyMedium: TextStyle(fontSize: 14, height: 1.25),
      labelLarge: TextStyle(
        fontSize: 16.0,
        fontWeight: FontWeight.bold,
        color: accent80,
      ),
    ),
    cardColor: Color(0xFF24252B),
    visualDensity: VisualDensity.adaptivePlatformDensity,
    tabBarTheme: const TabBarTheme(
      labelColor: Colors.white70,
    ),
    tooltipTheme: tooltipTheme(),
    splashColor: (isDesktop || isWebDesktop) ? Colors.transparent : null,
    highlightColor: (isDesktop || isWebDesktop) ? Colors.transparent : null,
    splashFactory: (isDesktop || isWebDesktop) ? NoSplash.splashFactory : null,
    textButtonTheme: (isDesktop || isWebDesktop)
        ? TextButtonThemeData(
            style: TextButton.styleFrom(
              splashFactory: NoSplash.splashFactory,
              disabledForegroundColor: Colors.white70,
              foregroundColor: Colors.white70,
              shape: RoundedRectangleBorder(
                borderRadius: BorderRadius.circular(18.0),
              ),
            ),
          )
        : mobileTextButtonTheme,
    elevatedButtonTheme: ElevatedButtonThemeData(
      style: ElevatedButton.styleFrom(
        backgroundColor: MyTheme.accent,
        foregroundColor: Colors.white,
        disabledForegroundColor: Colors.white70,
        disabledBackgroundColor: Colors.white10,
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(8.0),
        ),
      ),
    ),
    outlinedButtonTheme: OutlinedButtonThemeData(
      style: OutlinedButton.styleFrom(
        backgroundColor: Color(0xFF24252B),
        side: BorderSide(color: Colors.white12, width: 0.5),
        disabledForegroundColor: Colors.white70,
        foregroundColor: Colors.white70,
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(8.0),
        ),
      ),
    ),
    switchTheme: switchTheme(),
    radioTheme: radioTheme(),
    checkboxTheme: checkboxTheme,
    listTileTheme: listTileTheme,
    menuBarTheme: MenuBarThemeData(
        style: MenuStyle(
            backgroundColor: MaterialStatePropertyAll(Color(0xFF121212)))),
    colorScheme: ColorScheme.dark(
      primary: Colors.blue,
      secondary: accent,
      background: Color(0xFF24252B),
    ),
    popupMenuTheme: PopupMenuThemeData(
        shape: RoundedRectangleBorder(
      side: BorderSide(color: Colors.white24),
      borderRadius: BorderRadius.all(Radius.circular(8.0)),
    )),
  ).copyWith(
    extensions: <ThemeExtension<dynamic>>[
      ColorThemeExtension.dark,
      TabbarTheme.dark,
    ],
  );""",
        """  static ThemeData lightTheme = ThemeData(
    useMaterial3: false,
    brightness: Brightness.light,
    hoverColor: const Color(0xFFEBE4DB),
    scaffoldBackgroundColor: const Color(0xFFFAF8F5),
    dialogBackgroundColor: Colors.white,
    dividerColor: const Color(0xFFE5DED4),
    appBarTheme: AppBarTheme(
      backgroundColor: Colors.white,
      foregroundColor: Color(0xFF1C1A22),
      elevation: 0,
      shadowColor: Colors.transparent,
      iconTheme: IconThemeData(color: Color(0xFF1C1A22)),
    ),
    cardTheme: CardTheme(
      elevation: 0,
      color: Colors.white,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(12.0),
        side: BorderSide(color: Color(0xFFE5DED4), width: 1),
      ),
    ),
    dialogTheme: DialogTheme(
      elevation: 10,
      backgroundColor: Colors.white,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(14.0),
        side: BorderSide(
          width: 1,
          color: Color(0xFFE2DAD0),
        ),
      ),
    ),
    scrollbarTheme: scrollbarTheme,
    inputDecorationTheme: isDesktop
        ? InputDecorationTheme(
            fillColor: const Color(0xFFEFEAE2),
            filled: true,
            isDense: true,
            border: OutlineInputBorder(
              borderRadius: BorderRadius.circular(10),
              borderSide: const BorderSide(color: Color(0xFFDDD4C8), width: 1),
            ),
            enabledBorder: OutlineInputBorder(
              borderRadius: BorderRadius.circular(10),
              borderSide: const BorderSide(color: Color(0xFFDDD4C8), width: 1),
            ),
            focusedBorder: OutlineInputBorder(
              borderRadius: BorderRadius.circular(10),
              borderSide:
                  const BorderSide(color: Color(0xFFDF6322), width: 1.5),
            ),
          )
        : null,
    textTheme: const TextTheme(
        titleLarge: TextStyle(
            fontSize: 18,
            fontWeight: FontWeight.w600,
            color: Color(0xFF1C1A22)),
        titleSmall: TextStyle(fontSize: 14, color: Color(0xFF1C1A22)),
        bodySmall: TextStyle(fontSize: 12, color: Color(0xFF666373), height: 1.3),
        bodyMedium:
            TextStyle(fontSize: 14, color: Color(0xFF1C1A22), height: 1.35),
        labelLarge: TextStyle(fontSize: 15.0, color: Color(0xFFDF6322))),
    cardColor: Colors.white,
    hintColor: const Color(0xFF9490A0),
    visualDensity: VisualDensity.adaptivePlatformDensity,
    tabBarTheme: const TabBarTheme(
      labelColor: Color(0xFF1C1A22),
    ),
    tooltipTheme: tooltipTheme(),
    splashColor: (isDesktop || isWebDesktop) ? Colors.transparent : null,
    highlightColor: (isDesktop || isWebDesktop) ? Colors.transparent : null,
    splashFactory: (isDesktop || isWebDesktop) ? NoSplash.splashFactory : null,
    textButtonTheme: (isDesktop || isWebDesktop)
        ? TextButtonThemeData(
            style: TextButton.styleFrom(
              foregroundColor: const Color(0xFFDF6322),
              splashFactory: NoSplash.splashFactory,
              shape: RoundedRectangleBorder(
                borderRadius: BorderRadius.circular(10.0),
              ),
            ),
          )
        : mobileTextButtonTheme,
    elevatedButtonTheme: ElevatedButtonThemeData(
      style: ElevatedButton.styleFrom(
        elevation: 0,
        backgroundColor: const Color(0xFFDF6322),
        foregroundColor: Colors.white,
        textStyle: const TextStyle(fontWeight: FontWeight.w600),
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(10.0),
        ),
      ),
    ),
    outlinedButtonTheme: OutlinedButtonThemeData(
      style: OutlinedButton.styleFrom(
        backgroundColor: Colors.white,
        foregroundColor: const Color(0xFF1C1A22),
        side: const BorderSide(color: Color(0xFFD3C9BC), width: 1),
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(10.0),
        ),
      ),
    ),
    sliderTheme: SliderThemeData(
      activeTrackColor: const Color(0xFFDF6322),
      inactiveTrackColor: const Color(0xFFDDD4C8),
      thumbColor: const Color(0xFFDF6322),
      overlayColor: const Color(0xFFDF6322).withOpacity(0.16),
    ),
    progressIndicatorTheme: ProgressIndicatorThemeData(
      color: Color(0xFFDF6322),
      linearTrackColor: Color(0xFFE5DED4),
    ),
    bottomNavigationBarTheme: BottomNavigationBarThemeData(
      backgroundColor: Colors.white,
      selectedItemColor: Color(0xFFDF6322),
      unselectedItemColor: Color(0xFF7D798A),
      elevation: 0,
    ),
    switchTheme: switchTheme(),
    radioTheme: radioTheme(),
    checkboxTheme: checkboxTheme,
    listTileTheme: listTileTheme,
    menuBarTheme: MenuBarThemeData(
        style:
            MenuStyle(backgroundColor: MaterialStatePropertyAll(Colors.white))),
    colorScheme: ColorScheme.light(
        primary: Color(0xFFDF6322),
        secondary: accent,
        background: Color(0xFFF2EDE6),
        surface: Colors.white),
    popupMenuTheme: PopupMenuThemeData(
        color: Colors.white,
        shape: RoundedRectangleBorder(
          side: BorderSide(
              color: (isDesktop || isWebDesktop)
                  ? const Color(0xFFE2DAD0)
                  : Colors.transparent),
          borderRadius: const BorderRadius.all(Radius.circular(10.0)),
        )),
  ).copyWith(
    extensions: <ThemeExtension<dynamic>>[
      ColorThemeExtension.light,
      TabbarTheme.light,
    ],
  );
  static ThemeData darkTheme = ThemeData(
    useMaterial3: false,
    brightness: Brightness.dark,
    hoverColor: const Color(0xFF242430),
    scaffoldBackgroundColor: const Color(0xFF101015),
    dialogBackgroundColor: const Color(0xFF1B1B23),
    dividerColor: const Color(0xFF2B2B37),
    appBarTheme: AppBarTheme(
      backgroundColor: Color(0xFF16161D),
      foregroundColor: Color(0xFFF5F4FB),
      elevation: 0,
      shadowColor: Colors.transparent,
      iconTheme: IconThemeData(color: Color(0xFFF5F4FB)),
    ),
    cardTheme: CardTheme(
      elevation: 0,
      color: Color(0xFF1B1B23),
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(12.0),
        side: BorderSide(color: Color(0xFF2E2E3B), width: 1),
      ),
    ),
    dialogTheme: DialogTheme(
      elevation: 14,
      backgroundColor: Color(0xFF1B1B23),
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(14.0),
        side: BorderSide(
          width: 1,
          color: Color(0xFF343442),
        ),
      ),
    ),
    scrollbarTheme: scrollbarThemeDark,
    inputDecorationTheme: (isDesktop || isWebDesktop)
        ? InputDecorationTheme(
            fillColor: const Color(0xFF121218),
            filled: true,
            isDense: true,
            border: OutlineInputBorder(
              borderRadius: BorderRadius.circular(10),
              borderSide: const BorderSide(color: Color(0xFF2F2F3D), width: 1),
            ),
            enabledBorder: OutlineInputBorder(
              borderRadius: BorderRadius.circular(10),
              borderSide: const BorderSide(color: Color(0xFF2F2F3D), width: 1),
            ),
            focusedBorder: OutlineInputBorder(
              borderRadius: BorderRadius.circular(10),
              borderSide:
                  const BorderSide(color: Color(0xFFFF8A4C), width: 1.5),
            ),
          )
        : null,
    textTheme: const TextTheme(
      titleLarge: TextStyle(
          fontSize: 18,
          fontWeight: FontWeight.w600,
          color: Color(0xFFF5F4FB)),
      titleSmall: TextStyle(fontSize: 14, color: Color(0xFFF5F4FB)),
      bodySmall: TextStyle(fontSize: 12, color: Color(0xFFA5A4B4), height: 1.3),
      bodyMedium:
          TextStyle(fontSize: 14, color: Color(0xFFEBEAF4), height: 1.35),
      labelLarge: TextStyle(
        fontSize: 15.0,
        fontWeight: FontWeight.w600,
        color: accent,
      ),
    ),
    cardColor: const Color(0xFF1B1B23),
    hintColor: const Color(0xFF747386),
    visualDensity: VisualDensity.adaptivePlatformDensity,
    tabBarTheme: const TabBarTheme(
      labelColor: Color(0xFFF5F4FB),
    ),
    tooltipTheme: tooltipTheme(),
    splashColor: (isDesktop || isWebDesktop) ? Colors.transparent : null,
    highlightColor: (isDesktop || isWebDesktop) ? Colors.transparent : null,
    splashFactory: (isDesktop || isWebDesktop) ? NoSplash.splashFactory : null,
    textButtonTheme: (isDesktop || isWebDesktop)
        ? TextButtonThemeData(
            style: TextButton.styleFrom(
              splashFactory: NoSplash.splashFactory,
              disabledForegroundColor: Colors.white54,
              foregroundColor: const Color(0xFFFF9256),
              shape: RoundedRectangleBorder(
                borderRadius: BorderRadius.circular(10.0),
              ),
            ),
          )
        : mobileTextButtonTheme,
    elevatedButtonTheme: ElevatedButtonThemeData(
      style: ElevatedButton.styleFrom(
        elevation: 0,
        backgroundColor: MyTheme.accent,
        foregroundColor: const Color(0xFF1E1108),
        disabledForegroundColor: Colors.white54,
        disabledBackgroundColor: Colors.white10,
        textStyle: const TextStyle(fontWeight: FontWeight.w700),
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(10.0),
        ),
      ),
    ),
    outlinedButtonTheme: OutlinedButtonThemeData(
      style: OutlinedButton.styleFrom(
        backgroundColor: const Color(0xFF23232E),
        side: const BorderSide(color: Color(0xFF3B3B4B), width: 1),
        disabledForegroundColor: Colors.white38,
        foregroundColor: const Color(0xFFECEBF4),
        shape: RoundedRectangleBorder(
          borderRadius: BorderRadius.circular(10.0),
        ),
      ),
    ),
    sliderTheme: SliderThemeData(
      activeTrackColor: MyTheme.accent,
      inactiveTrackColor: const Color(0xFF323240),
      thumbColor: const Color(0xFFFF9A62),
      overlayColor: MyTheme.accent.withOpacity(0.18),
    ),
    progressIndicatorTheme: ProgressIndicatorThemeData(
      color: MyTheme.accent,
      linearTrackColor: Color(0xFF2B2B37),
    ),
    bottomNavigationBarTheme: BottomNavigationBarThemeData(
      backgroundColor: Color(0xFF16161D),
      selectedItemColor: MyTheme.accent,
      unselectedItemColor: Color(0xFF8B8A9C),
      elevation: 0,
    ),
    switchTheme: switchTheme(),
    radioTheme: radioTheme(),
    checkboxTheme: checkboxTheme,
    listTileTheme: listTileTheme,
    menuBarTheme: MenuBarThemeData(
        style: MenuStyle(
            backgroundColor: MaterialStatePropertyAll(Color(0xFF16161D)))),
    colorScheme: ColorScheme.dark(
      primary: MyTheme.accent,
      secondary: Color(0xFFFF9256),
      background: Color(0xFF16161D),
      surface: Color(0xFF1B1B23),
    ),
    popupMenuTheme: PopupMenuThemeData(
        color: Color(0xFF1B1B23),
        shape: RoundedRectangleBorder(
      side: BorderSide(color: Color(0xFF343442)),
      borderRadius: BorderRadius.all(Radius.circular(10.0)),
    )),
  ).copyWith(
    extensions: <ThemeExtension<dynamic>>[
      ColorThemeExtension.dark,
      TabbarTheme.dark,
    ],
  );""",
        "common_light_and_dark_themes",
    )

    replace_exact(
        common_dart,
        """      style: const TextStyle(
        color: Colors.blue,
        decoration: TextDecoration.underline,
      ),""",
        """      style: const TextStyle(
        color: MyTheme.accent,
        decoration: TextDecoration.underline,
      ),""",
        "common_link_accent_color",
    )
    replace_exact(
        common_dart,
        "  return Color(0xFF2C8CFF);",
        "  return MyTheme.accent;",
        "common_msgbox_default_accent",
    )
    replace_exact(
        common_dart,
        """String getWindowName({WindowType? overrideType}) {
  final name = bind.mainGetAppNameSync();""",
        """String getWindowName({WindowType? overrideType}) {
  const name = 'Burger Remote';""",
        "common_get_window_name_burger",
    )
    replace_exact(
        common_dart,
        """void checkUpdate() {
  if (!isWeb) {
    if (!bind.isCustomClient()) {
      platformFFI.registerEventHandler(
          kCheckSoftwareUpdateFinish, kCheckSoftwareUpdateFinish,
          (Map<String, dynamic> evt) async {
        if (evt['url'] is String) {
          stateGlobal.updateUrl.value = evt['url'];
        }
      });
      Timer(const Duration(seconds: 1), () async {
        bind.mainGetSoftwareUpdateUrl();
      });
    }
  }
}""",
        """void checkUpdate() {
  if (!isWeb) {
    if (!bind.isCustomClient()) {
      platformFFI.registerEventHandler(
          kCheckSoftwareUpdateFinish, kCheckSoftwareUpdateFinish,
          (Map<String, dynamic> evt) async {
        if (evt['url'] is String) {
          stateGlobal.updateUrl.value = evt['url'];
        }
      });
      Timer(const Duration(seconds: 1), () async {
        bind.mainGetSoftwareUpdateUrl();
      });
    }
  }
}

Future<String?> triggerManualUpdateCheck() async {
  if (isWeb) return null;
  final completer = Completer<String>();
  platformFFI.registerEventHandler(
      kCheckSoftwareUpdateFinish, 'burger-manual-update',
      (Map<String, dynamic> evt) async {
    final u = (evt['url'] is String) ? evt['url'] as String : '';
    stateGlobal.updateUrl.value = u;
    if (!completer.isCompleted) {
      completer.complete(u);
    }
  }, replace: true);
  try {
    await bind.mainSetCommon(key: 'check-update-now', value: '');
    final url = await completer.future.timeout(const Duration(seconds: 8));
    if (url.isNotEmpty) {
      final newVer = bind.mainGetNewVersion();
      showToast(newVer.isNotEmpty
          ? '${translate('Download new version')} ($newVer)'
          : translate('Download new version'));
    } else {
      final cur = await bind.mainGetVersion();
      showToast('已是最新版本 (v$cur)');
    }
    return url;
  } catch (_) {
    showToast('检查更新超时，请稍后重试');
    return null;
  } finally {
    platformFFI.unregisterEventHandler(
        kCheckSoftwareUpdateFinish, 'burger-manual-update');
  }
}""",
        "common_manual_update_check_helper",
    )

    # -------------------------------------------------------------------------
    # C. Desktop Titlebar & Tabbar (obsidian chrome + Burger brand)
    # -------------------------------------------------------------------------
    replace_exact(
        pathlib.Path("flutter/lib/desktop/widgets/titlebar_widget.dart"),
        """const sidebarColor = Color(0xFF0C6AF6);
const backgroundStartColor = Color(0xFF0583EA);
const backgroundEndColor = Color(0xFF0697EA);""",
        """const sidebarColor = Color(0xFF16161D);
const backgroundStartColor = Color(0xFF16161D);
const backgroundEndColor = Color(0xFF1B1B23);""",
        "titlebar_widget_obsidian_palette",
    )

    tabbar_widget = pathlib.Path("flutter/lib/desktop/widgets/tabbar_widget.dart")
    replace_exact(
        tabbar_widget,
        """                        Offstage(
                            offstage: !showTitle,
                            child: const Text(
                              "RustDesk",
                              style: TextStyle(fontSize: 13),
                            ).marginOnly(left: 2))""",
        """                        Offstage(
                            offstage: !showTitle,
                            child: const Text(
                              "Burger Remote",
                              style: TextStyle(
                                  fontSize: 13, fontWeight: FontWeight.w600),
                            ).marginOnly(left: 4))""",
        "tabbar_widget_burger_title",
    )
    replace_exact(
        tabbar_widget,
        """  static const light = TabbarTheme(
      selectedTabIconColor: MyTheme.accent,
      unSelectedTabIconColor: Color.fromARGB(255, 162, 203, 241),
      selectedTextColor: Colors.black,
      unSelectedTextColor: Color.fromARGB(255, 112, 112, 112),
      selectedIconColor: Color.fromARGB(255, 26, 26, 26),
      unSelectedIconColor: Color.fromARGB(255, 96, 96, 96),
      dividerColor: Color.fromARGB(255, 238, 238, 238),
      hoverColor: Colors.white54,
      closeHoverColor: Colors.white,
      selectedTabBackgroundColor: Colors.white54);

  static const dark = TabbarTheme(
      selectedTabIconColor: MyTheme.accent,
      unSelectedTabIconColor: Color.fromARGB(255, 30, 65, 98),
      selectedTextColor: Colors.white,
      unSelectedTextColor: Color.fromARGB(255, 192, 192, 192),
      selectedIconColor: Color.fromARGB(255, 192, 192, 192),
      unSelectedIconColor: Color.fromARGB(255, 255, 255, 255),
      dividerColor: Color.fromARGB(255, 64, 64, 64),
      hoverColor: Colors.black26,
      closeHoverColor: Colors.black,
      selectedTabBackgroundColor: Colors.black26);""",
        """  static const light = TabbarTheme(
      selectedTabIconColor: Color(0xFFDF6322),
      unSelectedTabIconColor: Color(0xFF9C96A5),
      selectedTextColor: Color(0xFF1C1A22),
      unSelectedTextColor: Color(0xFF777382),
      selectedIconColor: Color(0xFF1C1A22),
      unSelectedIconColor: Color(0xFF777382),
      dividerColor: Color(0xFFE2DAD0),
      hoverColor: Color(0xFFEAE2D8),
      closeHoverColor: Color(0xFFDDD4C8),
      selectedTabBackgroundColor: Color(0xFFFAF8F5));

  static const dark = TabbarTheme(
      selectedTabIconColor: MyTheme.accent,
      unSelectedTabIconColor: Color(0xFF7B7A8C),
      selectedTextColor: Color(0xFFF5F4FB),
      unSelectedTextColor: Color(0xFF9E9DAE),
      selectedIconColor: Color(0xFFF5F4FB),
      unSelectedIconColor: Color(0xFFB5B4C4),
      dividerColor: Color(0xFF282834),
      hoverColor: Color(0xFF22222D),
      closeHoverColor: Color(0xFF2F2F3D),
      selectedTabBackgroundColor: Color(0xFF101015));""",
        "tabbar_theme_burger",
    )

    # -------------------------------------------------------------------------
    # D. Desktop Settings: Remove 4px left stripe, clean cards, clean About
    # -------------------------------------------------------------------------
    desktop_settings = pathlib.Path("flutter/lib/desktop/pages/desktop_setting_page.dart")
    replace_exact(
        desktop_settings,
        """  Widget _listItem({required _TabInfo tab}) {
    return Obx(() {
      bool selected = tab.key == selectedTab.value;
      return SizedBox(
        width: _kTabWidth,
        height: _kTabHeight,
        child: InkWell(
          onTap: () {
            if (selectedTab.value != tab.key) {
              int index = DesktopSettingPage.tabKeys.indexOf(tab.key);
              if (index == -1) {
                return;
              }
              controller.jumpToPage(index);
            }
            selectedTab.value = tab.key;
          },
          child: Row(children: [
            Container(
              width: 4,
              height: _kTabHeight * 0.7,
              color: selected ? _accentColor : null,
            ),
            Icon(
              selected ? tab.selected : tab.unselected,
              color: selected ? _accentColor : null,
              size: 20,
            ).marginOnly(left: 13, right: 10),
            Text(
              translate(tab.label),
              style: TextStyle(
                  color: selected ? _accentColor : null,
                  fontWeight: FontWeight.w400,
                  fontSize: _kContentFontSize),
            ),
          ]),
        ),
      );
    });
  }""",
        """  Widget _listItem({required _TabInfo tab}) {
    final isDark = Theme.of(context).brightness == Brightness.dark;
    final activeColor = isDark ? MyTheme.accent : MyTheme.accentLight;
    final activeBg =
        isDark ? const Color(0xFF2A201A) : const Color(0xFFFCEEE5);
    return Obx(() {
      bool selected = tab.key == selectedTab.value;
      return Padding(
        padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 2),
        child: Material(
          color: selected ? activeBg : Colors.transparent,
          borderRadius: BorderRadius.circular(8),
          clipBehavior: Clip.antiAlias,
          child: InkWell(
            onTap: () {
              if (selectedTab.value != tab.key) {
                int index = DesktopSettingPage.tabKeys.indexOf(tab.key);
                if (index == -1) {
                  return;
                }
                controller.jumpToPage(index);
              }
              selectedTab.value = tab.key;
            },
            child: SizedBox(
              height: 40,
              child: Row(children: [
                const SizedBox(width: 12),
                Icon(
                  selected ? tab.selected : tab.unselected,
                  color: selected ? activeColor : null,
                  size: 18,
                ),
                const SizedBox(width: 10),
                Expanded(
                  child: Text(
                    translate(tab.label),
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(
                        color: selected ? activeColor : null,
                        fontWeight:
                            selected ? FontWeight.w600 : FontWeight.w400,
                        fontSize: 14),
                  ),
                ),
              ]),
            ),
          ),
        ),
      );
    });
  }""",
        "desktop_settings_nav_pill_no_left_stripe",
    )

    replace_exact(
        desktop_settings,
        """                    Expanded(
                        child: Text(
                      translate(title),
                      textAlign: TextAlign.start,
                      style: const TextStyle(
                        fontSize: _kTitleFontSize,
                      ),
                    )),""",
        """                    Expanded(
                        child: Text(
                      translate(title),
                      textAlign: TextAlign.start,
                      style: const TextStyle(
                        fontSize: 16,
                        fontWeight: FontWeight.w600,
                      ),
                    )),""",
        "desktop_settings_card_title_scale",
    )

    replace_exact(
        desktop_settings,
        """        child: _Card(title: translate('About RustDesk'), children: [
          Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              const SizedBox(
                height: 8.0,
              ),
              SelectionArea(
                  child: Text('${translate('Version')}: $version')
                      .marginSymmetric(vertical: 4.0)),
              SelectionArea(
                  child: Text('${translate('Build Date')}: $buildDate')
                      .marginSymmetric(vertical: 4.0)),
              if (!isWeb)
                SelectionArea(
                    child: Text('${translate('Fingerprint')}: $fingerprint')
                        .marginSymmetric(vertical: 4.0)),
              SelectionArea(
                  child: Text('${translate('ID')}: $myId')
                      .marginSymmetric(vertical: 4.0)),
              InkWell(
                  onTap: () {
                    launchUrlString('https://rustdesk.com/privacy.html');
                  },
                  child: Text(
                    translate('Privacy Statement'),
                    style: linkStyle,
                  ).marginSymmetric(vertical: 4.0)),
              InkWell(
                  onTap: () {
                    launchUrlString('https://rustdesk.com');
                  },
                  child: Text(
                    translate('Website'),
                    style: linkStyle,
                  ).marginSymmetric(vertical: 4.0)),
              Container(
                decoration: const BoxDecoration(color: Color(0xFF2c8cff)),
                padding:
                    const EdgeInsets.symmetric(vertical: 24, horizontal: 8),
                child: SelectionArea(
                    child: Row(
                  children: [
                    Expanded(
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          Text(
                            'Copyright © ${DateTime.now().toString().substring(0, 4)} Purslane Tech Pte. Ltd.\\n$license',
                            style: const TextStyle(color: Colors.white),
                          ),
                          Text(
                            translate('Slogan_tip'),
                            style: TextStyle(
                                fontWeight: FontWeight.w800,
                                color: Colors.white),
                          )
                        ],
                      ),
                    ),
                  ],
                )),
              ).marginSymmetric(vertical: 4.0)
            ],
          ).marginOnly(left: _kContentHMargin)
        ]),""",
        """        child: _Card(title: 'Burger Remote', children: [
          Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: [
              Row(
                children: [
                  loadIcon(40),
                  const SizedBox(width: 12),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        const Text(
                          'Burger Remote',
                          style: TextStyle(
                            fontSize: 17,
                            fontWeight: FontWeight.w700,
                          ),
                        ),
                        const SizedBox(height: 2),
                        Text(
                          '${translate('Version')} $version',
                          style: Theme.of(context).textTheme.bodySmall,
                        ),
                      ],
                    ),
                  ),
                  OutlinedButton.icon(
                    onPressed: () async {
                      await triggerManualUpdateCheck();
                    },
                    icon: const Icon(Icons.system_update_alt_rounded, size: 16),
                    label: const Text('检查更新'),
                  ),
                ],
              ).marginOnly(top: 4, bottom: 14),
              const Divider(height: 1),
              const SizedBox(height: 10),
              SelectionArea(
                  child: Text('${translate('Build Date')}: $buildDate')
                      .marginSymmetric(vertical: 4.0)),
              if (!isWeb)
                SelectionArea(
                    child: Text('${translate('Fingerprint')}: $fingerprint')
                        .marginSymmetric(vertical: 4.0)),
              SelectionArea(
                  child: Text('${translate('ID')}: $myId')
                      .marginSymmetric(vertical: 4.0)),
              const SizedBox(height: 12),
              Text(
                'Burger Remote — Powered by open-source RustDesk ($license)',
                style: Theme.of(context).textTheme.bodySmall,
              ),
            ],
          ).marginOnly(left: _kContentHMargin),
        ]),""",
        "desktop_settings_about_burger",
    )

    # -------------------------------------------------------------------------
    # E. Peer tabs and Connection Manager header
    # -------------------------------------------------------------------------
    replace_exact(
        pathlib.Path("flutter/lib/common/widgets/peer_tab_page.dart"),
        """          final color = selected
              ? MyTheme.tabbar(context).selectedTextColor
              : MyTheme.tabbar(context).unSelectedTextColor
            ?..withOpacity(0.5);""",
        """          final color = selected
              ? (Theme.of(context).brightness == Brightness.dark
                  ? MyTheme.accent
                  : MyTheme.accentLight)
              : MyTheme.tabbar(context).unSelectedTextColor;""",
        "peer_tab_page_active_accent",
    )

    replace_exact(
        pathlib.Path("flutter/lib/desktop/pages/server_page.dart"),
        """          colors: [
            Color(0xff00bfe1),
            Color(0xff0071ff),
          ],""",
        """          colors: [
            Color(0xFFFF9A56),
            Color(0xFFDF6322),
          ],""",
        "desktop_server_page_cm_gradient",
    )

    # -------------------------------------------------------------------------
    # F. Android Mobile UI: Brand Header, Concave Command Input, Settings Theme
    # -------------------------------------------------------------------------
    mobile_home = pathlib.Path("flutter/lib/mobile/pages/home_page.dart")
    replace_exact(
        mobile_home,
        """          appBar: AppBar(
            centerTitle: true,
            title: appTitle(),
            actions: _pages.elementAt(_selectedIndex).appBarActions,
          ),
          bottomNavigationBar: BottomNavigationBar(
            key: navigationBarKey,
            items: _pages
                .map((page) =>
                    BottomNavigationBarItem(icon: page.icon, label: page.title))
                .toList(),
            currentIndex: _selectedIndex,
            type: BottomNavigationBarType.fixed,
            selectedItemColor: MyTheme.accent, //
            unselectedItemColor: MyTheme.darkGray,""",
        """          appBar: AppBar(
            centerTitle: true,
            elevation: 0,
            bottom: PreferredSize(
              preferredSize: const Size.fromHeight(1),
              child: Container(
                height: 1,
                color: Theme.of(context).dividerColor,
              ),
            ),
            title: appTitle(),
            actions: _pages.elementAt(_selectedIndex).appBarActions,
          ),
          bottomNavigationBar: Container(
            decoration: BoxDecoration(
              border: Border(
                top: BorderSide(color: Theme.of(context).dividerColor, width: 1),
              ),
            ),
            child: BottomNavigationBar(
              key: navigationBarKey,
              elevation: 0,
              items: _pages
                  .map((page) =>
                      BottomNavigationBarItem(icon: page.icon, label: page.title))
                  .toList(),
              currentIndex: _selectedIndex,
              type: BottomNavigationBarType.fixed,
              selectedItemColor: Theme.of(context).brightness == Brightness.dark
                  ? MyTheme.accent
                  : MyTheme.accentLight,
              unselectedItemColor: MyTheme.darkGray,""",
        "mobile_home_appbar_and_nav_hairlines",
    )
    replace_exact(
        mobile_home,
        """                }
              }
            }),
          ),
          body: _pages.elementAt(_selectedIndex),""",
        """                }
              }
            }),
          ),
          ),
          body: _pages.elementAt(_selectedIndex),""",
        "mobile_home_close_nav_wrapper",
    )
    replace_exact(
        mobile_home,
        "    return Text(bind.mainGetAppNameSync());",
        """    final isDark = Theme.of(context).brightness == Brightness.dark;
    final fg = isDark ? const Color(0xFFF5F4FB) : const Color(0xFF1C1A22);
    final accent = isDark ? MyTheme.accent : MyTheme.accentLight;
    return Row(
      mainAxisSize: MainAxisSize.min,
      children: [
        loadIcon(22),
        const SizedBox(width: 8),
        RichText(
          text: TextSpan(
            style: TextStyle(
              fontSize: 16,
              fontWeight: FontWeight.w800,
              letterSpacing: 0.6,
              color: fg,
            ),
            children: [
              const TextSpan(text: 'BURGER '),
              TextSpan(text: 'REMOTE', style: TextStyle(color: accent)),
            ],
          ),
        ),
      ],
    );""",
        "mobile_home_brand_appbar_title",
    )

    mobile_conn = pathlib.Path("flutter/lib/mobile/pages/connection_page.dart")
    replace_exact(
        mobile_conn,
        """  Widget _buildRemoteIDTextField() {
    final w = SizedBox(
      height: 84,
      child: Padding(
        padding: const EdgeInsets.symmetric(vertical: 8, horizontal: 2),
        child: Ink(
          decoration: BoxDecoration(
            color: Theme.of(context).cardColor,
            borderRadius: BorderRadius.all(Radius.circular(13)),
          ),
          child: Row(
            children: <Widget>[
              Expanded(
                child: Container(
                  padding: const EdgeInsets.only(left: 16, right: 16),""",
        """  Widget _buildRemoteIDTextField() {
    final isDark = Theme.of(context).brightness == Brightness.dark;
    final wellBg = isDark ? const Color(0xFF14141B) : const Color(0xFFEFEAE2);
    final wellBorder =
        isDark ? const Color(0xFF2F2F3D) : const Color(0xFFDDD4C8);
    final w = SizedBox(
      height: 78,
      child: Padding(
        padding: const EdgeInsets.symmetric(vertical: 8, horizontal: 2),
        child: Container(
          decoration: BoxDecoration(
            color: wellBg,
            borderRadius: const BorderRadius.all(Radius.circular(14)),
            border: Border.all(color: wellBorder, width: 1),
          ),
          child: Row(
            children: <Widget>[
              Expanded(
                child: Container(
                  padding: const EdgeInsets.only(left: 16, right: 8),""",
        "mobile_conn_concave_input_well",
    )
    replace_exact(
        mobile_conn,
        """              SizedBox(
                width: 60,
                height: 60,
                child: IconButton(
                  icon: const Icon(Icons.arrow_forward,
                      color: MyTheme.darkGray, size: 45),
                  onPressed: onConnect,
                ),
              ),""",
        """              Padding(
                padding: const EdgeInsets.only(right: 8),
                child: Material(
                  color: isDark ? MyTheme.accent : MyTheme.accentLight,
                  borderRadius: BorderRadius.circular(10),
                  clipBehavior: Clip.antiAlias,
                  child: InkWell(
                    onTap: onConnect,
                    child: SizedBox(
                      width: 44,
                      height: 44,
                      child: Icon(
                        Icons.arrow_forward_rounded,
                        color: isDark
                            ? const Color(0xFF1E1108)
                            : Colors.white,
                        size: 24,
                      ),
                    ),
                  ),
                ),
              ),""",
        "mobile_conn_primary_connect_cta",
    )

    mobile_settings = pathlib.Path("flutter/lib/mobile/pages/settings_page.dart")
    replace_exact(
        mobile_settings,
        """    final settings = SettingsList(
      sections: [""",
        """    final settings = SettingsList(
      lightTheme: SettingsThemeData(
        settingsListBackground: Color(0xFFFAF8F5),
        settingsSectionBackground: Colors.white,
        titleTextColor: Color(0xFFDF6322),
        dividerColor: Color(0xFFE5DED4),
        leadingIconsColor: Color(0xFF6B6778),
        tileHighlightColor: Color(0xFFEBE4DB),
        settingsTileTextColor: Color(0xFF1C1A22),
      ),
      darkTheme: SettingsThemeData(
        settingsListBackground: Color(0xFF101015),
        settingsSectionBackground: Color(0xFF1B1B23),
        titleTextColor: MyTheme.accent,
        dividerColor: Color(0xFF2B2B37),
        leadingIconsColor: Color(0xFFA5A4B4),
        tileHighlightColor: Color(0xFF252532),
        settingsTileTextColor: Color(0xFFF5F4FB),
      ),
      sections: [""",
        "mobile_settings_burger_theme_data",
    )
    replace_exact(
        mobile_settings,
        """        SettingsSection(
          title: Text(translate("About")),
          tiles: [
            SettingsTile(
                onPressed: (context) async {
                  await launchUrl(Uri.parse(url));
                },
                title: Text('${translate('Version')}: $version'),
                value: Padding(
                  padding: EdgeInsets.symmetric(vertical: 8),
                  child: Text('rustdesk.com',
                      style: TextStyle(
                        decoration: TextDecoration.underline,
                      )),
                ),
                leading: Icon(Icons.info)),
            SettingsTile(
                title: Text(translate("Build Date")),
                value: Padding(
                  padding: EdgeInsets.symmetric(vertical: 8),
                  child: Text(_buildDate),
                ),
                leading: Icon(Icons.query_builder)),
            if (isAndroid)
              SettingsTile(
                  onPressed: (context) => onCopyFingerprint(_fingerprint),
                  title: Text(translate("Fingerprint")),
                  value: Padding(
                    padding: EdgeInsets.symmetric(vertical: 8),
                    child: Text(_fingerprint),
                  ),
                  leading: Icon(Icons.fingerprint)),
            SettingsTile(
                onPressed: (context) => onCopyId(_myId),
                title: Text(translate("ID")),
                value: Padding(
                  padding: EdgeInsets.symmetric(vertical: 8),
                  child: Text(_myId),
                ),
                leading: Icon(Icons.perm_identity)),
            SettingsTile(
              title: Text(translate("Privacy Statement")),
              onPressed: (context) =>
                  launchUrlString('https://rustdesk.com/privacy.html'),
              leading: Icon(Icons.privacy_tip),
            )
          ],
        ),""",
        """        SettingsSection(
          title: Text(translate("About")),
          tiles: [
            SettingsTile(
                title: Text('Burger Remote'),
                value: Padding(
                  padding: const EdgeInsets.symmetric(vertical: 6),
                  child: Text('${translate('Version')}: $version'),
                ),
                leading: const Icon(Icons.info_outline)),
            SettingsTile(
                onPressed: (context) async {
                  await triggerManualUpdateCheck();
                },
                title: const Text('检查更新'),
                value: const Padding(
                  padding: EdgeInsets.symmetric(vertical: 6),
                  child: Text('自建更新源'),
                ),
                leading: const Icon(Icons.system_update_alt_rounded)),
            SettingsTile(
                title: Text(translate("Build Date")),
                value: Padding(
                  padding: const EdgeInsets.symmetric(vertical: 6),
                  child: Text(_buildDate),
                ),
                leading: const Icon(Icons.query_builder)),
            if (isAndroid)
              SettingsTile(
                  onPressed: (context) => onCopyFingerprint(_fingerprint),
                  title: Text(translate("Fingerprint")),
                  value: Padding(
                    padding: const EdgeInsets.symmetric(vertical: 6),
                    child: Text(_fingerprint),
                  ),
                  leading: const Icon(Icons.fingerprint)),
            SettingsTile(
                onPressed: (context) => onCopyId(_myId),
                title: Text(translate("ID")),
                value: Padding(
                  padding: const EdgeInsets.symmetric(vertical: 6),
                  child: Text(_myId),
                ),
                leading: const Icon(Icons.perm_identity)),
          ],
        ),""",
        "mobile_settings_about_burger",
    )
    replace_exact(
        mobile_settings,
        """void showAbout(OverlayDialogManager dialogManager) {
  dialogManager.show((setState, close, context) {
    return CustomAlertDialog(
      title: Text(translate('About RustDesk')),
      content: Wrap(direction: Axis.vertical, spacing: 12, children: [
        Text('Version: $version'),
        InkWell(
            onTap: () async {
              const url = 'https://rustdesk.com/';
              await launchUrl(Uri.parse(url));
            },
            child: Padding(
              padding: EdgeInsets.symmetric(vertical: 8),
              child: Text('rustdesk.com',
                  style: TextStyle(
                    decoration: TextDecoration.underline,
                  )),
            )),
      ]),
      actions: [],
    );
  }, clickMaskDismiss: true, backDismiss: true);
}""",
        """void showAbout(OverlayDialogManager dialogManager) {
  dialogManager.show((setState, close, context) {
    return CustomAlertDialog(
      title: const Text('Burger Remote'),
      content: Wrap(direction: Axis.vertical, spacing: 10, children: [
        Text('${translate('Version')}: $version'),
        const Text('Powered by open-source RustDesk'),
      ]),
      actions: [
        dialogButton('Close', onPressed: close, isOutline: true),
      ],
    );
  }, clickMaskDismiss: true, backDismiss: true);
}""",
        "mobile_settings_show_about_burger",
    )

    mobile_server = pathlib.Path("flutter/lib/mobile/pages/server_page.dart")
    replace_exact(
        mobile_server,
        """                        style: ElevatedButton.styleFrom(
                          backgroundColor: Colors.blueAccent,
                        ),
                        child: Text(
                          isButtonLocked
                              ? "${translate("I Agree")} (${_countdown}s)"
                              : translate("I Agree"),""",
        """                        style: ElevatedButton.styleFrom(
                          backgroundColor: MyTheme.accent,
                        ),
                        child: Text(
                          isButtonLocked
                              ? "${translate("I Agree")} (${_countdown}s)"
                              : translate("I Agree"),""",
        "mobile_server_agree_btn_accent",
    )
    replace_exact(
        mobile_server,
        """                        style: ElevatedButton.styleFrom(
                          backgroundColor: Colors.blueAccent,
                        ),
                        child: Text(
                          translate("Decline"),""",
        """                        style: ElevatedButton.styleFrom(
                          backgroundColor: const Color(0xFF3A3A4A),
                          foregroundColor: Colors.white,
                        ),
                        child: Text(
                          translate("Decline"),""",
        "mobile_server_decline_btn_neutral",
    )


def apply_burger_ios() -> None:
    """Patch only the device build. Use the existing mobile controller and bridge."""
    import json
    import plistlib

    ios = pathlib.Path("flutter/ios")
    runner = ios / "Runner"
    bundle_id = "com.anicille.burgerremote"
    info = runner / "Info.plist"
    replace_exact(info, "<key>CFBundleDisplayName</key>\n\t<string>RustDesk</string>",
                  "<key>CFBundleDisplayName</key>\n\t<string>Burger Remote</string>", "ios_display_name")
    replace_exact(info, "<key>CFBundleName</key>\n\t<string>RustDesk</string>",
                  "<key>CFBundleName</key>\n\t<string>Burger Remote</string>", "ios_bundle_name")
    replace_exact(info, "<string>com.carriez.rustdesk</string>",
                  f"<string>{bundle_id}</string>", "ios_url_name")
    replace_exact(info, "<string>rustdesk</string>", "<string>burgerremote</string>", "ios_url_scheme")
    replace_exact(pathlib.Path("src/common.rs"),
                  'pub fn get_uri_prefix() -> String {\n    format!("{}://", get_app_name().to_lowercase())',
                  'pub fn get_uri_prefix() -> String {\n    "burgerremote://".to_owned()', "ios_uri_prefix")
    replace_exact(info, "<key>NSCameraUsageDescription</key>",
                  "<key>NSLocalNetworkUsageDescription</key>\n"
                  "\t<string>允许 Burger Remote 发现并直接连接同一网络中的电脑。</string>\n"
                  "\t<key>NSCameraUsageDescription</key>", "ios_lan_permission")
    replace_exact(info, "This app needs camera access to scan QR codes",
                  "使用相机扫描远程连接二维码。", "ios_camera_permission")
    replace_exact(info, "This app needs photo library access to get QR codes from image",
                  "从你选择的图片中识别远程连接二维码。", "ios_photos_permission")
    metadata = plistlib.loads(info.read_bytes())
    if not metadata.get("CADisableMinimumFrameDurationOnPhone") or not metadata.get("UISupportedInterfaceOrientations~ipad"):
        raise RuntimeError("Expected iOS high refresh support and iPad orientations")

    # Debug, Profile and Release must agree. Do not inherit the upstream team's
    # push or Wi-Fi information capabilities when signing with a personal account.
    project = ios / "Runner.xcodeproj/project.pbxproj"
    before = project.read_text(encoding="utf-8")
    after = before
    for old, new in [
        ("PRODUCT_BUNDLE_IDENTIFIER = com.carriez.flutterHbb;", f"PRODUCT_BUNDLE_IDENTIFIER = {bundle_id};"),
        ("\t\t\t\tDEVELOPMENT_TEAM = HZF9JMC8YN;\n", ""),
        ("\t\t\t\tCODE_SIGN_ENTITLEMENTS = Runner/Runner.entitlements;\n", ""),
        ("${DT_TOOLCHAIN_DIR}", "${TOOLCHAIN_DIR}"),
    ]:
        if after.count(old) != 3:
            raise RuntimeError(f"Unexpected iOS project settings for {old.strip()}")
        after = after.replace(old, new)
    replace_exact(project, before, after, "ios_runner_project")

    # The FFI bridge is generated separately. Only device media libraries are
    # linked here. vcpkg still resolves host tools such as pkgconf transitively.
    for package in ("aom", "libjpeg-turbo", "libvpx", "libyuv", "opus"):
        host_lib = '    {\n      "name": "' + package + '",\n      "host": true\n    },\n'
        replace_exact(pathlib.Path("vcpkg.json"), host_lib, "", "ios_skip_host_" + package)

    # The signed updater serves EXE/MSI and APK packages only.
    common = pathlib.Path("flutter/lib/common.dart")
    replace_exact(common, "void checkUpdate() {\n  if (!isWeb) {",
                  "void checkUpdate() {\n  if (!isWeb && !isIOS) {", "ios_no_desktop_update")
    replace_exact(common, "Future<String?> triggerManualUpdateCheck() async {\n  if (isWeb) return null;",
                  "Future<String?> triggerManualUpdateCheck() async {\n  if (isWeb || isIOS) return null;",
                  "ios_no_manual_update")
    settings = pathlib.Path("flutter/lib/mobile/pages/settings_page.dart")
    tile = "            SettingsTile(\n                onPressed: (context) async {\n                  await triggerManualUpdateCheck();"
    replace_exact(settings, tile, "            if (isAndroid)\n  " + tile, "ios_hide_apk_update")

    # The system masks the icon. The marketing asset must not even have an alpha channel.
    assets = runner / "Assets.xcassets"
    icons = assets / "AppIcon.appiconset"
    sizes = {}
    for item in json.loads((icons / "Contents.json").read_text(encoding="utf-8"))["images"]:
        pixels = int(float(item["size"].split("x")[0]) * int(item["scale"].rstrip("x")))
        path = icons / item["filename"]
        if path.parent != icons or not path.is_file() or sizes.setdefault(path, pixels) != pixels:
            raise RuntimeError("Unexpected iOS icon entry")
    if 1024 not in sizes.values() or 167 not in sizes.values():
        raise RuntimeError("Missing iOS marketing or iPad Pro icon")
    for path, size in sizes.items():
        path.write_bytes(_encode_png(size, size, _render_burger_rgba(size, "ios"), opaque=True))
    launch = assets / "LaunchImage.imageset"
    for scale, suffix in [(1, ""), (2, "@2x"), (3, "@3x")]:
        size = 104 * scale
        (launch / f"LaunchImage{suffix}.png").write_bytes(_encode_png(size, size, _render_burger_rgba(size)))
    replace_exact(runner / "Base.lproj/LaunchScreen.storyboard",
                  '<image name="LaunchImage" width="168" height="185"/>',
                  '<image name="LaunchImage" width="104" height="104"/>', "ios_launch_icon")


def main() -> None:
    server = os.environ.get("RENDEZVOUS_SERVER", "").strip()
    pub_key = os.environ.get("RS_PUB_KEY", "").strip()
    update_base_url = os.environ.get("UPDATE_BASE_URL", "").strip().rstrip("/")
    update_pub_key_bytes = os.environ.get("UPDATE_PUB_KEY_BYTES", "").strip()
    version = os.environ.get("BURGER_VERSION", "1.5.36").strip()
    build_num = os.environ.get("BURGER_BUILD_NUM", "104").strip()

    if not server or not pub_key:
        raise RuntimeError("RENDEZVOUS_SERVER and RS_PUB_KEY env vars must be set")
    if not update_base_url or not update_pub_key_bytes:
        raise RuntimeError("UPDATE_BASE_URL and UPDATE_PUB_KEY_BYTES env vars must be set")

    for val_name, val in [
        ("RENDEZVOUS_SERVER", server),
        ("RS_PUB_KEY", pub_key),
        ("UPDATE_BASE_URL", update_base_url),
    ]:
        if '"' in val or "\\" in val:
            raise RuntimeError(f"Invalid characters in {val_name}")

    parsed_update = urlparse(update_base_url)
    if parsed_update.scheme not in ("http", "https") or not parsed_update.hostname:
        raise RuntimeError(f"Invalid UPDATE_BASE_URL: {update_base_url}")
    update_scheme = parsed_update.scheme
    update_host = parsed_update.hostname
    update_port = parsed_update.port or (443 if update_scheme == "https" else 80)

    pub_bytes = [int(x.strip()) for x in update_pub_key_bytes.split(",") if x.strip()]
    if len(pub_bytes) != 32 or any(b < 0 or b > 255 for b in pub_bytes):
        raise RuntimeError("UPDATE_PUB_KEY_BYTES must contain exactly 32 byte values (0..255)")
    rust_pub_bytes = ", ".join(str(b) for b in pub_bytes)

    # =========================================================================
    # 1. Version bump (1.5.5 -> target version)
    # =========================================================================
    replace_exact(
        pathlib.Path("Cargo.toml"),
        'name = "rustdesk"\nversion = "1.5.5"',
        f'name = "rustdesk"\nversion = "{version}"',
        "cargo_toml_version",
    )
    replace_exact(
        pathlib.Path("Cargo.lock"),
        'name = "rustdesk"\nversion = "1.5.5"',
        f'name = "rustdesk"\nversion = "{version}"',
        "cargo_lock_version",
    )
    replace_exact(
        pathlib.Path("flutter/pubspec.yaml"),
        "version: 1.5.5+73",
        f"version: {version}+{build_num}",
        "pubspec_version",
    )

    # =========================================================================
    # 2. Hardcode self-hosted server/key & 60Hz default / 144Hz max in hbb_common
    # =========================================================================
    hbb_cfg = pathlib.Path("libs/hbb_common/src/config.rs")
    replace_exact(
        hbb_cfg,
        'pub const RENDEZVOUS_SERVERS: &[&str] = &["rs-ny.rustdesk.com"];',
        f'pub const RENDEZVOUS_SERVERS: &[&str] = &["{server}"];',
        "RENDEZVOUS_SERVERS",
    )
    replace_exact(
        hbb_cfg,
        'pub const RS_PUB_KEY: &str = "OeVuKk5nlHiXp+APNn0Y3pC1Iwpwn44JGqrQCsWqmBw=";',
        f'pub const RS_PUB_KEY: &str = "{pub_key}";',
        "RS_PUB_KEY",
    )
    replace_exact(
        hbb_cfg,
        'pub static ref PROD_RENDEZVOUS_SERVER: RwLock<String> = RwLock::new("".to_owned());',
        f'pub static ref PROD_RENDEZVOUS_SERVER: RwLock<String> = RwLock::new("{server}".to_owned());',
        "PROD_RENDEZVOUS_SERVER",
    )
    replace_exact(
        hbb_cfg,
        "keys::OPTION_CUSTOM_FPS => self.get_num_string(key, 30.0, 5.0, 120.0),",
        "keys::OPTION_CUSTOM_FPS => self.get_num_string(key, 60.0, 5.0, 144.0),",
        "hbb_default_and_max_fps",
    )

    hbb_lib = pathlib.Path("libs/hbb_common/src/lib.rs")
    replace_exact(
        hbb_lib,
        'const URL: &str = "https://api.rustdesk.com/version/latest";',
        f'const URL: &str = "{update_base_url}/latest.json";',
        "update_check_url",
    )

    # =========================================================================
    # 3. Rust backend: 144Hz cap, 60Hz out-of-the-box default, preserve last FPS
    # =========================================================================
    replace_exact(
        pathlib.Path("src/server/video_qos.rs"),
        "pub const FPS: u32 = 30;\npub const MIN_FPS: u32 = 1;\npub const MAX_FPS: u32 = 120;\npub const INIT_FPS: u32 = 15;",
        "pub const FPS: u32 = 60;\npub const MIN_FPS: u32 = 1;\npub const MAX_FPS: u32 = 144;\npub const INIT_FPS: u32 = 30;",
        "video_qos_fps_limits",
    )

    replace_exact(
        pathlib.Path("src/client/io_loop.rs"),
        """        let mut custom_fps = custom_fps.unwrap_or(30);
        if custom_fps < 5 || custom_fps > 120 {
            custom_fps = 30;
        }""",
        """        let mut custom_fps = custom_fps.unwrap_or(60);
        if custom_fps < 5 || custom_fps > 144 {
            custom_fps = 60;
        }""",
        "io_loop_fps_clamp_144",
    )

    replace_exact(
        pathlib.Path("src/ui_session_interface.rs"),
        """        if value != "custom" {
            let custom_fps = *self.lc.read().unwrap().custom_fps.lock().unwrap();
            if custom_fps.unwrap_or(30) != 30 {
                // non custom quality use 30 fps
                let msg = self.lc.write().unwrap().set_custom_fps(30, false);
                self.send(Data::Message(msg));
            }
        }""",
        """        // Burger Remote: preserve user's chosen FPS across all image quality presets.""",
        "ui_session_preserve_fps_on_quality_change",
    )

    client_rs = pathlib.Path("src/client.rs")
    replace_exact(
        client_rs,
        """            msg.custom_image_quality = quality << 8;
            #[cfg(feature = "flutter")]
            if let Some(custom_fps) = self.options.get("custom-fps") {
                let mut custom_fps = custom_fps.parse().unwrap_or(30);
                if !allow_more && custom_fps > 30 {
                    custom_fps = 30;
                }
                msg.custom_fps = custom_fps;
                *self.custom_fps.lock().unwrap() = Some(custom_fps as _);
            }
        }""",
        """            msg.custom_image_quality = quality << 8;
        }
        #[cfg(feature = "flutter")]
        {
            let saved_fps = self
                .options
                .get("custom-fps")
                .and_then(|v| v.parse::<f64>().ok())
                .map(|v| v.round() as i32)
                .or_else(|| {
                    hbb_common::config::UserDefaultConfig::load()
                        .get(keys::OPTION_CUSTOM_FPS)
                        .parse::<f64>()
                        .ok()
                        .map(|v| v.round() as i32)
                })
                .unwrap_or(60);
            let custom_fps = if (5..=144).contains(&saved_fps) {
                saved_fps
            } else {
                60
            };
            msg.custom_fps = custom_fps;
            *self.custom_fps.lock().unwrap() = Some(custom_fps as _);
        }""",
        "client_initial_fps_all_quality_modes",
    )

    replace_exact(
        client_rs,
        """    pub fn set_custom_fps(&mut self, fps: i32, save_config: bool) -> Message {
        let mut misc = Misc::new();
        misc.set_option(OptionMessage {
            custom_fps: fps,
            ..Default::default()
        });
        let mut msg_out = Message::new();
        msg_out.set_misc(misc);
        if save_config {
            let mut config = self.load_config();
            config
                .options
                .insert("custom-fps".to_owned(), fps.to_string());
            self.save_config(config);
        }
        *self.custom_fps.lock().unwrap() = Some(fps as _);
        msg_out
    }""",
        """    pub fn set_custom_fps(&mut self, fps: i32, save_config: bool) -> Message {
        let fps = fps.clamp(5, 144);
        let mut misc = Misc::new();
        misc.set_option(OptionMessage {
            custom_fps: fps,
            ..Default::default()
        });
        let mut msg_out = Message::new();
        msg_out.set_misc(misc);
        if save_config {
            let mut config = self.load_config();
            config
                .options
                .insert("custom-fps".to_owned(), fps.to_string());
            self.save_config(config);
            hbb_common::config::UserDefaultConfig::load()
                .set(keys::OPTION_CUSTOM_FPS.to_owned(), fps.to_string());
        }
        *self.custom_fps.lock().unwrap() = Some(fps as _);
        msg_out
    }""",
        "client_set_custom_fps_persist_global_and_peer",
    )

    # =========================================================================
    # 4. Self-hosted Ed25519-signed auto-updater backend (Windows & Android)
    # =========================================================================
    common_rs = pathlib.Path("src/common.rs")
    replace_exact(
        common_rs,
        """pub(crate) fn release_id_from_update_url(update_url: &str) -> ResultType<String> {
    let url = url::Url::parse(update_url)?;
    if url.scheme() != "https" || url.host_str() != Some("github.com") {
        bail!(
            "Update URL is not a GitHub HTTPS release URL: {}",
            update_url
        );
    }
    if url_has_explicit_port(update_url)
        || url.port().is_some()
        || !url.username().is_empty()
        || url.password().is_some()
    {
        bail!(
            "Update URL must not contain credentials or an explicit port: {}",
            update_url
        );
    }
    if url.query().is_some() || url.fragment().is_some() {
        bail!(
            "Update URL must not contain query or fragment: {}",
            update_url
        );
    }

    let Some(segments) = url.path_segments() else {
        bail!("Update URL has no path: {}", update_url);
    };
    let segments = segments.collect::<Vec<_>>();
    let release_id = match segments.as_slice() {
        ["rustdesk", "rustdesk", "releases", "tag", release_id] => *release_id,
        ["rustdesk", "rustdesk", "releases", "tag", release_id, ""] => *release_id,
        _ => bail!(
            "Update URL is not a RustDesk release tag URL: {}",
            update_url
        ),
    };""",
        f"""pub(crate) fn release_id_from_update_url(update_url: &str) -> ResultType<String> {{
    let url = url::Url::parse(update_url)?;
    if url.scheme() != "{update_scheme}"
        || url.host_str() != Some("{update_host}")
        || url.port_or_known_default() != Some({update_port})
    {{
        bail!(
            "Update URL is not an authorized Burger Remote release URL: {{}}",
            update_url
        );
    }}
    if !url.username().is_empty() || url.password().is_some() {{
        bail!(
            "Update URL must not contain credentials: {{}}",
            update_url
        );
    }}
    if url.query().is_some() || url.fragment().is_some() {{
        bail!(
            "Update URL must not contain query or fragment: {{}}",
            update_url
        );
    }}

    let Some(segments) = url.path_segments() else {{
        bail!("Update URL has no path: {{}}", update_url);
    }};
    let segments = segments.collect::<Vec<_>>();
    let release_id = match segments.as_slice() {{
        ["releases", "tag", release_id] => *release_id,
        ["releases", "tag", release_id, ""] => *release_id,
        _ => bail!(
            "Update URL is not a Burger Remote release tag URL: {{}}",
            update_url
        ),
    }};""",
        "common_release_id_from_update_url",
    )

    replace_exact(
        common_rs,
        """        *SOFTWARE_UPDATE_URL.lock().unwrap() = response_url;
    } else {
        clear_software_update_url();
    }""",
        """        *SOFTWARE_UPDATE_URL.lock().unwrap() = response_url;
    } else {
        clear_software_update_url();
        #[cfg(feature = "flutter")]
        {
            let mut m = HashMap::new();
            m.insert("name", "check_software_update_finish");
            m.insert("url", "");
            if let Ok(data) = serde_json::to_string(&m) {
                let _ = crate::flutter::push_global_event(crate::flutter::APP_TYPE_MAIN, data);
            }
        }
    }""",
        "common_emit_up_to_date_event",
    )

    replace_exact(
        pathlib.Path("src/update_metadata.rs"),
        """const TRUSTED_UPDATE_KEYS: &[TrustedUpdateKey] = &[TrustedUpdateKey {
    key_id: "2026-ed25519-main",
    algorithm: SIGNATURE_ALGORITHM,
    public_key: [
        52, 214, 32, 65, 191, 134, 137, 75, 157, 74, 67, 221, 150, 161, 118, 215, 218, 35, 236,
        156, 127, 120, 133, 156, 197, 141, 37, 22, 47, 106, 181, 177,
    ],
}];""",
        f"""const TRUSTED_UPDATE_KEYS: &[TrustedUpdateKey] = &[TrustedUpdateKey {{
    key_id: "burger-2026-ed25519",
    algorithm: SIGNATURE_ALGORITHM,
    public_key: [{rust_pub_bytes}],
}}];""",
        "update_metadata_trusted_key",
    )

    replace_exact(
        pathlib.Path("src/lib.rs"),
        '#[cfg(not(any(target_os = "android", target_os = "ios")))]\nmod updater;',
        '#[cfg(not(target_os = "ios"))]\nmod updater;',
        "lib_rs_enable_updater_on_android",
    )
    replace_exact(
        pathlib.Path("src/updater.rs"),
        '    #[cfg(target_os = "macos")]\n    if !manually {\n        return Ok(());\n    }',
        '    #[cfg(any(target_os = "macos", target_os = "android"))]\n    if !manually {\n        return Ok(());\n    }',
        "updater_rs_skip_daemon_auto_on_android",
    )

    updater_artifact = pathlib.Path("src/updater/artifact.rs")
    replace_exact(
        updater_artifact,
        """    #[cfg(not(any(target_os = "windows", target_os = "macos")))]
    {
        "unknown"
    }""",
        """    #[cfg(target_os = "android")]
    {
        "apk"
    }
    #[cfg(not(any(target_os = "windows", target_os = "macos", target_os = "android")))]
    {
        "unknown"
    }""",
        "updater_artifact_android_format",
    )
    replace_exact(
        updater_artifact,
        'let expected_artifact_url_prefix =\n        format!("https://github.com/rustdesk/rustdesk/releases/download/{release_id}/");',
        f'let expected_artifact_url_prefix =\n        format!("{update_base_url}/releases/download/{{release_id}}/");',
        "updater_artifact_url_prefix",
    )
    replace_exact(
        updater_artifact,
        """pub fn get_update_download_file_from_url(url: &str) -> Option<PathBuf> {
    let parsed = url::Url::parse(url).ok()?;
    // Check the raw prefix before Url normalizes default ports.
    if !url.starts_with("https://github.com/")
        || parsed.scheme() != "https"
        || parsed.host_str() != Some("github.com")
        || !parsed.username().is_empty()
        || parsed.password().is_some()
        || parsed.port().is_some()
        || parsed.query().is_some()
        || parsed.fragment().is_some()
    {
        return None;
    }

    let mut segments = parsed.path_segments()?;
    let owner = segments.next()?;
    let repo = segments.next()?;
    let releases = segments.next()?;
    let download = segments.next()?;
    let tag = segments.next()?;
    let filename = segments.next()?;

    if owner != "rustdesk"
        || repo != "rustdesk"
        || releases != "releases"
        || download != "download"
        || tag.is_empty()
        || segments.next().is_some()
        || !is_plain_update_filename(filename)
    {
        return None;
    }

    Some(std::env::temp_dir().join(filename))
}""",
        f"""pub fn get_update_download_file_from_url(url: &str) -> Option<PathBuf> {{
    let parsed = url::Url::parse(url).ok()?;
    if !url.starts_with("{update_base_url}/releases/download/")
        || parsed.scheme() != "{update_scheme}"
        || parsed.host_str() != Some("{update_host}")
        || parsed.port_or_known_default() != Some({update_port})
        || !parsed.username().is_empty()
        || parsed.password().is_some()
        || parsed.query().is_some()
        || parsed.fragment().is_some()
    {{
        return None;
    }}

    let mut segments = parsed.path_segments()?;
    let releases = segments.next()?;
    let download = segments.next()?;
    let tag = segments.next()?;
    let filename = segments.next()?;

    if releases != "releases"
        || download != "download"
        || tag.is_empty()
        || segments.next().is_some()
        || !is_plain_update_filename(filename)
    {{
        return None;
    }}

    #[cfg(target_os = "android")]
    {{
        let app_dir = hbb_common::config::APP_DIR.read().unwrap().clone();
        if app_dir.is_empty() {{
            return None;
        }}
        let dir = PathBuf::from(app_dir).join("updates");
        let _ = std::fs::create_dir_all(&dir);
        return Some(dir.join(filename));
    }}

    #[cfg(not(target_os = "android"))]
    Some(std::env::temp_dir().join(filename))
}}""",
        "updater_get_download_file_from_url",
    )

    http_client_rs = pathlib.Path("src/hbbs_http/http_client.rs")
    replace_exact(
        http_client_rs,
        """pub fn create_http_client_with_url_strict(url: &str) -> ResultType<SyncClient> {
    let parsed_url = url::Url::parse(url)?;
    if parsed_url.scheme() != "https" {
        bail!("Strict HTTP client requires HTTPS: {}", url);
    }""",
        f"""pub fn create_http_client_with_url_strict(url: &str) -> ResultType<SyncClient> {{
    let parsed_url = url::Url::parse(url)?;
    if parsed_url.scheme() != "https" && !url.starts_with("{update_base_url}/") {{
        bail!("Strict HTTP client requires HTTPS: {{}}", url);
    }}""",
        "http_client_strict_sync_allow_self_hosted_update",
    )
    replace_exact(
        http_client_rs,
        """pub async fn create_http_client_async_with_url_strict(url: &str) -> ResultType<AsyncClient> {
    let parsed_url = url::Url::parse(url)?;
    if parsed_url.scheme() != "https" {
        bail!("Strict HTTP client requires HTTPS: {}", url);
    }""",
        f"""pub async fn create_http_client_async_with_url_strict(url: &str) -> ResultType<AsyncClient> {{
    let parsed_url = url::Url::parse(url)?;
    if parsed_url.scheme() != "https" && !url.starts_with("{update_base_url}/") {{
        bail!("Strict HTTP client requires HTTPS: {{}}", url);
    }}""",
        "http_client_strict_async_allow_self_hosted_update",
    )

    flutter_ffi_rs = pathlib.Path("src/flutter_ffi.rs")
    replace_exact(
        flutter_ffi_rs,
        """pub fn main_set_common(_key: String, _value: String) {
    #[cfg(target_os = "windows")]""",
        """pub fn main_set_common(_key: String, _value: String) {
    if _key == "check-update-now" {
        std::thread::spawn(move || {
            let _ = crate::common::do_check_software_update();
        });
        return;
    }
    #[cfg(target_os = "windows")]""",
        "flutter_ffi_manual_check_update_now",
    )
    replace_exact(
        flutter_ffi_rs,
        """        } else if let Some(release_page_url) = key.strip_prefix("verified-download-url-") {
            #[cfg(any(target_os = "windows", target_os = "macos"))]
            {
                return match verified_update_artifact_for_release_page_url(release_page_url) {
                    Ok(artifact) => artifact.url,
                    Err(e) => format!("error:{}", e),
                };
            }
            #[cfg(not(any(target_os = "windows", target_os = "macos")))]
            {
                "error:unsupported".to_owned()
            }
        } else {""",
        """        } else if let Some(release_page_url) = key.strip_prefix("verified-download-url-") {
            #[cfg(any(target_os = "windows", target_os = "macos", target_os = "android"))]
            {
                return match verified_update_artifact_for_release_page_url(release_page_url) {
                    Ok(artifact) => artifact.url,
                    Err(e) => format!("error:{}", e),
                };
            }
            #[cfg(not(any(target_os = "windows", target_os = "macos", target_os = "android")))]
            {
                "error:unsupported".to_owned()
            }
        } else if let Some(download_url) = key.strip_prefix("update-file-path-") {
            #[cfg(any(target_os = "windows", target_os = "macos", target_os = "android"))]
            {
                return crate::updater::get_update_download_file_from_url(download_url)
                    .and_then(|p| p.to_str().map(|s| s.to_owned()))
                    .unwrap_or_default();
            }
            #[cfg(not(any(target_os = "windows", target_os = "macos", target_os = "android")))]
            {
                "".to_owned()
            }
        } else {""",
        "flutter_ffi_verified_url_and_file_path_android",
    )
    replace_exact(
        flutter_ffi_rs,
        """#[cfg(any(target_os = "windows", target_os = "macos"))]
fn verified_update_artifact_for_release_page_url(
    release_page_url: &str,
) -> ResultType<crate::update_metadata::VerifiedUpdateArtifact> {
    #[cfg(target_os = "windows")]
    let update_msi = crate::platform::windows::is_msi_installed()? && !crate::is_custom_client();
    #[cfg(target_os = "macos")]
    let update_msi = false;
    let query = crate::updater::current_update_artifact_query(update_msi);
    crate::updater::verified_update_artifact_for_release_page_url(release_page_url, query)
}""",
        """#[cfg(any(target_os = "windows", target_os = "macos", target_os = "android"))]
fn verified_update_artifact_for_release_page_url(
    release_page_url: &str,
) -> ResultType<crate::update_metadata::VerifiedUpdateArtifact> {
    #[cfg(target_os = "windows")]
    let update_msi = crate::platform::windows::is_msi_installed()? && !crate::is_custom_client();
    #[cfg(any(target_os = "macos", target_os = "android"))]
    let update_msi = false;
    let query = crate::updater::current_update_artifact_query(update_msi);
    crate::updater::verified_update_artifact_for_release_page_url(release_page_url, query)
}""",
        "flutter_ffi_verified_artifact_helper_android",
    )
    replace_exact(
        flutter_ffi_rs,
        """    #[cfg(any(target_os = "windows", target_os = "macos"))]
    {
        use crate::updater::get_update_download_file_from_url;
        if _key == "download-new-version" {""",
        """    #[cfg(any(target_os = "windows", target_os = "macos", target_os = "android"))]
    {
        use crate::updater::get_update_download_file_from_url;
        if _key == "download-new-version" {""",
        "flutter_ffi_download_new_version_android_open",
    )
    replace_exact(
        flutter_ffi_rs,
        """        } else if _key == "update-me" {
            let artifact = match crate::updater::verified_update_artifact_for_download_url(&_value)""",
        """        }
        #[cfg(any(target_os = "windows", target_os = "macos"))]
        if _key == "update-me" {
            let artifact = match crate::updater::verified_update_artifact_for_download_url(&_value)""",
        "flutter_ffi_update_me_desktop_guard",
    )

    # =========================================================================
    # 5. Flutter UI: 60Hz default, 144Hz max, gui-craft Segmented Control (30/60/120/144)
    # =========================================================================
    replace_exact(
        pathlib.Path("flutter/lib/consts.dart"),
        "const double kMinFps = 5;\nconst double kDefaultFps = 30;\nconst double kMaxFps = 120;",
        "const double kMinFps = 5;\nconst double kDefaultFps = 60;\nconst double kMaxFps = 144;\nconst List<int> kPresetFpsOptions = [30, 60, 120, 144];",
        "flutter_consts_fps",
    )

    replace_exact(
        pathlib.Path("flutter/lib/common/widgets/dialog.dart"),
        """  // fps
  final fpsOption =
      await bind.sessionGetOption(sessionId: sessionId, arg: 'custom-fps');
  initFps = fpsOption == null
      ? kDefaultFps
      : double.tryParse(fpsOption) ?? kDefaultFps;""",
        """  // fps
  final peerFpsOption =
      await bind.sessionGetOption(sessionId: sessionId, arg: 'custom-fps');
  final defaultFpsOption =
      bind.mainGetUserDefaultOption(key: 'custom-fps');
  final fpsOption =
      (peerFpsOption != null && peerFpsOption.isNotEmpty)
          ? peerFpsOption
          : defaultFpsOption;
  initFps = double.tryParse(fpsOption) ?? kDefaultFps;""",
        "dialog_fps_fallback_global_default",
    )

    setting_widgets = pathlib.Path("flutter/lib/common/widgets/setting_widgets.dart")
    replace_exact(
        setting_widgets,
        """      if (showFps)
        Obx(() => Row(
              children: [
                Expanded(
                  flex: 3,
                  child: Slider(
                    value: fpsValue.value,
                    min: kMinFps,
                    max: kMaxFps,
                    divisions: ((kMaxFps - kMinFps) / 5).round(),
                    onChanged: setFps == null
                        ? null
                        : (double value) async {
                            fpsValue.value = value;
                            debouncerFps.value = value;
                          },
                  ),
                ),
                Expanded(
                    flex: 1,
                    child: Text(
                      '${fpsValue.value.round()}',
                      style: const TextStyle(fontSize: 15),
                    )),
                Expanded(
                    flex: 2,
                    child: Text(
                      translate('FPS'),
                      style: const TextStyle(fontSize: 15),
                    ))
              ],
            )),""",
        """      if (showFps)
        Obx(() => Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Row(
                  children: [
                    Expanded(
                      flex: 3,
                      child: Slider(
                        value: fpsValue.value.clamp(kMinFps, kMaxFps),
                        min: kMinFps,
                        max: kMaxFps,
                        divisions: (kMaxFps - kMinFps).round(),
                        onChanged: setFps == null
                            ? null
                            : (double value) async {
                                final rounded = value.roundToDouble();
                                fpsValue.value = rounded;
                                debouncerFps.value = rounded;
                              },
                      ),
                    ),
                    Expanded(
                        flex: 1,
                        child: Text(
                          '${fpsValue.value.round()}',
                          style: const TextStyle(
                              fontSize: 14, fontWeight: FontWeight.w600),
                        )),
                    Expanded(
                        flex: 2,
                        child: Text(
                          translate('FPS'),
                          style: const TextStyle(fontSize: 14),
                        ))
                  ],
                ),
                Padding(
                  padding: const EdgeInsets.only(top: 4, bottom: 4),
                  child: BurgerFpsSegmentedControl(
                    selectedFps: fpsValue.value.round(),
                    enabled: setFps != null,
                    onSelected: (preset) {
                      final v = preset.toDouble();
                      fpsValue.value = v;
                      setFps?.call(v);
                    },
                  ),
                ),
              ],
            )),""",
        "setting_widgets_fps_slider_and_segmented",
    )

    replace_exact(
        setting_widgets,
        """      setFps: isFpsFixed
          ? null
          : (v) {
              bind.mainSetUserDefaultOption(key: fpsKey, value: v.toString());
            },
      showFps: true,
      showMoreQuality: true);
}""",
        """      setFps: isFpsFixed
          ? null
          : (v) {
              bind.mainSetUserDefaultOption(
                  key: fpsKey, value: v.round().toString());
            },
      showFps: true,
      showMoreQuality: true);
}

class BurgerFpsSegmentedControl extends StatelessWidget {
  final int selectedFps;
  final bool enabled;
  final ValueChanged<int> onSelected;

  const BurgerFpsSegmentedControl({
    Key? key,
    required this.selectedFps,
    required this.enabled,
    required this.onSelected,
  }) : super(key: key);

  @override
  Widget build(BuildContext context) {
    final isDark = Theme.of(context).brightness == Brightness.dark;
    final trackBg = isDark ? const Color(0xFF121218) : const Color(0xFFEFEAE2);
    final trackBorder =
        isDark ? const Color(0xFF2E2E3B) : const Color(0xFFDDD4C8);
    final activeBg = isDark ? MyTheme.accent : MyTheme.accentLight;
    final activeFg = isDark ? const Color(0xFF1E1108) : Colors.white;
    final inactiveFg =
        isDark ? const Color(0xFFA5A4B4) : const Color(0xFF666373);
    final isCustom = !kPresetFpsOptions.contains(selectedFps);

    return Row(
      children: [
        Expanded(
          child: Container(
            height: 36,
            padding: const EdgeInsets.all(3),
            decoration: BoxDecoration(
              color: trackBg,
              borderRadius: BorderRadius.circular(10),
              border: Border.all(color: trackBorder, width: 1),
            ),
            child: Row(
              children: kPresetFpsOptions.map((preset) {
                final isSelected = selectedFps == preset;
                return Expanded(
                  child: Material(
                    color: isSelected ? activeBg : Colors.transparent,
                    borderRadius: BorderRadius.circular(7),
                    clipBehavior: Clip.antiAlias,
                    child: InkWell(
                      onTap: enabled ? () => onSelected(preset) : null,
                      child: Center(
                        child: Text(
                          '$preset Hz',
                          maxLines: 1,
                          style: TextStyle(
                            fontSize: 13,
                            fontWeight:
                                isSelected ? FontWeight.w700 : FontWeight.w500,
                            color: isSelected
                                ? activeFg
                                : (enabled
                                    ? inactiveFg
                                    : inactiveFg.withOpacity(0.45)),
                          ),
                        ),
                      ),
                    ),
                  ),
                );
              }).toList(),
            ),
          ),
        ),
        if (isCustom) ...[
          const SizedBox(width: 8),
          Container(
            height: 28,
            padding: const EdgeInsets.symmetric(horizontal: 8),
            alignment: Alignment.center,
            decoration: BoxDecoration(
              color: trackBg,
              borderRadius: BorderRadius.circular(6),
              border: Border.all(color: trackBorder, width: 1),
            ),
            child: Text(
              '$selectedFps FPS',
              style: TextStyle(fontSize: 12, color: inactiveFg),
            ),
          ),
        ],
      ],
    );
  }
}

Widget fpsPresetSetting() {
  final fpsKey = 'custom-fps';
  final parsed =
      double.tryParse(bind.mainGetUserDefaultOption(key: fpsKey))?.round() ??
          kDefaultFps.round();
  final initFps =
      (parsed >= kMinFps.round() && parsed <= kMaxFps.round())
          ? parsed
          : kDefaultFps.round();
  final selectedFps = initFps.obs;
  final isFpsFixed = isOptionFixed(fpsKey);

  return Obx(() => BurgerFpsSegmentedControl(
        selectedFps: selectedFps.value,
        enabled: !isFpsFixed,
        onSelected: (preset) {
          selectedFps.value = preset;
          bind.mainSetUserDefaultOption(
              key: fpsKey, value: preset.toString());
        },
      ));
}""",
        "setting_widgets_fps_segmented_control",
    )

    toolbar_dart = pathlib.Path("flutter/lib/common/widgets/toolbar.dart")
    replace_exact(
        toolbar_dart,
        """Future<List<TRadioMenu<String>>> toolbarCodec(
    BuildContext context, String id, FFI ffi) async {""",
        """Future<List<TRadioMenu<String>>> toolbarFps(
    BuildContext context, String id, FFI ffi) async {
  final peerFps =
      await bind.sessionGetOption(sessionId: ffi.sessionId, arg: 'custom-fps');
  final defaultFps = bind.mainGetUserDefaultOption(key: 'custom-fps');
  final rawFps = (peerFps != null && peerFps.isNotEmpty) ? peerFps : defaultFps;
  final parsed = double.tryParse(rawFps)?.round() ?? kDefaultFps.round();
  final currentFps =
      (parsed >= kMinFps.round() && parsed <= kMaxFps.round())
          ? parsed
          : kDefaultFps.round();
  final groupValue = currentFps.toString();

  onChanged(String? value) async {
    if (value == null) return;
    final fps = int.tryParse(value);
    if (fps == null) return;
    await bind.sessionSetCustomFps(sessionId: ffi.sessionId, fps: fps);
    await bind.mainSetUserDefaultOption(
        key: 'custom-fps', value: fps.toString());
  }

  final items = <TRadioMenu<String>>[
    for (final preset in kPresetFpsOptions)
      TRadioMenu<String>(
        child: Text('$preset FPS'),
        value: preset.toString(),
        groupValue: groupValue,
        onChanged: onChanged,
      ),
  ];
  if (!kPresetFpsOptions.contains(currentFps)) {
    items.add(TRadioMenu<String>(
      child: Text('$currentFps FPS (${translate('Custom')})'),
      value: groupValue,
      groupValue: groupValue,
      onChanged: onChanged,
    ));
  }
  return items;
}

Future<List<TRadioMenu<String>>> toolbarCodec(
    BuildContext context, String id, FFI ffi) async {""",
        "toolbar_fps_menu_helper",
    )

    remote_toolbar = pathlib.Path("flutter/lib/desktop/widgets/remote_toolbar.dart")
    replace_exact(
        remote_toolbar,
        "        imageQuality(),\n        codec(),",
        "        imageQuality(),\n        fpsMenu(),\n        codec(),",
        "remote_toolbar_add_fps_menu_item",
    )
    replace_exact(
        remote_toolbar,
        """  codec() {
    return futureBuilder(
        future: toolbarCodec(context, id, ffi),""",
        """  fpsMenu() {
    return futureBuilder(
        future: toolbarFps(context, widget.id, widget.ffi),
        hasData: (data) {
          final v = data as List<TRadioMenu<String>>;
          return _SubmenuButton(
            ffi: widget.ffi,
            child: Text(translate('FPS')),
            menuChildren: v
                .map((e) => RdoMenuButton<String>(
                    value: e.value,
                    groupValue: e.groupValue,
                    onChanged: e.onChanged,
                    child: e.child,
                    ffi: ffi))
                .toList(),
          );
        });
  }

  codec() {
    return futureBuilder(
        future: toolbarCodec(context, id, ffi),""",
        "remote_toolbar_fps_submenu_widget",
    )

    mobile_remote = pathlib.Path("flutter/lib/mobile/pages/remote_page.dart")
    replace_exact(
        mobile_remote,
        """  List<TRadioMenu<String>> imageQualityRadios =
      await toolbarImageQuality(context, id, gFFI);
  List<TRadioMenu<String>> codecRadios = await toolbarCodec(context, id, gFFI);""",
        """  List<TRadioMenu<String>> imageQualityRadios =
      await toolbarImageQuality(context, id, gFFI);
  List<TRadioMenu<String>> fpsRadios = await toolbarFps(context, id, gFFI);
  List<TRadioMenu<String>> codecRadios = await toolbarCodec(context, id, gFFI);""",
        "mobile_remote_load_fps_radios",
    )
    replace_exact(
        mobile_remote,
        """    var imageQuality =
        (imageQualityRadios.isNotEmpty ? imageQualityRadios[0].groupValue : '')
            .obs;
    var codec = (codecRadios.isNotEmpty ? codecRadios[0].groupValue : '').obs;""",
        """    var imageQuality =
        (imageQualityRadios.isNotEmpty ? imageQualityRadios[0].groupValue : '')
            .obs;
    var selectedFps =
        (fpsRadios.isNotEmpty ? fpsRadios[0].groupValue : '60').obs;
    var codec = (codecRadios.isNotEmpty ? codecRadios[0].groupValue : '').obs;""",
        "mobile_remote_selected_fps_state",
    )
    replace_exact(
        mobile_remote,
        """      for (var e in imageQualityRadios)
        Obx(() => getRadio<String>(
            e.child,
            e.value,
            imageQuality.value,
            e.onChanged != null
                ? (v) {
                    e.onChanged?.call(v);
                    if (v != null) imageQuality.value = v;
                  }
                : null)),
      const Divider(color: MyTheme.border),""",
        """      for (var e in imageQualityRadios)
        Obx(() => getRadio<String>(
            e.child,
            e.value,
            imageQuality.value,
            e.onChanged != null
                ? (v) {
                    e.onChanged?.call(v);
                    if (v != null) imageQuality.value = v;
                  }
                : null)),
      const Divider(color: MyTheme.border),
      for (var e in fpsRadios)
        Obx(() => getRadio<String>(
            e.child,
            e.value,
            selectedFps.value,
            e.onChanged != null
                ? (v) {
                    e.onChanged?.call(v);
                    if (v != null) selectedFps.value = v;
                  }
                : null)),
      const Divider(color: MyTheme.border),""",
        "mobile_remote_render_fps_radios",
    )

    desktop_settings = pathlib.Path("flutter/lib/desktop/pages/desktop_setting_page.dart")
    replace_exact(
        desktop_settings,
        "      imageQuality(context),\n      codec(context),",
        "      imageQuality(context),\n      targetFps(context),\n      codec(context),",
        "desktop_settings_add_fps_card",
    )
    replace_exact(
        desktop_settings,
        "  Widget trackpadSpeed(BuildContext context) {",
        """  Widget targetFps(BuildContext context) {
    return _Card(title: 'FPS', children: [
      Padding(
        padding: const EdgeInsets.fromLTRB(15, 4, 0, 8),
        child: fpsPresetSetting(),
      ),
    ]);
  }

  Widget trackpadSpeed(BuildContext context) {""",
        "desktop_settings_fps_card_widget",
    )

    mobile_settings = pathlib.Path("flutter/lib/mobile/pages/settings_page.dart")
    replace_exact(
        mobile_settings,
        """            _getPopupDialogRadioEntry(
              title: 'Default Codec',""",
        """            _getPopupDialogRadioEntry(
              title: 'FPS',
              list: [
                for (final preset in kPresetFpsOptions)
                  _RadioEntry('$preset FPS', preset.toString()),
              ],
              getter: () {
                final v = bind.mainGetUserDefaultOption(key: 'custom-fps');
                final parsed = double.tryParse(v)?.round() ?? kDefaultFps.round();
                return parsed.toString();
              },
              asyncSetter: isOptionFixed('custom-fps')
                  ? null
                  : (value) async {
                      await bind.mainSetUserDefaultOption(
                          key: 'custom-fps', value: value);
                    },
            ),
            _getPopupDialogRadioEntry(
              title: 'Default Codec',""",
        "mobile_settings_add_fps_tile",
    )

    # =========================================================================
    # 6. Android self-hosted updates. Windows updates live in GPUI.
    # =========================================================================
    conn_page = pathlib.Path("flutter/lib/mobile/pages/connection_page.dart")
    replace_exact(
        conn_page,
        "import 'dart:async';",
        "import 'dart:async';\nimport 'dart:convert';",
        "connection_page_import_convert",
    )
    replace_exact(
        conn_page,
        """  Widget _buildUpdateUI(String updateUrl) {
    return updateUrl.isEmpty
        ? const SizedBox(height: 0)
        : InkWell(
            onTap: () async {
              final url = 'https://rustdesk.com/download';
              // https://pub.dev/packages/url_launcher#configuration
              // https://developer.android.com/training/package-visibility/use-cases#open-urls-custom-tabs
              //
              // `await launchUrl(Uri.parse(url))` can also run if skip
              // 1. The following check
              // 2. `<action android:name="android.support.customtabs.action.CustomTabsService" />` in AndroidManifest.xml
              //
              // But it is better to add the check.
              await launchUrl(Uri.parse(url));
            },
            child: Container(
                alignment: AlignmentDirectional.center,
                width: double.infinity,
                color: Colors.pinkAccent,
                padding: const EdgeInsets.symmetric(vertical: 12),
                child: Text(translate('Download new version'),
                    style: const TextStyle(
                        color: Colors.white, fontWeight: FontWeight.bold))));
  }""",
        """  final RxString _dismissedUpdateUrl = ''.obs;

  Future<void> _handleAndroidAutoUpdate(String releasePageUrl) async {
    final progress = 0.0.obs;
    final statusText = translate('Preparing for installation ...').obs;
    String downloadId = '';
    Timer? pollTimer;
    bool canceled = false;

    void cleanup() {
      pollTimer?.cancel();
      pollTimer = null;
      platformFFI.unregisterEventHandler(
          'download-new-version', 'burger-android-update');
    }

    gFFI.dialogManager.dismissAll();
    gFFI.dialogManager.show((setState, close, context) {
      return CustomAlertDialog(
        title: Text('${translate('Update')} (${bind.mainGetNewVersion()})'),
        content: Obx(() => Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(statusText.value),
                const SizedBox(height: 12),
                LinearProgressIndicator(
                  value: progress.value > 0 ? progress.value : null,
                  minHeight: 10,
                ),
              ],
            )),
        actions: [
          dialogButton('Cancel', onPressed: () async {
            canceled = true;
            cleanup();
            if (downloadId.isNotEmpty) {
              await bind.mainSetCommon(
                  key: 'cancel-downloader', value: downloadId);
            }
            close();
          }, isOutline: true),
        ],
      );
    });

    final verifiedUrl = await bind.mainGetCommon(
        key: 'verified-download-url-$releasePageUrl');
    if (canceled) return;
    if (verifiedUrl.isEmpty || verifiedUrl.startsWith('error:')) {
      cleanup();
      gFFI.dialogManager.dismissAll();
      final err = verifiedUrl.replaceFirst('error:', '');
      msgBox(gFFI.sessionId, 'custom-nocancel-nook-hasclose', 'Error',
          err.isEmpty ? 'Failed to verify update' : err, '', gFFI.dialogManager);
      return;
    }

    statusText.value = translate('Downloading ...');
    platformFFI.registerEventHandler(
        'download-new-version', 'burger-android-update', (evt) async {
      if (canceled) return;
      if (evt.containsKey('error')) {
        cleanup();
        gFFI.dialogManager.dismissAll();
        await launchUrl(Uri.parse(verifiedUrl),
            mode: LaunchMode.externalApplication);
        return;
      }
      if (evt.containsKey('id')) {
        downloadId = evt['id'] as String;
        pollTimer = Timer.periodic(const Duration(milliseconds: 300), (t) async {
          if (canceled) {
            cleanup();
            return;
          }
          final raw =
              bind.mainGetCommonSync(key: 'download-data-$downloadId');
          if (raw.startsWith('error:')) {
            cleanup();
            gFFI.dialogManager.dismissAll();
            await launchUrl(Uri.parse(verifiedUrl),
                mode: LaunchMode.externalApplication);
            return;
          }
          try {
            final map = jsonDecode(raw) as Map<String, dynamic>;
            if (map['error'] != null) {
              cleanup();
              gFFI.dialogManager.dismissAll();
              await launchUrl(Uri.parse(verifiedUrl),
                  mode: LaunchMode.externalApplication);
              return;
            }
            final total = (map['total_size'] as num?)?.toDouble() ?? 0;
            final done = (map['downloaded_size'] as num?)?.toDouble() ?? 0;
            if (total > 0) {
              progress.value = (done / total).clamp(0.0, 1.0);
              final pct = (progress.value * 100).round();
              statusText.value = '${translate('Downloading ...')} $pct%';
            }
            if (map['finished'] == true && total > 0 && done >= total) {
              cleanup();
              await bind.mainSetCommon(
                  key: 'remove-downloader', value: downloadId);
              final apkPath = bind.mainGetCommonSync(
                  key: 'update-file-path-$verifiedUrl');
              gFFI.dialogManager.dismissAll();
              if (apkPath.isNotEmpty) {
                try {
                  await platformFFI
                      .invokeMethod('install_apk', {'path': apkPath});
                  return;
                } catch (_) {}
              }
              await launchUrl(Uri.parse(verifiedUrl),
                  mode: LaunchMode.externalApplication);
            }
          } catch (_) {}
        });
      }
    }, replace: true);

    await bind.mainSetCommon(key: 'download-new-version', value: verifiedUrl);
  }

  Widget _buildUpdateUI(String updateUrl) {
    if (updateUrl.isEmpty || _dismissedUpdateUrl.value == updateUrl) {
      return const SizedBox.shrink();
    }
    final isDark = Theme.of(context).brightness == Brightness.dark;
    final tintBg = isDark ? const Color(0xFF281E18) : const Color(0xFFFFF4EC);
    final accentColor = isDark ? MyTheme.accent : MyTheme.accentLight;
    final textColor =
        isDark ? const Color(0xFFF5F4FB) : const Color(0xFF1C1A22);
    final newVer = bind.mainGetNewVersion();
    final label = newVer.isNotEmpty
        ? '${translate('Download new version')} ($newVer)'
        : translate('Download new version');

    return Container(
      margin: const EdgeInsets.fromLTRB(2, 8, 2, 2),
      decoration: BoxDecoration(
        color: tintBg,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: accentColor.withOpacity(0.45), width: 1),
      ),
      child: Material(
        color: Colors.transparent,
        borderRadius: BorderRadius.circular(12),
        clipBehavior: Clip.antiAlias,
        child: InkWell(
          onTap: () async {
            await _handleAndroidAutoUpdate(updateUrl);
          },
          child: Padding(
            padding: const EdgeInsets.fromLTRB(12, 10, 8, 10),
            child: Row(
              children: [
                Icon(Icons.system_update_rounded, size: 18, color: accentColor),
                const SizedBox(width: 8),
                Expanded(
                  child: Text(
                    label,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(
                      color: textColor,
                      fontWeight: FontWeight.w600,
                      fontSize: 13.5,
                    ),
                  ),
                ),
                const SizedBox(width: 6),
                InkWell(
                  borderRadius: BorderRadius.circular(6),
                  onTap: () {
                    _dismissedUpdateUrl.value = updateUrl;
                  },
                  child: Padding(
                    padding: const EdgeInsets.all(4),
                    child: Icon(Icons.close_rounded,
                        size: 16, color: textColor.withOpacity(0.65)),
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }""",
        "connection_page_android_in_app_update",
    )

    # =========================================================================
    # 7. Android branding, isolated applicationId, FileProvider & install_apk
    # =========================================================================
    replace_exact(
        pathlib.Path("flutter/android/app/build.gradle"),
        'applicationId "com.carriez.flutter_hbb"',
        'applicationId "com.burger.remote"',
        "android_applicationId",
    )

    manifest = pathlib.Path("flutter/android/app/src/main/AndroidManifest.xml")
    replace_exact(
        manifest,
        '    <uses-permission android:name="android.permission.SYSTEM_ALERT_WINDOW" />',
        '    <uses-permission android:name="android.permission.SYSTEM_ALERT_WINDOW" />\n    <uses-permission android:name="android.permission.REQUEST_INSTALL_PACKAGES" />',
        "android_install_packages_permission",
    )
    replace_exact(
        manifest,
        '        android:label="RustDesk"',
        '        android:label="Burger Remote"',
        "android_app_label",
    )
    replace_exact(
        manifest,
        '            android:label="RustDesk Input"',
        '            android:label="Burger Remote Input"',
        "android_input_label",
    )
    replace_exact(
        manifest,
        """        <meta-data
            android:name="flutterEmbedding"
            android:value="2" />
    </application>""",
        """        <provider
            android:name="androidx.core.content.FileProvider"
            android:authorities="${applicationId}.fileprovider"
            android:exported="false"
            android:grantUriPermissions="true">
            <meta-data
                android:name="android.support.FILE_PROVIDER_PATHS"
                android:resource="@xml/file_paths" />
        </provider>

        <meta-data
            android:name="flutterEmbedding"
            android:value="2" />
    </application>""",
        "android_file_provider",
    )

    file_paths = pathlib.Path("flutter/android/app/src/main/res/xml/file_paths.xml")
    file_paths.parent.mkdir(parents=True, exist_ok=True)
    file_paths.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<paths>\n"
        '    <cache-path name="updates" path="updates/" />\n'
        "</paths>\n",
        encoding="utf-8",
    )
    print(f"[OK] Created {file_paths}")

    main_activity = pathlib.Path(
        "flutter/android/app/src/main/kotlin/com/carriez/flutter_hbb/MainActivity.kt"
    )
    replace_exact(
        main_activity,
        "import androidx.annotation.RequiresApi",
        "import androidx.annotation.RequiresApi\nimport androidx.core.content.FileProvider",
        "main_activity_import_fileprovider",
    )
    replace_exact(
        main_activity,
        '            when (call.method) {\n                "init_service" -> {',
        """            when (call.method) {
                "install_apk" -> {
                    try {
                        val srcPath = call.argument<String>("path") ?: ""
                        val srcFile = File(srcPath)
                        if (!srcFile.isFile) {
                            result.error("NOT_FOUND", "APK file not found", null)
                            return@setMethodCallHandler
                        }
                        val outDir = File(cacheDir, "updates")
                        outDir.mkdirs()
                        val dstFile = File(outDir, srcFile.name)
                        srcFile.copyTo(dstFile, overwrite = true)
                        val apkUri = FileProvider.getUriForFile(
                            this,
                            "$packageName.fileprovider",
                            dstFile
                        )
                        val installIntent = Intent(Intent.ACTION_VIEW).apply {
                            setDataAndType(apkUri, "application/vnd.android.package-archive")
                            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                        }
                        startActivity(installIntent)
                        result.success(true)
                    } catch (e: Exception) {
                        Log.e(logTag, "install_apk failed: ${e.message}", e)
                        result.error("INSTALL_ERROR", e.message, null)
                    }
                }
                "init_service" -> {""",
        "main_activity_install_apk_handler",
    )

    # =========================================================================
    # 8. Fix FPS game cursor hiding (CS2 / SDL / DirectX) & 3D game raw mouse + fullscreen
    # =========================================================================
    apply_fps_cursor_hiding_fix()
    apply_windows_fullscreen_fix()
    apply_3d_game_raw_mouse_engine()

    # =========================================================================
    # 8b. Gaming high-bitrate / anti-stutter streaming pipeline & Ctrl+Alt+F shortcut
    # =========================================================================
    apply_high_bitrate_low_stutter_and_shortcut_fixes()
    apply_stream_monitor()
    apply_burger_audio_sync()
    apply_burger_video_pacing()
    apply_burger_stream_latency()
    apply_burger_packaging()

    # =========================================================================
    # 9. Complete Burger Remote rebranding (UI i18n, Windows shortcuts/ARP/service, EXE & MSI)
    # =========================================================================
    apply_full_burger_rebranding(version, update_base_url)

    # =========================================================================
    # 10. Apply gui-craft Burger Remote GUI overhaul & generate Burger icon suite
    # =========================================================================
    apply_gui_craft_overhaul(version)
    generate_burger_icons()
    apply_gpui_desktop(version)
    apply_burger_stream_recovery()
    apply_burger_session_switch()
    apply_burger_delivery_feedback()
    apply_burger_capture_continuity()
    apply_burger_high_fps_nvenc()
    apply_burger_frame_pacing()
    apply_burger_busy_gpu()
    apply_burger_capture_recovery()
    apply_burger_monitor_startup()
    apply_burger_windows_direct_route()
    apply_burger_tcp_backpressure()
    apply_burger_transport_flow()
    apply_burger_session_and_capture()
    apply_burger_udp_direct()
    apply_burger_video_window()
    apply_burger_pacing()
    apply_burger_portable_update(update_base_url)
    apply_burger_accounts(update_host)
    apply_burger_book_preferences()
    apply_burger_nickname(update_host)
    if os.environ.get("BURGER_TARGET") == "ios":
        apply_burger_ios()

    print(f"All Burger Remote v{version} customizations applied cleanly.")


def apply_burger_pacing() -> None:
    """Space desktop datagrams on congested UDP paths and bound bursts."""
    def patch(file: str, old: str, new: str, label: str) -> None:
        replace_exact(pathlib.Path(file), old, new, 'burger_pacing_' + label)

    patch('src/kcp_stream.rs', r'''pub struct KcpStream {''',
          r'''// Applied only by the sender of a negotiated desktop after measured delivery
// pressure. A separate budget per socket leaves other peers at their own rate.
#[derive(Default)]
struct BurgerPacer {
    due: Option<tokio::time::Instant>,
    busy: Option<tokio::time::Instant>,
}

impl BurgerPacer {
    fn sent(&mut self, now: tokio::time::Instant, bytes: usize, kbps: u32) {
        if kbps == 0 {
            *self = Self::default();
            return;
        }
        // ACKs and tiny input/audio packets consume no pacing credit.
        if bytes < 256 { return; }
        let due = self.due.unwrap_or(now);
        if now.saturating_duration_since(due) > std::time::Duration::from_millis(3) {
            self.busy = None;
        }
        let start = *self.busy.get_or_insert(now);
        let mut rate = (kbps as u64 * 3 / 2).clamp(2800, 180000);
        // Drain long keyframes and retransmit traffic faster, before local
        // pacing starts to look like packet loss to KCP.
        let busy_ms = now.saturating_duration_since(start).as_millis();
        if busy_ms >= 16 { rate *= 2; }
        if busy_ms >= 36 { rate *= 2; }
        let cost = |n: usize| std::time::Duration::from_micros(((n as u64 + 28)*8000 + rate - 1)/rate);
        // Carry timing error so a coarse timer cannot reduce steady throughput.
        // At most two extra datagrams of credit can accumulate across idle time.
        let earliest = now.checked_sub(cost(2800)).unwrap_or(now);
        self.due = Some(due.max(earliest) + cost(bytes));
    }
}


pub struct KcpStream {
    burger_rate: Arc<std::sync::atomic::AtomicU32>,''', 'pacer')

    patch('src/kcp_stream.rs', r'''impl KcpStream {''',
          r'''impl KcpStream {
    pub fn burger_pace_video(&self, kbps: u32) {
        self.burger_rate.store(kbps, std::sync::atomic::Ordering::Relaxed);
    }
''', 'set_rate')

    patch('src/kcp_stream.rs', r'''    pub async fn accept(
        udp_socket: Arc<UdpSocket>,
        timeout: std::time::Duration,
        init_packet: Option<BytesMut>,
    ) -> ResultType<(Self, Stream)> {
        let mut endpoint = KcpEndpoint::new();
        Self::apply_kcp_config(&mut endpoint);
        endpoint.run().await;

        let (input, output) = (
            endpoint.input_sender(),
            endpoint
                .output_receiver()
                .ok_or_else(|| anyhow::anyhow!("Failed to get output receiver"))?,
        );
        let (stop_sender, stop_receiver) = oneshot::channel();
        if let Some(packet) = init_packet {
            if packet.len() >= std::mem::size_of::<KcpPacketHeader>() {
                input.send(packet.into()).await?;
            }
        }
        Self::kcp_io(udp_socket.clone(), input, output, stop_receiver).await;

        let conn_id = tokio::time::timeout(timeout, endpoint.accept()).await??;
        if let Some(stream) = stream::KcpStream::new(&endpoint, conn_id) {
            Ok((
                Self {
                    endpoint,
                    conn_id,
                    stop_sender: Some(stop_sender),
                },
                Self::create_framed(stream, udp_socket.local_addr().ok()),
            ))
        } else {
            Err(anyhow::anyhow!("Failed to create KcpStream"))
        }
    }

''',
          r'''    pub async fn accept(
        udp_socket: Arc<UdpSocket>,
        timeout: std::time::Duration,
        init_packet: Option<BytesMut>,
    ) -> ResultType<(Self, Stream)> {
        let mut endpoint = KcpEndpoint::new();
        Self::apply_kcp_config(&mut endpoint);
        endpoint.run().await;

        let (input, output) = (
            endpoint.input_sender(),
            endpoint
                .output_receiver()
                .ok_or_else(|| anyhow::anyhow!("Failed to get output receiver"))?,
        );
        let (stop_sender, stop_receiver) = oneshot::channel();
        if let Some(packet) = init_packet {
            if packet.len() >= std::mem::size_of::<KcpPacketHeader>() {
                input.send(packet.into()).await?;
            }
        }
        let burger_rate = Arc::new(std::sync::atomic::AtomicU32::new(0));
        Self::kcp_io(udp_socket.clone(), input, output, stop_receiver, burger_rate.clone()).await;

        let conn_id = tokio::time::timeout(timeout, endpoint.accept()).await??;
        if let Some(stream) = stream::KcpStream::new(&endpoint, conn_id) {
            Ok((
                Self {
                    endpoint,
                    conn_id,
                    stop_sender: Some(stop_sender),
                    burger_rate,
                },
                Self::create_framed(stream, udp_socket.local_addr().ok()),
            ))
        } else {
            Err(anyhow::anyhow!("Failed to create KcpStream"))
        }
    }

''', 'connect_rate_accept')

    patch('src/kcp_stream.rs', r'''    pub async fn connect(
        udp_socket: Arc<UdpSocket>,
        timeout: std::time::Duration,
    ) -> ResultType<(Self, Stream)> {
        let mut endpoint = KcpEndpoint::new();
        Self::apply_kcp_config(&mut endpoint);
        endpoint.run().await;

        let (input, output) = (
            endpoint.input_sender(),
            endpoint
                .output_receiver()
                .ok_or_else(|| anyhow::anyhow!("Failed to get output receiver"))?,
        );
        let (stop_sender, stop_receiver) = oneshot::channel();
        Self::kcp_io(udp_socket.clone(), input, output, stop_receiver).await;

        let conn_id = endpoint.connect(timeout, 0, 0, Bytes::new()).await?;
        if let Some(stream) = stream::KcpStream::new(&endpoint, conn_id) {
            Ok((
                Self {
                    endpoint,
                    conn_id,
                    stop_sender: Some(stop_sender),
                },
                Self::create_framed(stream, udp_socket.local_addr().ok()),
            ))
        } else {
            Err(anyhow::anyhow!("Failed to create KcpStream"))
        }
    }

''',
          r'''    pub async fn connect(
        udp_socket: Arc<UdpSocket>,
        timeout: std::time::Duration,
    ) -> ResultType<(Self, Stream)> {
        let mut endpoint = KcpEndpoint::new();
        Self::apply_kcp_config(&mut endpoint);
        endpoint.run().await;

        let (input, output) = (
            endpoint.input_sender(),
            endpoint
                .output_receiver()
                .ok_or_else(|| anyhow::anyhow!("Failed to get output receiver"))?,
        );
        let (stop_sender, stop_receiver) = oneshot::channel();
        let burger_rate = Arc::new(std::sync::atomic::AtomicU32::new(0));
        Self::kcp_io(udp_socket.clone(), input, output, stop_receiver, burger_rate.clone()).await;

        let conn_id = endpoint.connect(timeout, 0, 0, Bytes::new()).await?;
        if let Some(stream) = stream::KcpStream::new(&endpoint, conn_id) {
            Ok((
                Self {
                    endpoint,
                    conn_id,
                    stop_sender: Some(stop_sender),
                    burger_rate,
                },
                Self::create_framed(stream, udp_socket.local_addr().ok()),
            ))
        } else {
            Err(anyhow::anyhow!("Failed to create KcpStream"))
        }
    }

''', 'connect_rate_connect')

    patch('src/kcp_stream.rs', r'''        mut stop_receiver: oneshot::Receiver<()>,
    ) {
        let udp = udp_socket.clone();
        tokio::spawn(async move {''',
          r'''        mut stop_receiver: oneshot::Receiver<()>,
        burger_rate: Arc<std::sync::atomic::AtomicU32>,
    ) {
        let udp = udp_socket.clone();
        tokio::spawn(async move {
            let mut pacer = BurgerPacer::default();''', 'pace_task')

    patch('src/kcp_stream.rs', r'''                    Some(data) = output.recv() => {
                        if let Err(e) = udp.send(&data.inner()).await {''',
          r'''                    // Drive receive and shutdown while waiting. Never sleep inside
                    // the socket write arm or block incoming control traffic.
                    Some(data) = async {
                        if let Some(due) = pacer.due {
                            if due > tokio::time::Instant::now() {
                                tokio::time::sleep_until(due).await;
                            }
                        }
                        output.recv().await
                    } => {
                        let payload = data.inner();
                        let rate = burger_rate.load(std::sync::atomic::Ordering::Relaxed);
                        if let Err(e) = udp.send(&payload).await {''', 'pace_ready')

    patch('src/kcp_stream.rs', r'''                        }
                    }
                    result = udp.recv_from(&mut buf) => {''',
          r'''                        } else if rate != 0 || pacer.due.is_some() {
                            pacer.sent(tokio::time::Instant::now(), payload.len(), rate);
                        }
                    }
                    result = udp.recv_from(&mut buf) => {''', 'pace_after_send')

    patch('libs/base/protos/message.proto', r'''  map<uint32, uint32> burger_capture_path = 116;''',
          r'''  map<uint32, uint32> burger_capture_path = 116;
  uint32 burger_udp_pace_kbps = 117;
  uint32 burger_video_ack_peak_ms = 118;''', 'diagnostics')

    patch('src/server/connection.rs', r'''    best_ms: Option<u32>,
    stalls: u32,''',
          r'''    best_ms: Option<u32>,
    stalls: u32,
    pacing_until: Option<Instant>,
    ack_peak: u32,''', 'pressure_clock')

    patch('src/server/connection.rs', r'''    fn acknowledge(&mut self, seq: u64, now: Instant) {
        if seq <= self.received || seq > self.serial { return; }
        self.received = seq;''',
          r'''    fn pacing(&self, now: Instant) -> bool {
        self.pacing_until.is_some_and(|end| end > now)
    }
    fn acknowledge(&mut self, seq: u64, now: Instant) {
        if seq <= self.received || seq > self.serial { return; }
        let outstanding = self.serial - self.received;
        self.received = seq;''', 'check_pressure')

    patch('src/server/connection.rs', r'''                self.best_ms = Some(self.best_ms.unwrap_or(100).min(elapsed.max(1)));''',
          r'''                // A slow RTT on an otherwise idle desktop is not evidence of a burst.
                // Require at least four unread frames and a measured baseline.
                self.ack_peak = self.ack_peak.max(elapsed);
                if outstanding >= 4 && self.best_ms.is_some_and(|base| elapsed >= base + 65) {
                    self.pacing_until = Some(now + Duration::from_secs(45));
                }
                self.best_ms = Some(self.best_ms.unwrap_or(2000).min(elapsed.max(1)));''', 'arm_pacing')

    patch('src/server/connection.rs', r'''                                        burger_flight.acknowledge(msg_in.burger_video_receipt, Instant::now());''',
          r'''                                        let now = Instant::now();
                                        let was_active = burger_flight.pacing(now);
                                        burger_flight.acknowledge(msg_in.burger_video_receipt, now);
                                        if !was_active && burger_flight.pacing(now) {
                                            if let Some(kcp) = conn.burger_kcp.as_ref() {
                                                let target = video_service::VIDEO_QOS.lock().unwrap().bitrate();
                                                kcp.burger_pace_video(target);
                                                log::debug!("Burger UDP: smoothing bursts, video_kbps={} receipt_ms={}", target, burger_flight.ack_peak);
                                            }
                                        }''', 'activate')

    patch('src/server/connection.rs', r'''                            probe.burger_qos_fps = qos.fps();''',
          r'''                            probe.burger_qos_fps = qos.fps();
                            if let Some(kcp) = conn.burger_kcp.as_ref() {
                                let pace = if flow && burger_flight.pacing(Instant::now()) {
                                    probe.target_bitrate
                                } else { 0 };
                                kcp.burger_pace_video(pace);
                                probe.burger_udp_pace_kbps = pace;
                                probe.burger_video_ack_peak_ms = std::mem::take(&mut burger_flight.ack_peak);
                            }''', 'adjust')

    patch('src/client/io_loop.rs', r'''                                t.target_bitrate, t.burger_qos_fps);''',
          r'''                                t.target_bitrate, t.burger_qos_fps);
                            if t.burger_video_ack_peak_ms > 0 || t.burger_udp_pace_kbps > 0 {
                                log::debug!("Burger UDP pressure: video_kbps={} ack_peak_ms={}",
                                    t.burger_udp_pace_kbps, t.burger_video_ack_peak_ms);
                            }''', 'report')

    patch('src/client/io_loop.rs', r'''    burger_last_recv: Option<Instant>,''',
          r'''    burger_last_recv: Option<Instant>,
    burger_last_frame_bytes: usize,''', 'record_bytes')

    patch('src/client/io_loop.rs', r'''            burger_last_recv: None,
            burger_in_gap: 0,''',
          r'''            burger_last_recv: None,
            burger_last_frame_bytes: 0,
            burger_in_gap: 0,''', 'init_bytes_0')

    patch('src/client/io_loop.rs', r'''                burger_last_recv: None,
                burger_in_gap: 0,''',
          r'''                burger_last_recv: None,
                burger_last_frame_bytes: 0,
                burger_in_gap: 0,''', 'init_bytes_1')

    patch('src/client/io_loop.rs', r'''                    thread.burger_delivery.observe(incoming, gap, vf.burger_media_ms, vf.burger_encoded_ms, display);''',
          r'''                    let previous_bytes = std::mem::replace(&mut thread.burger_last_frame_bytes, data.len());
                    if self.burger_udp_live && gap >= 100 && previous_bytes != 0 {
                        log::debug!("Burger UDP frame: prior_bytes={previous_bytes} bytes={} gap_ms={gap}", data.len());
                    }
                    thread.burger_delivery.observe(incoming, gap, vf.burger_media_ms, vf.burger_encoded_ms, display);''', 'frame_size')

    patch('src/server/connection.rs', r'''    fn hold_capture_until_ack_and_ignore_invalid_receipts() {''',
          r'''    fn pace_only_after_a_loaded_rtt_spike() {
        let mut g = BurgerFlight::default();
        let t = Instant::now();
        g.sent(0, t, t);
        g.acknowledge(1, t + Duration::from_millis(17));
        g.sent(0, t, t);
        g.acknowledge(2, t + Duration::from_millis(300));
        assert!(!g.pacing(t));
        let start = t + Duration::from_secs(1);
        for _ in 0..4 { g.sent(0, start, start); }
        g.acknowledge(3, start + Duration::from_millis(80));
        assert!(!g.pacing(start));
        g.sent(0, start, start);
        g.acknowledge(4, start + Duration::from_millis(95));
        assert!(g.pacing(start + Duration::from_secs(1)));
        assert!(!g.pacing(start + Duration::from_secs(46)));
    }
    #[test]
    fn hold_capture_until_ack_and_ignore_invalid_receipts() {''', 'pressure_test')


def apply_burger_video_window() -> None:
    """Limit outstanding video per direct KCP session and recover decoder bursts once."""
    def patch(file: str, old: str, new: str, label: str) -> None:
        replace_exact(pathlib.Path(file), old, new, 'burger_window_' + label)

    patch('libs/base/protos/message.proto', r'''  bool burger_udp_direct = 122;''',
          r'''  bool burger_udp_direct = 122;
  bool burger_udp_window = 123;''', 'flow_capability')

    patch('libs/base/protos/message.proto', r'''  bytes burger_udp_path = 122;''',
          r'''  bytes burger_udp_path = 122;
  uint64 burger_video_serial = 123;
  uint64 burger_video_receipt = 124;''', 'serial_and_receipt')

    patch('src/client.rs', r'''            burger_udp_direct: self.burger_udp_requested && self.conn_type == ConnType::DEFAULT_CONN,''',
          r'''            burger_udp_direct: self.burger_udp_requested && self.conn_type == ConnType::DEFAULT_CONN,
            burger_udp_window: self.burger_udp_requested && self.conn_type == ConnType::DEFAULT_CONN,''', 'request_credit')

    patch('src/server/connection.rs', r'''const SEC30: Duration = Duration::from_secs(30);''',
          r'''// KCP accepts a write into a reliable local queue before the peer has read
// any of it. Bound new desktop production by the real number of unread frames.
// This state lives only on the connection task. Input and audio are never gated.
#[derive(Default)]
struct BurgerFlight {
    serial: u64,
    received: u64,
    sent: std::collections::VecDeque<(u64, Instant)>,
    held: std::collections::HashMap<usize, Instant>,
    deadline: Option<Instant>,
    best_ms: Option<u32>,
    stalls: u32,
}

impl BurgerFlight {
    fn limit(&self) -> u64 {
        // One observed baseline round trip at 144 Hz plus four frames for
        // wake-up jitter. A slow loss recovery must not enlarge the window.
        let ms = self.best_ms.unwrap_or(28) as u64;
        ((ms * 144 + 999) / 1000 + 4).clamp(6, 20)
    }
    fn next(&self) -> u64 { self.serial.saturating_add(1) }
    fn sent(&mut self, display: usize, capture: Instant, now: Instant) -> bool {
        self.serial = self.next();
        if self.sent.len() >= 32 { self.sent.pop_front(); }
        self.sent.push_back((self.serial, now));
        if self.serial.saturating_sub(self.received) < self.limit() { return true; }
        self.held.insert(display, capture);
        self.deadline.get_or_insert(now + Duration::from_millis(500));
        false
    }
    fn acknowledge(&mut self, seq: u64, now: Instant) {
        if seq <= self.received || seq > self.serial { return; }
        self.received = seq;
        while let Some(&(s, at)) = self.sent.front() {
            if s > seq { break; }
            self.sent.pop_front();
            if s == seq {
                let elapsed = now.saturating_duration_since(at).as_millis().min(2000) as u32;
                self.best_ms = Some(self.best_ms.unwrap_or(100).min(elapsed.max(1)));
            }
        }
    }
    fn release(&mut self, now: Instant, mut notify: impl FnMut(usize, Instant)) {
        let Some(deadline) = self.deadline else { return; };
        if self.serial.saturating_sub(self.received) >= self.limit() {
            if now < deadline { return; }
            // Permit a single new probe per display, not a whole new window.
            self.stalls = self.stalls.saturating_add(1);
            if self.stalls == 1 || self.stalls % 20 == 0 {
                log::debug!("Burger UDP: capture credit timeout, outstanding={} window={}",
                    self.serial.saturating_sub(self.received), self.limit());
            }
        }
        for (display, frame) in self.held.drain() { notify(display, frame); }
        self.deadline = None;
    }
}

#[cfg(test)]
mod burger_flight_tests {
    use super::{BurgerFlight, Duration, Instant};
    #[test]
    fn hold_capture_until_ack_and_ignore_invalid_receipts() {
        let t = Instant::now();
        let mut g = BurgerFlight::default();
        let limit = g.limit();
        for n in 1..=limit { assert_eq!(g.sent(0,t,t),n<limit); }
        for bad in [0,limit+1,u64::MAX] { g.acknowledge(bad,t); }
        g.release(t,|_,_| panic!("unearned credit"));
        g.acknowledge(limit,t+Duration::from_millis(16));
        g.acknowledge(limit-1,t);
        let mut ok=0;
        g.release(t+Duration::from_millis(16),|d,stamp| {
            assert_eq!((d,stamp),(0,t)); ok+=1;
        });
        g.release(t+Duration::from_secs(1),|_,_|panic!("duplicate credit"));
        assert_eq!(ok,1);
        assert_eq!(g.received,limit);
        assert_eq!(g.limit(),7);
    }
    #[test]
    fn one_timeout_releases_one_more_frame_per_display() {
        let t=Instant::now();
        let mut g=BurgerFlight::default();
        for _ in 0..g.limit(){g.sent(1,t,t);}
        assert!(!g.sent(3,t,t));
        g.release(t+Duration::from_millis(499),|_,_|panic!("early"));
        let mut ready=Vec::new();
        g.release(t+Duration::from_millis(500),|d,_|ready.push(d));
        ready.sort(); assert_eq!(ready,vec![1,3]);
        assert!(!g.sent(1,t,t+Duration::from_millis(501)));
        assert!(!g.sent(3,t,t+Duration::from_millis(502)));
        g.release(t+Duration::from_millis(880),|_,_|panic!("new full window"));
        g.acknowledge(g.serial,t+Duration::from_millis(940));
        g.release(t+Duration::from_millis(941),|_,_|ready.push(0));
        assert_eq!(ready.len(),4);
        assert!(g.held.is_empty());
    }
    #[test]
    fn steady_144fps_over_25ms_never_starves() {
        let mut g=BurgerFlight::default();
        let t=Instant::now();
        for i in 0..864u64 {
            let now=t+Duration::from_micros(i*1_000_000/144);
            if i>=4 { g.acknowledge(i-3,now); }
            assert!(g.sent(0,now,now));
        }
        assert_eq!(g.sent.len(),4);
        assert_eq!(g.serial,864);
    }
}

const SEC30: Duration = Duration::from_secs(30);''', 'flight_window')

    patch('src/server/connection.rs', r'''        let mut manual_disconnect = false;
        loop {
            is_kcp |= conn.burger_kcp.is_some();
            tokio::select! {''',
          r'''        let mut manual_disconnect = false;
        let mut burger_flight = BurgerFlight::default();
        loop {
            is_kcp |= conn.burger_kcp.is_some();
            let flow = conn.burger_kcp.is_some() && conn.authorized
                && conn.lr.burger_udp_window && !conn.video_ack_required && conn.is_authed_remote_conn();
            burger_flight.release(Instant::now(), |display, at| {
                video_service::notify_video_frame_fetched(display, id, Some(at.into()));
            });
            let credit_deadline = burger_flight.deadline;
            tokio::select! {
                _ = time::sleep_until(credit_deadline.unwrap_or_else(Instant::now)), if credit_deadline.is_some() => {
                    continue;
                }''', 'input_independent_credit')

    patch('src/server/connection.rs', r'''                                if let Ok(msg_in) = Message::parse_from_bytes(&bytes) {
                                    if !conn.on_message(msg_in).await {''',
          r'''                                if let Ok(msg_in) = Message::parse_from_bytes(&bytes) {
                                    if flow && msg_in.burger_video_receipt != 0 && msg_in.union.is_none() {
                                        burger_flight.acknowledge(msg_in.burger_video_receipt, Instant::now());
                                        continue;
                                    }
                                    if !conn.on_message(msg_in).await {''', 'cumulative_receipts')

    patch('src/server/connection.rs', r'''                    if local_ack && duplex { notify(); }
                    if let Some(message::Union::VideoFrame(vf)) = &value.union {''',
          r'''                    if local_ack && duplex { notify(); }
                    if let Some(message::Union::VideoFrame(vf)) = &value.union {
                        if controlled && burger_flight.sent(vf.display as usize, instant, burger_write_start) {
                            notify();
                        }''', 'defer_until_receipt')

    patch('src/server/connection.rs', r'''                    let local_ack = !conn.video_ack_required;
                    let notify = || {
                        if let Some(message::Union::VideoFrame(vf)) = &value.union {
                            video_service::notify_video_frame_fetched(vf.display as usize, id, Some(instant.into()));
                        }
                    };
                    if local_ack && !duplex { notify(); }''',
          r'''                    let controlled = flow && matches!(&value.union, Some(message::Union::VideoFrame(_)));
                    let mut value = value;
                    if controlled {
                        Arc::make_mut(&mut value).burger_video_serial = burger_flight.next();
                    }
                    let local_ack = !conn.video_ack_required;
                    let notify = || {
                        if let Some(message::Union::VideoFrame(vf)) = &value.union {
                            video_service::notify_video_frame_fetched(vf.display as usize, id, Some(instant.into()));
                        }
                    };
                    if local_ack && !duplex && !controlled { notify(); }''', 'per_connection_sequence')

    patch('src/client/io_loop.rs', r'''                Some(message::Union::VideoFrame(vf)) => {''',
          r'''                Some(message::Union::VideoFrame(vf)) => {
                    if self.burger_udp_live && msg_in.burger_video_serial != 0 {
                        let mut receipt = Message::new();
                        receipt.burger_video_receipt = msg_in.burger_video_serial;
                        if peer.send(&receipt).await.is_err() { return false; }
                    }''', 'receive_credit')

    patch('src/client.rs', r'''use crossbeam_queue::ArrayQueue;
''',
          r'''''', 'remove_array_import')

    patch('src/client/io_loop.rs', r'''use crossbeam_queue::ArrayQueue;
''',
          r'''''', 'remove_loop_import')

    patch('src/client.rs', r'''/// Media data.
pub enum MediaData {
    VideoQueue,
    VideoFrame(Box<VideoFrame>),''',
          r'''// A wake belongs to one decoder generation. Retired wakes must never
// consume the keyframe or any dependent frame of the next generation.
pub struct BurgerVideoQueue<T> {
    pending: std::collections::VecDeque<T>,
    generation: u64,
    waiting: Option<std::time::Instant>,
}

impl<T> Default for BurgerVideoQueue<T> {
    fn default() -> Self {
        Self { pending: Default::default(), generation: 0, waiting: None }
    }
}

impl<T> BurgerVideoQueue<T> {
    pub fn len(&self) -> usize { self.pending.len() }
    pub fn capacity(&self) -> usize { VIDEO_QUEUE_SIZE }
    pub fn is_empty(&self) -> bool { self.pending.is_empty() }
    fn retire(&mut self) -> u32 {
        let n = self.len() as u32;
        self.pending.clear();
        self.generation = self.generation.wrapping_add(1);
        n
    }
    pub fn refresh(&mut self, now: std::time::Instant) -> u32 {
        self.waiting = Some(now);
        self.retire()
    }
    // Return the wake generation, number of actually discarded frames, and
    // whether the peer needs a refresh. Never decode a delta after a gap.
    pub fn offer(&mut self, frame: T, key: bool, now: std::time::Instant) -> (Option<u64>, u32, bool) {
        if key {
            self.waiting = None;
        } else if let Some(since) = self.waiting {
            let retry = now.saturating_duration_since(since) >= std::time::Duration::from_millis(1500);
            if retry { self.waiting = Some(now); }
            return (None, 1, retry);
        }
        let mut dropped = 0;
        if self.len() >= VIDEO_QUEUE_SIZE {
            dropped = self.retire();
            if !key {
                self.waiting = Some(now);
                return (None, dropped + 1, true);
            }
        }
        self.pending.push_back(frame);
        (Some(self.generation), dropped, false)
    }
    pub fn pop(&mut self, generation: u64) -> Option<T> {
        if generation != self.generation { return None; }
        self.pending.pop_front()
    }
}

#[cfg(test)]
mod burger_video_queue_tests {
    use super::{BurgerVideoQueue, VIDEO_QUEUE_SIZE};
    use std::time::{Instant,Duration};
    #[test]
    fn one_burst_is_one_refresh_and_one_drop_per_frame() {
        let now = Instant::now();
        let mut q = BurgerVideoQueue::default();
        let (mut drops,mut refreshes) = (0,0);
        for i in 0..343 {
            let (_, lost, refresh) = q.offer(i, false, now);
            drops += lost;
            refreshes += refresh as usize;
            assert!(q.len() <= VIDEO_QUEUE_SIZE);
        }
        assert_eq!((drops,refreshes,q.len()),(343,1,0));
        assert_eq!(q.offer(343,false,now+Duration::from_millis(1499)),(None,1,false));
        assert_eq!(q.offer(344,false,now+Duration::from_millis(1500)),(None,1,true));
        let (wake, lost, _) = q.offer(345,true,now+Duration::from_millis(1510));
        assert_eq!(lost,0);
        assert_eq!(q.pop(0),None);
        assert_eq!(q.pop(wake.unwrap()),Some(345));
    }
    #[test]
    fn key_at_capacity_needs_no_refresh_and_old_wakes_do_nothing() {
        let now = Instant::now();
        let mut q = BurgerVideoQueue::default();
        for i in 0..VIDEO_QUEUE_SIZE { assert_eq!(q.offer(i,false,now),(Some(0),0,false)); }
        assert_eq!(q.offer(450,true,now),(Some(1),VIDEO_QUEUE_SIZE as u32,false));
        assert_eq!(q.offer(451,false,now),(Some(1),0,false));
        for _ in 0..VIDEO_QUEUE_SIZE { assert_eq!(q.pop(0),None); }
        assert_eq!(q.pop(1),Some(450));
        assert_eq!(q.pop(1),Some(451));
        assert!(q.is_empty());
    }
    #[test]
    fn manual_refresh_cannot_recount_discarded_frames() {
        let now = Instant::now();
        let mut q = BurgerVideoQueue::default();
        for i in 0..20 { q.offer(i,i==0,now); }
        for i in 0..9 { assert_eq!(q.pop(0),Some(i)); }
        assert_eq!(q.refresh(now),11);
        assert_eq!(q.refresh(now),0);
        assert_eq!(q.offer(26,false,now),(None,1,false));
        assert_eq!(q.offer(27,true,now),(Some(2),0,false));
        assert_eq!(q.pop(2),Some(27));
    }
}

/// Media data.
pub enum MediaData {
    VideoQueue(u64),''', 'ordered_decoder_queue')

    patch('src/client.rs', r'''    video_queue: Arc<RwLock<ArrayQueue<VideoFrame>>>,''',
          r'''    video_queue: Arc<RwLock<BurgerVideoQueue<VideoFrame>>>,''', 'worker_queue')

    patch('src/client/io_loop.rs', r'''    video_queue: Arc<RwLock<ArrayQueue<VideoFrame>>>,''',
          r'''    video_queue: Arc<RwLock<client::BurgerVideoQueue<VideoFrame>>>,''', 'owner_queue')

    patch('src/client.rs', r'''    discard_queue: Arc<RwLock<bool>>,
''',
          r'''''', 'remove_worker_flag')

    patch('src/client/io_loop.rs', r'''    discard_queue: Arc<RwLock<bool>>,
''',
          r'''''', 'remove_owner_flag')

    patch('src/client/io_loop.rs', r'''        let discard_queue = Arc::new(RwLock::new(false));
''',
          r'''''', 'remove_flags_0')

    patch('src/client/io_loop.rs', r'''            discard_queue: discard_queue.clone(),
''',
          r'''''', 'remove_flags_1')

    patch('src/client/io_loop.rs', r'''            discard_queue,
''',
          r'''''', 'remove_flags_2')

    patch('src/client/io_loop.rs', r'''                discard_queue: Default::default(),
''',
          r'''''', 'remove_flags_3')

    patch('src/client/io_loop.rs', r'''        let video_queue = Arc::new(RwLock::new(ArrayQueue::new(client::VIDEO_QUEUE_SIZE)));''',
          r'''        let video_queue = Arc::new(RwLock::new(client::BurgerVideoQueue::<VideoFrame>::default()));''', 'init_queue')

    patch('src/client/io_loop.rs', r'''                video_queue: Arc::new(RwLock::new(ArrayQueue::new(client::VIDEO_QUEUE_SIZE))),''',
          r'''                video_queue: Arc::new(RwLock::new(client::BurgerVideoQueue::<VideoFrame>::default())),''', 'test_queue')

    patch('src/client.rs', r'''                    MediaData::VideoFrame(_) | MediaData::VideoQueue => {
                        let vf = match data {
                            MediaData::VideoFrame(vf) => {
                                *discard_queue.write().unwrap() = false;
                                *vf
                            }
                            MediaData::VideoQueue => {
                                if let Some(vf) = video_queue.read().unwrap().pop() {
                                    if discard_queue.read().unwrap().clone() {
                                        continue;
                                    }
                                    vf
                                } else {
                                    continue;
                                }
                            }
                            _ => {
                                // unreachable!();
                                continue;
                            }
                        };
''',
          r'''                    MediaData::VideoQueue(generation) => {
                        let Some(vf) = video_queue.write().unwrap().pop(generation) else {
                            continue;
                        };
''', 'ignore_retired_wakes')

    patch('src/client/io_loop.rs', r'''                        Some(misc::Union::RefreshVideo(_)) => {
                            self.video_threads.iter().for_each(|(_, v)| {
                                let dropped = v.video_queue.read().unwrap().len() as u32;
                                if dropped > 0 {
                                    v.burger_drop_count.fetch_add(dropped, Ordering::Relaxed);
                                }
                                *v.discard_queue.write().unwrap() = true;
                            });
                        }
                        Some(misc::Union::RefreshVideoDisplay(display)) => {
                            if let Some(v) = self.video_threads.get_mut(&(display as usize)) {
                                let dropped = v.video_queue.read().unwrap().len() as u32;
                                if dropped > 0 {
                                    v.burger_drop_count.fetch_add(dropped, Ordering::Relaxed);
                                }
                                *v.discard_queue.write().unwrap() = true;
                            }
                        }
''',
          r'''                        Some(misc::Union::RefreshVideo(_)) => {
                            for thread in self.video_threads.values() { thread.burger_reset_decoder(); }
                        }
                        Some(misc::Union::RefreshVideoDisplay(display)) => {
                            if let Some(thread) = self.video_threads.get(&(display as usize)) {
                                thread.burger_reset_decoder();
                            }
                        }
''', 'count_actual_invalidations')

    patch('src/client/io_loop.rs', r'''                    if Self::contains_key_frame(&vf) {
                        thread
                            .video_sender
                            .send(MediaData::VideoFrame(Box::new(vf)))
                            .ok();
                    } else {
                        let video_queue = thread.video_queue.read().unwrap();
                        if video_queue.force_push(vf).is_some() {
                            thread.burger_drop_count.fetch_add(1, Ordering::Relaxed);
                            drop(video_queue);
                            self.handler.refresh_video(display as _);
                        } else {
                            thread.video_sender.send(MediaData::VideoQueue).ok();
                        }
                    }
''',
          r'''                    let key = Self::contains_key_frame(&vf);
                    let (wake, lost, refresh) = thread.video_queue.write().unwrap()
                        .offer(vf, key, std::time::Instant::now());
                    if lost > 0 { thread.burger_drop_count.fetch_add(lost, Ordering::Relaxed); }
                    if let Some(generation) = wake {
                        thread.video_sender.send(MediaData::VideoQueue(generation)).ok();
                    }
                    if refresh {
                        // The queue is already retired. Send the request in order here,
                        // so a later keyframe cannot be discarded by our own queued reset.
                        let version = self.handler.lc.read().unwrap().version;
                        let request = if crate::common::is_support_multi_ui_session_num(version) {
                            client::LoginConfigHandler::refresh_display(display)
                        } else { client::LoginConfigHandler::refresh() };
                        log::debug!("Burger decoder: request one keyframe, display={display} dropped={lost}");
                        if peer.send(&request).await.is_err() { return false; }
                    }
''', 'bounded_decoder_recovery')

    patch('src/client/io_loop.rs', r'''impl Drop for VideoThread {
    fn drop(&mut self) {
        // since channels are buffered, messages sent before the disconnect will still be properly received.
        *self.discard_queue.write().unwrap() = true;
    }
}

''',
          r'''impl VideoThread {
    fn burger_reset_decoder(&self) {
        let retired = self.video_queue.write().unwrap().refresh(std::time::Instant::now());
        if retired > 0 { self.burger_drop_count.fetch_add(retired, Ordering::Relaxed); }
    }
}

impl Drop for VideoThread {
    fn drop(&mut self) {
        self.video_queue.write().unwrap().retire();
    }
}

''', 'retire_once_on_close')


def apply_burger_udp_direct() -> None:
    """Try direct UDP/KCP only on authenticated desktop sessions. Keep TCP on probe failure."""
    def patch(file: str, old: str, new: str, label: str) -> None:
        replace_exact(pathlib.Path(file), old, new, "burger_udp_direct_" + label)

    patch('libs/base/protos/message.proto', r'''  bool trusted_device_v2_supported = 19;''',
          r'''  bool trusted_device_v2_supported = 19;
  bool burger_udp_direct = 122;''', 'login_opt_in')

    patch('libs/base/protos/message.proto', r'''message Message {
''',
          r'''message Message {
  bytes burger_udp_path = 122;
''', 'encrypted_control')

    patch('libs/hbb_common/src/tcp.rs', r'''    #[cfg(windows)]
    fn burger_tcp(&self) -> Option<&tokio::net::TcpStream>;''',
          r'''    fn burger_tcp(&self) -> Option<&tokio::net::TcpStream>;''', 'inspect_native_endpoints_0')

    patch('libs/hbb_common/src/tcp.rs', r'''    #[cfg(windows)]
    fn burger_tcp(&self) -> Option<&tokio::net::TcpStream> {''',
          r'''    fn burger_tcp(&self) -> Option<&tokio::net::TcpStream> {''', 'inspect_native_endpoints_1')

    patch('src/common.rs', r'''pub fn get_udp_punch_enabled() -> bool {
    config::option2bool(''',
          r'''pub fn get_udp_punch_enabled() -> bool {
    if LocalConfig::get_option(keys::OPTION_ENABLE_UDP_PUNCH).is_empty()
        && !is_public(&Config::get_rendezvous_server()) {
        return false;
    }
    config::option2bool(''', 'keep_legacy_hbbs_policy')

    patch('src/common.rs', r'''    if key == keys::OPTION_ENABLE_UDP_PUNCH
        || key == keys::OPTION_ENABLE_IPV6_PUNCH''',
          r'''    if key == keys::OPTION_ENABLE_UDP_PUNCH && v.is_empty() && cfg!(any(windows, target_os = "android")) {
        return "Y".into();
    }
    if key == keys::OPTION_ENABLE_UDP_PUNCH
        || key == keys::OPTION_ENABLE_IPV6_PUNCH''', 'show_effective_udp_default')

    patch('src/common.rs', r'''#[inline]
pub fn is_udp_disabled() -> bool {''',
          r'''// The normal authenticated TCP link remains in use until both parties have
// tested, and explicitly accepted, the same UDP path. No relay/server changes.
pub(crate) mod burger_udp {
    use base::{message_proto::Message, config::keys};
    use crate::kcp_stream::KcpStream;
    use hbb_common::{
        anyhow::anyhow, bail, bytes::BytesMut, config::{self, Config, LocalConfig},
        futures::{future::select_ok, FutureExt}, log,
        protobuf::Message as _, tokio::{self, net::UdpSocket}, ResultType, Stream,
    };
    use std::{collections::VecDeque, net::{IpAddr, Ipv4Addr, SocketAddr}, sync::Arc, time::Duration};
    pub type Queue = VecDeque<BytesMut>;
    type Candidate = (Arc<UdpSocket>, u16);
    const PORT: u8 = 2;
    const VOTE: u8 = 3;
    pub const OFFER: &[u8] = &[1];
    const CHALLENGE: usize = 24;
    const PROBE_SIZE: usize = 3072;

    pub fn enabled() -> bool {
        if !cfg!(any(windows, target_os = "android")) || super::is_udp_disabled()
            || Config::is_proxy() || config::use_ws() { return false; }
        let v = if cfg!(windows) {
            LocalConfig::get_option_from_file(keys::OPTION_ENABLE_UDP_PUNCH)
        } else { LocalConfig::get_option(keys::OPTION_ENABLE_UDP_PUNCH) };
        config::option2bool(keys::OPTION_ENABLE_UDP_PUNCH, &v)
    }

    fn public(ip: Ipv4Addr) -> bool {
        let [a,b,c,_] = ip.octets();
        a != 0 && a < 224 && !ip.is_private() && !ip.is_loopback() && !ip.is_link_local()
            && !ip.is_documentation() && !(a == 100 && (64..128).contains(&b))
            && !(a == 198 && (b == 18 || b == 19)) && !(a == 192 && b == 0 && c == 0)
    }

    // The UDP peer IP is always the address of the authenticated TCP socket.
    // Nothing in a peer's candidate message can redirect probes to another IP.
    pub fn endpoints(stream: &Stream) -> Option<(Ipv4Addr, Ipv4Addr)> {
        if !stream.is_secured() || !enabled() { return None; }
        let Stream::Tcp(s) = stream else { return None; };
        let tcp = s.0.get_ref().0.as_ref().burger_tcp()?;
        let IpAddr::V4(local) = hbb_common::try_into_v4(tcp.local_addr().ok()?).ip() else { return None; };
        let IpAddr::V4(remote) = hbb_common::try_into_v4(tcp.peer_addr().ok()?).ip() else { return None; };
        (public(remote) && !local.is_unspecified() && !local.is_loopback()).then_some((local, remote))
    }

    async fn query(local: Ipv4Addr, server: String) -> ResultType<Candidate> {
        let addr = tokio::net::lookup_host(server).await?
            .find(|a| matches!(a.ip(), IpAddr::V4(v) if public(v)))
            .ok_or_else(|| anyhow!("no STUN IPv4 route"))?;
        let socket = UdpSocket::bind((local, 0)).await?;
        let stun = stunclient::StunClient::new(addr);
        let mapped = stun.query_external_address_async(&socket).await?;
        if mapped.port() < 1024 || !matches!(mapped.ip(), IpAddr::V4(v) if public(v)) {
            bail!("no public UDP binding");
        }
        Ok((Arc::new(socket), mapped.port()))
    }

    async fn discover(local: Ipv4Addr) -> Option<Candidate> {
        let queries: Vec<_> = hbb_common::webrtc::WebRTCStream::default_stun_servers()
            .into_iter().map(|s| query(local, s).boxed()).collect();
        if queries.is_empty() { return None; }
        let (candidate, _) = tokio::time::timeout(Duration::from_millis(650),
            select_ok(queries)).await.ok()?.ok()?;
        Some(candidate)
    }

    async fn signal(tcp: &mut Stream, frame: &[u8]) -> ResultType<()> {
        let mut msg = Message::new();
        msg.burger_udp_path = frame.to_vec().into();
        tcp.send(&msg).await
    }

    async fn reply(tcp: &mut Stream, queue: &mut Queue, host: bool) -> ResultType<Vec<u8>> {
        let mut queued = 0usize;
        loop {
            let bytes = tcp.next().await.ok_or_else(|| anyhow!("TCP peer closed during UDP setup"))??;
            let msg = Message::parse_from_bytes(&bytes)?;
            if !msg.burger_udp_path.is_empty() && msg.union.is_none() {
                if msg.burger_udp_path.len() > CHALLENGE + 3 { bail!("invalid UDP signal"); }
                return Ok(msg.burger_udp_path.to_vec());
            }
            // Only the host may have ordinary in-flight requests ahead of the
            // reply. Keep them for the original session dispatcher, in order.
            queued = queued.saturating_add(bytes.len());
            if !host || queue.len() >= 32 || queued > 256 * 1024 { bail!("unexpected UDP negotiation input"); }
            queue.push_back(bytes);
        }
    }

    async fn test_path(sock: Arc<UdpSocket>, remote: SocketAddr, host: bool, mine: &[u8], theirs: &[u8])
        -> ResultType<(KcpStream, Stream)> {
        sock.connect(remote).await?;
        let init = super::punch_udp(sock.clone(), host).await?;
        let wait = Duration::from_millis(650);
        let (guard, mut path) = if host { KcpStream::accept(sock, wait, init).await? }
            else { KcpStream::connect(sock, wait).await? };
        // Exchange disposable probes only. Validate both directions and
        // fragmentation before considering this path usable for desktop video.
        let mut probe = vec![0u8; PROBE_SIZE];
        probe[..CHALLENGE].copy_from_slice(mine);
        path.set_max_packet_length(PROBE_SIZE);
        path.send_raw(probe).await?;
        let check = path.next().await.ok_or_else(|| anyhow!("UDP preflight closed"))??;
        if check.len() != PROBE_SIZE || &check[..CHALLENGE] != theirs { bail!("UDP preflight mismatch"); }
        Ok((guard, path))
    }

    pub async fn negotiate(tcp: &mut Stream, host: bool, queue: &mut Queue, endpoints: Option<(Ipv4Addr, Ipv4Addr)>)
        -> ResultType<Option<KcpStream>> {
        if !tcp.is_secured() || !matches!(tcp, Stream::Tcp(_)) { bail!("secure TCP required"); }
        if host { signal(tcp, OFFER).await?; }
        let binding = match endpoints {
            Some((local, remote)) => discover(local).await.map(|(s,port)| (s, port, remote)),
            None => None,
        };
        let mut msg = [0u8; 3 + CHALLENGE];
        msg[0] = PORT;
        hbb_common::sodiumoxide::randombytes::randombytes_into(&mut msg[3..]);
        if let Some((_, port, _)) = binding.as_ref() {
            msg[1..3].copy_from_slice(&port.to_be_bytes());
        }
        signal(tcp, &msg).await?;
        let candidate = reply(tcp, queue, host).await?;
        if candidate.len() != msg.len() || candidate[0] != PORT { bail!("invalid UDP offer"); }
        let port = u16::from_be_bytes([candidate[1],candidate[2]]);
        let Some((sock,_, ip)) = binding.filter(|_| port >= 1024) else {
            log::info!("Burger UDP: no usable mapping, TCP retained");
            return Ok(None);
        };
        let work = test_path(sock, SocketAddr::new(ip.into(), port), host, &msg[3..], &candidate[3..]);
        let path = match tokio::time::timeout(Duration::from_millis(1150), work).await {
            Ok(Ok(pair)) => Some(pair),
            Ok(Err(_)) => { log::info!("Burger UDP: path preflight failed"); None }
            Err(_) => { log::info!("Burger UDP: path preflight timed out"); None }
        };
        signal(tcp, &[VOTE, u8::from(path.is_some())]).await?;
        let vote = reply(tcp, queue, host).await?;
        if vote != [VOTE, 0] && vote != [VOTE, 1] { bail!("invalid UDP path vote"); }
        let Some((guard, mut next)) = path.filter(|_| vote[1] == 1) else {
            log::info!("Burger UDP: fallback confirmed, TCP retained");
            return Ok(None);
        };
        let Stream::Tcp(current) = tcp else { bail!("expected TCP session"); };
        let Stream::Tcp(next) = &mut next else { bail!("expected KCP framing"); };
        // Carry over the original negotiated crypto states, permissions and
        // timeout. All prior TCP messages have been drained up to both votes.
        std::mem::swap(&mut current.0, &mut next.0);
        current.1 = next.1;
        tcp.set_max_packet_length(usize::MAX);
        log::info!("Burger UDP: both preflights passed, direct UDP/KCP active");
        Ok(Some(guard))
    }
}


#[inline]
pub fn is_udp_disabled() -> bool {''', 'direct_udp_negotiation')

    patch('src/client.rs', r'''    pub force_relay: bool,''',
          r'''    pub force_relay: bool,
    pub burger_udp_requested: bool,''', 'state')

    patch('src/client.rs', r'''            username: pure_id,
            password: password.into(),''',
          r'''            username: pure_id,
            password: password.into(),
            burger_udp_direct: self.burger_udp_requested && self.conn_type == ConnType::DEFAULT_CONN,''', 'signal_on_login')

    patch('src/client/io_loop.rs', r'''                let is_secured = peer.is_secured();''',
          r'''                let is_secured = peer.is_secured();
                {
                    let permitted = direct && is_secured && pk.is_some() && kcp.is_none()
                        && stream_type == "TCP" && conn_type == ConnType::DEFAULT_CONN
                        && crate::common::burger_udp::endpoints(&peer).is_some();
                    let mut lc = self.handler.lc.write().unwrap();
                    lc.burger_udp_requested = permitted && !lc.force_relay;
                    log::debug!("Burger UDP: authenticated path eligible={}", lc.burger_udp_requested);
                }''', 'controller_gate')

    patch('src/client/io_loop.rs', r'''    first_frame: bool,''',
          r'''    first_frame: bool,
    burger_udp_ready: Option<crate::kcp_stream::KcpStream>,
    burger_udp_live: bool,''', 'pending_path')

    patch('src/client/io_loop.rs', r'''            first_frame: false,''',
          r'''            first_frame: false,
            burger_udp_ready: None,
            burger_udp_live: false,''', 'reset_path')

    patch('src/client/io_loop.rs', r'''Ok(((mut peer, direct, pk, kcp, stream_type),''',
          r'''Ok(((mut peer, direct, pk, mut kcp, stream_type),''', 'live_guard')

    patch('src/client/io_loop.rs', r'''                                        if !self.handle_msg_from_peer(bytes, &mut peer).await {
                                            break
                                        }''',
          r'''                                        if !self.handle_msg_from_peer(bytes, &mut peer).await {
                                            break
                                        }
                                        if let Some(guard) = self.burger_udp_ready.take() {
                                            kcp = Some(guard);
                                            self.burger_udp_live = true;
                                            self.handler.set_connection_type(true, true, "UDP");
                                        }''', 'adopt_kcp_watchdog')

    patch('src/client/io_loop.rs', r'''        if let Ok(msg_in) = Message::parse_from_bytes(&data) {''',
          r'''        if let Ok(msg_in) = Message::parse_from_bytes(&data) {
            if !msg_in.burger_udp_path.is_empty() && msg_in.union.is_none() {
                let requested = {
                    let mut lc = self.handler.lc.write().unwrap();
                    std::mem::take(&mut lc.burger_udp_requested)
                };
                if !requested || self.first_frame || self.burger_udp_live
                    || &msg_in.burger_udp_path[..] != crate::common::burger_udp::OFFER {
                    log::warn!("Unexpected UDP setup message");
                    return false;
                }
                let endpoints = crate::common::burger_udp::endpoints(peer);
                let mut queue = Default::default();
                match hbb_common::tokio::time::timeout(std::time::Duration::from_secs(6),
                    crate::common::burger_udp::negotiate(peer, false, &mut queue, endpoints)).await {
                    Ok(Ok(path)) => { self.burger_udp_ready = path; return true; }
                    _ => { log::warn!("Burger UDP: TCP control exchange interrupted"); return false; }
                }
            }
            if matches!(msg_in.union.as_ref(), Some(message::Union::LoginResponse(r)) if r.has_peer_info()) {
                self.handler.lc.write().unwrap().burger_udp_requested = false;
            }''', 'accept_offer')

    patch('src/client/io_loop.rs', r'''                        log::info!("Received first video frame");''',
          r'''                        log::info!("Received first video frame");
                        if self.burger_udp_live && peer.is_secured() {
                            log::info!("Burger UDP: first encrypted desktop frame over direct UDP/KCP");
                        }''', 'video_evidence')

    patch('src/server/connection.rs', r'''    stream: &'a mut Stream,''',
          r'''    stream: &'a mut Stream,
    burger_pending: crate::common::burger_udp::Queue,
    burger_kcp: Option<crate::kcp_stream::KcpStream>,
    burger_initial_kcp: bool,''', 'host_state')

    patch('src/server/connection.rs', r'''        let mut conn = Connection {
            inner:''',
          r'''        let mut conn = Connection {
            burger_pending: Default::default(),
            burger_kcp: None,
            burger_initial_kcp: is_kcp,
            inner:''', 'host_init')

    patch('src/server/connection.rs', r'''            is_kcp,
        } = meta;''',
          r'''            mut is_kcp,
        } = meta;''', 'live_transport_flag')

    patch('src/server/connection.rs', r'''                res = conn.stream.next() => {''',
          r'''                res = async {
                    if let Some(bytes) = conn.burger_pending.pop_front() {
                        Some(Ok(bytes))
                    } else { conn.stream.next().await }
                } => {''', 'handle_early_requests')

    patch('src/server/connection.rs', r'''        loop {
            tokio::select! {''',
          r'''        loop {
            is_kcp |= conn.burger_kcp.is_some();
            tokio::select! {''', 'activate_stats')

    patch('src/server/connection.rs', r'''        msg_out.set_login_response(res);
        self.send(msg_out).await;
        self.update_scoped_login_options().await;''',
          r'''        if self.authorized && conn_type == 0 && res.has_peer_info() && self.lr.burger_udp_direct
            && !self.burger_initial_kcp && self.burger_kcp.is_none() {
            if let Some(pair) = crate::common::burger_udp::endpoints(self.stream)
                .filter(|(_, ip)| self.ip.parse::<std::net::Ipv4Addr>().ok() == Some(*ip)) {
                match hbb_common::tokio::time::timeout(std::time::Duration::from_secs(6),
                    crate::common::burger_udp::negotiate(self.stream, true, &mut self.burger_pending, Some(pair))).await {
                    Ok(Ok(path)) => self.burger_kcp = path,
                    _ => { log::warn!("Burger UDP: TCP control exchange interrupted"); return false; }
                }
            }
        }
        msg_out.set_login_response(res);
        self.send(msg_out).await;
        self.update_scoped_login_options().await;''', 'host_authorized_only')

    patch('flutter/lib/common/widgets/overlay.dart', r'''      final transport = model.webrtcTransport ?? h.transport;''',
          r'''      final transport = model.webrtcTransport ??
          (h.transport == 'UDP' ? 'UDP/KCP' : h.transport);''', 'path_badge')


def apply_burger_session_and_capture() -> None:
    """Avoid persisting one-off relay requests and rebuild stale capture resources."""
    def patch(path: str, old: str, new: str, label: str) -> None:
        replace_exact(pathlib.Path(path), old, new, "burger_session_capture_" + label)

    patch("src/client.rs", r'''    // The peer-scoped part of it, and the only part that may be written back to the peer.
    pub peer_relay: bool,''',
          r'''''', "no_cached_peer_override")

    patch("src/client.rs", r'''        // Three scopes: what was decided about this PEER, what this CLIENT is set up as (proxy),
        // and what its TRANSPORT forces (ws). Only the first may be written back to the peer's
        // config — persisting the others would make a local setup a permanent peer property.
        self.peer_relay =
            config::option2bool("force-always-relay", &self.get_option("force-always-relay"))
                || force_relay;
        self.policy_relay = self.peer_relay || Config::is_proxy();
        self.force_relay = self.policy_relay || use_ws();''',
          r'''        // A /r suffix is an instruction for this session only. Read the stored
        // preference for each new connection, never infer it from the route.
        let saved_relay = config::option2bool(
            "force-always-relay", &self.get_option("force-always-relay"));
        self.policy_relay = saved_relay || force_relay || Config::is_proxy();
        self.force_relay = self.policy_relay || use_ws();''', "temporary_relay")

    patch("src/client.rs", r'''        // peer_relay only — see `initialize`: neither the proxy nor the WebSocket transport is a
        // fact about this peer, and writing one here makes it permanent.
        if self.peer_relay {
            config
                .options
                .insert("force-always-relay".to_owned(), "Y".to_owned());
        }''',
          r'''        // Only the explicit "Always connect via relay" control owns the
        // saved option. A successful connection must not change it.''', "no_autosave")

    patch("src/ui_session_interface.rs", r'''            // An explicit retry-via-relay is a decision about this peer, not transport
            // necessity: Relay-only ICE for this round like any force-always-relay session,
            // and it is the one kind of relay that belongs in the peer's saved config.
            lc.policy_relay = true;
            lc.peer_relay = true;''',
          r'''            // Retrying via relay changes this session, including its ICE policy.
            // Only the explicit per-device preference persists across sessions.
            lc.policy_relay = true;''', "retry_policy")

    patch("src/server/video_service.rs", r'''        let next = self.next.get_or_insert(now + Duration::from_secs(8));
        if now < *next { return false; }
        self.probes = self.probes.saturating_add(1);
        let seconds = match self.probes { 1 => 30, 2 => 90, _ => 300 };''',
          r'''        // Probe early after a transient desktop switch. Retain backoff across
        // service restarts when a driver repeatedly refuses duplication.
        let next = self.next.get_or_insert(now + Duration::from_secs(2));
        if now < *next { return false; }
        self.probes = self.probes.saturating_add(1);
        let seconds = match self.probes { 1 => 4, 2 => 10, 3 => 30, _ => 60 };''', "retry_budget")

    patch("src/server/video_service.rs", r'''        for n in [8, 38, 128, 428, 728] {''',
          r'''        for n in [2, 6, 16, 46, 106, 166] {''', "retry_test")

    patch("src/server/video_service.rs", r'''                let recovery_attempt = if !c.is_gdi() && err.kind() == ConnectionReset {''',
          r'''                let transient_dxgi = matches!(err.kind(), ConnectionReset
                    | std::io::ErrorKind::InvalidData | std::io::ErrorKind::Interrupted
                    | std::io::ErrorKind::AddrNotAvailable | std::io::ErrorKind::Other);
                #[cfg(windows)]
                let recovery_attempt = if !c.is_gdi() && transient_dxgi {''', "retry_transient")

    patch("src/server/video_service.rs", r'''                    if err.kind() == ConnectionReset {
                        if let Some(attempt) = recovery_attempt {
                            log::debug!(
                                "dxgi access lost, restart capture: attempt {attempt}, error: {err:?}"
                            );
                            bail!("SWITCH");
                        }
                        log::warn!(
                            "dxgi access lost after {DXGI_RECOVERY_LIMIT} restarts in {} seconds, fall back to gdi: {err:?}",''',
          r'''                    if transient_dxgi {
                        if let Some(attempt) = recovery_attempt {
                            log::debug!(
                                "Burger DXGI transient: restart capture attempt {attempt}, error: {err:?}"
                            );
                            bail!("SWITCH");
                        }
                        log::warn!(
                            "dxgi unavailable after {DXGI_RECOVERY_LIMIT} restarts in {} seconds, fall back to gdi: {err:?}",''', "limited_restarts")

    patch("libs/scrap/src/dxgi/mod.rs", r'''    // Keep the GDI context live on every failure. Probe only the output we
    // already own. Do not map, send or record any pixels from the probe.
    pub(crate) fn burger_probe_dxgi(&mut self) -> bool {
        if !self.is_gdi() || self.device.is_null() || self.display.inner.is_null()
            || self.display.gdi || self.output_texture {
            return false;
        }
        unsafe {
            if (*self.device.0).GetDeviceRemovedReason() != S_OK { return false; }
            // One duplication per output per process. Discard the failed one.
            let _ = self.release_frame();
            self.texture = ComPtr(ptr::null_mut());
            self.surface = ComPtr(ptr::null_mut());
            self.hdr = None;
            self.duplication = ComPtr(ptr::null_mut());
            let mut output: DXGI_OUTPUT_DESC = mem::zeroed();
            if (*self.display.inner.0).GetDesc(&mut output) != S_OK
                || !Self::burger_same_output(&self.display.desc, &output) {
                return false;
            }
            let mut raw = ptr::null_mut();
            let hr = Self::duplicate_output(&self.display, self.device.0, &mut raw);
            let probe = ComPtr(raw);
            if hr != S_OK || probe.is_null() { return false; }
            let mut info: DXGI_OUTDUPL_FRAME_INFO = mem::zeroed();
            let mut frame = ptr::null_mut();
            let hr = (*probe.0).AcquireNextFrame(24, &mut info, &mut frame);
            let image = ComPtr(frame);
            if hr != S_OK { return false; }
            let present = !image.is_null() && *info.LastPresentTime.QuadPart() != 0
                && info.AccumulatedFrames != 0;
            drop(image);
            (*probe.0).ReleaseFrame() == S_OK && present
                && (*self.device.0).GetDeviceRemovedReason() == S_OK
                && (*self.display.inner.0).GetDesc(&mut output) == S_OK
                && Self::burger_same_output(&self.display.desc, &output)
        }
    }''',
          r'''    // A GDI fallback can hold a stale DXGI output, a removed D3D device,
    // or no DXGI objects at all. Re-enumerate the original monitor by name
    // and desktop rectangle. Never guess a monitor by its ordinal.
    fn burger_matches_probe_output(old: &DXGI_OUTPUT_DESC, new: &DXGI_OUTPUT_DESC) -> bool {
        let (x, y) = (&old.DesktopCoordinates, &new.DesktopCoordinates);
        let name = old.DeviceName.split(|c| *c == 0).next().unwrap_or(&[]);
        old.AttachedToDesktop != FALSE && new.AttachedToDesktop != FALSE
            && !new.Monitor.is_null() && !name.is_empty()
            && new.DeviceName.split(|c| *c == 0).next() == Some(name)
            && (x.left, x.top, x.right, x.bottom) == (y.left, y.top, y.right, y.bottom)
            && x.right > x.left && x.bottom > x.top
            && (old.Monitor.is_null() || old.Rotation == new.Rotation)
    }

    pub(crate) fn burger_probe_dxgi(&mut self) -> bool {
        if !self.is_gdi() || self.output_texture { return false; }
        // Release only stale duplication state. Keep GDI fully usable until
        // a real desktop image is proven and normal service setup takes over.
        let _ = self.release_frame();
        self.texture = ComPtr(ptr::null_mut());
        self.surface = ComPtr(ptr::null_mut());
        self.hdr = None;
        self.duplication = ComPtr(ptr::null_mut());
        let Ok(displays) = Displays::new() else { return false };
        let mut matches = displays.filter(|d| !d.gdi && !d.inner.is_null() && !d.adapter.is_null()
            && Self::burger_matches_probe_output(&self.display.desc, &d.desc));
        let Some(display) = matches.next() else { return false };
        if matches.next().is_some() { return false; }
        let Ok(candidate) = Self::new(display) else { return false };
        if candidate.is_gdi() || candidate.duplication.is_null() || candidate.device.is_null() {
            hbb_common::log::debug!("Burger DXGI recovery: fresh output not ready");
            return false;
        }
        // A pointer move can be the first notification on a perfectly good
        // duplication. Release it and wait within the same finite deadline.
        let end = std::time::Instant::now() + std::time::Duration::from_millis(24);
        for _ in 0..32 {
            let remaining = end.saturating_duration_since(std::time::Instant::now());
            if remaining.is_zero() { return false; }
            let timeout = ((remaining.as_micros() + 999) / 1000).min(24) as UINT;
            unsafe {
                let mut info: DXGI_OUTDUPL_FRAME_INFO = mem::zeroed();
                let mut frame = ptr::null_mut();
                let hr = (*candidate.duplication.0).AcquireNextFrame(timeout, &mut info, &mut frame);
                let image = ComPtr(frame);
                if hr != S_OK { return false; }
                let present = !image.is_null() && *info.LastPresentTime.QuadPart() != 0
                    && info.AccumulatedFrames != 0;
                drop(image);
                if (*candidate.duplication.0).ReleaseFrame() != S_OK { return false; }
                if present {
                    let mut output: DXGI_OUTPUT_DESC = mem::zeroed();
                    return (*candidate.device.0).GetDeviceRemovedReason() == S_OK
                        && (*candidate.display.inner.0).GetDesc(&mut output) == S_OK
                        && Self::burger_same_output(&candidate.display.desc, &output);
                }
            }
        }
        false
    }''', "fresh_desktop")


def apply_burger_transport_flow() -> None:
    """Keep desktop TCP input live and pace the producer against real writes."""
    def patch(path: str, old: str, new: str, label: str) -> None:
        replace_exact(pathlib.Path(path), old, new, "burger_transport_" + label)

    patch("libs/hbb_common/src/tcp.rs", r'''        let mut msg = msg;
        if let Some(key) = self.2.as_mut() {
            msg = key.enc(&msg);
        }
        self.send_bytes(bytes::Bytes::from(msg)).await?;
        Ok(())''',
          r'''        let bytes = self.burger_wire_bytes(msg);
        self.send_bytes(bytes).await
    }

    #[inline]
    fn burger_wire_bytes(&mut self, msg: Vec<u8>) -> Bytes {
        let mut msg = msg;
        if let Some(key) = self.2.as_mut() {
            msg = key.enc(&msg);
        }
        Bytes::from(msg)
    }

    // One ordered sink and the same serializer as send(). No background queue,
    // no retry of an already accepted packet and no cancellation of a partial write.
    #[cfg(windows)]
    pub async fn burger_feed_video(&mut self, msg: &impl Message) -> ResultType<()> {
        let bytes = self.burger_wire_bytes(msg.write_to_bytes()?);
        self.0.feed(bytes).await?;
        Ok(())
    }

    #[cfg(windows)]
    pub async fn burger_flush_or_input(&mut self) -> io::Result<Option<BytesMut>> {
        use std::future::{poll_fn, Future};
        poll_fn(|cx| {
            // Drive output first on every wake even when input floods the connection.
            if let Poll::Ready(result) = self.0.poll_flush_unpin(cx) {
                return Poll::Ready(result.map(|_| None));
            }
            // Both partial reads and the unsent tail are owned by Framed. next()
            // completes decoding in the same poll that consumes a whole message.
            match std::pin::pin!(self.next()).poll(cx) {
                Poll::Ready(Some(result)) => Poll::Ready(result.map(Some)),
                Poll::Ready(None) => Poll::Ready(Err(Error::new(ErrorKind::UnexpectedEof, "Reset by the peer"))),
                Poll::Pending => Poll::Pending,
            }
        }).await''', "duplex_sink")

    patch("src/server/connection.rs", r'''    async fn on_message(&mut self, msg: Message) -> bool {''',
          r'''    // While the video writer is backpressured, continue to process peer input
    // through the regular permission checks. Do not admit another video packet.
    #[cfg(windows)]
    async fn burger_write_desktop(&mut self, value: &Message, last_recv: &mut Instant) -> ResultType<bool> {
        let Stream::Tcp(socket) = &mut *self.stream else { unreachable!() };
        let started = Instant::now();
        let deadline = started + Duration::from_millis(SEND_TIMEOUT_VIDEO);
        time::timeout_at(deadline, socket.burger_feed_video(value)).await??;
        let mut received = 0u32;
        loop {
            let Stream::Tcp(socket) = &mut *self.stream else { unreachable!() };
            if Instant::now() >= deadline {
                return Err(std::io::Error::new(std::io::ErrorKind::TimedOut, "Video send timeout").into());
            }
            let Some(bytes) = time::timeout_at(deadline, socket.burger_flush_or_input()).await?? else {
                if received > 0 && started.elapsed() >= Duration::from_millis(80) {
                    log::debug!("Burger TCP duplex: serviced={received} write_ms={}", started.elapsed().as_millis());
                }
                return Ok(true);
            };
            *last_recv = Instant::now();
            if let Some(t) = self.session_last_recv_time.as_ref() {
                *t.lock().unwrap() = Instant::now();
            }
            if let Ok(msg) = Message::parse_from_bytes(&bytes) {
                if !self.on_message(msg).await {
                    return Ok(false);
                }
                received = received.saturating_add(1);
            }
        }
    }

    async fn on_message(&mut self, msg: Message) -> bool {''', "desktop_writer")

    patch("src/server/connection.rs", r'''                    if !conn.video_ack_required {
                        if let Some(message::Union::VideoFrame(vf)) = &value.union {
                            video_service::notify_video_frame_fetched(vf.display as usize, id, Some(instant.into()));
                        }
                    }
                    if let Err(err) = conn.stream.send(&value as &Message).await {
                        conn.on_close(&err.to_string(), false).await;
                        break;
                    }''',
          r'''                    #[cfg(windows)]
                    let duplex = !is_kcp && conn.is_authed_remote_conn()
                        && matches!(&*conn.stream, Stream::Tcp(t) if t.0.get_ref().0.as_ref().burger_tcp().is_some());
                    #[cfg(not(windows))]
                    let duplex = false;
                    let local_ack = !conn.video_ack_required;
                    let notify = || {
                        if let Some(message::Union::VideoFrame(vf)) = &value.union {
                            video_service::notify_video_frame_fetched(vf.display as usize, id, Some(instant.into()));
                        }
                    };
                    if local_ack && !duplex { notify(); }
                    #[cfg(windows)]
                    let sent = if duplex {
                        conn.burger_write_desktop(&value, &mut last_recv_time).await
                    } else {
                        conn.stream.send(&value as &Message).await.map(|_| true)
                    };
                    #[cfg(not(windows))]
                    let sent = conn.stream.send(&value as &Message).await.map(|_| true);
                    match sent {
                        Err(err) => {
                            conn.on_close(&err.to_string(), false).await;
                            break;
                        }
                        Ok(false) => break,
                        Ok(true) => {}
                    }
                    // Capture the next desktop *after* this flush. With a slow receiver,
                    // a frame captured at dequeue would already be obsolete by then.
                    if local_ack && duplex { notify(); }''', "ack_after_flush")

    patch("src/server/connection.rs", r'''                        #[cfg(windows)]
                        if !is_kcp && ms >= 80 && !burger_pressure_seen
                            && burger_previous_tcp.is_some()
                            && burger_last_pressure_read.map_or(true, |t| t.elapsed() >= Duration::from_millis(250))
                        {
                            burger_last_pressure_read = Some(Instant::now());
                            if let Some((out, resent, _, _)) = burger_tcp_info(conn.stream) {
                                let ppm = burger_retrans_ppm(burger_previous_tcp, Some((out, resent)));
                                burger_pressure_seen = video_service::VIDEO_QOS.lock().unwrap()
                                    .burger_tcp_backpressure(id, ppm, ms);
                            }
                        }''',
          r'''                        #[cfg(windows)]
                        if duplex && ms >= 80 {
                            let mut ppm = None;
                            if !burger_pressure_seen && burger_previous_tcp.is_some()
                                && burger_last_pressure_read.map_or(true, |t| t.elapsed() >= Duration::from_millis(250))
                            {
                                burger_last_pressure_read = Some(Instant::now());
                                if let Some((out, resent, _, _)) = burger_tcp_info(conn.stream) {
                                    ppm = burger_retrans_ppm(burger_previous_tcp, Some((out, resent)));
                                }
                            }
                            let mut qos = video_service::VIDEO_QOS.lock().unwrap();
                            if !burger_pressure_seen && qos.burger_tcp_backpressure(id, ppm, ms) {
                                burger_pressure_seen = true;
                            } else if qos.burger_completed_write(id, ms) {
                                burger_pressure_seen = true;
                            }
                        }''', "distinct_writes")

    patch("src/server/video_qos.rs", r'''    burger_first_stall: Option<Instant>,''',
          r'''    burger_first_stall: Option<Instant>,
    #[cfg(any(windows, test))]
    burger_slow_write: Option<(Instant, u32)>,''', "track_per_viewer")

    patch("src/server/video_qos.rs", r'''    pub fn burger_tcp_backpressure(&mut self, id: i32, ppm: Option<u32>, write_ms: u32) -> bool {
        let Some(ppm) = ppm else { return false };
        if write_ms < 80 || ppm < 50_000 || !self.users.contains_key(&id)
            || !self.can_reduce_bitrate()
            || self.since(self.adjust_ratio_instant) < Duration::from_millis(1000)
        {
            return false;
        }
        let factor = if write_ms >= 200 && ppm >= 100_000 { 0.55 } else { 0.78 };''',
          r'''    pub fn burger_tcp_backpressure(&mut self, id: i32, ppm: Option<u32>, write_ms: u32) -> bool {
        let Some(ppm) = ppm else { return false };
        if write_ms < 80 || ppm < 50_000 { return false; }
        let factor = if write_ms >= 200 && ppm >= 100_000 { 0.55 } else { 0.78 };
        self.burger_cut_transport(id, write_ms, Some(ppm), factor)
    }

    // Only actual, distinct writes enter this path. The 1s probe replays the
    // peak for a whole interval and must never count it as a second write.
    #[cfg(any(windows, test))]
    pub fn burger_completed_write(&mut self, id: i32, ms: u32) -> bool {
        if ms < 80 || !self.can_reduce_bitrate() { return false; }
        let now = self.now();
        let Some(user) = self.users.get_mut(&id) else { return false };
        let Some((first, prev)) = user.delay.burger_slow_write.replace((now, ms)) else {
            return false;
        };
        if now.saturating_duration_since(first) > Duration::from_secs(8) || prev.max(ms) < 160 {
            return false;
        }
        let factor = if prev.min(ms) >= 300 { 0.65 } else { 0.80 };
        self.burger_cut_transport(id, ms, None, factor)
    }

    #[cfg(any(windows, test))]
    fn burger_cut_transport(&mut self, id: i32, write_ms: u32, ppm: Option<u32>, factor: f32) -> bool {
        if !self.users.contains_key(&id) || !self.can_reduce_bitrate()
            || self.since(self.adjust_ratio_instant) < Duration::from_millis(1000)
        {
            return false;
        }''', "adapt_tcp")

    patch("src/server/video_qos.rs", r'''        log::debug!("Burger TCP pressure: write_ms={write_ms} retrans_ppm={ppm} ratio={next:.3}");''',
          r'''        for viewer in self.users.values_mut() {
            viewer.delay.burger_slow_write = None;
        }
        log::debug!("Burger TCP pressure: write_ms={write_ms} retrans_ppm={ppm:?} ratio={next:.3}");''', "reset_writes")

    patch("src/server/video_qos.rs", r'''    fn burger_blocked_tcp_needs_two_signals_and_respects_the_user() {''',
          r'''    fn burger_independent_tcp_writes_only() {
        let mut q = burger_delivery_session();
        q.advance_ms(1000);
        q.users.insert(2, UserData::default());
        let base = q.ratio();
        assert!(!q.burger_completed_write(1, 1099));
        assert!(!q.burger_tcp_backpressure(1, None, 1099));
        assert!(!q.burger_completed_write(2, 754));
        assert!(!q.burger_completed_write(1, 79));
        assert!(!q.burger_completed_write(99, 500));
        assert_eq!(base, q.ratio());
        q.advance_ms(4000);
        assert!(q.burger_completed_write(1, 754));
        assert_eq!(base * 0.65, q.ratio());
        assert_eq!(q.fps(), FPS);
        assert!(!q.burger_completed_write(2, 451));
        assert!(!q.burger_tcp_backpressure(2, Some(200_000), 451));
        q.advance_ms(8100);
        assert!(!q.burger_completed_write(2, 151));
        assert!(!q.burger_completed_write(2, 84));
        assert!(q.burger_completed_write(2, 168));
    }

    #[test]
    fn burger_slow_writes_respect_abr_and_floor() {
        let mut q = burger_delivery_session();
        q.advance_ms(1000);
        let base = q.ratio();
        q.abr_config = false;
        for _ in 0..3 { assert!(!q.burger_completed_write(1, 725)); }
        q.abr_config = true;
        q.set_support_changing_quality("d", false);
        for _ in 0..3 { assert!(!q.burger_completed_write(1, 725)); }
        q.set_support_changing_quality("d", true);
        assert_eq!(base, q.ratio());
        assert!(!q.burger_completed_write(1, 725));
        for _ in 0..25 {
            q.advance_ms(1001);
            q.burger_completed_write(1, 320);
            assert!(q.ratio() >= q.min_ratio());
        }
        assert!(!q.can_reduce_bitrate());
    }

    #[test]
    fn burger_blocked_tcp_needs_two_signals_and_respects_the_user() {''', "qos_tests")

    patch("src/server/video_service.rs", r'''        // On direct connections the writer may already have taken this frame.
        // Consume ready acknowledgements without entering the runtime in that case.
        if let Ok(mut ready) = receiver.try_lock() {
            while let Ok((id, _)) = ready.try_recv() {
                if self.send_conn_ids.contains(&id) {
                    fetched_conn_ids.insert(id);
                }
            }
            if fetched_conn_ids.len() >= self.send_conn_ids.len() {
                return;
            }
        }
        self.rt.block_on(async {
            let mut receiver_guard = receiver.lock().await;
            match hbb_common::tokio::time::timeout(timeout_dur, receiver_guard.recv()).await {
                Err(_) => {}
                Ok(Some((id, instant))) => {
                    if let Some(tm) = instant {
                        log::trace!("Channel recv latency: {}", tm.elapsed().as_secs_f32());
                    }
                    fetched_conn_ids.insert(id);
                }
                Ok(None) => {}
            }
            while !receiver_guard.is_empty() {
                if let Some((id, instant)) = receiver_guard.recv().await {
                    if let Some(tm) = instant {
                        log::trace!("Channel recv latency: {}", tm.elapsed().as_secs_f32());
                    }
                    fetched_conn_ids.insert(id);
                }
            }''',
          r'''        let mut account = |id: i32, sent: Option<Instant>| {
            // None releases a disconnected viewer. Ignore late packets for
            // an older frame or an unrelated connection on the same monitor.
            if self.send_conn_ids.contains(&id) && sent.map_or(true, |t| t >= self.cur) {
                fetched_conn_ids.insert(id);
            }
            fetched_conn_ids.len() >= self.send_conn_ids.len()
        };
        if let Ok(mut ready) = receiver.try_lock() {
            while let Ok((id, sent)) = ready.try_recv() {
                if account(id, sent) { return; }
            }
        }
        self.rt.block_on(async {
            let mut receiver_guard = receiver.lock().await;
            let until = hbb_common::tokio::time::Instant::now() + timeout_dur;
            while let Ok(Some((id, sent))) =
                hbb_common::tokio::time::timeout_at(until, receiver_guard.recv()).await
            {
                if account(id, sent) { break; }
            }''', "frame_ack")

    patch("src/server/video_service.rs", r'''struct BurgerVideoTiming {''',
          r'''struct BurgerVideoTiming {
    quality_retry: Option<Instant>,''', "quality_retry_clock")

    patch("src/server/video_service.rs", r'''    if *ratio != target {
        *ratio = target;
        if encoder.support_changing_quality() {
            allow_err!(encoder.set_quality(target));
            let bitrate = encoder.bitrate();
            VIDEO_QOS.lock().unwrap().store_bitrate(bitrate);
        } else if switch_quality {
            log::info!("switch to change quality");
            bail!("SWITCH");
        }
    }''',
          r'''    if *ratio != target {
        if encoder.support_changing_quality() {
            if timing.quality_retry.is_some_and(|last| last.elapsed() < Duration::from_secs(1)) {
                return Ok(());
            }
            if let Err(err) = encoder.set_quality(target) {
                timing.quality_retry = Some(Instant::now());
                log::warn!("Burger bitrate change rejected for display {display_idx}: {err}");
                return Ok(());
            }
            VIDEO_QOS.lock().unwrap().store_bitrate(encoder.bitrate());
        } else if switch_quality {
            log::info!("switch to change quality");
            bail!("SWITCH");
        }
        *ratio = target;
    }
    timing.quality_retry = None;''', "commit_after_driver")

    patch("libs/scrap/src/common/hwcodec.rs", r'''            self.encoder.set_bitrate(bitrate as _).ok();''',
          r'''            if self.encoder.set_bitrate(bitrate as _).is_err() {
                bail!("Hardware encoder rejected bitrate {}", bitrate);
            }''', "hw_bitrate")

    patch("libs/scrap/src/common/vram.rs", r'''            if self.encoder.set_bitrate((bitrate) as _).is_ok() {
                self.bitrate = bitrate;
            }''',
          r'''            if self.encoder.set_bitrate(bitrate as _).is_err() {
                bail!("GPU encoder rejected bitrate {}", bitrate);
            }
            self.bitrate = bitrate;''', "gpu_bitrate")


def apply_burger_tcp_backpressure() -> None:
    """Respond to actual blocked TCP video writes without dropping reference frames."""
    conn = pathlib.Path("src/server/connection.rs")
    qos = pathlib.Path("src/server/video_qos.rs")
    io = pathlib.Path("src/client/io_loop.rs")
    def patch(path: pathlib.Path, old: str, new: str, label: str) -> None:
        replace_exact(path, old, new, "burger_tcp_pressure_" + label)

    patch(conn, "        let mut burger_slow_writes = 0u32;",
          """        let mut burger_slow_writes = 0u32;
        #[cfg(windows)]
        let mut burger_pressure_seen = false;
        #[cfg(windows)]
        let mut burger_last_pressure_read: Option<Instant> = None;""", "state")
    patch(conn, """                        *peak = (*peak).max(ms.saturating_add(burger_wait_ms));
                        if ms >= 16 { burger_slow_writes = burger_slow_writes.saturating_add(1); }""",
          """                        // Queue delay is already measured by the capture controller.
                        // Only count time spent sending this frame in the Write field.
                        *peak = (*peak).max(ms);
                        if ms >= 16 { burger_slow_writes = burger_slow_writes.saturating_add(1); }
                        if burger_wait_ms >= 80 || ms >= 80 {
                            log::debug!("Burger video backlog: queue_ms={burger_wait_ms} write_ms={ms}");
                        }
                        // TestDelay shares this writer and can itself be stalled. Sample as
                        // soon as a blocked send finishes, never on the normal fast path.
                        #[cfg(windows)]
                        if !is_kcp && ms >= 80 && !burger_pressure_seen
                            && burger_previous_tcp.is_some()
                            && burger_last_pressure_read.map_or(true, |t| t.elapsed() >= Duration::from_millis(250))
                        {
                            burger_last_pressure_read = Some(Instant::now());
                            if let Some((out, resent, _, _)) = burger_tcp_info(conn.stream) {
                                let ppm = burger_retrans_ppm(burger_previous_tcp, Some((out, resent)));
                                burger_pressure_seen = video_service::VIDEO_QOS.lock().unwrap()
                                    .burger_tcp_backpressure(id, ppm, ms);
                            }
                        }""", "fast_path")
    patch(conn, "                            qos.burger_link_sample(id, ppm, backed_up);",
          """                            qos.burger_link_sample(id, ppm, backed_up);
                            #[cfg(windows)]
                            {
                                // A timer can observe retransmits that arrived just after the
                                // write returned. Never apply the same interval twice.
                                if !burger_pressure_seen && !is_kcp {
                                    let blocked = probe.burger_send_ms.values().copied().max().unwrap_or(0);
                                    qos.burger_tcp_backpressure(id, ppm, blocked);
                                }
                                burger_pressure_seen = false;
                            }""", "probe")
    anchor = "    pub fn burger_link_sample(&mut self, id: i32, ppm: Option<u32>, backed_up: bool) {"
    patch(qos, anchor, r"""    // One real write stall plus retransmitted bytes on that same socket
    // corroborate each other. Do not cut for a quiet screen or an isolated
    // RTT spike. Share the encoder cooldown across all viewers.
    #[cfg(any(windows, test))]
    pub fn burger_tcp_backpressure(&mut self, id: i32, ppm: Option<u32>, write_ms: u32) -> bool {
        let Some(ppm) = ppm else { return false };
        if write_ms < 80 || ppm < 50_000 || !self.users.contains_key(&id)
            || !self.can_reduce_bitrate()
            || self.since(self.adjust_ratio_instant) < Duration::from_millis(1000)
        {
            return false;
        }
        let factor = if write_ms >= 200 && ppm >= 100_000 { 0.55 } else { 0.78 };
        let next = (self.ratio * factor).max(self.min_ratio());
        if next >= self.ratio { return false; }
        self.ratio = next;
        self.adjust_ratio_instant = self.now();
        self.reset_send_counters();
        if let Some(user) = self.users.get_mut(&id) {
            let d = &mut user.delay;
            d.burger_first_stall = None;
            d.burger_recovery_hold = d.burger_recovery_hold.max(4);
            d.replies_after_bitrate_reduction = Some(0);
        }
        log::debug!("Burger TCP pressure: write_ms={write_ms} retrans_ppm={ppm} ratio={next:.3}");
        true
    }

""" + anchor, "abr")
    anchor = "    #[test]\n    fn occasional_spikes_do_not_accumulate_congestion() {"
    patch(qos, anchor, r"""    #[test]
    fn burger_blocked_tcp_needs_two_signals_and_respects_the_user() {
        let mut q = burger_delivery_session();
        // stable_qos just completed a regular ABR update. Let its cooldown expire.
        q.advance_ms(1000);
        let base = q.ratio();
        for (loss, ms) in [(None, 503), (Some(0), 503), (Some(49_999), 503),
                           (Some(617_600), 1), (Some(617_600), 79)] {
            assert!(!q.burger_tcp_backpressure(1, loss, ms));
        }
        assert!(!q.burger_tcp_backpressure(77, Some(617_600), 503));
        q.abr_config = false;
        assert!(!q.burger_tcp_backpressure(1, Some(617_600), 503));
        q.abr_config = true;
        q.set_support_changing_quality("d", false);
        assert!(!q.burger_tcp_backpressure(1, Some(617_600), 503));
        q.set_support_changing_quality("d", true);
        assert_eq!(q.ratio(), base);
        assert!(q.burger_tcp_backpressure(1, Some(50_000), 80));
        assert_eq!(q.ratio(), base * 0.78);
        assert_eq!(q.fps(), FPS);
    }

    #[test]
    fn burger_blocked_tcp_shares_cooldown_and_recovers_after_clean_samples() {
        let mut q = burger_delivery_session();
        // stable_qos just completed a regular ABR update. Let its cooldown expire.
        q.advance_ms(1000);
        let base = q.ratio();
        q.users.insert(2, UserData::default());
        assert!(q.burger_tcp_backpressure(1, Some(617_600), 503));
        assert_eq!(q.ratio(), base * 0.55);
        q.advance_ms(999);
        assert!(!q.burger_tcp_backpressure(2, Some(617_600), 503));
        q.user_network_delay(2, 10);
        q.burger_link_sample(1, Some(0), false);
        q.advance_ms(1001);
        q.update_display_data("d", 120);
        assert_eq!(q.ratio(), base * 0.55);
        for _ in 0..5 {
            q.burger_link_sample(1, Some(0), false);
            q.advance_ms(1000);
            q.update_display_data("d", 120);
        }
        assert!(q.ratio() > base * 0.55 && q.ratio() <= base);
        for _ in 0..20 {
            q.advance_ms(1100);
            q.burger_tcp_backpressure(2, Some(617_600), 503);
        }
        assert!(q.ratio() >= q.min_ratio());
        assert!(!q.burger_tcp_backpressure(2, Some(617_600), 503));
    }

""" + anchor, "tests")
    anchor = "                        if t.burger_max_encode_ms.values().any(|&v| v >= 16)"
    patch(io, anchor, """                        if t.burger_retrans_ppm_plus_one > 15_000
                            || t.burger_transit_stall_ms >= 80
                            || t.burger_max_encode_ms.values().any(|&v| v >= 16)""", "log_trigger")
    patch(io, 'fetch={:?} write={:?} gpu={:?} path={:?}",',
          'fetch={:?} write={:?} gpu={:?} path={:?} retrans_ppm={:?} loss_events={:?} tcp_ms={:?} target_kbps={} cap={}",',
          "log_format")
    patch(io, "t.burger_fetch_wait_ms, t.burger_send_ms, t.burger_gpu_state, t.burger_capture_path);",
          """t.burger_fetch_wait_ms, t.burger_send_ms, t.burger_gpu_state, t.burger_capture_path,
                                t.burger_retrans_ppm_plus_one.checked_sub(1),
                                t.burger_tcp_loss_events_plus_one.checked_sub(1),
                                t.burger_tcp_rtt_ms_plus_one.checked_sub(1),
                                t.target_bitrate, t.burger_qos_fps);""", "log_fields")



def apply_burger_windows_direct_route() -> None:
    """Pin only native Burger IPv4 transport sockets when Clash owns the route."""
    common = pathlib.Path("libs/hbb_common")
    client = common / "src/socket_client.rs"
    replace_exact(common / "Cargo.toml", "[build-dependencies]", """[target.'cfg(windows)'.dependencies]
windows-sys = { version = "=0.61.2", features = [
    "Win32_Foundation", "Win32_Networking_WinSock",
    "Win32_NetworkManagement_IpHelper", "Win32_NetworkManagement_Ndis",
] }

[build-dependencies]""", "burger_interface_api")
    replace_exact(pathlib.Path("Cargo.lock"), ' "webrtc",\n "whoami",\n "x11 2.21.0",',
                  ' "webrtc",\n "whoami",\n "windows-sys 0.61.2",\n "x11 2.21.0",',
                  "burger_interface_lock")
    anchor = "pub trait IsResolvedSocketAddr {"
    replace_exact(client, anchor, r"""#[cfg(windows)]
pub(crate) mod burger_route {
    use std::{net::{Ipv4Addr, SocketAddr}, os::windows::io::AsRawSocket};
    use windows_sys::Win32::{
        NetworkManagement::{IpHelper::*, Ndis::IfOperStatusUp},
        Networking::WinSock::{AF_INET, IPPROTO_IP, IP_UNICAST_IF, setsockopt, getsockopt, WSAGetLastError},
    };

    fn public(ip: Ipv4Addr) -> bool {
        let [a,b,c,_] = ip.octets();
        !ip.is_private() && !ip.is_loopback() && !ip.is_link_local()
            && !ip.is_documentation() && a != 0 && a < 224
            && !(a == 100 && (64..128).contains(&b))
            && !(a == 198 && (b == 18 || b == 19)) // Clash fake IP pool
            && !(a == 192 && b == 0 && c == 0)
    }

    fn clash(alias: &str) -> bool {
        matches!(alias.trim().to_ascii_lowercase().as_str(),
                 "flclash" | "clash" | "mihomo" | "meta" | "clash meta" | "clash verge")
    }

    fn interface(index: u32) -> Option<MIB_IF_ROW2> {
        let mut row = MIB_IF_ROW2::default();
        row.InterfaceIndex = index;
        // The caller owns the row. Windows fills it by index.
        (unsafe { GetIfEntry2(&mut row) } == 0 && row.OperStatus == IfOperStatusUp)
            .then_some(row)
    }

    fn physical_default() -> Option<u32> {
        struct Routes(*mut MIB_IPFORWARD_TABLE2);
        impl Drop for Routes {
            fn drop(&mut self) { unsafe { FreeMibTable(self.0.cast()) } }
        }
        let mut ptr = std::ptr::null_mut();
        if unsafe { GetIpForwardTable2(AF_INET, &mut ptr) } != 0 || ptr.is_null() {
            return None;
        }
        let table = Routes(ptr);
        // The OS owns NumEntries inline rows until FreeMibTable.
        let rows = unsafe {
            std::slice::from_raw_parts(std::ptr::addr_of!((*table.0).Table).cast::<MIB_IPFORWARD_ROW2>(),
                                       (*table.0).NumEntries as usize)
        };
        rows.iter().filter_map(|r| {
            if r.DestinationPrefix.PrefixLength != 0 || r.ValidLifetime == 0
                || unsafe { r.NextHop.Ipv4.sin_addr.S_un.S_addr } == 0 { return None; }
            let nic = interface(r.InterfaceIndex)?;
            // HardwareInterface is bit zero. Exclude other tunnels, virtual switches and loopback.
            if nic.InterfaceAndOperStatusFlags._bitfield & 1 == 0
                || !matches!(nic.Type, IF_TYPE_ETHERNET_CSMACD | IF_TYPE_IEEE80211) { return None; }
            let mut ip = MIB_IPINTERFACE_ROW::default();
            ip.Family = AF_INET;
            ip.InterfaceIndex = r.InterfaceIndex;
            if unsafe { GetIpInterfaceEntry(&mut ip) } != 0 || !ip.Connected { return None; }
            Some((u64::from(r.Metric) + u64::from(ip.Metric), r.InterfaceIndex))
        }).min().map(|(_,idx)| idx)
    }

    pub(super) fn server(addr: SocketAddr) -> bool {
        (21115..=21118).contains(&addr.port()) && crate::config::RENDEZVOUS_SERVERS.iter()
            .any(|s| s.parse::<std::net::IpAddr>().ok() == Some(addr.ip()))
    }

    pub(crate) fn select(addr: SocketAddr, punch: bool) -> Option<u32> {
        let SocketAddr::V4(v4) = addr else { return None };
        if !public(*v4.ip()) || (!punch && !server(addr)) || crate::config::Config::is_proxy() {
            return None;
        }
        let mut best = 0;
        if unsafe { GetBestInterface(u32::from_ne_bytes(v4.ip().octets()), &mut best) } != 0 {
            return None;
        }
        let nic = interface(best)?;
        let len = nic.Alias.iter().position(|&v| v == 0).unwrap_or(nic.Alias.len());
        if nic.InterfaceAndOperStatusFlags._bitfield & 1 != 0
            || !clash(&String::from_utf16_lossy(&nic.Alias[..len])) { return None; }
        physical_default().filter(|&idx| idx != best)
    }

    pub(crate) fn pin(sock: &impl AsRawSocket, index: u32) -> std::io::Result<()> {
        // IP_UNICAST_IF takes an IPv4 interface index in network byte order.
        let bytes = index.to_be_bytes();
        if unsafe { setsockopt(sock.as_raw_socket() as _, IPPROTO_IP, IP_UNICAST_IF,
                                bytes.as_ptr(), 4) } != 0 {
            return Err(std::io::Error::from_raw_os_error(unsafe { WSAGetLastError() }));
        }
        Ok(())
    }

    pub(super) fn udp(sock: &tokio::net::UdpSocket, addr: SocketAddr) {
        if let Some(index) = select(addr, false) {
            match pin(sock, index) {
                Ok(()) => log::info!("Burger route: UDP port={} Clash -> ifIndex={}", addr.port(), index),
                Err(e) => log::warn!("Burger route: UDP using system route: {}", e),
            }
        }
    }

    pub(super) fn pinned(sock: &tokio::net::UdpSocket) -> bool {
        let mut bytes = [0u8; 4];
        let mut size = 4;
        unsafe { getsockopt(sock.as_raw_socket() as _, IPPROTO_IP, IP_UNICAST_IF,
                            bytes.as_mut_ptr(), &mut size) == 0 && bytes != [0; 4] }
    }

    #[cfg(test)]
    mod tests {
        use super::*;
        #[test]
        fn burger_route_scope() {
            for a in ["127.0.0.1", "192.168.1.1", "10.0.0.1", "169.254.1.2", "100.64.1.1",
                      "198.18.0.1", "198.19.255.254", "224.0.0.1", "255.255.255.255"] {
                assert!(!public(a.parse().unwrap()));
            }
            assert!(public("1.1.1.1".parse().unwrap()));
            assert!(clash("FlClash") && clash("Meta") && clash("Mihomo"));
            assert!(!clash("Corporate VPN") && !clash("Ethernet"));
            assert!(!server("1.1.1.1:21120".parse().unwrap()));
            assert!(!server("127.0.0.1:21117".parse().unwrap()));
        }
    }
}

""" + anchor, "burger_route_windows")
    replace_exact(common / "src/tcp.rs", """                let socket = new_socket(local, true)?;
                Ok(super::timeout(ms_timeout, socket.connect(remote_addr)).await??)""",
                  r"""                #[cfg(windows)]
                let ms_timeout = {
                    use crate::socket_client::burger_route;
                    let started = std::time::Instant::now();
                    if let Some(index) = burger_route::select(remote_addr, local_addr.is_some()) {
                        let direct = async {
                            let socket = new_socket(local, true)?;
                            burger_route::pin(&socket, index)?;
                            socket.connect(remote_addr).await
                        };
                        match super::timeout(ms_timeout.min(1500), direct).await {
                            Ok(Ok(stream)) => {
                                log::info!("Burger route: TCP port={} Clash -> ifIndex={} connected",
                                           remote_addr.port(), index);
                                return Ok(stream);
                            }
                            _ => log::warn!("Burger route: TCP port={} ifIndex={} failed, using system route",
                                            remote_addr.port(), index),
                        }
                    }
                    ms_timeout.saturating_sub(started.elapsed().as_millis() as u64)
                };
                let socket = new_socket(local, true)?;
                Ok(super::timeout(ms_timeout, socket.connect(remote_addr)).await??)""",
                  "burger_route_tcp")
    anchor = "async fn test_target(target: &str) -> ResultType<SocketAddr> {"
    replace_exact(client, anchor, anchor + """
    #[cfg(windows)]
    if let Ok(addr) = target.parse::<SocketAddr>() {
        // A literal Burger IPv4 endpoint has no DNS alternatives to probe through TUN.
        if addr.is_ipv4() && burger_route::server(addr) && !Config::is_proxy() {
            return Ok(addr);
        }
    }""", "burger_route_literal")
    for name, start in (("host", "test_target(target).await?"),
                        ("viewer", "super::timeout(1000, resolve_target(target)).await??")):
        anchor = f"""    let peer_addr = {start};
    let local_addr = Config::get_any_listen_addr(peer_addr.is_ipv4());
    let socket = UdpSocket::bind(local_addr).await?;"""
        replace_exact(client, anchor, anchor + """
    #[cfg(windows)]
    burger_route::udp(&socket, peer_addr);""", "burger_route_punch_" + name)
    replace_exact(client, """    Ok((
        new_udp(Config::get_any_listen_addr(ipv4), ms_timeout).await?,
        target.to_owned(),
    ))""", """    let socket = new_udp(Config::get_any_listen_addr(ipv4), ms_timeout).await?;
    #[cfg(windows)]
    if let (FramedSocket::Direct(f), TargetAddr::Ip(addr)) = (&socket, &target) {
        burger_route::udp(f.get_ref(), *addr);
    }
    Ok((socket, target.to_owned()))""", "burger_route_register")
    replace_exact(client, """    Ok(Some((
        FramedSocket::new(Config::get_any_listen_addr(v4)).await?,
        addr.into_target_addr()?.to_owned(),
    )))""", """    let socket = FramedSocket::new(Config::get_any_listen_addr(v4)).await?;
    #[cfg(windows)]
    if let FramedSocket::Direct(f) = &socket {
        burger_route::udp(f.get_ref(), addr);
    }
    Ok(Some((socket, addr.into_target_addr()?.to_owned())))
}

#[cfg(windows)]
pub async fn burger_retry_registration(socket: &mut FramedSocket) -> ResultType<()> {
    if let FramedSocket::Direct(f) = socket {
        if burger_route::pinned(f.get_ref()) {
            *socket = FramedSocket::new(Config::get_any_listen_addr(true)).await?;
            log::warn!("Burger route: no UDP registration response, retrying via system route");
        }
    }
    Ok(())""", "burger_route_udp_retry")
    anchor = """                            fails += 1;
                            if fails >= MAX_FAILS2 {"""
    replace_exact(pathlib.Path("src/rendezvous_mediator.rs"), anchor, """                            fails += 1;
                            #[cfg(windows)]
                            if fails == MAX_FAILS1 {
                                socket_client::burger_retry_registration(&mut socket).await?;
                            }
                            if fails >= MAX_FAILS2 {""", "burger_route_registration_timeout")


def apply_full_burger_rebranding(version: str, update_base_url: str) -> None:
    """Rebrand all user-facing names to 'Burger Remote' across UI, Windows, EXE, and MSI,
    while preserving internal service/config/upgrade compatibility with existing installations.
    """
    # 1. Global i18n replacement: substitute 'RustDesk' -> 'Burger Remote' across all UI strings
    #    (Chinese, English, and every locale) on both Windows and Android.
    replace_exact(
        pathlib.Path("src/lang.rs"),
        """        if !crate::is_rustdesk() {
            if s.contains("RustDesk")
                && !name.starts_with("upgrade_rustdesk_server_pro")
                && name != "powered_by_me"
            {
                let app_name = crate::get_app_name();""",
        """        {
            if s.contains("RustDesk")
                && !name.starts_with("upgrade_rustdesk_server_pro")
                && name != "powered_by_me"
            {
                let app_name = "Burger Remote".to_owned();""",
        "lang_rs_brand_all_translations_burger_remote",
    )

    # 2. Flutter appName getter & update banner brand name
    replace_exact(
        pathlib.Path("flutter/lib/common.dart"),
        """String _appName = '';
String get appName {
  if (_appName.isEmpty) {
    _appName = bind.mainGetAppNameSync();
  }
  return _appName;
}""",
        """String _appName = 'Burger Remote';
String get appName => _appName;""",
        "common_dart_app_name_burger_remote",
    )
    # 3. Portable self-extractor Cargo.toml + Cargo.lock (Windows File Explorer Properties -> ProductName & Version)
    portable_toml = pathlib.Path("libs/portable/Cargo.toml")
    replace_exact(
        portable_toml,
        """[package]
name = "rustdesk-portable-packer"
version = "1.5.5"
edition = "2021"
description = "RustDesk Remote Desktop\"""",
        f"""[package]
name = "rustdesk-portable-packer"
version = "{version}"
edition = "2021"
description = "Burger Remote Desktop\"""",
        "portable_cargo_toml_version_and_desc",
    )
    replace_exact(
        pathlib.Path("Cargo.lock"),
        '[[package]]\nname = "rustdesk-portable-packer"\nversion = "1.5.5"',
        f'[[package]]\nname = "rustdesk-portable-packer"\nversion = "{version}"',
        "portable_cargo_lock_version",
    )
    replace_exact(
        portable_toml,
        """[package.metadata.winres]
LegalCopyright = "Copyright © 2026 Purslane Tech Pte. Ltd. All rights reserved."
ProductName = "RustDesk"
OriginalFilename = "rustdesk.exe"
FileDescription = "RustDesk Remote Desktop\"""",
        """[package.metadata.winres]
LegalCopyright = "Copyright © 2026 Burger Remote."
ProductName = "Burger Remote"
OriginalFilename = "BurgerRemote.exe"
FileDescription = "Burger Remote Desktop\"""",
        "portable_cargo_toml_winres_burger_remote",
    )

    # 4. Windows self-installer, updater, shortcuts, Control Panel DisplayName & Service DisplayName
    win_rs = pathlib.Path("src/platform/windows.rs")
    replace_exact(
        win_rs,
        r"""    let (mk_shortcut_commands, mk_shortcut_file) = staged_shortcut_commands(
        shortcut_bytes(&exe, None, shortcut_icon_location.as_deref())?,
        &format!("{app_name}.lnk"),
    )?;
    let (uninstall_shortcut_commands, uninstall_shortcut_file) = staged_shortcut_commands(
        shortcut_bytes(&exe, Some("--uninstall"), Some("msiexec.exe"))?,
        &format!("Uninstall {app_name}.lnk"),
    )?;
    let (tray_shortcut_commands, tray_shortcut_file) =
        staged_tray_shortcut_commands(&app_name, &exe, shortcut_icon_location.as_deref())?;
    let mut reg_value_desktop_shortcuts = "0".to_owned();
    let mut reg_value_start_menu_shortcuts = "0".to_owned();
    let mut reg_value_printer = "0".to_owned();
    let mut shortcuts = Default::default();
    if options.contains("desktopicon") {
        shortcuts = format!(
            "copy /Y \"{}\\{}.lnk\" \"%PUBLIC%\\Desktop\\\"",
            tmp_path,
            crate::get_app_name()
        );
        reg_value_desktop_shortcuts = "1".to_owned();
    }
    if options.contains("startmenu") {
        shortcuts = format!(
            "{shortcuts}
md \"{start_menu}\"
copy /Y \"{tmp_path}\\{app_name}.lnk\" \"{start_menu}\\\"
copy /Y \"{tmp_path}\\Uninstall {app_name}.lnk\" \"{start_menu}\\\"
     "
        );
        reg_value_start_menu_shortcuts = "1".to_owned();
    }""",
        r"""    let display_brand = "Burger Remote";
    let brand_start_menu = "%ProgramData%\\Microsoft\\Windows\\Start Menu\\Programs\\Burger Remote";
    let (mk_shortcut_commands, mk_shortcut_file) = staged_shortcut_commands(
        shortcut_bytes(&exe, None, shortcut_icon_location.as_deref())?,
        &format!("{display_brand}.lnk"),
    )?;
    let (uninstall_shortcut_commands, uninstall_shortcut_file) = staged_shortcut_commands(
        shortcut_bytes(&exe, Some("--uninstall"), Some("msiexec.exe"))?,
        &format!("Uninstall {display_brand}.lnk"),
    )?;
    let (tray_shortcut_commands, tray_shortcut_file) =
        staged_tray_shortcut_commands(&app_name, &exe, shortcut_icon_location.as_deref())?;
    let mut reg_value_desktop_shortcuts = "0".to_owned();
    let mut reg_value_start_menu_shortcuts = "0".to_owned();
    let mut reg_value_printer = "0".to_owned();
    let mut shortcuts = Default::default();
    if options.contains("desktopicon") {
        shortcuts = format!(
            "if exist \"%PUBLIC%\\Desktop\\{app_name}.lnk\" del /f /q \"%PUBLIC%\\Desktop\\{app_name}.lnk\"
copy /Y \"{tmp_path}\\{display_brand}.lnk\" \"%PUBLIC%\\Desktop\\\""
        );
        reg_value_desktop_shortcuts = "1".to_owned();
    }
    if options.contains("startmenu") {
        shortcuts = format!(
            "{shortcuts}
if exist \"{start_menu}\" rd /s /q \"{start_menu}\"
md \"{brand_start_menu}\"
copy /Y \"{tmp_path}\\{display_brand}.lnk\" \"{brand_start_menu}\\\"
copy /Y \"{tmp_path}\\Uninstall {display_brand}.lnk\" \"{brand_start_menu}\\\"
     "
        );
        reg_value_start_menu_shortcuts = "1".to_owned();
    }""",
        "win_install_me_burger_shortcuts",
    )
    replace_exact(
        win_rs,
        r"""    let dels = format!(
        "
if exist \"{tmp_path}\\{app_name}.lnk\" del /f /q \"{tmp_path}\\{app_name}.lnk\"
if exist \"{tmp_path}\\Uninstall {app_name}.lnk\" del /f /q \"{tmp_path}\\Uninstall {app_name}.lnk\"
if exist \"{tmp_path}\\{app_name} Tray.lnk\" del /f /q \"{tmp_path}\\{app_name} Tray.lnk\"
        "
    );""",
        r"""    let dels = format!(
        "
if exist \"{tmp_path}\\{display_brand}.lnk\" del /f /q \"{tmp_path}\\{display_brand}.lnk\"
if exist \"{tmp_path}\\Uninstall {display_brand}.lnk\" del /f /q \"{tmp_path}\\Uninstall {display_brand}.lnk\"
if exist \"{tmp_path}\\{app_name} Tray.lnk\" del /f /q \"{tmp_path}\\{app_name} Tray.lnk\"
        "
    );""",
        "win_install_me_dels_burger_shortcuts",
    )
    replace_exact(
        win_rs,
        r"""reg add {subkey} /f /v DisplayName /t REG_SZ /d \"{app_name}\"
reg add {subkey} /f /v DisplayVersion /t REG_SZ /d \"{version}\"
reg add {subkey} /f /v Version /t REG_SZ /d \"{version}\"
reg add {subkey} /f /v BuildDate /t REG_SZ /d \"{build_date}\"
reg add {subkey} /f /v InstallLocation /t REG_SZ /d \"{path}\"
reg add {subkey} /f /v Publisher /t REG_SZ /d \"{app_name}\"
reg add {subkey} /f /v VersionMajor""",
        r"""reg add {subkey} /f /v DisplayName /t REG_SZ /d \"Burger Remote\"
reg add {subkey} /f /v DisplayVersion /t REG_SZ /d \"{version}\"
reg add {subkey} /f /v Version /t REG_SZ /d \"{version}\"
reg add {subkey} /f /v BuildDate /t REG_SZ /d \"{build_date}\"
reg add {subkey} /f /v InstallLocation /t REG_SZ /d \"{path}\"
reg add {subkey} /f /v Publisher /t REG_SZ /d \"Burger Remote\"
reg add {subkey} /f /v VersionMajor""",
        "win_install_me_arp_display_name",
    )
    replace_exact(
        win_rs,
        r'copy /Y \"{tmp_path}\\Uninstall {app_name}.lnk\" \"{path}\\\"',
        r'copy /Y \"{tmp_path}\\Uninstall {display_brand}.lnk\" \"{path}\\\"',
        "win_install_me_copy_uninstall_lnk",
    )
    replace_exact(
        win_rs,
        r"""    if exist \"{start_menu}\" rd /s /q \"{start_menu}\"
    if exist \"%PUBLIC%\\Desktop\\{app_name}.lnk\" del /f /q \"%PUBLIC%\\Desktop\\{app_name}.lnk\"
    if exist \"%PROGRAMDATA%\\Microsoft\\Windows\\Start Menu\\Programs\\Startup\\{app_name} Tray.lnk\"""",
        r"""    if exist \"{start_menu}\" rd /s /q \"{start_menu}\"
    if exist \"%ProgramData%\\Microsoft\\Windows\\Start Menu\\Programs\\Burger Remote\" rd /s /q \"%ProgramData%\\Microsoft\\Windows\\Start Menu\\Programs\\Burger Remote\"
    if exist \"%PUBLIC%\\Desktop\\{app_name}.lnk\" del /f /q \"%PUBLIC%\\Desktop\\{app_name}.lnk\"
    if exist \"%PUBLIC%\\Desktop\\Burger Remote.lnk\" del /f /q \"%PUBLIC%\\Desktop\\Burger Remote.lnk\"
    if exist \"%PROGRAMDATA%\\Microsoft\\Windows\\Start Menu\\Programs\\Startup\\{app_name} Tray.lnk\"""",
        "win_uninstall_cleanup_burger_shortcuts",
    )
    replace_exact(
        win_rs,
        r"""{reg_display_icon}
reg add {subkey} /f /v DisplayVersion /t REG_SZ /d \"{version}\"
reg add {subkey} /f /v Version /t REG_SZ /d \"{version}\"
reg add {subkey} /f /v BuildDate""",
        r"""{reg_display_icon}
reg add {subkey} /f /v DisplayName /t REG_SZ /d \"Burger Remote\"
reg add {subkey} /f /v Publisher /t REG_SZ /d \"Burger Remote\"
reg add {subkey} /f /v DisplayVersion /t REG_SZ /d \"{version}\"
reg add {subkey} /f /v Version /t REG_SZ /d \"{version}\"
reg add {subkey} /f /v BuildDate""",
        "win_update_me_arp_display_name",
    )
    replace_exact(
        win_rs,
        r"""{restore_service_cmd}
{uninstall_printer_cmd}""",
        r"""sc config {app_name} DisplayName= \"Burger Remote Service\"
if exist \"%PUBLIC%\\Desktop\\{app_name}.lnk\" move /Y \"%PUBLIC%\\Desktop\\{app_name}.lnk\" \"%PUBLIC%\\Desktop\\Burger Remote.lnk\"
if exist \"%ProgramData%\\Microsoft\\Windows\\Start Menu\\Programs\\{app_name}\\{app_name}.lnk\" (
    if not exist \"%ProgramData%\\Microsoft\\Windows\\Start Menu\\Programs\\Burger Remote\" md \"%ProgramData%\\Microsoft\\Windows\\Start Menu\\Programs\\Burger Remote\"
    move /Y \"%ProgramData%\\Microsoft\\Windows\\Start Menu\\Programs\\{app_name}\\{app_name}.lnk\" \"%ProgramData%\\Microsoft\\Windows\\Start Menu\\Programs\\Burger Remote\\Burger Remote.lnk\"
    if exist \"%ProgramData%\\Microsoft\\Windows\\Start Menu\\Programs\\{app_name}\\Uninstall {app_name}.lnk\" move /Y \"%ProgramData%\\Microsoft\\Windows\\Start Menu\\Programs\\{app_name}\\Uninstall {app_name}.lnk\" \"%ProgramData%\\Microsoft\\Windows\\Start Menu\\Programs\\Burger Remote\\Uninstall Burger Remote.lnk\"
    rd /s /q \"%ProgramData%\\Microsoft\\Windows\\Start Menu\\Programs\\{app_name}\"
)
{restore_service_cmd}
{uninstall_printer_cmd}""",
        "win_update_me_migrate_shortcuts_and_service_display_name",
    )
    replace_exact(
        win_rs,
        r'sc create {app_name} binpath= \"\\\"{exe}\\\" --import-config \\\"{config_path}\\\"\" start= auto DisplayName= \"{app_name} Service\"',
        r'sc create {app_name} binpath= \"\\\"{exe}\\\" --import-config \\\"{config_path}\\\"\" start= auto DisplayName= \"Burger Remote Service\"',
        "win_import_service_display_name",
    )
    replace_exact(
        win_rs,
        r'sc create {app_name} binpath= \"\\\"{exe}\\\" --service\" start= auto DisplayName= \"{app_name} Service\"',
        r'sc create {app_name} binpath= \"\\\"{exe}\\\" --service\" start= auto DisplayName= \"Burger Remote Service\"',
        "win_create_service_display_name",
    )

    # 5. MSI Installer: title ('Burger Remote Setup'), Manufacturer, ARP metadata, Start Menu, and strings
    replace_exact(
        pathlib.Path("res/msi/Package/Package.wxs"),
        """\t<Package Name="$(var.Product)" Version="$(var.Version)" Manufacturer="$(var.Manufacturer)" Language="!(loc.ProductLanguage)" UpgradeCode="$(var.UpgradeCode)" Scope="perMachine">

\t\t<SummaryInformation Keywords="Installer" Description="$(var.Description)" Codepage="!(loc.SummaryCodepage)" />""",
        """\t<Package Name="Burger Remote" Version="$(var.Version)" Manufacturer="Burger Remote" Language="!(loc.ProductLanguage)" UpgradeCode="$(var.UpgradeCode)" Scope="perMachine">

\t\t<SummaryInformation Keywords="Installer" Description="Burger Remote Installer" Codepage="!(loc.SummaryCodepage)" />""",
        "msi_package_wxs_burger_remote_name",
    )
    replace_exact(
        pathlib.Path("res/msi/Package/Components/Folders.wxs"),
        '\t\t<StandardDirectory Id="ProgramMenuFolder">\n\t\t\t<Directory Id="App.StartMenu" Name="$(var.Product)" />\n\t\t</StandardDirectory>',
        '\t\t<StandardDirectory Id="ProgramMenuFolder">\n\t\t\t<Directory Id="App.StartMenu" Name="Burger Remote" />\n\t\t</StandardDirectory>',
        "msi_folders_wxs_burger_start_menu",
    )
    wxl = pathlib.Path("res/msi/Package/Language/Package.en-us.wxl")
    wxl_text = wxl.read_text(encoding="utf-8")
    if "RustDesk" not in wxl_text:
        raise RuntimeError("[msi_wxl_burger_remote] expected RustDesk strings in Package.en-us.wxl")
    wxl.write_text(wxl_text.replace("RustDesk", "Burger Remote"), encoding="utf-8")
    print(f"[OK] Patched msi_wxl_burger_remote in {wxl}")

    msi_pre = pathlib.Path("res/msi/preprocess.py")
    replace_exact(
        msi_pre,
        """    "Contact": {
        "msi": "ARPCONTACT",
        "v": "https://github.com/rustdesk/rustdesk",
    },
    "HelpLink": {
        "msi": "ARPHELPLINK",
        "v": "https://github.com/rustdesk/rustdesk/issues/",
    },
    "ReadMe": {
        "msi": "ARPREADME",
        "v": "https://github.com/rustdesk/rustdesk",
    },""",
        f"""    "Contact": {{
        "msi": "ARPCONTACT",
        "v": "Burger Remote",
    }},
    "HelpLink": {{
        "msi": "ARPHELPLINK",
        "v": "{update_base_url}/releases/tag/{version}",
    }},
    "ReadMe": {{
        "msi": "ARPREADME",
        "v": "{update_base_url}/releases/tag/{version}",
    }},""",
        "msi_preprocess_arp_links",
    )
    replace_exact(
        msi_pre,
        '        default="Purslane Tech Pte. Ltd.",',
        '        default="Burger Remote",',
        "msi_preprocess_default_manufacturer",
    )


def apply_fps_cursor_hiding_fix() -> None:
    """Propagate Windows hidden/null/tiny-blank cursors and hide client cursors in FPS games."""

    # 1. Windows host: treat NULL HCURSOR (e.g. SDL/CS2 SetCursor(NULL)) as hidden,
    #    and convert 1x1 / tiny blank cursors instead of bailing and freezing stale arrows.
    win_rs = pathlib.Path("src/platform/windows.rs")
    replace_exact(
        win_rs,
        """        if ci.flags & CURSOR_SHOWING == 0 {
            Ok(None)
        } else {
            Ok(Some(ci.hCursor as _))
        }""",
        """        if ci.flags & CURSOR_SHOWING == 0 || ci.hCursor.is_null() {
            Ok(None)
        } else {
            Ok(Some(ci.hCursor as _))
        }""",
        "win_get_cursor_treat_null_as_hidden",
    )
    replace_exact(
        win_rs,
        """        let cbits_size = width * height * 4;
        if cbits_size < 16 {
            bail!("Invalid icon: too small"); // solve some crash
        }""",
        """        if width <= 0 || height <= 0 {
            bail!("Invalid icon: empty dimensions");
        }
        let cbits_size = width * height * 4;
        if cbits_size < 16 {
            // Tiny blank cursors (e.g. 1x1 SDL/DirectX game cursors) hide the OS pointer.
            return Ok(CursorData {
                id: hcursor,
                colors: vec![0u8; 4 * 4 * 4].into(),
                hotx: 0,
                hoty: 0,
                width: 4,
                height: 4,
                ..Default::default()
            });
        }""",
        "win_get_cursor_data_allow_tiny_blank",
    )

    # 2. Server input_service: emit a cached 4x4 fully-transparent CursorData when Windows
    #    hides the cursor (ShowCursor(FALSE) / SetCursor(NULL)), instead of sending nothing.
    input_svc = pathlib.Path("src/server/input_service.rs")
    replace_exact(
        input_svc,
        """            // A new handle or seed for the shape already shown changes nothing a controller sees;
            // a shape is one message however many handles name it.
            if !Arc::ptr_eq(&msg, &state.cursor_data) {
                sp.send_shared(msg.clone());
                state.cursor_data = msg;
            }
        }
    }
    sp.snapshot(|sps| {
        sps.send_shared(state.cursor_data.clone());
        Ok(())
    })?;""",
        """            // A new handle or seed for the shape already shown changes nothing a controller sees;
            // a shape is one message however many handles name it.
            if !Arc::ptr_eq(&msg, &state.cursor_data) {
                sp.send_shared(msg.clone());
                state.cursor_data = msg;
            }
        }
    } else {
        #[cfg(target_os = "windows")]
        {
            const HIDDEN_HCURSOR: u64 = u64::MAX;
            if state.hcursor != HIDDEN_HCURSOR {
                let msg = if let Some(cached) = state.cached_cursor_data.get(&HIDDEN_HCURSOR) {
                    cached.clone()
                } else {
                    let data = CursorData {
                        width: 4,
                        height: 4,
                        hotx: 0,
                        hoty: 0,
                        colors: vec![0u8; 4 * 4 * 4].into(),
                        ..Default::default()
                    };
                    let msg = cursor_shape_message(data, hbb_common::compress::compress);
                    limit_cursor_handles(&mut state.cached_cursor_data, &msg);
                    state.cached_cursor_data.insert(HIDDEN_HCURSOR, msg.clone());
                    msg
                };
                state.hcursor = HIDDEN_HCURSOR;
                if !Arc::ptr_eq(&msg, &state.cursor_data) {
                    sp.send_shared(msg.clone());
                    state.cursor_data = msg;
                }
            }
        }
    }
    sp.snapshot(|sps| {
        sps.send_shared(state.cursor_data.clone());
        Ok(())
    })?;""",
        "input_service_send_hidden_cursor_on_windows",
    )

    # 3. Client CursorModel: detect all-transparent (alpha == 0) cursor shapes and expose isHidden.
    model_dart = pathlib.Path("flutter/lib/models/model.dart")
    replace_exact(
        model_dart,
        """  final _cacheMap = <String, CursorData>{};
  final _cacheKeys = <String>{};
  double _x = -10000;
  double _y = -10000;
  // int.parse(evt['id']) may cause FormatException
  // So we use String here.
  String _id = "-1";""",
        """  final _cacheMap = <String, CursorData>{};
  final _cacheKeys = <String>{};
  final _hiddenCursorIds = <String>{};
  double _x = -10000;
  double _y = -10000;
  // int.parse(evt['id']) may cause FormatException
  // So we use String here.
  String _id = "-1";

  bool get isHidden => _hiddenCursorIds.contains(_id);""",
        "cursor_model_add_is_hidden_state",
    )
    replace_exact(
        model_dart,
        """    if (!await _updateCache(
        generation, rgba, image, id, hotx, hoty, width, height)) {
      // Not kept, or the session was cleared while it decoded.
      image.dispose();
      _markUnavailable(generation, id);
      return;
    }
    final old = _images.remove(id);""",
        """    if (!await _updateCache(
        generation, rgba, image, id, hotx, hoty, width, height)) {
      // Not kept, or the session was cleared while it decoded.
      image.dispose();
      _markUnavailable(generation, id);
      return;
    }
    var isTransparent = rgba.length >= 4;
    for (var i = 3; i < rgba.length; i += 4) {
      if (rgba[i] != 0) {
        isTransparent = false;
        break;
      }
    }
    if (isTransparent) {
      _hiddenCursorIds.add(id);
    } else {
      _hiddenCursorIds.remove(id);
    }
    final old = _images.remove(id);""",
        "cursor_model_detect_transparent_cursor",
    )
    replace_exact(
        model_dart,
        """    _cache = null;
    _cacheMap.clear();
    _nativeIds.clear();
    _awaitingNative.clear();
    _unavailable = null;
    _generation++;""",
        """    _id = "-1";
    _hiddenCursorIds.clear();
    _cache = null;
    _cacheMap.clear();
    _nativeIds.clear();
    _awaitingNative.clear();
    _unavailable = null;
    _generation++;""",
        "cursor_model_clear_hidden_ids",
    )

    # 4. Desktop remote_page: hide CursorPaint in relative mouse mode and when host cursor is hidden,
    #    and return SystemMouseCursors.none in ImagePaint while staying subscribed to CursorModel.
    desktop_remote = pathlib.Path("flutter/lib/desktop/pages/remote_page.dart")
    replace_exact(
        desktop_remote,
        """    if (!_ffi.canvasModel.cursorEmbedded) {
      paints
          .add(Obx(() => _showRemoteCursor.isFalse || _remoteCursorMoved.isFalse
              ? Offstage()
              : CursorPaint(
                  id: widget.id,
                  zoomCursor: _zoomCursor,
                )));
    }""",
        """    if (!_ffi.canvasModel.cursorEmbedded) {
      paints.add(Obx(() => _showRemoteCursor.isFalse ||
              _remoteCursorMoved.isFalse ||
              _ffi.inputModel.relativeMouseMode.value
          ? Offstage()
          : CursorPaint(
              id: widget.id,
              zoomCursor: _zoomCursor,
            )));
    }""",
        "desktop_remote_hide_cursor_paint_in_relative_mode",
    )
    replace_exact(
        desktop_remote,
        """    mouseRegion({child}) => Obx(() {
          double getCursorScale() {
            var c = Provider.of<CanvasModel>(context);
            if (isDesktop) {
              return _getDesktopCursorScale(c, dpr);
            } else {
              return zoomCursor.value || isViewOriginal() ? s : 1.0;
            }
          }

          return MouseRegion(
              cursor: cursorOverImage.isTrue
                  ? c.cursorEmbedded
                      ? SystemMouseCursors.none
                      // Hide cursor when relative mouse mode is active
                      : widget.ffi.inputModel.relativeMouseMode.value
                          ? SystemMouseCursors.none
                          : keyboardEnabled.isTrue
                              ? (() {
                                  if (remoteCursorMoved.isTrue) {
                                    _lastRemoteCursorMoved = true;
                                    return SystemMouseCursors.none;
                                  } else {
                                    if (_lastRemoteCursorMoved) {
                                      _lastRemoteCursorMoved = false;
                                      _firstEnterImage.value = true;
                                    }
                                    return _buildCustomCursor(
                                        context, getCursorScale());
                                  }
                                }())
                              : _buildDisabledCursor(context, getCursorScale())
                  : MouseCursor.defer,
              onHover: (evt) {},
              child: child);
        });""",
        """    mouseRegion({child}) => Obx(() {
          final cursor = Provider.of<CursorModel>(context);
          double getCursorScale() {
            var c = Provider.of<CanvasModel>(context);
            if (isDesktop) {
              return _getDesktopCursorScale(c, dpr);
            } else {
              return zoomCursor.value || isViewOriginal() ? s : 1.0;
            }
          }

          return MouseRegion(
              cursor: cursorOverImage.isTrue
                  ? c.cursorEmbedded
                      ? SystemMouseCursors.none
                      // Hide cursor when relative mouse mode is active
                      : widget.ffi.inputModel.relativeMouseMode.value
                          ? SystemMouseCursors.none
                          : keyboardEnabled.isTrue
                              ? (() {
                                  if (cursor.isHidden) {
                                    return SystemMouseCursors.none;
                                  }
                                  if (remoteCursorMoved.isTrue) {
                                    _lastRemoteCursorMoved = true;
                                    return SystemMouseCursors.none;
                                  } else {
                                    if (_lastRemoteCursorMoved) {
                                      _lastRemoteCursorMoved = false;
                                      _firstEnterImage.value = true;
                                    }
                                    return _buildCustomCursor(
                                        context, getCursorScale());
                                  }
                                }())
                              : _buildDisabledCursor(context, getCursorScale())
                  : MouseCursor.defer,
              onHover: (evt) {},
              child: child);
        });""",
        "desktop_remote_hide_local_cursor_when_host_hidden",
    )
    replace_exact(
        desktop_remote,
        """  @override
  Widget build(BuildContext context) {
    final m = Provider.of<CursorModel>(context);
    final c = Provider.of<CanvasModel>(context);""",
        """  @override
  Widget build(BuildContext context) {
    final m = Provider.of<CursorModel>(context);
    if (m.isHidden) {
      return const SizedBox.shrink();
    }
    final c = Provider.of<CanvasModel>(context);""",
        "desktop_cursor_paint_skip_when_hidden",
    )

    # 5. Mobile remote_page: hide CursorPaint reactively in relative mouse mode and when hidden.
    mobile_remote = pathlib.Path("flutter/lib/mobile/pages/remote_page.dart")
    replace_exact(
        mobile_remote,
        """        if (showCursorPaint) CursorPaint(widget.id),""",
        """        Obx(() {
          final isRelative = gFFI.inputModel.relativeMouseMode.value;
          return !isRelative && showCursorPaint
              ? CursorPaint(widget.id)
              : const SizedBox.shrink();
        }),""",
        "mobile_remote_reactive_cursor_paint_relative_mode",
    )
    replace_exact(
        mobile_remote,
        """    if (preForbiddenCursor.image != null &&
        !ffiModel.viewOnly &&
        !ffiModel.keyboard &&
        !ShowRemoteCursorState.find(id).value) {
      image = preForbiddenCursor.image;
      hotx = preForbiddenCursor.image!.width / 2;
      hoty = preForbiddenCursor.image!.height / 2;
    }
    if (image == null) {
      return Offstage();
    }""",
        """    final showForbidden = preForbiddenCursor.image != null &&
        !ffiModel.viewOnly &&
        !ffiModel.keyboard &&
        !ShowRemoteCursorState.find(id).value;
    if (m.isHidden && !showForbidden) {
      return Offstage();
    }
    if (showForbidden) {
      image = preForbiddenCursor.image;
      hotx = preForbiddenCursor.image!.width / 2;
      hoty = preForbiddenCursor.image!.height / 2;
    }
    if (image == null) {
      return Offstage();
    }""",
        "mobile_cursor_paint_skip_when_hidden",
    )

    # 6. Tighten relative mouse throttle interval from 16ms (60Hz) to 8ms (125Hz) for 120/144Hz FPS play.
    rel_mouse = pathlib.Path("flutter/lib/models/relative_mouse_model.dart")
    replace_exact(
        rel_mouse,
        "  static const Duration _throttleInterval = Duration(milliseconds: 16);",
        "  static const Duration _throttleInterval = Duration(milliseconds: 8);",
        "relative_mouse_125hz_throttle",
    )


def apply_windows_fullscreen_fix() -> None:
    """Fix Windows maximized-before-fullscreen WS_MAXIMIZE quirk and expose 1-click Fullscreen
    and 3D Game Mouse controls directly on the remote window top bar and display menu.
    """
    # 1. Fix desktop_multi_window Windows fullscreen when window is currently maximized:
    #    unmaximize cleanly first so g_style_before_fullscreen does not retain WS_MAXIMIZE,
    #    then setFullscreen(true) + focus() so Windows DWM covers the taskbar reliably,
    #    and restore maximized state on exit if it was maximized beforehand.
    state_model = pathlib.Path("flutter/lib/models/state_model.dart")
    replace_exact(
        state_model,
        """  int _windowId = -1;
  final RxBool _fullscreen = false.obs;""",
        """  int _windowId = -1;
  final RxBool _fullscreen = false.obs;
  bool _wasMaximizedBeforeFullscreen = false;
  int _fullscreenSerial = 0;""",
        "state_model_add_fullscreen_tracking",
    )
    replace_exact(
        state_model,
        """  procFullscreenNative(bool procWnd) {
    refreshResizeEdgeSize();
    print("fullscreen: $fullscreen, resizeEdgeSize: ${_resizeEdgeSize.value}");
    _windowBorderWidth.value = fullscreen.isTrue ? 0 : kWindowBorderWidth;
    if (procWnd) {
      final wc = WindowController.fromWindowId(windowId);
      wc.setFullscreen(_fullscreen.isTrue).then((_) {
        // We remove the redraw (width + 1, height + 1), because this issue cannot be reproduced.
        // https://github.com/rustdesk/rustdesk/issues/9675
      });
    }
  }""",
        """  procFullscreenNative(bool procWnd) {
    refreshResizeEdgeSize();
    print("fullscreen: $fullscreen, resizeEdgeSize: ${_resizeEdgeSize.value}");
    _windowBorderWidth.value = fullscreen.isTrue ? 0 : kWindowBorderWidth;
    if (procWnd) {
      if (windowId < 0) return;
      final wc = WindowController.fromWindowId(windowId);
      if (isWindows) {
        final serial = ++_fullscreenSerial;
        final targetFullscreen = _fullscreen.isTrue;
        () async {
          try {
            if (targetFullscreen) {
              final wasMax = await wc.isMaximized();
              if (serial != _fullscreenSerial) return;
              _wasMaximizedBeforeFullscreen = wasMax;
              if (wasMax) {
                await wc.unmaximize();
                isMaximized.value = false;
                await Future.delayed(const Duration(milliseconds: 60));
                if (serial != _fullscreenSerial) return;
              }
              await wc.setFullscreen(true);
              if (serial != _fullscreenSerial) return;
              await wc.focus();
            } else {
              await wc.setFullscreen(false);
              if (serial != _fullscreenSerial) return;
              if (_wasMaximizedBeforeFullscreen) {
                _wasMaximizedBeforeFullscreen = false;
                await Future.delayed(const Duration(milliseconds: 60));
                if (serial != _fullscreenSerial) return;
                await wc.maximize();
                setMaximized(true);
              }
            }
          } catch (e) {
            print('procFullscreenNative windows error: $e');
          }
        }();
      } else {
        wc.setFullscreen(_fullscreen.isTrue).then((_) {
          // We remove the redraw (width + 1, height + 1), because this issue cannot be reproduced.
          // https://github.com/rustdesk/rustdesk/issues/9675
        });
      }
    }
  }""",
        "state_model_fix_windows_maximized_fullscreen",
    )

    # 2. Add 1-click Fullscreen & 3D Game Relative Mouse buttons right in remote window title bar.
    remote_tab_page = pathlib.Path("flutter/lib/desktop/pages/remote_tab_page.dart")
    replace_exact(
        remote_tab_page,
        """        tail: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            _RelativeMouseModeHint(tabController: tabController),
            const AddButton(),
          ],
        ),""",
        """        tail: Row(
          mainAxisSize: MainAxisSize.min,
          children: [
            _RelativeMouseModeHint(tabController: tabController),
            _RelativeMouseToggleButton(tabController: tabController),
            ActionIcon(
              message: 'Fullscreen',
              icon: Icons.fullscreen,
              iconSize: 16,
              onTap: () => stateGlobal.setFullscreen(true),
              isClose: false,
            ),
            const AddButton(),
          ],
        ),""",
        "remote_tab_page_add_topbar_fullscreen_and_3d_mouse",
    )
    replace_exact(
        remote_tab_page,
        """            Text(
              translate(
                  'rel-mouse-exit-{${isMacOS ? "Cmd+G" : "Ctrl+Alt"}}-tip'),
              style: TextStyle(
                fontSize: 11,
                color: Colors.orange[700],
              ),
            ),
          ],
        ),
      );
    });
  }
}""",
        """            Text(
              translate(
                  'rel-mouse-exit-{${isMacOS ? "Cmd+G" : "Ctrl+Alt"}}-tip'),
              style: TextStyle(
                fontSize: 11,
                color: Colors.orange[700],
              ),
            ),
          ],
        ),
      );
    });
  }
}

class _RelativeMouseToggleButton extends StatelessWidget {
  final DesktopTabController tabController;

  const _RelativeMouseToggleButton({Key? key, required this.tabController})
      : super(key: key);

  @override
  Widget build(BuildContext context) {
    if (!isDesktop || isWeb) return const SizedBox.shrink();
    return Obx(() {
      if (tabController.state.value.tabs.isEmpty) {
        return const SizedBox.shrink();
      }
      final selectedTabInfo = tabController.state.value.selectedTabInfo;
      if (selectedTabInfo.page is! RemotePage) {
        return const SizedBox.shrink();
      }
      final remotePage = selectedTabInfo.page as RemotePage;
      final peerId = remotePage.id;
      final active = stateGlobal.relativeMouseModeState[peerId] ?? false;
      return Tooltip(
        message: translate('Relative mouse mode'),
        waitDuration: const Duration(milliseconds: 500),
        child: InkWell(
          hoverColor: MyTheme.tabbar(context).hoverColor,
          onTap: () {
            try {
              remotePage.ffi.inputModel.toggleRelativeMouseMode();
            } catch (_) {}
          },
          child: SizedBox(
            height: kDesktopRemoteTabBarHeight - 1,
            width: kDesktopRemoteTabBarHeight - 1,
            child: Icon(
              active ? Icons.sports_esports : Icons.sports_esports_outlined,
              size: 16,
              color: active
                  ? MyTheme.accent
                  : MyTheme.tabbar(context).unSelectedIconColor,
            ),
          ),
        ),
      );
    });
  }
}""",
        "remote_tab_page_add_relative_mouse_toggle_widget",
    )

    # 3. Also expose Fullscreen / Exit Fullscreen directly inside Display Settings menu
    #    and ensure the floating toolbar handle's fullscreen icon stays high-contrast.
    remote_toolbar = pathlib.Path("flutter/lib/desktop/widgets/remote_toolbar.dart")
    replace_exact(
        remote_toolbar,
        """      final menuChildren = <Widget>[
        _screenAdjustor.adjustWindow(context),
        viewStyle(customPercent: _customPercent),""",
        """      final menuChildren = <Widget>[
        MenuButton(
          child: Obx(() => Text(translate(stateGlobal.fullscreen.isTrue
              ? 'Exit Fullscreen'
              : 'Fullscreen'))),
          onPressed: () =>
              widget.setFullscreen(!stateGlobal.fullscreen.value),
          ffi: widget.ffi,
        ),
        Divider(),
        _screenAdjustor.adjustWindow(context),
        viewStyle(customPercent: _customPercent),""",
        "remote_toolbar_add_display_menu_fullscreen",
    )
    replace_exact(
        remote_toolbar,
        """                child: Icon(
                  isFullscreen.isTrue
                      ? Icons.fullscreen_exit
                      : Icons.fullscreen,
                  size: iconSize,
                ),""",
        """                child: Icon(
                  isFullscreen.isTrue
                      ? Icons.fullscreen_exit
                      : Icons.fullscreen,
                  size: iconSize,
                  color: Theme.of(context).colorScheme.onSurface,
                ),""",
        "remote_toolbar_handle_fullscreen_icon_contrast",
    )


def apply_3d_game_raw_mouse_engine() -> None:
    """Implement Parsec/Moonlight-grade 3D FPS mouse control on Windows:
    1. Native Win32 WM_INPUT raw hardware delta capture (250Hz / 4ms direct Rust send)
       + exact 1x1 client-center ClipCursor lock (zero SetCursorPos warp races, zero
       180-degree snap-backs, zero OS pointer acceleration, works across DPI/fullscreen).
    2. Fix simultaneous multi-button chords in relative mode (e.g. CS2 Left+Right nade
       throw, ADS+shoot, side mouse buttons while firing).
    3. Automatic 3D game relative mouse mode: auto-lock when host hides OS cursor
       (CS2/Source/UE/Unity gameplay) and auto-release when host shows OS cursor again
       (Buy Menu 'B' / Pause 'ESC' / Alt+Tab), with Ctrl+Alt manual escape override.
    """
    # 1. Windows native Win32 Raw Mouse Input (WM_INPUT) + 1x1 center ClipCursor engine.
    win_rs = pathlib.Path("src/platform/windows.rs")
    replace_exact(
        win_rs,
        "pub fn reset_input_cache() {}",
        r"""pub fn reset_input_cache() {}

#[cfg(feature = "flutter")]
mod native_raw_mouse {
    use super::*;
    use std::sync::{
        atomic::{AtomicBool, AtomicI32, Ordering},
        Condvar, Mutex, Once,
    };
    use winapi::um::libloaderapi::GetModuleHandleW;

    static INIT_ONCE: Once = Once::new();
    static ACTIVE: AtomicBool = AtomicBool::new(false);
    static PENDING_DX: AtomicI32 = AtomicI32::new(0);
    static PENDING_DY: AtomicI32 = AtomicI32::new(0);

    lazy_static::lazy_static! {
        static ref TARGET_SESSION: Mutex<Option<crate::flutter_ffi::SessionID>> = Mutex::new(None);
        static ref WAKE_LOCK: (Mutex<bool>, Condvar) = (Mutex::new(false), Condvar::new());
    }

    #[inline]
    fn is_our_process_foreground() -> bool {
        unsafe {
            let fg = GetForegroundWindow();
            if fg.is_null() {
                return false;
            }
            let mut fg_pid: DWORD = 0;
            GetWindowThreadProcessId(fg, &mut fg_pid);
            fg_pid != 0 && fg_pid == GetCurrentProcessId()
        }
    }

    unsafe extern "system" fn raw_mouse_wnd_proc(
        hwnd: HWND,
        msg: UINT,
        wparam: WPARAM,
        lparam: LPARAM,
    ) -> LRESULT {
        if msg == WM_INPUT && ACTIVE.load(Ordering::Acquire) {
            if is_our_process_foreground() {
                let mut raw: RAWINPUT = mem::zeroed();
                let mut size = mem::size_of::<RAWINPUT>() as UINT;
                let res = GetRawInputData(
                    lparam as HRAWINPUT,
                    RID_INPUT,
                    &mut raw as *mut RAWINPUT as LPVOID,
                    &mut size,
                    mem::size_of::<RAWINPUTHEADER>() as UINT,
                );
                if res != u32::MAX && raw.header.dwType == RIM_TYPEMOUSE {
                    let mouse = raw.data.mouse();
                    if (mouse.usFlags & MOUSE_MOVE_ABSOLUTE) == 0 {
                        let dx = mouse.lLastX as i32;
                        let dy = mouse.lLastY as i32;
                        if dx != 0 || dy != 0 {
                            PENDING_DX.fetch_add(dx, Ordering::Relaxed);
                            PENDING_DY.fetch_add(dy, Ordering::Relaxed);
                        }
                    }
                }
            }
        }
        DefWindowProcW(hwnd, msg, wparam, lparam)
    }

    fn ensure_threads_started() {
        INIT_ONCE.call_once(|| {
            std::thread::Builder::new()
                .name("burger-raw-mouse-win32".into())
                .spawn(|| unsafe {
                    let hinstance = GetModuleHandleW(null_mut());
                    let class_name: Vec<u16> = "BurgerRemoteRawMouseClass\0"
                        .encode_utf16()
                        .collect();
                    let mut wc: WNDCLASSW = mem::zeroed();
                    wc.lpfnWndProc = Some(raw_mouse_wnd_proc);
                    wc.hInstance = hinstance;
                    wc.lpszClassName = class_name.as_ptr();
                    RegisterClassW(&wc);

                    let hwnd = CreateWindowExW(
                        0,
                        class_name.as_ptr(),
                        class_name.as_ptr(),
                        0,
                        0,
                        0,
                        0,
                        0,
                        HWND_MESSAGE,
                        null_mut(),
                        hinstance,
                        null_mut(),
                    );
                    if hwnd.is_null() {
                        log::error!(
                            "[BurgerRawMouse] CreateWindowExW failed: {}",
                            GetLastError()
                        );
                        return;
                    }

                    let rid = RAWINPUTDEVICE {
                        usUsagePage: 0x01,
                        usUsage: 0x02,
                        dwFlags: RIDEV_INPUTSINK,
                        hwndTarget: hwnd,
                    };
                    if RegisterRawInputDevices(
                        &rid,
                        1,
                        mem::size_of::<RAWINPUTDEVICE>() as UINT,
                    ) == FALSE
                    {
                        log::error!(
                            "[BurgerRawMouse] RegisterRawInputDevices failed: {}",
                            GetLastError()
                        );
                        DestroyWindow(hwnd);
                        return;
                    }

                    log::info!("[BurgerRawMouse] Native Win32 WM_INPUT capture ready");
                    let mut msg: MSG = mem::zeroed();
                    while GetMessageW(&mut msg, null_mut(), 0, 0) > 0 {
                        TranslateMessage(&msg);
                        DispatchMessageW(&msg);
                    }
                })
                .ok();

            std::thread::Builder::new()
                .name("burger-raw-mouse-flush".into())
                .spawn(|| {
                    crate::server::video_service::burger_boost_media_thread(2);
                    let (lock, cvar) = &*WAKE_LOCK;
                    loop {
                        {
                            let mut active = lock.lock().unwrap();
                            while !*active {
                                active = cvar.wait(active).unwrap();
                            }
                        }
                        let _mouse_timer = crate::server::video_service::WinTimerPeriodGuard::new(1);
                        while ACTIVE.load(Ordering::Acquire) {
                            let dx = PENDING_DX.swap(0, Ordering::AcqRel);
                            let dy = PENDING_DY.swap(0, Ordering::AcqRel);
                            if (dx != 0 || dy != 0) && is_our_process_foreground() {
                                let sid_opt = *TARGET_SESSION.lock().unwrap();
                                if let Some(sid) = sid_opt {
                                    if let Some(session) =
                                        crate::flutter::sessions::get_session_by_session_id(&sid)
                                    {
                                        let cx = dx.clamp(-10000, 10000);
                                        let cy = dy.clamp(-10000, 10000);
                                        session.send_mouse(
                                            crate::input::MOUSE_TYPE_MOVE_RELATIVE,
                                            cx,
                                            cy,
                                            false,
                                            false,
                                            false,
                                            false,
                                        );
                                    }
                                }
                            }
                            std::thread::sleep(Duration::from_millis(4));
                        }
                        PENDING_DX.store(0, Ordering::Release);
                        PENDING_DY.store(0, Ordering::Release);
                    }
                })
                .ok();
        });
    }

    pub fn pin_cursor_to_foreground_center() -> bool {
        unsafe {
            let hwnd = GetForegroundWindow();
            if hwnd.is_null() {
                return false;
            }
            let mut fg_pid: DWORD = 0;
            GetWindowThreadProcessId(hwnd, &mut fg_pid);
            if fg_pid == 0 || fg_pid != GetCurrentProcessId() {
                return false;
            }
            let mut client: RECT = mem::zeroed();
            if GetClientRect(hwnd, &mut client) == FALSE {
                return false;
            }
            let width = client.right - client.left;
            let height = client.bottom - client.top;
            if width <= 4 || height <= 4 {
                return false;
            }
            let mut pt = POINT {
                x: client.left + width / 2,
                y: client.top + height / 2,
            };
            if ClientToScreen(hwnd, &mut pt) == FALSE {
                return false;
            }
            let _ = SetCursorPos(pt.x, pt.y);
            let lock_rect = RECT {
                left: pt.x,
                top: pt.y,
                right: pt.x + 1,
                bottom: pt.y + 1,
            };
            ClipCursor(&lock_rect) != FALSE
        }
    }

    pub fn set_enabled(session_id: crate::flutter_ffi::SessionID, enable: bool) {
        if enable {
            ensure_threads_started();
            *TARGET_SESSION.lock().unwrap() = Some(session_id);
            PENDING_DX.store(0, Ordering::Release);
            PENDING_DY.store(0, Ordering::Release);
            ACTIVE.store(true, Ordering::Release);
            let _ = pin_cursor_to_foreground_center();
            let (lock, cvar) = &*WAKE_LOCK;
            let mut active = lock.lock().unwrap();
            *active = true;
            cvar.notify_all();
        } else {
            let mut target = TARGET_SESSION.lock().unwrap();
            if target.as_ref() == Some(&session_id) || target.is_none() {
                ACTIVE.store(false, Ordering::Release);
                *target = None;
                drop(target);
                PENDING_DX.store(0, Ordering::Release);
                PENDING_DY.store(0, Ordering::Release);
                unsafe {
                    ClipCursor(null_mut());
                }
                let (lock, cvar) = &*WAKE_LOCK;
                let mut active = lock.lock().unwrap();
                *active = false;
                cvar.notify_all();
            }
        }
    }

    pub fn recenter_clip(session_id: crate::flutter_ffi::SessionID) {
        if ACTIVE.load(Ordering::Acquire) {
            let target = TARGET_SESSION.lock().unwrap();
            if target.as_ref() == Some(&session_id) {
                drop(target);
                let _ = pin_cursor_to_foreground_center();
            }
        }
    }

    pub fn stop_for_session(session_id: &crate::flutter_ffi::SessionID) {
        set_enabled(*session_id, false);
    }
}

#[cfg(feature = "flutter")]
pub fn set_native_raw_mouse(session_id: crate::flutter_ffi::SessionID, enable: bool) {
    native_raw_mouse::set_enabled(session_id, enable);
}

#[cfg(feature = "flutter")]
pub fn recenter_native_raw_mouse(session_id: crate::flutter_ffi::SessionID) {
    native_raw_mouse::recenter_clip(session_id);
}

#[cfg(feature = "flutter")]
pub fn stop_native_raw_mouse(session_id: &crate::flutter_ffi::SessionID) {
    native_raw_mouse::stop_for_session(session_id);
}""",
        "win_rs_native_raw_mouse_engine",
    )

    # 2. Wire native-raw-mouse through existing session_set_common / session_close / session_send_mouse
    #    in src/flutter_ffi.rs (zero flutter_rust_bridge ABI changes required).
    ffi_rs = pathlib.Path("src/flutter_ffi.rs")
    replace_exact(
        ffi_rs,
        """pub fn session_close(session_id: SessionID) {
    if let Some(session) = sessions::remove_session_by_session_id(&session_id) {""",
        """pub fn session_close(session_id: SessionID) {
    #[cfg(target_os = "windows")]
    crate::platform::windows::stop_native_raw_mouse(&session_id);
    if let Some(session) = sessions::remove_session_by_session_id(&session_id) {""",
        "flutter_ffi_stop_raw_mouse_on_session_close",
    )
    replace_exact(
        ffi_rs,
        """            if !active {
                #[cfg(not(any(target_os = "android", target_os = "ios")))]
                crate::keyboard::set_relative_mouse_mode_state(false);
                return;
            }""",
        """            if !active {
                #[cfg(target_os = "windows")]
                crate::platform::windows::stop_native_raw_mouse(&session_id);
                #[cfg(not(any(target_os = "android", target_os = "ios")))]
                crate::keyboard::set_relative_mouse_mode_state(false);
                return;
            }""",
        "flutter_ffi_stop_raw_mouse_on_deactivate_marker",
    )
    replace_exact(
        ffi_rs,
        """pub fn session_set_common(session_id: SessionID, key: String, value: String) {
    if let Some(s) = sessions::get_session_by_session_id(&session_id) {""",
        """pub fn session_set_common(session_id: SessionID, key: String, value: String) {
    #[cfg(target_os = "windows")]
    if key == "native-raw-mouse" {
        if value == "recenter" {
            crate::platform::windows::recenter_native_raw_mouse(session_id);
        } else {
            crate::platform::windows::set_native_raw_mouse(session_id, value == "1");
        }
        return;
    }
    if let Some(s) = sessions::get_session_by_session_id(&session_id) {""",
        "flutter_ffi_session_set_common_native_raw_mouse",
    )

    # 3. RelativeMouseModel: drive Windows native WM_INPUT engine + 1x1 ClipCursor
    #    instead of racy Flutter logical SetCursorPos recentering.
    rel_mouse = pathlib.Path("flutter/lib/models/relative_mouse_model.dart")
    replace_exact(
        rel_mouse,
        """  // Whether native relative mouse mode is currently active for this model
  bool get _isNativeRelativeMouseModeActive =>
      isMacOS && _activeNativeModel == this;""",
        """  // Native Windows Win32 WM_INPUT relative mouse state
  bool _windowsNativeRawMouseActive = false;

  void _enableWindowsNativeRawMouse() {
    if (!isWindows) return;
    _windowsNativeRawMouseActive = true;
    bind.sessionSetCommon(
      sessionId: sessionId,
      key: 'native-raw-mouse',
      value: '1',
    );
  }

  void _disableWindowsNativeRawMouse() {
    if (!isWindows) return;
    if (!_windowsNativeRawMouseActive) return;
    _windowsNativeRawMouseActive = false;
    bind.sessionSetCommon(
      sessionId: sessionId,
      key: 'native-raw-mouse',
      value: '0',
    );
  }

  void _recenterWindowsNativeRawMouse() {
    if (!isWindows || !_windowsNativeRawMouseActive) return;
    bind.sessionSetCommon(
      sessionId: sessionId,
      key: 'native-raw-mouse',
      value: 'recenter',
    );
  }

  // Whether native relative mouse mode is currently active for this model
  bool get _isNativeRelativeMouseModeActive =>
      (isMacOS && _activeNativeModel == this) ||
      (isWindows && _windowsNativeRawMouseActive);""",
        "relative_mouse_windows_native_helpers",
    )
    replace_exact(
        rel_mouse,
        """  // Callback to cancel external throttle timer when relative mouse mode is disabled.
  VoidCallback? onDisabled;""",
        """  // Callback to cancel external throttle timer when relative mouse mode is disabled.
  VoidCallback? onDisabled;
  // Callback fired when user explicitly presses Ctrl+Alt / Cmd+G exit shortcut.
  VoidCallback? onExitShortcutTriggered;""",
        "relative_mouse_exit_shortcut_callback",
    )
    replace_exact(
        rel_mouse,
        """    // macOS: Cmd+G to exit
    if (isMacOS) {
      final isGKey = logicalKey == LogicalKeyboardKey.keyG;
      if (isGKey && commandPressed) {
        _exitShortcutKeyDown = true;
        setRelativeMouseMode(false);
        return true;
      }
      return false;
    }

    // Windows/Linux: Ctrl+Alt to exit
    // Triggered when both modifiers are pressed (check on either Ctrl or Alt key down)
    final isCtrlKey = logicalKey == LogicalKeyboardKey.controlLeft ||
        logicalKey == LogicalKeyboardKey.controlRight;
    final isAltKey = logicalKey == LogicalKeyboardKey.altLeft ||
        logicalKey == LogicalKeyboardKey.altRight;

    // When Ctrl is pressed and Alt is already down, or vice versa
    if ((isCtrlKey && altPressed) || (isAltKey && ctrlPressed)) {
      _exitShortcutKeyDown = true;
      setRelativeMouseMode(false);
      return true;
    }""",
        """    // macOS: Cmd+G to exit
    if (isMacOS) {
      final isGKey = logicalKey == LogicalKeyboardKey.keyG;
      if (isGKey && commandPressed) {
        _exitShortcutKeyDown = true;
        onExitShortcutTriggered?.call();
        setRelativeMouseMode(false);
        return true;
      }
      return false;
    }

    // Windows/Linux: Ctrl+Alt to exit
    // Triggered when both modifiers are pressed (check on either Ctrl or Alt key down)
    final isCtrlKey = logicalKey == LogicalKeyboardKey.controlLeft ||
        logicalKey == LogicalKeyboardKey.controlRight;
    final isAltKey = logicalKey == LogicalKeyboardKey.altLeft ||
        logicalKey == LogicalKeyboardKey.altRight;

    // When Ctrl is pressed and Alt is already down, or vice versa
    if ((isCtrlKey && altPressed) || (isAltKey && ctrlPressed)) {
      _exitShortcutKeyDown = true;
      onExitShortcutTriggered?.call();
      setRelativeMouseMode(false);
      return true;
    }""",
        "relative_mouse_notify_exit_shortcut",
    )
    replace_exact(
        rel_mouse,
        """  void onEnterOrLeaveImage(bool enter) {
    if (!enabled.value) return;

    // Keep the shared pointer-in-image flag in sync.
    setPointerInsideImage(enter);

    // macOS native mode: cursor is locked by CGAssociateMouseAndMouseCursorPosition,
    // no need for recenter logic.
    if (_isNativeRelativeMouseModeActive) {
      return;
    }

    if (!enter) {
      _releaseCursorClip();
      return;
    }

    // Windows: clip cursor to window rect
    // Linux: use recenter method
    updatePointerLockCenter().then((_) {
      _recenterMouse();
    });
  }

  void onWindowBlur() {
    if (!enabled.value) return;

    // Focus can change while the pointer is outside the window (e.g. taskbar activation).
    // Do not rely on the previous "pointer inside" state across focus boundaries.
    setPointerInsideImage(false);
    // macOS native mode: don't call _releaseCursorClip as it would break CGAssociateMouseAndMouseCursorPosition
    if (!_isNativeRelativeMouseModeActive) {
      _releaseCursorClip();
    }
  }

  void onWindowFocus() {
    if (!enabled.value) return;

    // macOS native mode: cursor is already locked
    if (_isNativeRelativeMouseModeActive) {
      setPointerInsideImage(false);
      return;
    }

    // Guard: image widget size must be available for proper center calculation.
    if (_imageWidgetSize == null) {
      _disableWithCleanup();
      return;
    }

    // Fail-safe: keep cursor usable on focus gain. Pointer lock will be re-engaged
    // on the next pointer enter/move/hover inside the remote image.
    setPointerInsideImage(false);
    _releaseCursorClip();

    // Best-effort: refresh center so the next engage is immediate.
    updatePointerLockCenter();
  }""",
        """  void onEnterOrLeaveImage(bool enter) {
    if (!enabled.value) return;

    // Keep the shared pointer-in-image flag in sync.
    setPointerInsideImage(enter);

    if (isWindows) {
      if (enter && !_windowsNativeRawMouseActive) {
        _enableWindowsNativeRawMouse();
      }
      return;
    }

    // macOS native mode: cursor is locked by CGAssociateMouseAndMouseCursorPosition,
    // no need for recenter logic.
    if (_isNativeRelativeMouseModeActive) {
      return;
    }

    if (!enter) {
      _releaseCursorClip();
      return;
    }

    // Linux: use recenter method
    updatePointerLockCenter().then((_) {
      _recenterMouse();
    });
  }

  void onWindowBlur() {
    if (!enabled.value) return;

    // Focus can change while the pointer is outside the window (e.g. taskbar activation).
    // Do not rely on the previous "pointer inside" state across focus boundaries.
    setPointerInsideImage(false);
    if (isWindows) {
      _disableWindowsNativeRawMouse();
      _releaseCursorClip();
      return;
    }
    // macOS native mode: don't call _releaseCursorClip as it would break CGAssociateMouseAndMouseCursorPosition
    if (!_isNativeRelativeMouseModeActive) {
      _releaseCursorClip();
    }
  }

  void onWindowFocus() {
    if (!enabled.value) return;

    if (isWindows) {
      // Keep cursor unlocked until pointer interacts with the remote image again.
      setPointerInsideImage(false);
      return;
    }

    // macOS native mode: cursor is already locked
    if (_isNativeRelativeMouseModeActive) {
      setPointerInsideImage(false);
      return;
    }

    // Guard: image widget size must be available for proper center calculation.
    if (_imageWidgetSize == null) {
      _disableWithCleanup();
      return;
    }

    // Fail-safe: keep cursor usable on focus gain. Pointer lock will be re-engaged
    // on the next pointer enter/move/hover inside the remote image.
    setPointerInsideImage(false);
    _releaseCursorClip();

    // Best-effort: refresh center so the next engage is immediate.
    updatePointerLockCenter();
  }""",
        "relative_mouse_windows_focus_and_enter_lifecycle",
    )
    replace_exact(
        rel_mouse,
        """  bool setRelativeMouseMode(bool value) {
    // Web is not supported due to Pointer Lock API integration complexity with Flutter's input system
    if (isWeb) {
      return false;
    }

    if (value) {
      if (!keyboardPerm() || isViewCamera()) {
        return false;
      }

      if (isDesktop && _imageWidgetSize == null) {
        // Desktop only: Ensure image widget size is available for proper center calculation.
        showToast(translate('rel-mouse-not-ready-tip'));
        return false;
      }

      if (!isSupported) {
        // Check server version support before enabling.
        showToast(translate('rel-mouse-not-supported-peer-tip'));
        return false;
      }
    }

    if (value) {
      try {
        if (isDesktop) {
          final requestId = ++_enableRequestId;
          if (isMacOS) {
            // macOS: Use native relative mouse mode with CGAssociateMouseAndMouseCursorPosition
            // This locks the cursor in place and provides raw delta via NSEvent monitor.
            _enableNativeRelativeMouseMode().then((success) {
              // Guard against stale callback: user may have toggled off relative mode
              // while the async enable was in progress.
              if (_enableRequestId != requestId) {
                return;
              }
              if (success) {
                _completeEnableRelativeMouseMode();
              }
              // Note: _enableNativeRelativeMouseMode already handles its own cleanup on failure
            });
          } else {
            // Windows/Linux: Use Flutter-based cursor recenter approach
            if (!getPointerInsideImage()) {
              _releaseCursorClip();
            }

            updatePointerLockCenter().then((_) => _recenterMouse()).then((_) {
              if (_enableRequestId != requestId) {
                return;
              }
              _completeEnableRelativeMouseMode();
            }).catchError((e) {
              if (_enableRequestId != requestId) {
                return;
              }
              debugPrint('[RelMouse] Platform setup failed: $e');
              _resetState();
            });
          }
        } else {
          // Mobile: enable immediately (no platform-specific setup needed)
          _completeEnableRelativeMouseMode();
        }
      } catch (e) {
        _disableWithCleanup();
        return false;
      }
    } else {
      // Best-effort marker for Rust rdev grab loop (ESC behavior).
      // Bypass keyboardPerm check to ensure Rust state is always synced,
      // even if permission was revoked while relative mode was active.
      _sendMouseMessageToSession(
        {
          'relative_mouse_mode': '0',
        },
        disableRelativeOnError: false,
        bypassKeyboardPerm: true,
      );

      // Desktop only: cursor manipulation
      if (isDesktop) {
        if (isMacOS) {
          // macOS: Disable native relative mouse mode
          // This already calls CGAssociateMouseAndMouseCursorPosition(1) to re-associate mouse
          _disableNativeRelativeMouseMode();
        } else {
          _releaseCursorClip();
        }
      }
      enabled.value = false;
      _resetState();
      onDisabled?.call();
    }

    return true;
  }

  /// Called when platform setup completes successfully to finalize enabling relative mouse mode.
  void _completeEnableRelativeMouseMode() {
    enabled.value = true;

    // Show toast notification so user knows how to exit relative mouse mode (desktop only).
    if (isDesktop) {
      showToast(
          translate('rel-mouse-exit-{${isMacOS ? "Cmd+G" : "Ctrl+Alt"}}-tip'),
          alignment: Alignment.center);
    }""",
        """  bool setRelativeMouseMode(bool value, {bool showExitToast = true}) {
    // Web is not supported due to Pointer Lock API integration complexity with Flutter's input system
    if (isWeb) {
      return false;
    }

    if (value) {
      if (!keyboardPerm() || isViewCamera()) {
        return false;
      }

      if (isDesktop && _imageWidgetSize == null) {
        // Desktop only: Ensure image widget size is available for proper center calculation.
        showToast(translate('rel-mouse-not-ready-tip'));
        return false;
      }

      if (!isSupported) {
        // Check server version support before enabling.
        showToast(translate('rel-mouse-not-supported-peer-tip'));
        return false;
      }
    }

    if (value) {
      try {
        if (isDesktop) {
          final requestId = ++_enableRequestId;
          if (isMacOS) {
            // macOS: Use native relative mouse mode with CGAssociateMouseAndMouseCursorPosition
            // This locks the cursor in place and provides raw delta via NSEvent monitor.
            _enableNativeRelativeMouseMode().then((success) {
              // Guard against stale callback: user may have toggled off relative mode
              // while the async enable was in progress.
              if (_enableRequestId != requestId) {
                return;
              }
              if (success) {
                _completeEnableRelativeMouseMode(showExitToast: showExitToast);
              }
              // Note: _enableNativeRelativeMouseMode already handles its own cleanup on failure
            });
          } else if (isWindows) {
            // Windows: Native Win32 WM_INPUT raw deltas + 1x1 client-center ClipCursor lock.
            _enableWindowsNativeRawMouse();
            _completeEnableRelativeMouseMode(showExitToast: showExitToast);
          } else {
            // Linux: Use Flutter-based cursor recenter approach
            if (!getPointerInsideImage()) {
              _releaseCursorClip();
            }

            updatePointerLockCenter().then((_) => _recenterMouse()).then((_) {
              if (_enableRequestId != requestId) {
                return;
              }
              _completeEnableRelativeMouseMode(showExitToast: showExitToast);
            }).catchError((e) {
              if (_enableRequestId != requestId) {
                return;
              }
              debugPrint('[RelMouse] Platform setup failed: $e');
              _resetState();
            });
          }
        } else {
          // Mobile: enable immediately (no platform-specific setup needed)
          _completeEnableRelativeMouseMode(showExitToast: showExitToast);
        }
      } catch (e) {
        _disableWithCleanup();
        return false;
      }
    } else {
      // Best-effort marker for Rust rdev grab loop (ESC behavior).
      // Bypass keyboardPerm check to ensure Rust state is always synced,
      // even if permission was revoked while relative mode was active.
      _sendMouseMessageToSession(
        {
          'relative_mouse_mode': '0',
        },
        disableRelativeOnError: false,
        bypassKeyboardPerm: true,
      );

      // Desktop only: cursor manipulation
      if (isDesktop) {
        if (isMacOS) {
          // macOS: Disable native relative mouse mode
          // This already calls CGAssociateMouseAndMouseCursorPosition(1) to re-associate mouse
          _disableNativeRelativeMouseMode();
        } else if (isWindows) {
          _disableWindowsNativeRawMouse();
          _releaseCursorClip();
        } else {
          _releaseCursorClip();
        }
      }
      enabled.value = false;
      _resetState();
      onDisabled?.call();
    }

    return true;
  }

  /// Called when platform setup completes successfully to finalize enabling relative mouse mode.
  void _completeEnableRelativeMouseMode({bool showExitToast = true}) {
    enabled.value = true;

    // Show toast notification at topCenter so it never blocks a 3D game's crosshair.
    if (isDesktop && showExitToast) {
      showToast(
          translate('rel-mouse-exit-{${isMacOS ? "Cmd+G" : "Ctrl+Alt"}}-tip'),
          alignment: Alignment.topCenter);
    }""",
        "relative_mouse_windows_native_enable_disable",
    )
    replace_exact(
        rel_mouse,
        """  Future<void> updatePointerLockCenter({Offset? localCenter}) async {
    if (!isDesktop) return;""",
        """  Future<void> updatePointerLockCenter({Offset? localCenter}) async {
    if (!isDesktop) return;
    if (isWindows && _windowsNativeRawMouseActive) {
      _recenterWindowsNativeRawMouse();
      return;
    }""",
        "relative_mouse_windows_recenter_via_native",
    )
    replace_exact(
        rel_mouse,
        """  void _ensurePointerLockEngaged() {
    if (!enabled.value) return;
    if (!isDesktop) return;

    setPointerInsideImage(true);

    final needsCenter =
        _pointerLockCenterLocal == null || _pointerLockCenterScreen == null;
    // Windows only: cursor clip
    final needsClip = isWindows && !_cursorClipApplied;""",
        """  void _ensurePointerLockEngaged() {
    if (!enabled.value) return;
    if (!isDesktop) return;

    setPointerInsideImage(true);

    if (isWindows) {
      if (!_windowsNativeRawMouseActive) {
        _enableWindowsNativeRawMouse();
      }
      return;
    }

    final needsCenter =
        _pointerLockCenterLocal == null || _pointerLockCenterScreen == null;
    // Windows only: cursor clip
    final needsClip = isWindows && !_cursorClipApplied;""",
        "relative_mouse_windows_ensure_lock_native",
    )
    replace_exact(
        rel_mouse,
        """    // macOS: Disable native relative mouse mode
    // This already calls CGAssociateMouseAndMouseCursorPosition(1) to re-associate mouse
    if (isMacOS) {
      _disableNativeRelativeMouseMode();
    } else {
      _releaseCursorClip();
    }""",
        """    // macOS/Windows: Disable native relative mouse mode
    if (isMacOS) {
      _disableNativeRelativeMouseMode();
    } else if (isWindows) {
      _disableWindowsNativeRawMouse();
      _releaseCursorClip();
    } else {
      _releaseCursorClip();
    }""",
        "relative_mouse_windows_cleanup_native",
    )

    # 4. InputModel: forward showExitToast & exit shortcut callback, and fix simultaneous
    #    multi-button chords (e.g. CS2 Left+Right nade throw, ADS+shoot) in relative mode.
    input_model = pathlib.Path("flutter/lib/models/input_model.dart")
    replace_exact(
        input_model,
        """  // Callback to cancel external throttle timer when relative mouse mode is disabled.
  VoidCallback? onRelativeMouseModeDisabled;""",
        """  // Callback to cancel external throttle timer when relative mouse mode is disabled.
  VoidCallback? onRelativeMouseModeDisabled;
  // Callback when user explicitly presses Ctrl+Alt / Cmd+G to exit relative mouse mode.
  VoidCallback? onUserExitedRelativeMouseMode;""",
        "input_model_add_user_exit_callback",
    )
    replace_exact(
        input_model,
        """    _relativeMouse.onDisabled = () => onRelativeMouseModeDisabled?.call();""",
        """    _relativeMouse.onDisabled = () => onRelativeMouseModeDisabled?.call();
    _relativeMouse.onExitShortcutTriggered =
        () => onUserExitedRelativeMouseMode?.call();""",
        "input_model_wire_exit_shortcut_callback",
    )
    replace_exact(
        input_model,
        """  bool setRelativeMouseMode(bool enabled) {
    return _relativeMouse.setRelativeMouseMode(enabled);
  }""",
        """  bool setRelativeMouseMode(bool enabled, {bool showExitToast = true}) {
    return _relativeMouse.setRelativeMouseMode(enabled,
        showExitToast: showExitToast);
  }""",
        "input_model_forward_show_exit_toast",
    )
    replace_exact(
        input_model,
        """    // Reset local modifier state
    resetModifiers();

    // Now exit relative mouse mode
    _relativeMouse.setRelativeMouseMode(false);""",
        """    // Reset local modifier state
    resetModifiers();

    // Notify page so auto 3D game relative mode respects manual Ctrl+Alt escape.
    onUserExitedRelativeMouseMode?.call();

    // Now exit relative mouse mode
    _relativeMouse.setRelativeMouseMode(false);""",
        "input_model_notify_manual_exit_rdev",
    )
    replace_exact(
        input_model,
        """    if (_queryOtherWindowCoords) {
      Future.delayed(Duration.zero, () async {
        _windowRect = await fillRemoteCoordsAndGetCurFrame(_remoteWindowCoords);
      });
      _queryOtherWindowCoords = false;
    }
    if (isPhysicalMouse.value) {
      if (!_relativeMouse.handleRelativeMouseMove(e.localPosition)) {
        final canvasPosition = _pointerPositionForRemoteCanvas(e);
        handleMouse(_getMouseEvent(e, _kMouseEventMove), canvasPosition,
            edgeScroll: useEdgeScroll);
      }
    }""",
        """    if (_queryOtherWindowCoords) {
      Future.delayed(Duration.zero, () async {
        _windowRect = await fillRemoteCoordsAndGetCurFrame(_remoteWindowCoords);
      });
      _queryOtherWindowCoords = false;
    }
    if (isPhysicalMouse.value) {
      if (_relativeMouse.enabled.value && e.buttons != _lastButtons) {
        final prev = _lastButtons;
        final curr = e.buttons;
        _lastButtons = curr;
        const buttonBits = [
          kPrimaryMouseButton,
          kSecondaryMouseButton,
          kMiddleMouseButton,
          kBackMouseButton,
          kForwardMouseButton,
        ];
        for (final bit in buttonBits) {
          final wasDown = (prev & bit) != 0;
          final isDown = (curr & bit) != 0;
          if (!wasDown && isDown) {
            _relativeMouse.sendRelativeMouseButton(
                {'type': _kMouseEventDown, 'buttons': bit});
          } else if (wasDown && !isDown) {
            _pressedMouseButtons &= ~bit;
            _relativeMouse.sendRelativeMouseButton(
                {'type': _kMouseEventUp, 'buttons': bit});
          }
        }
      }
      if (!_relativeMouse.handleRelativeMouseMove(e.localPosition)) {
        final canvasPosition = _pointerPositionForRemoteCanvas(e);
        handleMouse(_getMouseEvent(e, _kMouseEventMove), canvasPosition,
            edgeScroll: useEdgeScroll);
      }
    }""",
        "input_model_fix_relative_multibutton_chords",
    )

    # 5. Desktop RemotePage: Parsec-style automatic 3D game relative mouse mode
    #    (auto-engage when host hides OS cursor, auto-release on Buy Menu/ESC/blur,
    #    manual Ctrl+Alt escape respected until clicking back into the remote game).
    desktop_remote = pathlib.Path("flutter/lib/desktop/pages/remote_page.dart")
    replace_exact(
        desktop_remote,
        """  // Debounce timer for pointer lock center updates during window events.
  // Uses kDefaultPointerLockCenterThrottleMs from consts.dart for the duration.
  Timer? _pointerLockCenterDebounceTimer;""",
        """  // Debounce timer for pointer lock center updates during window events.
  // Uses kDefaultPointerLockCenterThrottleMs from consts.dart for the duration.
  Timer? _pointerLockCenterDebounceTimer;
  // Parsec-style automatic 3D game relative mouse state.
  bool _autoRelativeEngaged = false;
  bool _userEscapedAutoRelative = false;
  bool _shownAutoRelativeHint = false;""",
        "desktop_remote_add_auto_3d_mouse_state",
    )
    replace_exact(
        desktop_remote,
        """    // Register callback to cancel debounce timer when relative mouse mode is disabled
    _ffi.inputModel.onRelativeMouseModeDisabled =
        _cancelPointerLockCenterDebounceTimer;""",
        """    // Register callback to cancel debounce timer when relative mouse mode is disabled
    _ffi.inputModel.onRelativeMouseModeDisabled = () {
      _autoRelativeEngaged = false;
      _cancelPointerLockCenterDebounceTimer();
    };
    _ffi.inputModel.onUserExitedRelativeMouseMode =
        _onUserExitedRelativeMouseMode;
    _ffi.cursorModel.addListener(_onCursorModelChanged);""",
        "desktop_remote_attach_cursor_listener",
    )
    replace_exact(
        desktop_remote,
        """  /// Cancel the pointer lock center debounce timer
  void _cancelPointerLockCenterDebounceTimer() {
    _pointerLockCenterDebounceTimer?.cancel();
    _pointerLockCenterDebounceTimer = null;
  }""",
        """  /// Cancel the pointer lock center debounce timer
  void _cancelPointerLockCenterDebounceTimer() {
    _pointerLockCenterDebounceTimer?.cancel();
    _pointerLockCenterDebounceTimer = null;
  }

  void _onUserExitedRelativeMouseMode() {
    _userEscapedAutoRelative = true;
    _autoRelativeEngaged = false;
  }

  void _onCursorModelChanged() {
    if (!mounted) return;
    _syncAutoRelativeMouseMode();
  }

  void _syncAutoRelativeMouseMode({bool fromPointerClick = false}) {
    if (!(isWindows || isMacOS)) return;
    if (!mounted) return;

    final hidden = _ffi.cursorModel.isHidden;
    if (!hidden) {
      // Host OS cursor became visible again (e.g. CS2 Buy Menu 'B' / Pause 'ESC').
      _userEscapedAutoRelative = false;
      if (_autoRelativeEngaged && _ffi.inputModel.relativeMouseMode.value) {
        _autoRelativeEngaged = false;
        _ffi.inputModel.setRelativeMouseMode(false);
      }
      return;
    }

    if (fromPointerClick) {
      _userEscapedAutoRelative = false;
    }
    if (_userEscapedAutoRelative) return;
    if (_isWindowBlur) return;
    if (!_cursorOverImage.value && !fromPointerClick) return;
    if (!_isSelectedTab) return;
    if (_blockableOverlayState.middleBlocked.isTrue) return;
    if (!_keyboardEnabled.value || _ffi.ffiModel.viewOnly) return;
    if (!_ffi.inputModel.isRelativeMouseModeSupported) return;
    if (_ffi.inputModel.relativeMouseMode.value) return;

    _autoRelativeEngaged = true;
    final showHint = !_shownAutoRelativeHint;
    _shownAutoRelativeHint = true;
    final ok = _ffi.inputModel
        .setRelativeMouseMode(true, showExitToast: showHint);
    if (!ok) {
      _autoRelativeEngaged = false;
    }
  }""",
        "desktop_remote_auto_3d_mouse_logic",
    )
    replace_exact(
        desktop_remote,
        """    // When window loses focus, temporarily release relative mouse mode constraints
    // to allow user to interact with other applications normally.
    // The cursor will be re-hidden and re-centered when window regains focus.
    if (_ffi.inputModel.relativeMouseMode.value) {
      _ffi.inputModel.onWindowBlur();
    }""",
        """    // When window loses focus, release relative mouse constraints immediately.
    // If engaged automatically by a 3D game, turn off cleanly so returning to
    // the titlebar/toolbar never traps the cursor until entering/clicking the game.
    if (_autoRelativeEngaged && _ffi.inputModel.relativeMouseMode.value) {
      _autoRelativeEngaged = false;
      _ffi.inputModel.setRelativeMouseMode(false);
    } else if (_ffi.inputModel.relativeMouseMode.value) {
      _ffi.inputModel.onWindowBlur();
    }""",
        "desktop_remote_blur_release_auto_3d_mouse",
    )
    replace_exact(
        desktop_remote,
        """      _ffi.inputModel.onWindowFocus();
    }
    _syncMacOSKeyboardGrab(reassert: true, allowInactiveLifecycle: true);
  }""",
        """      _ffi.inputModel.onWindowFocus();
    }
    _syncMacOSKeyboardGrab(reassert: true, allowInactiveLifecycle: true);
    if (isWindows && _cursorOverImage.value) {
      _syncAutoRelativeMouseMode();
    }
  }""",
        "desktop_remote_focus_resume_auto_3d_mouse",
    )
    replace_exact(
        desktop_remote,
        """  @override
  void onWindowEnterFullScreen() {
    super.onWindowEnterFullScreen();
    if (isMacOS) {
      stateGlobal.setFullscreen(true);
      _queueMacOSKeyboardAfterFullScreen();
    }
  }

  @override
  void onWindowLeaveFullScreen() {
    super.onWindowLeaveFullScreen();
    if (isMacOS) {
      stateGlobal.setFullscreen(false);
      _queueMacOSKeyboardAfterFullScreen();
    }
  }""",
        """  @override
  void onWindowEnterFullScreen() {
    super.onWindowEnterFullScreen();
    if (isMacOS) {
      stateGlobal.setFullscreen(true);
      _queueMacOSKeyboardAfterFullScreen();
    }
    _updatePointerLockCenterIfNeeded();
  }

  @override
  void onWindowLeaveFullScreen() {
    super.onWindowLeaveFullScreen();
    if (isMacOS) {
      stateGlobal.setFullscreen(false);
      _queueMacOSKeyboardAfterFullScreen();
    }
    _updatePointerLockCenterIfNeeded();
  }""",
        "desktop_remote_recenter_clip_on_fullscreen_change",
    )
    replace_exact(
        desktop_remote,
        """    // Clear callback reference to prevent memory leaks and stale references
    _ffi.inputModel.onRelativeMouseModeDisabled = null;""",
        """    // Clear callback references to prevent memory leaks and stale references
    _ffi.cursorModel.removeListener(_onCursorModelChanged);
    _ffi.inputModel.onRelativeMouseModeDisabled = null;
    _ffi.inputModel.onUserExitedRelativeMouseMode = null;""",
        "desktop_remote_dispose_cursor_listener",
    )
    replace_exact(
        desktop_remote,
        """      if (!_isWindowBlur &&
          _windowsCanFocusRemoteInput &&
          !_rawKeyFocusNode.hasFocus) {
        _rawKeyFocusNode.requestFocus();
      }
    } else {""",
        """      if (!_isWindowBlur &&
          _windowsCanFocusRemoteInput &&
          !_rawKeyFocusNode.hasFocus) {
        _rawKeyFocusNode.requestFocus();
      }
      _syncAutoRelativeMouseMode();
    } else {""",
        "desktop_remote_enter_view_sync_auto_3d_mouse",
    )
    replace_exact(
        desktop_remote,
        """        } else if (!_rawKeyFocusNode.hasFocus) {
          _rawKeyFocusNode.requestFocus();
        }
      },
      inputModel: _ffi.inputModel,""",
        """        } else if (!_rawKeyFocusNode.hasFocus) {
          _rawKeyFocusNode.requestFocus();
        }
        if (onEnter != null && onExit != null) {
          _cursorOverImage.value = true;
          _syncAutoRelativeMouseMode(fromPointerClick: true);
        }
      },
      inputModel: _ffi.inputModel,""",
        "desktop_remote_pointer_down_reengage_auto_3d_mouse",
    )


def apply_high_bitrate_low_stutter_and_shortcut_fixes() -> None:
    """Fix low bitrate (~2 Mbps cap), Windows 60Hz sleep quantization, client auto-FPS sawtooth
    stuttering, HW encoder 30fps VBV miscalibration, small TCP buffers, and enable out-of-the-box
    configurable Ctrl+Alt+F fullscreen shortcut (editable in Settings -> Keyboard Shortcuts).
    """
    # 1. Raise bitrate tiers & multi-thread decode floor in libs/scrap/src/common/codec.rs
    codec_rs = pathlib.Path("libs/scrap/src/common/codec.rs")
    replace_exact(
        codec_rs,
        """pub const BR_BEST: f32 = 1.5;
pub const BR_BALANCED: f32 = 0.67;
pub const BR_SPEED: f32 = 0.5;""",
        """pub const BR_BEST: f32 = 2.6;
pub const BR_BALANCED: f32 = 1.35;
pub const BR_SPEED: f32 = 0.65;""",
        "codec_gaming_bitrate_ratios",
    )
    replace_exact(
        codec_rs,
        """    const RESOLUTION_PRESETS: &[(u32, u32, u32)] = &[
        (640, 480, 400),     // VGA, 307k pixels
        (800, 600, 500),     // SVGA, 480k pixels
        (1024, 768, 800),    // XGA, 786k pixels
        (1280, 720, 1000),   // 720p, 921k pixels
        (1366, 768, 1100),   // HD, 1049k pixels
        (1440, 900, 1300),   // WXGA+, 1296k pixels
        (1600, 900, 1500),   // HD+, 1440k pixels
        (1920, 1080, 2073),  // 1080p, 2073k pixels
        (2048, 1080, 2200),  // 2K DCI, 2211k pixels
        (2560, 1440, 3000),  // 2K QHD, 3686k pixels
        (3440, 1440, 4000),  // UWQHD, 4953k pixels
        (3840, 2160, 5000),  // 4K UHD, 8294k pixels
        (7680, 4320, 12000), // 8K UHD, 33177k pixels
    ];""",
        """    const RESOLUTION_PRESETS: &[(u32, u32, u32)] = &[
        (640, 480, 1200),    // VGA, 307k pixels
        (800, 600, 1600),    // SVGA, 480k pixels
        (1024, 768, 2400),   // XGA, 786k pixels
        (1280, 720, 3600),   // 720p, 921k pixels
        (1366, 768, 4000),   // HD, 1049k pixels
        (1440, 900, 4800),   // WXGA+, 1296k pixels
        (1600, 900, 5600),   // HD+, 1440k pixels
        (1920, 1080, 7500),  // 1080p, 2073k pixels (~10.7 Mbps Balanced / ~20 Mbps Best)
        (2048, 1080, 8200),  // 2K DCI, 2211k pixels
        (2560, 1440, 12000), // 2K QHD, 3686k pixels (~16.6 Mbps Balanced / ~31.7 Mbps Best)
        (3440, 1440, 15000), // UWQHD, 4953k pixels
        (3840, 2160, 22000), // 4K UHD, 8294k pixels
        (7680, 4320, 48000), // 8K UHD, 33177k pixels
    ];""",
        "codec_gaming_base_bitrate_presets",
    )
    replace_exact(
        codec_rs,
        '        .unwrap_or(((1920 * 1080) as u32, &2073)); // default 1080p',
        '        .unwrap_or(((1920 * 1080) as u32, &7500)); // default 1080p',
        "codec_gaming_base_bitrate_fallback",
    )
    replace_exact(
        codec_rs,
        "    res = std::cmp::min(res, max / 2);\n    res = std::cmp::min(res, memory as usize / 2);",
        "    res = std::cmp::min(res, max / 2);\n    res = std::cmp::min(res, std::cmp::max(memory as usize / 2, 4));",
        "codec_thread_num_min_4_threads",
    )

    # 2. Calibrate HW encoder VBV framerate to 60 FPS (fixes 30fps rate-controller overshoot/drops)
    replace_exact(
        pathlib.Path("libs/scrap/src/common/vram.rs"),
        """                        kbitrate: bitrate as _,
                        framerate: 30,
                        gop,""",
        """                        kbitrate: bitrate as _,
                        framerate: 60,
                        gop,""",
        "vram_encoder_60fps_vbv",
    )
    replace_exact(
        pathlib.Path("libs/scrap/src/common/hwcodec.rs"),
        "pub const DEFAULT_FPS: i32 = 30;",
        "pub const DEFAULT_FPS: i32 = 60;",
        "hwram_encoder_60fps_vbv",
    )

    # 3. Fast ABR ramp-up & higher bitrate floor in src/server/video_qos.rs
    qos_rs = pathlib.Path("src/server/video_qos.rs")
    replace_exact(
        qos_rs,
        "const ADJUST_RATIO_INTERVAL: usize = 3; // Adjust quality ratio every 3 seconds",
        "const ADJUST_RATIO_INTERVAL: usize = 2; // Adjust quality ratio every 2 seconds",
        "video_qos_faster_interval",
    )
    replace_exact(
        qos_rs,
        """        let ratio_1mbps = if current_bitrate > 0 {
            Some((self.ratio * 1000.0 / current_bitrate as f32).max(BR_MIN_HIGH_RESOLUTION))
        } else {
            None
        };""",
        """        let ratio_1mbps = if current_bitrate > 0 {
            Some((self.ratio * 2000.0 / current_bitrate as f32).max(BR_MIN_HIGH_RESOLUTION))
        } else {
            None
        };""",
        "video_qos_higher_floor_2mbps",
    )
    replace_exact(
        qos_rs,
        """        // Calculate ratio for adding 150kbps bandwidth
        let ratio_add_150kbps = if current_bitrate > 0 {
            Some((current_bitrate + 150) as f32 * current_ratio / current_bitrate as f32)
        } else {
            None
        };""",
        """        // Allow smooth fast recovery (+2500kbps per interval) for high-bitrate gaming
        let ratio_add_150kbps = if current_bitrate > 0 {
            Some((current_bitrate + 2500) as f32 * current_ratio / current_bitrate as f32)
        } else {
            None
        };""",
        "video_qos_fast_bitrate_recovery_cap",
    )
    replace_exact(
        qos_rs,
        """        if let Some(factor) = reduction {
            v = current_ratio * factor;
        } else if max_delay < 50 {
            if dynamic_screen {
                v = current_ratio * 1.15;
            }
        } else if max_delay < 100 {
            if dynamic_screen {
                v = current_ratio * 1.1;
            }
        } else if dynamic_screen {
            v = current_ratio * 1.05;
        }""",
        """        if let Some(factor) = reduction {
            v = current_ratio * factor;
        } else if max_delay < 50 {
            if dynamic_screen {
                v = current_ratio * 1.25;
            }
        } else if max_delay < 100 {
            if dynamic_screen {
                v = current_ratio * 1.15;
            }
        } else if dynamic_screen {
            v = current_ratio * 1.08;
        }""",
        "video_qos_fast_ratio_step",
    )

    # 4. Host video_service.rs: persistent Tokio runtime in VideoFrameController (stop creating
    #    144 runtimes/sec) + Windows 1ms timeBeginPeriod guard + precise 120/144Hz frame pacing.
    video_srv = pathlib.Path("src/server/video_service.rs")
    replace_exact(
        video_srv,
        """struct VideoFrameController {
    display_idx: usize,
    cur: Instant,
    send_conn_ids: HashSet<i32>,
}

impl VideoFrameController {
    fn new(display_idx: usize) -> Self {
        Self {
            display_idx,
            cur: Instant::now(),
            send_conn_ids: HashSet::new(),
        }
    }""",
        """#[cfg(windows)]
struct WinTimerPeriodGuard(u32);

#[cfg(windows)]
impl WinTimerPeriodGuard {
    fn new(ms: u32) -> Self {
        #[link(name = "winmm")]
        extern "system" {
            fn timeBeginPeriod(uPeriod: u32) -> u32;
        }
        unsafe {
            timeBeginPeriod(ms);
        }
        Self(ms)
    }
}

#[cfg(windows)]
impl Drop for WinTimerPeriodGuard {
    fn drop(&mut self) {
        #[link(name = "winmm")]
        extern "system" {
            fn timeEndPeriod(uPeriod: u32) -> u32;
        }
        unsafe {
            timeEndPeriod(self.0);
        }
    }
}

struct VideoFrameController {
    display_idx: usize,
    cur: Instant,
    send_conn_ids: HashSet<i32>,
    rt: hbb_common::tokio::runtime::Runtime,
}

impl VideoFrameController {
    fn new(display_idx: usize) -> Self {
        let rt = hbb_common::tokio::runtime::Builder::new_current_thread()
            .enable_time()
            .build()
            .expect("Failed to build video frame controller runtime");
        Self {
            display_idx,
            cur: Instant::now(),
            send_conn_ids: HashSet::new(),
            rt,
        }
    }""",
        "video_service_timer_guard_and_persistent_rt",
    )
    replace_exact(
        video_srv,
        """    #[tokio::main(flavor = "current_thread")]
    async fn try_wait_next(&mut self, fetched_conn_ids: &mut HashSet<i32>, timeout_millis: u64) {
        if self.send_conn_ids.is_empty() {
            return;
        }

        let timeout_dur = Duration::from_millis(timeout_millis as u64);
        let receiver = {
            match FRAME_FETCHED_NOTIFIERS
                .lock()
                .unwrap()
                .get(&self.display_idx)
            {
                Some(notifier) => notifier.1.clone(),
                None => {
                    return;
                }
            }
        };
        let mut receiver_guard = receiver.lock().await;
        match tokio::time::timeout(timeout_dur, receiver_guard.recv()).await {
            Err(_) => {
                // break if timeout
                // log::error!("blocking wait frame receiving timeout {}", timeout_millis);
            }
            Ok(Some((id, instant))) => {
                if let Some(tm) = instant {
                    log::trace!("Channel recv latency: {}", tm.elapsed().as_secs_f32());
                }
                fetched_conn_ids.insert(id);
            }
            Ok(None) => {
                // this branch would never be reached
            }
        }
        while !receiver_guard.is_empty() {
            if let Some((id, instant)) = receiver_guard.recv().await {
                if let Some(tm) = instant {
                    log::trace!("Channel recv latency: {}", tm.elapsed().as_secs_f32());
                }
                fetched_conn_ids.insert(id);
            }
        }
    }""",
        """    fn try_wait_next(&mut self, fetched_conn_ids: &mut HashSet<i32>, timeout_millis: u64) {
        if self.send_conn_ids.is_empty() {
            return;
        }

        let timeout_dur = Duration::from_millis(timeout_millis as u64);
        let receiver = {
            match FRAME_FETCHED_NOTIFIERS
                .lock()
                .unwrap()
                .get(&self.display_idx)
            {
                Some(notifier) => notifier.1.clone(),
                None => {
                    return;
                }
            }
        };
        self.rt.block_on(async {
            let mut receiver_guard = receiver.lock().await;
            match hbb_common::tokio::time::timeout(timeout_dur, receiver_guard.recv()).await {
                Err(_) => {}
                Ok(Some((id, instant))) => {
                    if let Some(tm) = instant {
                        log::trace!("Channel recv latency: {}", tm.elapsed().as_secs_f32());
                    }
                    fetched_conn_ids.insert(id);
                }
                Ok(None) => {}
            }
            while !receiver_guard.is_empty() {
                if let Some((id, instant)) = receiver_guard.recv().await {
                    if let Some(tm) = instant {
                        log::trace!("Channel recv latency: {}", tm.elapsed().as_secs_f32());
                    }
                    fetched_conn_ids.insert(id);
                }
            }
        });
    }""",
        "video_service_reuse_runtime_per_frame",
    )
    replace_exact(
        video_srv,
        "    let mut frame_controller = VideoFrameController::new(display_idx);",
        "    #[cfg(windows)]\n    let _win_timer_guard = WinTimerPeriodGuard::new(1);\n    let mut frame_controller = VideoFrameController::new(display_idx);",
        "video_service_enable_win_1ms_timer",
    )
    replace_exact(
        video_srv,
        """        if elapsed < spf {
            std::thread::sleep(spf - elapsed);
        }""",
        """        if elapsed < spf {
            let remaining = spf - elapsed;
            if remaining > Duration::from_millis(2) {
                std::thread::sleep(remaining - Duration::from_millis(1));
            }
            while now.elapsed() < spf {
                std::thread::yield_now();
            }
        }""",
        "video_service_precise_144hz_pacing",
    )

    # 5. Client io_loop.rs: stop aggressive auto-FPS sawtooth on normal 2-4 frame TCP bursts
    io_loop_rs = pathlib.Path("src/client/io_loop.rs")
    replace_exact(
        io_loop_rs,
        """        let mut limited_fps = if direct {
            min_decode_fps * 9 / 10 // 30 got 27
        } else {
            min_decode_fps * 4 / 5 // 30 got 24
        };""",
        """        let mut limited_fps = if direct {
            min_decode_fps
        } else {
            min_decode_fps * 9 / 10
        };""",
        "io_loop_no_direct_10pct_fps_tax",
    )
    replace_exact(
        io_loop_rs,
        """            if len > 1 && last_auto_fps > limited_fps || len > std::cmp::max(1, decode_fps / 2) {
                ctl.idle_counter = 0;
                return Some(false);
            }
            if len <= 1 {
                ctl.idle_counter += 1;
                if ctl.idle_counter > 3 && last_auto_fps + 3 <= limited_fps {
                    return Some(true);
                }
            }
            if len > 1 {
                ctl.idle_counter = 0;
            }""",
        """            if len > 4 && last_auto_fps > limited_fps || len > std::cmp::max(4, decode_fps / 2) {
                ctl.idle_counter = 0;
                return Some(false);
            }
            if len <= 2 {
                ctl.idle_counter += 1;
                if ctl.idle_counter >= 2 && last_auto_fps + 2 <= limited_fps {
                    return Some(true);
                }
            }
            if len > 2 {
                ctl.idle_counter = 0;
            }""",
        "io_loop_smooth_burst_tolerance",
    )

    # 6. Increase TCP socket send/recv buffers to 2 MB for high-bitrate IDR keyframes
    replace_exact(
        pathlib.Path("libs/hbb_common/src/tcp.rs"),
        """    socket.bind(addr)?;
    Ok(socket)""",
        """    socket.set_send_buffer_size(2 * 1024 * 1024).ok();
    socket.set_recv_buffer_size(2 * 1024 * 1024).ok();
    socket.bind(addr)?;
    Ok(socket)""",
        "tcp_2mb_socket_buffers",
    )

    # 7. Default configurable Ctrl+Alt+F fullscreen shortcut (enabled out of the box, editable in Settings)
    shortcuts_rs = pathlib.Path("src/keyboard/shortcuts.rs")
    replace_exact(
        shortcuts_rs,
        '        Binding { action: action_id::TOGGLE_FULLSCREEN.into(),         mods: prefix(), key: "enter".into() },',
        '        Binding { action: action_id::TOGGLE_FULLSCREEN.into(),         mods: vec![Modifier::Primary, Modifier::Alt], key: "f".into() },',
        "rust_shortcut_default_ctrl_alt_f",
    )
    replace_exact(
        shortcuts_rs,
        """    let mut parsed: Bindings = if raw.is_empty() {
        Bindings::default()
    } else {""",
        """    let mut parsed: Bindings = if raw.is_empty() {
        Bindings {
            enabled: true,
            pass_through: false,
            bindings: default_bindings(),
        }
    } else {""",
        "rust_shortcut_enable_defaults_out_of_box",
    )

    replace_exact(
        pathlib.Path("flutter/lib/common/widgets/keyboard_shortcuts/shortcut_constants.dart"),
        """final List<Map<String, Object>> kDefaultShortcutBindings = [
  for (final entry in <List<Object>>[
    [kShortcutActionSendCtrlAltDel,         'delete'],
    [kShortcutActionToggleFullscreen,       'enter'],
    [kShortcutActionSwitchDisplayNext,      'arrow_right'],
    [kShortcutActionSwitchDisplayPrev,      'arrow_left'],
    [kShortcutActionScreenshot,             'p'],
    [kShortcutActionToggleShowRemoteCursor, 'm'],
    // The tested iPad/Bluetooth keyboard setup did not deliver the complete
    // Cmd+Option+Shift+S chord, also in Safari. Other physical keyboards are
    // unverified; Mute can be rebound to a chord that reaches the app.
    [kShortcutActionToggleMute,             's'],
    [kShortcutActionToggleBlockInput,       'i'],
    [kShortcutActionToggleChat,             'c'],
  ])
    {
      'action': entry[0],
      'mods': const ['primary', 'alt', 'shift'],
      'key': entry[1],
    },
];""",
        """final List<Map<String, Object>> kDefaultShortcutBindings = [
  {
    'action': kShortcutActionToggleFullscreen,
    'mods': const ['primary', 'alt'],
    'key': 'f',
  },
  for (final entry in <List<Object>>[
    [kShortcutActionSendCtrlAltDel,         'delete'],
    [kShortcutActionSwitchDisplayNext,      'arrow_right'],
    [kShortcutActionSwitchDisplayPrev,      'arrow_left'],
    [kShortcutActionScreenshot,             'p'],
    [kShortcutActionToggleShowRemoteCursor, 'm'],
    // The tested iPad/Bluetooth keyboard setup did not deliver the complete
    // Cmd+Option+Shift+S chord, also in Safari. Other physical keyboards are
    // unverified; Mute can be rebound to a chord that reaches the app.
    [kShortcutActionToggleMute,             's'],
    [kShortcutActionToggleBlockInput,       'i'],
    [kShortcutActionToggleChat,             'c'],
  ])
    {
      'action': entry[0],
      'mods': const ['primary', 'alt', 'shift'],
      'key': entry[1],
    },
];""",
        "flutter_shortcut_default_ctrl_alt_f",
    )

    shortcut_model = pathlib.Path("flutter/lib/models/shortcut_model.dart")
    replace_exact(
        shortcut_model,
        "import '../common/widgets/keyboard_shortcuts/shortcut_utils.dart';",
        "import '../common/widgets/keyboard_shortcuts/shortcut_constants.dart';\nimport '../common/widgets/keyboard_shortcuts/shortcut_utils.dart';",
        "shortcut_model_import_constants",
    )
    replace_exact(
        shortcut_model,
        """  static String _configRaw = '';
  static ShortcutConfig _config = ShortcutConfig.parse('');
  static ShortcutConfig _activeConfig = _config;""",
        """  static String? _configRaw;
  static ShortcutConfig _config = ShortcutConfig.parse('');
  static ShortcutConfig _activeConfig = _config;""",
        "shortcut_model_force_initial_platform_filter",
    )
    replace_exact(
        shortcut_model,
        """    if (raw.isNotEmpty) {
      try {
        json = jsonDecode(raw) as Map<String, dynamic>;
      } catch (_) {
        json = {};
      }
    }
    json['pass_through'] = v;""",
        """    if (raw.isNotEmpty) {
      try {
        json = jsonDecode(raw) as Map<String, dynamic>;
      } catch (_) {
        json = {};
      }
    } else {
      json = {
        'enabled': true,
        'bindings': filterDefaultBindingsForPlatform(
          jsonDecode(bind.mainGetDefaultKeyboardShortcuts()) as List,
          currentPlatformCapabilities(),
        ),
      };
    }
    json['pass_through'] = v;""",
        "shortcut_model_passthrough_seed_defaults",
    )
    replace_exact(
        shortcut_model,
        """    if (raw.isEmpty) return const ShortcutConfig._(false, false, []);""",
        """    if (raw.isEmpty) {
      return ShortcutConfig._(
        true,
        false,
        List.unmodifiable(kDefaultShortcutBindings),
      );
    }""",
        "shortcut_model_parse_empty_enabled_defaults",
    )

    replace_exact(
        pathlib.Path("flutter/lib/common/widgets/keyboard_shortcuts/page_body.dart"),
        """  Map<String, dynamic> _readJson() {
    final raw = bind.mainGetLocalOption(key: kShortcutLocalConfigKey);
    if (raw.isEmpty) return {'enabled': false, 'bindings': <dynamic>[]};""",
        """  Map<String, dynamic> _readJson() {
    final raw = bind.mainGetLocalOption(key: kShortcutLocalConfigKey);
    if (raw.isEmpty) {
      return {
        'enabled': true,
        'bindings': filterDefaultBindingsForPlatform(
          jsonDecode(bind.mainGetDefaultKeyboardShortcuts()) as List,
          ShortcutModel.currentPlatformCapabilities(),
        ),
      };
    }""",
        "shortcut_settings_ui_default_enabled_ctrl_alt_f",
    )


# BEGIN BURGER STREAM MONITOR
def apply_stream_monitor() -> None:
    """High-FPS (120/144 Hz) pipeline optimization, congestion-aware ABR,
    real-time performance chart, and end-to-end bottleneck telemetry.
    Keeps the Flutter Rust Bridge ABI unchanged; missing telemetry stays missing.
    """
    def patch(rel, old, new, label):
        replace_exact(pathlib.Path(rel), old, new, "stream_" + label)

    qos = "src/server/video_qos.rs"
    service = "src/server/video_service.rs"
    conn = "src/server/connection.rs"
    io = "src/client/io_loop.rs"
    model = "flutter/lib/models/model.dart"
    overlay = "flutter/lib/common/widgets/overlay.dart"
    tcp = "libs/hbb_common/src/tcp.rs"

    # 1. Enable Windows D3D11 zero-copy VRAM decode (allow-d3d-render) by default
    #    when unset, still respecting explicit 'N' in Settings -> Display -> Use D3D rendering.
    #    Automatic fallback to HwRamDecoder remains intact when VRAM decode is unavailable.
    patch("libs/hbb_common/src/config.rs",
          'pub fn option2bool(option: &str, value: &str) -> bool {\n    if option.starts_with("enable-") {\n        value != "N"',
          'pub fn option2bool(option: &str, value: &str) -> bool {\n    if option.starts_with("enable-") || option == "allow-d3d-render" {\n        value != "N"',
          "d3d_render_default_on_rust")
    patch("flutter/lib/common.dart",
          """bool option2bool(String option, String value) {
  bool res;
  if (option.startsWith("enable-")) {
    res = value != "N";""",
          """bool option2bool(String option, String value) {
  bool res;
  if (option.startsWith("enable-") || option == kOptionD3DRender) {
    res = value != "N";""", "d3d_render_default_on_dart")
    patch("flutter/lib/common.dart",
          """  if (option.startsWith('enable-') &&
      option != kOptionEnableUdpPunch &&
      option != kOptionEnableIpv6Punch &&
      option != kOptionEnableWebrtc) {
    res = b ? defaultOptionYes : 'N';""",
          """  if ((option.startsWith('enable-') &&
      option != kOptionEnableUdpPunch &&
      option != kOptionEnableIpv6Punch &&
      option != kOptionEnableWebrtc) || option == kOptionD3DRender) {
    res = b ? defaultOptionYes : 'N';""", "d3d_render_bool2option_dart")

    # 2. Fix Windows DXGI capture bottlenecks:
    #    a) Round AcquireNextFrame timeout UP to ms (avoid 6.94ms -> 6ms / 8.33ms -> 8ms misses).
    #    b) Drain cursor-only updates (LastPresentTime == 0 / AccumulatedFrames == 0) inside the
    #       remaining timeout budget instead of returning WouldBlock in 0.1ms and triggering a
    #       full-frame sleep in video_service.rs during 1000Hz gaming mouse movement.
    #    c) Reuse DXGI staging ID3D11Texture2D in ohgodwhat() instead of CreateTexture2D per frame.
    patch("libs/scrap/src/common/dxgi.rs",
          """impl TraitCapturer for Capturer {
    fn frame<'a>(&'a mut self, timeout: Duration) -> io::Result<Frame<'a>> {
        match self.inner.frame(timeout.as_millis() as _) {""",
          """impl TraitCapturer for Capturer {
    fn frame<'a>(&'a mut self, timeout: Duration) -> io::Result<Frame<'a>> {
        let timeout_ms = if timeout.is_zero() {
            0
        } else {
            ((timeout.as_micros() + 999) / 1000).min(u32::MAX as u128) as _
        };
        match self.inner.frame(timeout_ms) {""", "dxgi_ceil_timeout")
    patch("libs/scrap/src/dxgi/mod.rs",
          """    surface: ComPtr<IDXGISurface>,
    texture: ComPtr<ID3D11Texture2D>,""",
          """    surface: ComPtr<IDXGISurface>,
    staging_texture: ComPtr<ID3D11Texture2D>,
    staging_desc: (u32, u32, winapi::shared::dxgiformat::DXGI_FORMAT),
    texture: ComPtr<ID3D11Texture2D>,""", "dxgi_staging_fields")
    patch("libs/scrap/src/dxgi/mod.rs",
          """            surface: ComPtr(ptr::null_mut()),
            texture: ComPtr(ptr::null_mut()),""",
          """            surface: ComPtr(ptr::null_mut()),
            staging_texture: ComPtr(ptr::null_mut()),
            staging_desc: (0, 0, 0),
            texture: ComPtr(ptr::null_mut()),""", "dxgi_staging_init")
    patch("libs/scrap/src/dxgi/mod.rs",
          """        let mut frame = ptr::null_mut();
        #[allow(invalid_value)]
        let mut info = mem::MaybeUninit::uninit().assume_init();

        wrap_hresult((*self.duplication.0).AcquireNextFrame(timeout, &mut info, &mut frame))?;
        self.frame_state = FrameState::Acquired;
        let frame = ComPtr(frame);

        if *info.LastPresentTime.QuadPart() == 0 {
            return Err(std::io::ErrorKind::WouldBlock.into());
        }""",
          """        let deadline =
            std::time::Instant::now() + std::time::Duration::from_millis(timeout as u64);
        let mut remaining_ms = timeout;
        let frame = {
            let mut acquired = None;
            for _ in 0..64 {
                let mut raw = ptr::null_mut();
                #[allow(invalid_value)]
                let mut info = mem::MaybeUninit::uninit().assume_init();
                wrap_hresult((*self.duplication.0).AcquireNextFrame(
                    remaining_ms,
                    &mut info,
                    &mut raw,
                ))?;
                self.frame_state = FrameState::Acquired;
                let candidate = ComPtr(raw);
                if *info.LastPresentTime.QuadPart() != 0 {
                    acquired = Some(candidate);
                    break;
                }
                drop(candidate);
                self.release_frame()?;
                let rem = deadline.saturating_duration_since(std::time::Instant::now());
                if rem.is_zero() {
                    return Err(std::io::ErrorKind::WouldBlock.into());
                }
                remaining_ms = ((rem.as_micros() + 999) / 1000).min(timeout as u128) as UINT;
            }
            match acquired {
                Some(f) => f,
                None => return Err(std::io::ErrorKind::WouldBlock.into()),
            }
        };""", "dxgi_load_frame_drain_cursor_only")
    patch("libs/scrap/src/dxgi/mod.rs",
          """            self.release_frame()?;
            let mut frame = ptr::null_mut();
            #[allow(invalid_value)]
            let mut info = mem::MaybeUninit::uninit().assume_init();

            wrap_hresult((*self.duplication.0).AcquireNextFrame(timeout, &mut info, &mut frame))?;
            self.frame_state = FrameState::Acquired;
            let frame = ComPtr(frame);

            if info.AccumulatedFrames == 0 || *info.LastPresentTime.QuadPart() == 0 {
                return Err(std::io::ErrorKind::WouldBlock.into());
            }""",
          """            self.release_frame()?;
            let deadline =
                std::time::Instant::now() + std::time::Duration::from_millis(timeout as u64);
            let mut remaining_ms = timeout;
            let frame = {
                let mut acquired = None;
                for _ in 0..64 {
                    let mut raw = ptr::null_mut();
                    #[allow(invalid_value)]
                    let mut info = mem::MaybeUninit::uninit().assume_init();
                    wrap_hresult((*self.duplication.0).AcquireNextFrame(
                        remaining_ms,
                        &mut info,
                        &mut raw,
                    ))?;
                    self.frame_state = FrameState::Acquired;
                    let candidate = ComPtr(raw);
                    if info.AccumulatedFrames != 0 && *info.LastPresentTime.QuadPart() != 0 {
                        acquired = Some(candidate);
                        break;
                    }
                    drop(candidate);
                    self.release_frame()?;
                    let rem = deadline.saturating_duration_since(std::time::Instant::now());
                    if rem.is_zero() {
                        return Err(std::io::ErrorKind::WouldBlock.into());
                    }
                    remaining_ms = ((rem.as_micros() + 999) / 1000).min(timeout as u128) as UINT;
                }
                match acquired {
                    Some(f) => f,
                    None => return Err(std::io::ErrorKind::WouldBlock.into()),
                }
            };""", "dxgi_get_texture_drain_cursor_only")
    patch("libs/scrap/src/dxgi/mod.rs",
          """        texture_desc.Usage = D3D11_USAGE_STAGING;
        texture_desc.BindFlags = 0;
        texture_desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
        texture_desc.MiscFlags = 0;

        let mut readable = ptr::null_mut();
        wrap_hresult((*self.device.0).CreateTexture2D(
            &mut texture_desc,
            ptr::null(),
            &mut readable,
        ))?;
        (*readable).SetEvictionPriority(DXGI_RESOURCE_PRIORITY_MAXIMUM);
        let readable = ComPtr(readable);

        let mut surface = ptr::null_mut();
        (*readable.0).QueryInterface(
            &IID_IDXGISurface,
            &mut surface as *mut *mut _ as *mut *mut _,
        );

        (*self.context.0).CopyResource(readable.0 as *mut _, source as *mut _);""",
          """        let key = (texture_desc.Width, texture_desc.Height, texture_desc.Format);
        if self.staging_texture.is_null() || self.staging_desc != key {
            texture_desc.Usage = D3D11_USAGE_STAGING;
            texture_desc.BindFlags = 0;
            texture_desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
            texture_desc.MiscFlags = 0;

            let mut readable = ptr::null_mut();
            wrap_hresult((*self.device.0).CreateTexture2D(
                &mut texture_desc,
                ptr::null(),
                &mut readable,
            ))?;
            (*readable).SetEvictionPriority(DXGI_RESOURCE_PRIORITY_MAXIMUM);
            self.staging_texture = ComPtr(readable);
            self.staging_desc = key;
        }

        let mut surface = ptr::null_mut();
        (*self.staging_texture.0).QueryInterface(
            &IID_IDXGISurface,
            &mut surface as *mut *mut _ as *mut *mut _,
        );

        (*self.context.0).CopyResource(self.staging_texture.0 as *mut _, source as *mut _);""",
          "dxgi_reuse_staging_texture")

    # 3. Query only the session's actual OS TCP socket. KCP tunnels, TLS wrappers,
    #    WebRTC and SOCKS are not evidence about the remote desktop's TCP path.
    patch("Cargo.toml", '    "Win32_System_IO",',
          '    "Win32_System_IO",\n    "Win32_Networking_WinSock",\n    "Win32_NetworkManagement_IpHelper",',
          "windows_network_api")
    patch(tcp, "pub trait TcpStreamTrait: AsyncRead + AsyncWrite + Unpin {}",
          """pub trait TcpStreamTrait: AsyncRead + AsyncWrite + Unpin {
    #[cfg(windows)]
    fn burger_tcp(&self) -> Option<&tokio::net::TcpStream>;
}""", "tcp_view")
    patch(tcp, "impl<R: AsyncRead + AsyncWrite + Unpin> TcpStreamTrait for R {}",
          """impl<R: AsyncRead + AsyncWrite + Unpin + 'static> TcpStreamTrait for R {
    #[cfg(windows)]
    fn burger_tcp(&self) -> Option<&tokio::net::TcpStream> {
        (self as &dyn std::any::Any).downcast_ref()
    }
}""", "tcp_downcast")
    # Restore OS TCP send/receive auto-tuning (setting SO_RCVBUF disables Windows
    # receive auto-tuning; forcing 2 MiB SO_SNDBUF causes stale video bufferbloat
    # on constrained links while OS dynamic send buffering scales cleanly for bulk transfers).
    patch(tcp, """    socket.set_send_buffer_size(2 * 1024 * 1024).ok();
    socket.set_recv_buffer_size(2 * 1024 * 1024).ok();
    socket.bind(addr)?;""", """    socket.bind(addr)?;""", "transport_autotune")

    # 4. Optional protobuf telemetry fields on TestDelay (backward-compatible with older peers;
    #    zero flutter_rust_bridge ABI changes).
    patch("libs/base/protos/message.proto", "  uint32 target_bitrate = 4;\n}",
          """  uint32 target_bitrate = 4;
  uint32 burger_qos_fps = 101;
  map<uint32, uint32> burger_sent_fps = 102;
  map<uint32, uint32> burger_panel_hz = 103;
  uint32 burger_retrans_ppm_plus_one = 104;
  map<uint32, uint32> burger_capture_fps = 105;
  uint32 burger_tcp_rtt_ms_plus_one = 106;
  map<uint32, uint32> burger_max_encode_ms = 107;
  uint32 burger_tcp_loss_events_plus_one = 108;
}""", "optional_host_counters")
    patch("src/platform/windows.rs", "pub fn current_resolution(name: &str) -> ResultType<Resolution> {",
          """pub fn burger_refresh_rate(name: &str) -> Option<u32> {
    if name.is_empty() { return None; }
    let device = str_to_device_name(name);
    unsafe {
        let mut mode: DEVMODEW = std::mem::zeroed();
        mode.dmSize = std::mem::size_of::<DEVMODEW>() as _;
        if EnumDisplaySettingsW(device.as_ptr(), ENUM_CURRENT_SETTINGS, &mut mode) == 0 {
            return None;
        }
        (mode.dmDisplayFrequency > 1).then_some(mode.dmDisplayFrequency)
    }
}

pub fn current_resolution(name: &str) -> ResultType<Resolution> {""", "current_display_hz")

    patch(conn, "const TEST_DELAY_TIMEOUT: Duration = Duration::from_secs(1);",
          r"""const TEST_DELAY_TIMEOUT: Duration = Duration::from_secs(1);

#[cfg(windows)]
fn burger_tcp_info(stream: &Stream) -> Option<(u64, u32, u32, u32)> {
    use std::os::windows::io::AsRawSocket;
    use windows::Win32::Networking::WinSock::{SOCKET, SIO_TCP_INFO, TCP_INFO_v0, WSAIoctl};
    let Stream::Tcp(s) = stream else { return None; };
    let sock = s.0.get_ref().0.as_ref().burger_tcp()?;
    let version = 0u32;
    let mut info = TCP_INFO_v0::default();
    let size = std::mem::size_of_val(&info) as u32;
    let mut returned = 0;
    // Synchronous read on the borrowed socket. Both buffers live through WSAIoctl.
    let rc = unsafe {
        WSAIoctl(SOCKET(sock.as_raw_socket() as usize), SIO_TCP_INFO,
            Some((&version as *const u32).cast()), 4,
            Some((&mut info as *mut TCP_INFO_v0).cast()), size,
            &mut returned, None, None)
    };
    let loss_events = info.FastRetrans.wrapping_add(info.TimeoutEpisodes);
    (rc == 0 && returned == size).then_some((info.BytesOut, info.BytesRetrans, info.RttUs, loss_events))
}

fn burger_retrans_ppm(prev: Option<(u64, u32)>, next: Option<(u64, u32)>) -> Option<u32> {
    let (out, retrans) = next?;
    let (old_out, old_retrans) = prev?;
    let bytes = out.checked_sub(old_out)?;
    if bytes < 4096 { return None; } // ignore keepalives and idle intervals
    let resent = retrans.wrapping_sub(old_retrans) as u64;
    Some(((resent * 1_000_000 / bytes).min(1_000_000)) as u32)
}""", "socket_stats")
    patch(conn, "        let mut test_delay_timer =",
          """        let mut burger_sent = std::collections::HashMap::<u32, u32>::new();
        let mut burger_window = Instant::now();
        let mut burger_previous_tcp: Option<(u64, u32)> = None;
        let mut burger_previous_loss_events: Option<u32> = None;
        let mut test_delay_timer =""", "session_counters")
    patch(conn, """                    if let Err(err) = conn.stream.send(&value as &Message).await {
                        conn.on_close(&err.to_string(), false).await;
                        break;
                    }""",
          """                    if let Err(err) = conn.stream.send(&value as &Message).await {
                        conn.on_close(&err.to_string(), false).await;
                        break;
                    }
                    if let Some(message::Union::VideoFrame(vf)) = &value.union {
                        *burger_sent.entry(vf.display as u32).or_default() += 1;
                    }""", "count_sent_video")
    patch(conn, """                        msg_out.set_test_delay(TestDelay{
                            last_delay: conn.network_delay,
                            target_bitrate: video_service::VIDEO_QOS.lock().unwrap().bitrate(),
                            ..Default::default()
                        });""",
          """                        let mut probe = TestDelay {
                            last_delay: conn.network_delay,
                            target_bitrate: video_service::VIDEO_QOS.lock().unwrap().bitrate(),
                            ..Default::default()
                        };
                        if conn.is_authed_remote_conn() || conn.view_camera {
                            let elapsed = burger_window.elapsed().as_secs_f64().max(0.001);
                            burger_window = Instant::now();
                            #[cfg(windows)]
                            let tcp_info = if is_kcp { None } else { burger_tcp_info(conn.stream) };
                            #[cfg(not(windows))]
                            let tcp_info: Option<(u64, u32, u32, u32)> = None;
                            let counters = tcp_info.map(|(out, retrans, _, _)| (out, retrans));
                            let ppm = burger_retrans_ppm(burger_previous_tcp, counters);
                            burger_previous_tcp = counters;
                            let loss_events = tcp_info.and_then(|(_, _, _, ev)| {
                                let delta = burger_previous_loss_events.map(|prev| ev.wrapping_sub(prev));
                                burger_previous_loss_events = Some(ev);
                                delta
                            });
                            probe.burger_retrans_ppm_plus_one = ppm.map_or(0, |n| n + 1);
                            probe.burger_tcp_rtt_ms_plus_one = tcp_info
                                .and_then(|(_, _, rtt_us, _)| (rtt_us > 0).then_some((rtt_us + 500) / 1000))
                                .map_or(0, |ms| ms + 1);
                            probe.burger_tcp_loss_events_plus_one = loss_events.map_or(0, |n| n.saturating_add(1));
                            for (&display, count) in burger_sent.iter_mut() {
                                let fps = (*count as f64 / elapsed).round() as u32;
                                probe.burger_sent_fps.insert(display, fps);
                                *count = 0;
                            }
                            probe.burger_capture_fps = video_service::burger_capture_fps();
                            probe.burger_max_encode_ms = video_service::burger_max_encode_ms();
                            #[cfg(windows)]
                            if !conn.view_camera {
                                for (idx, d) in display_service::get_sync_displays().iter().enumerate() {
                                    if let Some(hz) = crate::platform::windows::burger_refresh_rate(&d.name) {
                                        probe.burger_panel_hz.insert(idx as u32, hz);
                                    }
                                }
                            }
                            let mut qos = video_service::VIDEO_QOS.lock().unwrap();
                            qos.burger_link_sample(id, ppm);
                            probe.burger_qos_fps = qos.fps();
                        } else {
                            burger_window = Instant::now();
                        }
                        msg_out.set_test_delay(probe);""", "send_session_stats")

    # 5. Congestion-aware ABR & fast high-FPS cap ramp-up in src/server/video_qos.rs
    #    Keep all high-bitrate gaming ceilings intact, but allow emergency ABR floor
    #    to drain queues down to 1 Mbps when a link actually drops below 2 Mbps.
    patch(qos,
          'Some((self.ratio * 2000.0 / current_bitrate as f32).max(BR_MIN_HIGH_RESOLUTION))',
          'Some((self.ratio * 1000.0 / current_bitrate as f32).max(BR_MIN_HIGH_RESOLUTION))',
          "abr_emergency_floor_1mbps")
    patch(qos, "    delay_history: VecDeque<u32>,",
          """    delay_history: VecDeque<u32>,
    burger_loss_streak: u8,
    burger_recovery_hold: u8,""", "abr_history")
    patch(qos, """    pub fn user_custom_fps(&mut self, id: i32, fps: u32) {
        if fps < MIN_FPS || fps > MAX_FPS {
            return;
        }
        if let Some(user) = self.users.get_mut(&id) {
            user.custom_fps = Some(fps);
        }
    }""",
          """    pub fn user_custom_fps(&mut self, id: i32, fps: u32) {
        if fps < MIN_FPS || fps > MAX_FPS {
            return;
        }
        if let Some(user) = self.users.get_mut(&id) {
            let old_cap = user.fps_cap();
            user.custom_fps = Some(fps);
            if user.fps_cap() > old_cap && user.delay.consecutive_bad_samples == 0 {
                user.delay.startup_good_samples = 0;
            }
        }
        self.adjust_fps();
    }""", "custom_fps_fast_ramp")
    patch(qos, "    pub fn user_network_delay(&mut self, id: i32, delay: u32) {",
          """    pub fn burger_link_sample(&mut self, id: i32, ppm: Option<u32>) {
        let Some(user) = self.users.get_mut(&id) else { return; };
        let d = &mut user.delay;
        d.burger_loss_streak = match ppm {
            Some(n) if n >= 15_000 => d.burger_loss_streak.saturating_add(1),
            _ => 0,
        };
        d.burger_recovery_hold = if d.burger_loss_streak >= 2 {
            4
        } else {
            d.burger_recovery_hold.saturating_sub(1)
        };
    }

    pub fn user_network_delay(&mut self, id: i32, delay: u32) {""", "abr_feedback")
    patch(qos, """        if reduction.is_none() && max_delay >= DELAY_THRESHOLD_150MS {""",
          """        let loss_cut = self.users.values().any(|u| u.delay.burger_loss_streak >= 2);
        let reduction = if loss_cut {
            Some(reduction.unwrap_or(1.0).min(0.80))
        } else {
            reduction
        };
        let hold = self.users.values().any(|u| u.delay.burger_recovery_hold > 0);
        if reduction.is_none() && (hold || max_delay >= DELAY_THRESHOLD_150MS) {""", "abr_retrans_cut")
    patch(qos, """        } else if max_delay < 50 {
            if dynamic_screen {
                v = current_ratio * 1.25;
            }
        } else if max_delay < 100 {
            if dynamic_screen {
                v = current_ratio * 1.15;
            }
        } else if dynamic_screen {
            v = current_ratio * 1.08;
        }""",
          """        } else if dynamic_screen && max_delay < 20 {
            v = current_ratio * 1.15;
        } else if dynamic_screen && max_delay < 50 {
            v = current_ratio * 1.05;
        } else if dynamic_screen && max_delay >= 80 {
            // Stop feeding a growing send queue before the legacy 150ms brake.
            v = current_ratio * 0.90;
        }""", "abr_queue_recovery")

    # 6. Configure hardware encoders from the viewer FPS limit AND dynamically update
    #    VRamEncoder framerate when the target FPS changes (60 -> 120/144) without restart.
    patch(qos, "    fn highest_fps(&self) -> u32 {", "    pub fn highest_fps(&self) -> u32 {", "encoder_cap")
    patch("libs/scrap/src/common/codec.rs",
          "    fn set_quality(&mut self, ratio: f32) -> ResultType<()>;",
          """    fn set_quality(&mut self, ratio: f32) -> ResultType<()>;

    fn set_framerate(&mut self, _fps: u32) -> ResultType<()> {
        Ok(())
    }""", "encoder_api_set_framerate")
    for hw, field, rate in (("vram", "framerate", "60"), ("hwcodec", "fps", "DEFAULT_FPS")):
        path = "libs/scrap/src/common/" + hw + ".rs"
        patch(path, "    pub quality: f32,\n", "    pub quality: f32,\n    pub stream_fps: i32,\n", hw + "_config")
        patch(path, "                    " + field + ": " + rate + ",",
              "                    " + field + ": config.stream_fps,", hw + "_rate")
    patch("libs/scrap/src/common/vram.rs",
          """        if bitrate > 0 {
            if self.encoder.set_bitrate((bitrate) as _).is_ok() {
                self.bitrate = bitrate;
            }
        }
        Ok(())
    }""",
          """        if bitrate > 0 {
            if self.encoder.set_bitrate((bitrate) as _).is_ok() {
                self.bitrate = bitrate;
            }
        }
        Ok(())
    }

    fn set_framerate(&mut self, fps: u32) -> ResultType<()> {
        let fps = fps.clamp(30, 144) as i32;
        if fps != self.ctx.d.framerate && self.encoder.set_framerate(fps).is_ok() {
            self.ctx.d.framerate = fps;
        }
        Ok(())
    }""", "vram_dynamic_set_framerate")
    for kind, cls in (("VRAM", "VRamEncoderConfig"), ("HWRAM", "HwRamEncoderConfig")):
        anchor = f"return EncoderCfg::{kind}({cls} {{"
        patch(service, anchor, anchor + "\n                    stream_fps: VIDEO_QOS.lock().unwrap().highest_fps().clamp(30, 144) as i32,", kind + "_requested")
        anchor = f"::{cls} {{"
        patch("src/server/video_service/static_refresh.rs", anchor, anchor + "\n                stream_fps: 60,", kind + "_fixture")
    patch("libs/scrap/examples/benchmark.rs", "EncoderCfg::HWRAM(HwRamEncoderConfig {",
          "EncoderCfg::HWRAM(HwRamEncoderConfig {\n                stream_fps: 60,", "benchmark_config")

    # 7. Host capture FPS & encode latency telemetry, dynamic encoder FPS sync,
    #    elevated media thread priority, throttled desktop_changed syscall,
    #    absolute deadline pacing, and 1ms Win32 timer precision across host,
    #    portable_service, and client decode thread (eliminates 15.6ms Sleep(1) freezes
    #    inside hwcodec NativeDevice::Query() on every VRAM-decoded frame).
    patch(service, "    pub static ref VIDEO_QOS: Arc<Mutex<VideoQoS>> = Default::default();",
          """    pub static ref VIDEO_QOS: Arc<Mutex<VideoQoS>> = Default::default();
    static ref BURGER_CAPTURE_FPS: Arc<Mutex<HashMap<usize, u32>>> = Default::default();
    static ref BURGER_MAX_ENCODE_MS: Arc<Mutex<HashMap<usize, u32>>> = Default::default();""",
          "capture_fps_store")
    patch(service, "pub fn notify_video_frame_fetched_by_conn_id(",
          """pub fn burger_capture_fps() -> HashMap<u32, u32> {
    BURGER_CAPTURE_FPS
        .lock()
        .unwrap()
        .iter()
        .map(|(&k, &v)| (k as u32, v))
        .collect()
}

pub fn burger_max_encode_ms() -> HashMap<u32, u32> {
    BURGER_MAX_ENCODE_MS
        .lock()
        .unwrap()
        .iter()
        .map(|(&k, &v)| (k as u32, v))
        .collect()
}

pub fn notify_video_frame_fetched_by_conn_id(""", "capture_fps_getter")
    patch(service, "        DISPLAY_CONN_IDS.lock().unwrap().remove(&self.display_idx);",
          """        DISPLAY_CONN_IDS.lock().unwrap().remove(&self.display_idx);
        BURGER_CAPTURE_FPS.lock().unwrap().remove(&self.display_idx);
        BURGER_MAX_ENCODE_MS.lock().unwrap().remove(&self.display_idx);""", "capture_fps_drop")
    patch(service, "    #[cfg(windows)]\n    let _win_timer_guard = WinTimerPeriodGuard::new(1);",
          """    #[cfg(windows)]
    let _win_timer_guard = WinTimerPeriodGuard::new(1);
    #[cfg(windows)]
    burger_boost_media_thread(1);""", "host_video_thread_priority")
    patch(service, "    let mut last_check_displays = time::Instant::now();",
          """    let mut last_check_displays = time::Instant::now();
    #[cfg(windows)]
    let mut last_desktop_check = time::Instant::now();""", "host_desktop_check_clock")
    patch(service, """        #[cfg(windows)]
        {
            if crate::platform::windows::desktop_changed()
                && !crate::portable_service::client::running()
            {
                bail!("Desktop changed");
            }
        }""",
          """        #[cfg(windows)]
        if last_desktop_check.elapsed() >= Duration::from_millis(250) {
            last_desktop_check = time::Instant::now();
            if crate::platform::windows::desktop_changed()
                && !crate::portable_service::client::running()
            {
                bail!("Desktop changed");
            }
        }""", "host_throttle_desktop_changed")
    patch(service, "    let (mut second_instant, mut send_counter) = (Instant::now(), 0);",
          """    let (mut second_instant, mut send_counter) = (Instant::now(), 0);
    let mut burger_capture_counter: usize = 0;
    let mut burger_max_encode_ms: u32 = 0;
    let mut burger_deadline = Instant::now();""", "pacing_clock")
    patch(service, """        check_qos(
            &mut encoder,
            &mut quality,
            &mut spf,
            client_record,
            &mut send_counter,
            &mut second_instant,
            &sp.name(),
        )?;""",
          """        check_qos(
            &mut encoder,
            &mut quality,
            &mut spf,
            client_record,
            &mut send_counter,
            &mut burger_capture_counter,
            &mut burger_max_encode_ms,
            &mut second_instant,
            display_idx,
            &sp.name(),
        )?;""", "check_qos_call")
    patch(service, """            Ok(frame) => {
                repeat_encode_counter = 0;
                if frame.valid() {""",
          """            Ok(frame) => {
                repeat_encode_counter = 0;
                if frame.valid() {
                    burger_capture_counter += 1;""", "count_captured_frame")
    patch(service, """                    let result = handle_one_frame(
                        display_idx,
                        &sp,
                        frame,
                        ms,
                        &mut encoder,
                        recorder.clone(),
                        &mut encode_fail_counter,
                        &mut first_frame,
                        &mut encoder_warmed_up,
                        capture_width,
                        capture_height,
                    )?;""",
          """                    let enc_start = Instant::now();
                    let result = handle_one_frame(
                        display_idx,
                        &sp,
                        frame,
                        ms,
                        &mut encoder,
                        recorder.clone(),
                        &mut encode_fail_counter,
                        &mut first_frame,
                        &mut encoder_warmed_up,
                        capture_width,
                        capture_height,
                    )?;
                    burger_max_encode_ms = burger_max_encode_ms.max(enc_start.elapsed().as_millis() as u32);""",
          "measure_encode_peak_ms")
    patch(service, """fn check_qos(
    encoder: &mut Encoder,
    ratio: &mut f32,
    spf: &mut Duration,
    client_record: bool,
    send_counter: &mut usize,
    second_instant: &mut Instant,
    name: &str,
) -> ResultType<()> {
    let mut video_qos = VIDEO_QOS.lock().unwrap();
    *spf = video_qos.spf();
    if *ratio != video_qos.ratio() {""",
          """fn check_qos(
    encoder: &mut Encoder,
    ratio: &mut f32,
    spf: &mut Duration,
    client_record: bool,
    send_counter: &mut usize,
    capture_counter: &mut usize,
    max_encode_ms: &mut u32,
    second_instant: &mut Instant,
    display_idx: usize,
    name: &str,
) -> ResultType<()> {
    let mut video_qos = VIDEO_QOS.lock().unwrap();
    *spf = video_qos.spf();
    allow_err!(encoder.set_framerate(video_qos.highest_fps().clamp(30, 144)));
    if *ratio != video_qos.ratio() {""", "check_qos_sync_fps")
    patch(service, """    if second_instant.elapsed() > Duration::from_secs(1) {
        *second_instant = Instant::now();
        video_qos.update_display_data(&name, *send_counter);
        *send_counter = 0;
    }""",
          """    if second_instant.elapsed() >= Duration::from_secs(1) {
        let sec = second_instant.elapsed().as_secs_f64().max(0.001);
        *second_instant = Instant::now();
        let cap_fps = (*capture_counter as f64 / sec).round() as u32;
        *capture_counter = 0;
        let enc_peak = std::mem::take(max_encode_ms);
        BURGER_CAPTURE_FPS.lock().unwrap().insert(display_idx, cap_fps);
        BURGER_MAX_ENCODE_MS.lock().unwrap().insert(display_idx, enc_peak);
        video_qos.update_display_data(&name, *send_counter);
        *send_counter = 0;
    }""", "check_qos_publish_capture_fps")
    patch(service, """        let elapsed = now.elapsed();
        // may need to enable frame(timeout)
        log::trace!("{:?} {:?}", time::Instant::now(), elapsed);
        if elapsed < spf {
            let remaining = spf - elapsed;
            if remaining > Duration::from_millis(2) {
                std::thread::sleep(remaining - Duration::from_millis(1));
            }
            while now.elapsed() < spf {
                std::thread::yield_now();
            }
        }""",
          """        burger_deadline += spf;
        let end = Instant::now();
        if end > burger_deadline {
            // Do not replay missed slots after a stall or an idle screen.
            burger_deadline = end;
        } else {
            let remaining = burger_deadline.duration_since(end);
            if remaining > Duration::from_millis(1) {
                std::thread::sleep(remaining - Duration::from_micros(850));
            }
            while Instant::now() < burger_deadline {
                std::thread::yield_now();
            }
        }""", "deadline_pacing")
    patch(service, "struct WinTimerPeriodGuard", "pub(crate) struct WinTimerPeriodGuard", "timer_visibility")
    patch(service, "impl WinTimerPeriodGuard {\n    fn new(", "impl WinTimerPeriodGuard {\n    pub(crate) fn new(", "timer_ctor")
    patch(service, """        unsafe {
            timeEndPeriod(self.0);
        }
    }
}""",
          """        unsafe {
            timeEndPeriod(self.0);
        }
    }
}

#[cfg(windows)]
pub(crate) fn burger_boost_media_thread(priority: i32) {
    #[link(name = "kernel32")]
    extern "system" {
        fn GetCurrentThread() -> *mut std::ffi::c_void;
        fn SetThreadPriority(hThread: *mut std::ffi::c_void, nPriority: i32) -> i32;
    }
    unsafe {
        SetThreadPriority(GetCurrentThread(), priority);
    }
}""", "media_thread_priority_helper")
    patch("src/server/portable_service.rs", "        let mut last_timeout_ms: i32 = 33;",
          """        // The shared-memory producer can run in a separate process.
        let _timer = crate::server::video_service::WinTimerPeriodGuard::new(1);
        crate::server::video_service::burger_boost_media_thread(1);
        let mut last_timeout_ms: i32 = 33;""", "portable_capture_timer")
    patch("src/client.rs", """    std::thread::spawn(move || {
        #[cfg(windows)]
        sync_cpu_usage();""",
          """    std::thread::spawn(move || {
        #[cfg(windows)]
        let _win_timer_guard = crate::server::video_service::WinTimerPeriodGuard::new(1);
        #[cfg(windows)]
        crate::server::video_service::burger_boost_media_thread(1);
        #[cfg(windows)]
        sync_cpu_usage();""", "client_decode_thread_1ms_timer_and_priority")

    # 8. Client auto-FPS control, lock-safe FPS rounding, recv/drop/GPU-render counters,
    #    and honest Windows IPv4 ICMP probe (never reports fake 0% or 100%).
    patch(io, "    idle_counter: usize,\n    inactive_counter: usize,",
          "    idle_counter: usize,\n    burger_busy: usize,\n    inactive_counter: usize,", "busy_samples")
    patch(io, """            if len > 4 && last_auto_fps > limited_fps || len > std::cmp::max(4, decode_fps / 2) {
                ctl.idle_counter = 0;
                return Some(false);
            }
            if len <= 2 {
                ctl.idle_counter += 1;
                if ctl.idle_counter >= 2 && last_auto_fps + 2 <= limited_fps {
                    return Some(true);
                }
            }
            if len > 2 {
                ctl.idle_counter = 0;
            }""",
          """            if len > 3 {
                ctl.idle_counter = 0;
                ctl.burger_busy = ctl.burger_busy.saturating_add(1);
                if len >= (decode_fps / 8).clamp(6, 18) || ctl.burger_busy >= 2 {
                    return Some(false);
                }
            } else {
                ctl.burger_busy = 0;
                if len <= 2 && ctl.inactive_counter == 0 {
                    ctl.idle_counter = ctl.idle_counter.saturating_add(1);
                    if ctl.idle_counter >= 2 && last_auto_fps < custom_fps {
                        ctl.idle_counter = 0;
                        return Some(true);
                    }
                } else {
                    ctl.idle_counter = 0;
                }
            }""", "queue_hysteresis")
    patch(io, """        let should_increase = !should_decrease && trendings.iter().any(|v| *v == Some(true));""",
          """        let should_increase = !should_decrease && max_queue_len <= 2
            && trendings.iter().any(|v| *v == Some(true));""", "all_queues_drained")
    patch(io, """            // limited_fps to ensure decoding is faster than encoding
            let mut auto_fps = limited_fps;
            if should_decrease && limited_fps < max_queue_len {
                auto_fps = limited_fps / 2;
            }
            if auto_fps < 1 {
                auto_fps = 1;
            }""",
          """            let auto_fps = burger_next_fps(
                custom_fps, last_auto_fps, limited_fps, max_queue_len, should_decrease,
            );""", "adaptive_target")
    patch(io, "pub struct Remote<T: InvokeUiSession> {",
          r"""fn burger_next_fps(requested: usize, last: Option<usize>, capacity: usize,
                   queued: usize, congested: bool) -> usize {
    let previous = last.unwrap_or(requested).min(requested);
    let next = if congested {
        let drain = if queued >= (capacity / 4).max(10) { 65 } else { 88 };
        (previous * drain / 100).min(capacity * 95 / 100)
    } else if last.is_some() {
        // Bounded probes above the estimated throughput, only on a drained queue.
        previous + (previous / 4).clamp(8, 30)
    } else {
        requested
    };
    next.clamp(5, requested)
}

// No ICMP on a guessed address, a KCP loopback tunnel, or a proxy wrapper.
// Probe only the connected IPv4 endpoint and only while the monitor is visible.
// Closing the session drops the sender and wakes the worker immediately.
#[cfg(windows)]
struct BurgerEcho {
    _stop: std::sync::mpsc::Sender<()>,
    ppm: Arc<AtomicUsize>,
}

#[cfg(windows)]
impl BurgerEcho {
    fn start(peer: &Stream) -> Option<Self> {
        use windows::Win32::{Foundation::GetLastError, NetworkManagement::IpHelper::{
            IcmpCreateFile, IcmpCloseHandle, IcmpSendEcho, ICMP_ECHO_REPLY, IP_REQ_TIMED_OUT,
        }};
        let Stream::Tcp(s) = peer else { return None; };
        let addr = s.0.get_ref().0.as_ref().burger_tcp()?.peer_addr().ok()?;
        let v4 = match addr.ip() {
            std::net::IpAddr::V4(ip) => ip,
            std::net::IpAddr::V6(ip) => ip.to_ipv4_mapped()?,
        };
        if v4.is_loopback() || v4.is_unspecified() || v4.is_multicast() || v4.is_broadcast() {
            return None;
        }
        let dest = u32::from_ne_bytes(v4.octets());
        let (tx, rx) = std::sync::mpsc::channel::<()>();
        let ppm = Arc::new(AtomicUsize::new(usize::MAX));
        let output = ppm.clone();
        std::thread::Builder::new().name("burger-echo".into()).spawn(move || {
            let Ok(handle) = (unsafe { IcmpCreateFile() }) else { return; };
            let mut samples = std::collections::VecDeque::<bool>::with_capacity(20);
            let mut has_reply = false;
            let payload = [0x42u8; 16];
            loop {
                let start = std::time::Instant::now();
                // Aligned space for ICMP_ECHO_REPLY, payload, and error data.
                let mut reply = [0u64; 32];
                let count = unsafe {
                    IcmpSendEcho(handle, dest, payload.as_ptr().cast(), payload.len() as u16,
                        None, reply.as_mut_ptr().cast(), std::mem::size_of_val(&reply) as u32, 600)
                };
                let sample = if count != 0 {
                    let header = unsafe { &*reply.as_ptr().cast::<ICMP_ECHO_REPLY>() };
                    if header.Status == 0 && header.Address == dest {
                        Some(true)
                    } else if header.Status == IP_REQ_TIMED_OUT {
                        Some(false)
                    } else { None }
                } else if unsafe { GetLastError() }.0 == IP_REQ_TIMED_OUT {
                    Some(false)
                } else { None };
                if let Some(success) = sample {
                    if samples.len() == 20 { samples.pop_front(); }
                    samples.push_back(success);
                    has_reply |= success;
                    let lost = samples.iter().filter(|&&ok| !ok).count();
                    let val = if has_reply && samples.len() >= 4 {
                        lost * 1_000_000 / samples.len()
                    } else { usize::MAX };
                    output.store(val, Ordering::Relaxed);
                } else {
                    samples.clear();
                    has_reply = false;
                    output.store(usize::MAX, Ordering::Relaxed);
                }
                let period = if !has_reply && samples.len() >= 5 { 3000 } else { 500 };
                let wait = Duration::from_millis(period).saturating_sub(start.elapsed());
                if !matches!(rx.recv_timeout(wait), Err(std::sync::mpsc::RecvTimeoutError::Timeout)) {
                    break;
                }
            }
            let _ = unsafe { IcmpCloseHandle(handle) };
        }).ok()?;
        Some(Self { _stop: tx, ppm })
    }
}

pub struct Remote<T: InvokeUiSession> {""", "echo_worker")
    patch(io, "                let mut fps_instant = Instant::now();",
          """                let mut fps_instant = Instant::now();
                #[cfg(windows)]
                let mut burger_echo: Option<BurgerEcho> = None;""", "echo_lifetime")
    patch(io, """                            let elapsed = fps_instant.elapsed().as_millis();
                            if elapsed < 1000 {
                                continue;
                            }
                            fps_instant = Instant::now();""",
          """                            let tick = Instant::now();
                            let elapsed = tick.duration_since(fps_instant).as_millis();
                            if elapsed < 500 {
                                continue;
                            }
                            fps_instant = tick;
                            #[cfg(windows)]
                            let echo_ppm = {
                                let visible = self.handler.lc.read().unwrap().get_toggle_option("show-quality-monitor");
                                if !visible || kcp.is_some() || !self.is_connected || self.video_threads.is_empty() {
                                    burger_echo = None;
                                } else if burger_echo.is_none() {
                                    burger_echo = BurgerEcho::start(&peer);
                                }
                                burger_echo.as_ref().and_then(|e| {
                                    let n = e.ppm.load(Ordering::Relaxed);
                                    (n <= 1_000_000).then_some(n as u32)
                                })
                            };
                            #[cfg(not(windows))]
                            let echo_ppm: Option<u32> = None;""", "echo_while_visible")
    patch(io, """                            let fps = self.video_threads.iter().map(|(k, v)| {
                                // Correcting the inaccuracy of status_timer
                                (k.clone(), (*v.frame_count.read().unwrap() as i32) * 1000 / elapsed as i32)
                            }).collect::<HashMap<usize, i32>>();
                            self.video_threads.iter().for_each(|(_, v)| {
                                *v.frame_count.write().unwrap() = 0;
                            });""",
          """                            let fps = self.video_threads.iter().map(|(&k, v)| {
                                // Take and reset under one lock. Rounding avoids a permanent
                                // 59 reading when 60 frames took 1001 milliseconds.
                                let n = std::mem::take(&mut *v.frame_count.write().unwrap());
                                (k, (n as f64 * 1000.0 / elapsed as f64).round() as i32)
                            }).collect::<HashMap<usize, i32>>();""", "count_without_race")
    patch(io, """                            self.handler.update_quality_status(QualityStatus {
                                speed: Some(speed),""",
          """                            let requested = self.handler.lc.read().unwrap().custom_fps.clone();
                            let requested = (*requested.lock().unwrap()).unwrap_or(60).clamp(5, 144);
                            let queued: HashMap<_, _> = self.video_threads.iter()
                                .map(|(&k, v)| (k, v.video_queue.read().unwrap().len())).collect();
                            let recv: HashMap<_, _> = self.video_threads.iter().map(|(&k, v)| {
                                let n = v.burger_recv_count.swap(0, Ordering::Relaxed);
                                (k, (n as f64 * 1000.0 / elapsed as f64).round() as u32)
                            }).collect();
                            let drops: HashMap<_, _> = self.video_threads.iter().map(|(&k, v)| {
                                (k, v.burger_drop_count.swap(0, Ordering::Relaxed))
                            }).collect();
                            let render: HashMap<_, _> = self.video_threads.iter().filter_map(|(&k, v)| {
                                let m = v.burger_render_mode.load(Ordering::Relaxed);
                                (m > 0).then_some((k, m))
                            }).collect();
                            let gaps: HashMap<_, _> = self.video_threads.iter().filter_map(|(&k, v)| {
                                let g = v.burger_max_gap_ms.swap(0, Ordering::Relaxed);
                                (g > 0).then_some((k, g))
                            }).collect();
                            let local_stats = serde_json::json!({
                                "selected": requested,
                                "requested": self.last_auto_fps.unwrap_or(requested),
                                "queue": queued,
                                "loss": echo_ppm,
                                "recv": recv,
                                "drop": drops,
                                "render": render,
                                "gap": gaps,
                            });
                            self.handler.update_quality_status(QualityStatus {
                                burger_local: Some(local_stats.to_string()),
                                speed: Some(speed),""", "report_client")
    patch(io, """                        Some(misc::Union::RefreshVideo(_)) => {
                            self.video_threads.iter().for_each(|(_, v)| {
                                *v.discard_queue.write().unwrap() = true;
                            });
                        }
                        Some(misc::Union::RefreshVideoDisplay(display)) => {
                            if let Some(v) = self.video_threads.get_mut(&(display as usize)) {
                                *v.discard_queue.write().unwrap() = true;
                            }
                        }""",
          """                        Some(misc::Union::RefreshVideo(_)) => {
                            self.video_threads.iter().for_each(|(_, v)| {
                                let dropped = v.video_queue.read().unwrap().len() as u32;
                                if dropped > 0 {
                                    v.burger_drop_count.fetch_add(dropped, Ordering::Relaxed);
                                }
                                *v.discard_queue.write().unwrap() = true;
                            });
                        }
                        Some(misc::Union::RefreshVideoDisplay(display)) => {
                            if let Some(v) = self.video_threads.get_mut(&(display as usize)) {
                                let dropped = v.video_queue.read().unwrap().len() as u32;
                                if dropped > 0 {
                                    v.burger_drop_count.fetch_add(dropped, Ordering::Relaxed);
                                }
                                *v.discard_queue.write().unwrap() = true;
                            }
                        }""", "count_refresh_drops")
    patch(io, """                    let Some(thread) = self.video_threads.get_mut(&display) else {
                        return true;
                    };
                    if Self::contains_key_frame(&vf) {
                        thread
                            .video_sender
                            .send(MediaData::VideoFrame(Box::new(vf)))
                            .ok();
                    } else {
                        let video_queue = thread.video_queue.read().unwrap();
                        if video_queue.force_push(vf).is_some() {
                            drop(video_queue);
                            self.handler.refresh_video(display as _);
                        } else {""",
          """                    let Some(thread) = self.video_threads.get_mut(&display) else {
                        return true;
                    };
                    thread.burger_recv_count.fetch_add(1, Ordering::Relaxed);
                    if Self::contains_key_frame(&vf) {
                        thread
                            .video_sender
                            .send(MediaData::VideoFrame(Box::new(vf)))
                            .ok();
                    } else {
                        let video_queue = thread.video_queue.read().unwrap();
                        if video_queue.force_push(vf).is_some() {
                            thread.burger_drop_count.fetch_add(1, Ordering::Relaxed);
                            drop(video_queue);
                            self.handler.refresh_video(display as _);
                        } else {""", "count_recv_and_overflow_drops")
    patch(io, """        let frame_count = Arc::new(RwLock::new(0));
        let discard_queue = Arc::new(RwLock::new(false));
        let video_thread = VideoThread {
            video_queue: video_queue.clone(),
            video_sender,
            decode_fps: decode_fps.clone(),
            frame_count: frame_count.clone(),
            fps_control: Default::default(),
            discard_queue: discard_queue.clone(),
        };""",
          """        let frame_count = Arc::new(RwLock::new(0));
        let burger_recv_count = Arc::new(std::sync::atomic::AtomicU32::new(0));
        let burger_drop_count = Arc::new(std::sync::atomic::AtomicU32::new(0));
        let burger_render_mode = Arc::new(std::sync::atomic::AtomicU8::new(0));
        let burger_max_gap_ms = Arc::new(std::sync::atomic::AtomicU32::new(0));
        let mut burger_last_frame: Option<Instant> = None;
        let discard_queue = Arc::new(RwLock::new(false));
        let video_thread = VideoThread {
            video_queue: video_queue.clone(),
            video_sender,
            decode_fps: decode_fps.clone(),
            frame_count: frame_count.clone(),
            burger_recv_count,
            burger_drop_count,
            burger_render_mode: burger_render_mode.clone(),
            burger_max_gap_ms: burger_max_gap_ms.clone(),
            fps_control: Default::default(),
            discard_queue: discard_queue.clone(),
        };""", "video_thread_init_counters")
    patch(io, """                *frame_count.write().unwrap() += 1;
                if pixelbuffer {""",
          """                *frame_count.write().unwrap() += 1;
                let frame_now = Instant::now();
                if let Some(prev) = burger_last_frame {
                    let gap = frame_now.duration_since(prev).as_millis() as u32;
                    if gap <= 500 {
                        burger_max_gap_ms.fetch_max(gap, Ordering::Relaxed);
                    }
                }
                burger_last_frame = Some(frame_now);
                burger_render_mode.store(if pixelbuffer { 1 } else { 2 }, Ordering::Relaxed);
                if pixelbuffer {""", "video_callback_render_mode")
    patch(io, """struct VideoThread {
    video_queue: Arc<RwLock<ArrayQueue<VideoFrame>>>,
    video_sender: MediaSender,
    decode_fps: Arc<RwLock<Option<usize>>>,
    frame_count: Arc<RwLock<usize>>,
    discard_queue: Arc<RwLock<bool>>,
    fps_control: FpsControl,
}""",
          """struct VideoThread {
    video_queue: Arc<RwLock<ArrayQueue<VideoFrame>>>,
    video_sender: MediaSender,
    decode_fps: Arc<RwLock<Option<usize>>>,
    frame_count: Arc<RwLock<usize>>,
    burger_recv_count: Arc<std::sync::atomic::AtomicU32>,
    burger_drop_count: Arc<std::sync::atomic::AtomicU32>,
    burger_render_mode: Arc<std::sync::atomic::AtomicU8>,
    burger_max_gap_ms: Arc<std::sync::atomic::AtomicU32>,
    discard_queue: Arc<RwLock<bool>>,
    fps_control: FpsControl,
}""", "video_thread_fields")
    patch(io, """            VideoThread {
                video_queue: Arc::new(RwLock::new(ArrayQueue::new(client::VIDEO_QUEUE_SIZE))),
                video_sender,
                decode_fps: Arc::new(RwLock::new(Some(23))),
                frame_count: Default::default(),
                discard_queue: Default::default(),
                fps_control: Default::default(),
            },""",
          """            VideoThread {
                video_queue: Arc::new(RwLock::new(ArrayQueue::new(client::VIDEO_QUEUE_SIZE))),
                video_sender,
                decode_fps: Arc::new(RwLock::new(Some(23))),
                frame_count: Default::default(),
                burger_recv_count: Default::default(),
                burger_drop_count: Default::default(),
                burger_render_mode: Default::default(),
                burger_max_gap_ms: Default::default(),
                discard_queue: Default::default(),
                fps_control: Default::default(),
            },""", "test_video_thread_fields")
    patch(io, "    async fn manual_fps_update_allows_the_same_automatic_limit_again() {",
          "    async fn manual_fps_update_survives_a_slow_estimate_with_empty_queue() {", "test_name")
    patch(io, "in [(None, 20), (Some(90), 90), (None, 20)] {",
          "in [(None, 60), (Some(90), 90), (None, 90)] {", "test_requests")
    patch("src/client/helper.rs", "pub struct QualityStatus {",
          """pub struct QualityStatus {
    pub burger_local: Option<String>,
    pub burger_host: Option<String>,""", "quality_fields")
    patch("src/ui_session_interface.rs", "                delay: Some(t.last_delay as _),",
          """                burger_host: Some(serde_json::json!({
                    "cap": t.burger_qos_fps,
                    "sent": &t.burger_sent_fps,
                    "capture": &t.burger_capture_fps,
                    "encode": &t.burger_max_encode_ms,
                    "hz": &t.burger_panel_hz,
                    "retrans": t.burger_retrans_ppm_plus_one.checked_sub(1),
                    "rtt": t.burger_tcp_rtt_ms_plus_one.checked_sub(1),
                    "loss_events": t.burger_tcp_loss_events_plus_one.checked_sub(1),
                }).to_string()),
                delay: Some(t.last_delay as _),""", "report_host")
    patch("src/flutter.rs", '                ("speed", &status.speed.map_or(NULL, |it| it)),',
          """                ("burger_local", &status.burger_local.unwrap_or_default()),
                ("burger_host", &status.burger_host.unwrap_or_default()),
                ("speed", &status.speed.map_or(NULL, |it| it)),""", "quality_event")

    # 9. Flutter monitor history & 60s real-time performance chart (no bridge ABI change).
    patch(model, "class QualityMonitorData {", r"""// A local tick and a TestDelay arrive separately. Only the local tick
// appends a point. Expire unanswered probes instead of plotting false zeroes.
class BurgerSample {
  final int timeMs;
  final List<double?> values;
  final int? selected, requested, cap, hz, queue, sent, target;
  final int? capture, recv, drop, tcpRtt, renderMode, gapMs, encodeMs, lossEvents;
  final bool allDisplays;

  BurgerSample(this.timeMs, this.values,
      {this.selected, this.requested, this.cap, this.hz, this.queue,
      this.sent, this.target, this.capture, this.recv, this.drop,
      this.tcpRtt, this.renderMode, this.gapMs, this.encodeMs, this.lossEvents,
      this.allDisplays = false});
}

class BurgerHistory {
  final _clock = Stopwatch()..start();
  final List<BurgerSample> points = [];
  Map<String, dynamic> _host = const {};
  int? _lastProbe, _display;
  int? _delay, _target;
  bool? direct;
  String transport = '';

  void reset(bool isDirect, String path) {
    points.clear();
    _host = const {};
    _lastProbe = _display = _delay = _target = null;
    direct = isDirect;
    transport = path;
  }

  void ingest(Map<String, dynamic> event, int display, {int? atMs}) {
    final now = atMs ?? _clock.elapsedMilliseconds;
    Map<String, dynamic> decode(String field) {
      final text = event[field];
      if (text is! String || text.isEmpty) return const {};
      try {
        final obj = jsonDecode(text);
        if (obj is Map<String, dynamic>) return obj;
      } on FormatException {
        return const {};
      }
      return const {};
    }

    int? number(dynamic value) {
      final n = int.tryParse('$value');
      return n != null && n >= 0 ? n : null;
    }

    double? percent(dynamic value) {
      final ppm = number(value);
      return ppm != null && ppm <= 1000000 ? ppm / 10000 : null;
    }

    final multi = display == kAllDisplayValue;
    int? forDisplay(dynamic map, {bool sumMulti = false}) {
      if (map is! Map) return null;
      if (!multi) return number(map['$display']);
      final counts = map.values.map(number).whereType<int>();
      if (counts.isEmpty) return null;
      return sumMulti ? counts.reduce((a, b) => a + b) : counts.reduce(max);
    }

    final delay = number(event['delay']);
    if (delay != null) {
      _host = decode('burger_host');
      _delay = delay > 0 ? delay : null;
      _target = number(event['target_bitrate']);
      _lastProbe = now;
    }
    final speed = event['speed'];
    if (speed is! String || speed.isEmpty) return;
    if (_display != display) {
      _display = display;
      points.clear();
    }
    final local = decode('burger_local');
    final recent = _lastProbe != null && now - _lastProbe! <= 2500;
    final host = recent ? _host : const <String, dynamic>{};
    final kb = double.tryParse(speed.replaceFirst(RegExp(r'kB/s$'), ''));
    final cap = number(host['cap']);
    points.add(BurgerSample(now, [
      forDisplay(decode('fps'))?.toDouble(),
      recent ? _delay?.toDouble() : null,
      percent(local['loss']),
      percent(host['retrans']),
      kb != null && kb.isFinite && kb >= 0 ? kb * 8192 / 1000000 : null,
    ],
      selected: number(local['selected']),
      requested: number(local['requested']),
      cap: cap == 0 ? null : cap,
      sent: forDisplay(host['sent']),
      capture: forDisplay(host['capture']),
      encodeMs: forDisplay(host['encode']),
      recv: forDisplay(local['recv']),
      drop: forDisplay(local['drop'], sumMulti: true),
      gapMs: forDisplay(local['gap']),
      tcpRtt: number(host['rtt']),
      lossEvents: number(host['loss_events']),
      renderMode: forDisplay(local['render']),
      hz: multi ? null : forDisplay(host['hz']),
      queue: forDisplay(local['queue'], sumMulti: true),
      target: recent ? _target : null,
      allDisplays: multi,
    ));
    points.removeWhere((p) => now - p.timeMs > 60000);
    if (points.length > 125) points.removeRange(0, points.length - 125);
  }
}

class QualityMonitorData {""", "history")
    patch(model, "  final _data = QualityMonitorData();",
          """  final burgerHistory = BurgerHistory();
  var _data = QualityMonitorData();

  void burgerReset(bool direct, String transport) {
    burgerHistory.reset(direct, transport);
    _data = QualityMonitorData();
    if (_show) notifyListeners();
  }""", "history_per_session")
    patch(model, "      } else if (name == 'connection_ready') {",
          """      } else if (name == 'connection_ready') {
        parent.target?.qualityMonitorModel.burgerReset(
            evt['direct'] == 'true', evt['stream_type'] ?? '');""", "reset_on_reconnect")
    patch(model, """      if (evt.containsKey('chroma') && (evt['chroma'] as String).isNotEmpty) {
        _data.chroma = evt['chroma'];
      }
      notifyListeners();""",
          """      if (evt.containsKey('chroma') && (evt['chroma'] as String).isNotEmpty) {
        _data.chroma = evt['chroma'];
      }
      burgerHistory.ingest(evt, parent.target?.ffiModel.pi.currentDisplay ?? 0);
      if (_show && (evt['speed'] ?? '').isNotEmpty) notifyListeners();""", "merge_samples")
    patch(overlay, "import 'package:provider/provider.dart';\n", "", "provider_import")
    patch(overlay, "import 'package:auto_size_text/auto_size_text.dart';\n", "", "imports")
    patch(overlay, r"""class QualityMonitor extends StatelessWidget {
  final QualityMonitorModel qualityMonitorModel;
  QualityMonitor(this.qualityMonitorModel);

  Widget _row(String info, String? value, {Color? rightColor}) {
    return Row(
      children: [
        Expanded(
            flex: 8,
            child: AutoSizeText(info,
                style: TextStyle(color: Color.fromARGB(255, 210, 210, 210)),
                textAlign: TextAlign.right,
                maxLines: 1)),
        Spacer(flex: 1),
        Expanded(
            flex: 8,
            child: AutoSizeText(value ?? '',
                style: TextStyle(color: rightColor ?? Colors.white),
                maxLines: 1)),
      ],
    );
  }

  @override
  Widget build(BuildContext context) => ChangeNotifierProvider.value(
      value: qualityMonitorModel,
      child: Consumer<QualityMonitorModel>(
          builder: (context, qualityMonitorModel, child) => qualityMonitorModel
                  .show
              ? Container(
                  constraints: BoxConstraints(maxWidth: 200),
                  padding: const EdgeInsets.all(8),
                  color: MyTheme.canvasColor.withAlpha(150),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      _row("Speed", qualityMonitorModel.data.speed ?? '-'),
                      _row("FPS", qualityMonitorModel.data.fps ?? '-'),
                      // let delay be 0 if fps is 0
                      _row(
                          "Delay",
                          "${qualityMonitorModel.data.delay == null ? '-' : (qualityMonitorModel.data.fps ?? "").replaceAll(' ', '').replaceAll('0', '').isEmpty ? 0 : qualityMonitorModel.data.delay}ms",
                          rightColor: Colors.green),
                      _row("Target Bitrate",
                          "${qualityMonitorModel.data.targetBitrate ?? '-'}kb"),
                      _row(
                          "Codec", qualityMonitorModel.data.codecFormat ?? '-'),
                      _row("Chroma", qualityMonitorModel.data.chroma ?? '-'),
                      if (qualityMonitorModel.webrtcTransport != null)
                        _row("Transport",
                            qualityMonitorModel.webrtcTransport!),
                    ],
                  ),
                )
              : const SizedBox.shrink()));
}""", r"""class QualityMonitor extends StatelessWidget {
  final QualityMonitorModel qualityMonitorModel;
  const QualityMonitor(this.qualityMonitorModel, {super.key});

  @override
  Widget build(BuildContext context) => AnimatedBuilder(
    animation: qualityMonitorModel,
    builder: (context, _) {
      final model = qualityMonitorModel;
      if (!model.show) return const SizedBox.shrink();
      final h = model.burgerHistory;
      final d = model.data;
      final bounds = MediaQuery.sizeOf(context);
      final width = (bounds.width - 24).clamp(1.0, 326.0).toDouble();
      final height = (bounds.height - 64).clamp(1.0, 304.0).toDouble();
      final zh = localeName.toString().toLowerCase().startsWith('zh') ||
          translate('Show quality monitor').contains('质量');
      String label(String chinese, String english) => zh ? chinese : english;
      final route = h.direct == null ? '' :
          (h.direct! ? label('直连', 'Direct') : label('中继', 'Relay'));
      final transport = model.webrtcTransport ?? h.transport;
      final header = [route, transport].where((s) => s.isNotEmpty).join('  ');
      final last = h.points.isEmpty ? null : h.points.last;
      final render = last?.renderMode == 2 ? 'GPU' : last?.renderMode == 1 ? 'CPU' : null;
      final format = [d.codecFormat, d.chroma, render]
          .whereType<String>().where((v) => v.isNotEmpty && v != '-').join('  ');
      return IgnorePointer(
        child: ConstrainedBox(
          constraints: BoxConstraints(maxWidth: width, maxHeight: height),
          child: FittedBox(fit: BoxFit.scaleDown, alignment: Alignment.topRight,
            child: RepaintBoundary(
              child: CustomPaint(size: const Size(326, 304), painter: _BurgerChart(
                List<BurgerSample>.of(h.points), header, format, zh,
                h.direct == false, d.fps ?? '')),
            ),
          ),
        ),
      );
    },
  );
}

class _BurgerChart extends CustomPainter {
  final List<BurgerSample> samples;
  final String route, format, displayFps;
  final bool zh, relayed;
  _BurgerChart(this.samples, this.route, this.format, this.zh, this.relayed, this.displayFps);

  static const _colors = [
    Color(0xff65dbff), Color(0xffffb172), Color(0xffff788b),
    Color(0xffc4a2ff), Color(0xff50dfb5),
  ];
  static const _white = Color(0xfff6f7fb);
  static const _light = Color(0xffcfd8e6);
  static const _muted = Color(0xffafbacb);
  static const _grid = Color(0xff343b48);

  @override
  void paint(Canvas canvas, Size size) {
    const x0 = 116.0, x1 = 311.0, dy = 38.0;
    String t(String cn, String en) => zh ? cn : en;
    void text(String s, double x, double y, double font, Color color,
        {double align = 0, double maxWidth = 303, bool bold = false}) {
      final p = TextPainter(
        text: TextSpan(text: s, style: TextStyle(
          fontSize: font, height: 1.1, color: color,
          fontWeight: bold ? FontWeight.w600 : FontWeight.w400,
          fontFamily: 'Segoe UI', fontFamilyFallback: const ['Microsoft YaHei UI', 'Roboto'])),
        textDirection: TextDirection.ltr, maxLines: 1, ellipsis: '…',
      )..layout(maxWidth: maxWidth);
      p.paint(canvas, Offset(x - align * p.width, y - p.height / 2));
      p.dispose();
    }

    final card = RRect.fromRectAndRadius(
        Offset.zero & size, const Radius.circular(10));
    canvas.drawRRect(card, Paint()..color = const Color(0xed10141d));
    canvas.drawRRect(card.deflate(.5), Paint()..color = const Color(0x405d6b81)
        ..style = PaintingStyle.stroke);
    final ruler = Paint()..color = _grid..strokeWidth = .7;
    final last = samples.isEmpty ? null : samples.last;
    text(route, 13, 16, 12, _white, bold: true, maxWidth: 146);
    text(format, 313, 16, 11.5, _muted, align: 1, maxWidth: 152);
    canvas.drawLine(const Offset(12, 30), const Offset(314, 30), ruler);
    final hasIcmp = samples.any((p) => p.values[2] != null);
    final labels = [
      last?.allDisplays == true ? t('解码峰值', 'Max FPS') : t('解码帧率', 'Decode'),
      t('往返延迟', 'Delay'),
      hasIcmp
          ? (relayed ? t('中继探测丢包', 'Relay loss') : t('探测丢包', 'Ping loss'))
          : t('卡顿峰值', 'Frame gap'),
      relayed ? t('主机到中继重传', 'Host retry') : t('TCP 重传', 'TCP retry'),
      t('接收速度', 'Receive'),
    ];
    final units = ['FPS', 'ms', hasIcmp ? '%' : 'ms', '%', 'Mbps'];
    final floors = [60.0, 25.0, hasIcmp ? 5.0 : 50.0, 1.0, 5.0];
    double? rowVal(BurgerSample p, int row) =>
        (row == 2 && !hasIcmp) ? p.gapMs?.toDouble() : p.values[row];
    for (int row = 0; row < 5; row++) {
      final color = _colors[row];
      final top = 38.0 + row * dy;
      final bottom = top + 28;
      double peak = floors[row];
      for (final point in samples) {
        final n = rowVal(point, row);
        if (n != null && n > peak) peak = n;
      }
      final scale = row == 0
          ? (peak <= 60 ? 60.0 : peak <= 120 ? 120.0 : peak <= 144 ? 144.0 : peak.ceilToDouble())
          : const [1.0, 2.0, 5.0, 10.0, 20.0, 25.0, 50.0, 100.0, 200.0, 500.0, 1000.0]
              .firstWhere((n) => n >= peak, orElse: () => peak.ceilToDouble());
      final value = last == null ? null : rowVal(last, row);
      final decimals = (row < 2 || (row == 2 && !hasIcmp)) ? 0 : row == 3 ? 2 : 1;
      final formatted = value == null ? '—' : value.toStringAsFixed(decimals);
      text(labels[row], 13, top + 5, 10.5, _muted, maxWidth: 78);
      text('$formatted ${units[row]}', 13, bottom - 5, 13.5,
          value == null ? _muted : color, bold: true, maxWidth: 80);
      text(scale.toInt().toString(), x0 - 6, top + 3, 9.5, _muted, align: 1, maxWidth: 23);
      text('0', x0 - 6, bottom - 3, 9.5, _muted, align: 1);
      canvas.drawLine(Offset(x0, top), Offset(x1, top), ruler);
      canvas.drawLine(Offset(x0, bottom), Offset(x1, bottom), ruler);
      for (var k = 0; k <= 4; k++) {
        final x = x0 + (x1 - x0) * k / 4;
        canvas.drawLine(Offset(x, top), Offset(x, bottom), ruler);
        if (row == 4) {
          text(k == 4 ? t('现在', 'Now') : '−${60 - k * 15}s',
              x, bottom + 13, 10, _muted, align: k == 4 ? .8 : .5);
        }
      }

      final line = Paint()..color = color..strokeWidth = 1.6
        ..strokeJoin = StrokeJoin.round..strokeCap = StrokeCap.round
        ..style = PaintingStyle.stroke;
      final path = Path();
      Offset? end;
      int? previous;
      bool any = false;
      for (final p in samples) {
        final v = rowVal(p, row);
        if (v == null) {
          previous = null;
          end = null;
          continue;
        }
        any = true;
        final x = x1 - (last!.timeMs - p.timeMs) * (x1 - x0) / 60000;
        final y = bottom - v / scale * (bottom - top);
        end = Offset(x, y);
        if (previous == null || p.timeMs - previous > 2100) {
          path.moveTo(x, y);
          canvas.drawCircle(end, 1.1, Paint()..color = color);
        } else {
          path.lineTo(x, y);
        }
        previous = p.timeMs;
      }
      canvas.drawPath(path, line);
      if (end != null) canvas.drawCircle(end, 2.5, Paint()..color = color);
      if (!any) {
        final hint = row == 2 ? t('画面静止 / 无帧间隔', 'Idle / no gap') :
            row == 3 ? t('暂无发送端数据', 'No sender data') : '—';
        text(hint, (x0 + x1) / 2, top + 14, 10, _muted, align: .5);
      }
    }
    canvas.drawLine(const Offset(12, 239), const Offset(314, 239), ruler);
    String numOrDash(int? n) => n?.toString() ?? '—';
    const cols = [13.0, 88.0, 163.0, 240.0];
    final rates = [last?.selected, last?.requested, last?.cap, last?.sent];
    final titles = zh ? ['设置', '请求', '上限', '发送'] : ['Set', 'Ask', 'QoS', 'Sent'];
    for (int i = 0; i < 4; i++) {
      text('${titles[i]} ${numOrDash(rates[i])}', cols[i], 252, 11.2, _white, maxWidth: 72);
    }
    final encText = last?.encodeMs == null ? '—' : '${last!.encodeMs}ms';
    final retxText = last?.lossEvents == null ? '—' : (zh ? '${last!.lossEvents}次' : '${last!.lossEvents}');
    final pipe = [
      '${t("采集", "Capt")} ${numOrDash(last?.capture)}',
      '${t("接收", "Recv")} ${numOrDash(last?.recv)}',
      '${t("编码", "Enc")} $encText',
      '${t("重传", "Retx")} $retxText',
    ];
    for (int i = 0; i < 4; i++) {
      text(pipe[i], cols[i], 271, 10.6, _light, maxWidth: i == 3 ? 74 : 72);
    }
    final rate = last?.target;
    final target = rate == null || rate == 0 ? '—' : '${(rate / 1000).toStringAsFixed(1)}M';
    final panel = last?.allDisplays == true ? displayFps :
        '${t("屏幕", "Hz")} ${numOrDash(last?.hz)}${zh ? "Hz" : ""}';
    final qd = '${t("队", "Q")}${numOrDash(last?.queue)} ${t("丢", "D")}${numOrDash(last?.drop)}';
    final rttText = last?.tcpRtt == null ? '—' : '${last!.tcpRtt}ms';
    text(panel, 13, 290, 10.5, _muted, maxWidth: 80);
    text(qd, 96, 290, 10.5, _muted, maxWidth: 68);
    text('TCP $rttText', 168, 290, 10.5, _muted, maxWidth: 68);
    text('${t("目标", "Tgt")} $target', 313, 290, 10.5, _muted, align: 1, maxWidth: 78);
  }

  @override
  bool shouldRepaint(_BurgerChart old) =>
      old.samples.lastOrNull != samples.lastOrNull || old.route != route ||
      old.format != format || old.zh != zh || old.relayed != relayed ||
      old.displayFps != displayFps;
}""", "quality_chart")
# END BURGER STREAM MONITOR


def apply_burger_audio_sync() -> None:
    """Keep live desktop sound near the decoded video while preserving voice and old peers."""
    def patch(rel, old, new, label):
        replace_exact(pathlib.Path(rel), old, new, "av_" + label)

    proto = "libs/base/protos/message.proto"
    client = "src/client.rs"
    io = "src/client/io_loop.rs"
    video = "src/server/video_service.rs"
    sound = "src/server/audio_service.rs"

    # An independent, monotonic host clock for both media types. Never alter
    # codec PTS or compare wall clocks between machines. Zero means unavailable.
    patch(proto, "  int32 display = 14;\n}",
          "  int32 display = 14;\n  uint64 burger_media_ms = 101;\n}", "video_time")
    patch(proto, "message AudioFrame { \n  bytes data = 1; \n}",
          "message AudioFrame {\n  bytes data = 1;\n  uint64 burger_media_ms = 101;\n}", "audio_time")
    patch("src/server.rs", "pub mod audio_service;",
          """pub mod audio_service;

pub(crate) fn burger_media_ms() -> u64 {
    static START: std::sync::OnceLock<std::time::Instant> = std::sync::OnceLock::new();
    START.get_or_init(std::time::Instant::now).elapsed().as_millis() as u64 + 1
}""", "host_clock")
    patch(video, "    let first = *first_frame;",
          """    let burger_media_ms = crate::server::burger_media_ms();
    let first = *first_frame;""", "video_encoder_clock")
    patch(video, "            vf.display = display as _;",
          """            vf.display = display as _;
            vf.burger_media_ms = burger_media_ms;""", "video_stamp")
    patch(sound, "    if !encoder.should_encode(data) {",
          """    let burger_media_ms = crate::server::burger_media_ms();
    if !encoder.should_encode(data) {""", "audio_encoder_clock")
    patch(sound, "                        msg_out.set_audio_frame(AudioFrame {\n                            data: data.into(),",
          """                        msg_out.set_audio_frame(AudioFrame {
                            burger_media_ms: burger_media_ms
                                .saturating_sub(((n - 1 - i) as u64) * 10).max(1),
                            data: data.into(),""", "android_audio_stamp")
    patch(sound, "            msg_out.set_audio_frame(AudioFrame {\n                data: data.into(),",
          """            msg_out.set_audio_frame(AudioFrame {
                burger_media_ms,
                data: data.into(),""", "desktop_audio_stamp")
    patch("src/server/connection.rs", """                    if latency > 1000 {
                        match &msg.union {
                            Some(message::Union::AudioFrame(_)) => {""",
          """                    let audio_limit_ms = if !conn.voice_calling && conn.is_authed_remote_conn() {
                        100
                    } else {
                        1000
                    };
                    if latency > audio_limit_ms {
                        match &msg.union {
                            Some(message::Union::AudioFrame(_)) => {""", "drop_stale_desktop_sound")

    patch(client, "/// Audio handler for the [`Client`].",
          r"""// Per-connection phase reference. A missing timestamp, a frozen or
// idle desktop, or a distant timestamp falls back to the bounded PCM policy.
#[derive(Default)]
pub struct BurgerAvClock {
    video: Mutex<Option<(u64, std::time::Instant)>>,
    voice: std::sync::atomic::AtomicBool,
    #[cfg(not(target_os = "linux"))]
    pcm: Mutex<Option<(std::sync::Weak<Mutex<ringbuf::HeapRb<f32>>>, usize)>>,
}

impl BurgerAvClock {
    fn decoded(&self, stamp: u64) {
        if stamp == 0 { return; }
        let now = std::time::Instant::now();
        let mut slot = self.video.lock().unwrap();
        if let Some((last, when)) = *slot {
            // Multiple display decoders may complete out of order.
            if stamp < last && now.duration_since(when).as_millis() < 120 { return; }
        }
        *slot = Some((stamp, now));
    }

    fn target_ms(&self, audio: u64) -> usize {
        if audio == 0 { return 36; }
        let Some((video, when)) = *self.video.lock().unwrap() else { return 36; };
        let aged = when.elapsed().as_millis() as u64;
        if aged > 120 || audio.abs_diff(video) > 250 { return 36; }
        // A small tolerance covers encoder framing and callback granularity.
        // Do not make audio wait for a stalled video decoder.
        let lead = audio as i128 - video as i128 - aged.min(20) as i128;
        (32 + lead).clamp(20, 55) as usize
    }

    pub(crate) fn audio_ms(&self) -> Option<u32> {
        #[cfg(not(target_os = "linux"))]
        {
            if self.voice.load(std::sync::atomic::Ordering::Relaxed) { return None; }
            let (weak, rate) = self.pcm.try_lock().ok()?.clone()?;
            let queue = weak.upgrade()?;
            let count = queue.try_lock().ok()?.occupied_len();
            return Some(((count * 1000 + rate / 2) / rate.max(1)) as u32);
        }
        #[cfg(target_os = "linux")]
        None
    }
}

/// Audio handler for the [`Client`].""", "session_clock")
    patch(io, "    audio_sender: MediaSender,",
          """    audio_sender: MediaSender,
    burger_av: Arc<crate::client::BurgerAvClock>,""", "session_av")
    patch(io, """        Self {
            handler,
            audio_sender: crate::client::start_audio_thread(),""",
          """        let burger_av = Arc::new(crate::client::BurgerAvClock::default());
        Self {
            handler,
            audio_sender: crate::client::start_audio_thread_with_clock(Some(burger_av.clone())),
            burger_av,""", "audio_session")
    patch(io, """                    if !self.handler.lc.read().unwrap().disable_audio.v {
                        self.audio_sender""",
          """                    if !self.handler.lc.read().unwrap().disable_audio.v {
                        self.burger_av.voice.store(self.stop_voice_call_sender.is_some(),
                            std::sync::atomic::Ordering::Relaxed);
                        self.audio_sender""", "voice_preserve")
    patch(io, """        crate::client::start_video_thread(
            self.handler.clone(),""",
          """        crate::client::start_video_thread(
            self.handler.clone(),
            self.burger_av.clone(),""", "video_session")
    patch(client, """pub fn start_video_thread<F, T>(
    session: Session<T>,""",
          """pub fn start_video_thread<F, T>(
    session: Session<T>,
    burger_av: Arc<BurgerAvClock>,""", "decoder_clock")
    patch(client, """                            match handler.handle_frame(vf, &mut pixelbuffer, &mut tmp_chroma) {
                                Ok(true) => {
                                    video_callback(""",
          """                            let burger_stamp = vf.burger_media_ms;
                            match handler.handle_frame(vf, &mut pixelbuffer, &mut tmp_chroma) {
                                Ok(true) => {
                                    burger_av.decoded(burger_stamp);
                                    video_callback(""", "decoded_reference")
    patch(client, "pub fn start_audio_thread() -> MediaSender {",
          """pub fn start_audio_thread() -> MediaSender {
    start_audio_thread_with_clock(None)
}

fn start_audio_thread_with_clock(av: Option<Arc<BurgerAvClock>>) -> MediaSender {""",
          "voice_thread")
    patch(client, "                        audio_handler.handle_frame(*af);",
          """                        if let Some(clock) = av.as_deref()
                            .filter(|clock| !clock.voice.load(std::sync::atomic::Ordering::Relaxed)) {
                            audio_handler.handle_timed_frame(*af, Some(clock));
                        } else {
                            audio_handler.handle_frame(*af);
                        }""", "remote_playback")
    patch(client, "    pub fn handle_frame(&mut self, frame: AudioFrame) {",
          """    pub fn handle_frame(&mut self, frame: AudioFrame) {
        self.handle_timed_frame(frame, None);
    }

    fn handle_timed_frame(&mut self, frame: AudioFrame, clock: Option<&BurgerAvClock>) {""",
          "timed_playback")
    patch(client, "                self.audio_buffer.append_pcm(&buffer);",
          """                if let Some(clock) = clock {
                    let mut buffer = buffer;
                    self.audio_buffer.append_desktop_pcm(&mut buffer, self.device_channel as usize,
                        self.sample_rate.1 as usize, clock, frame.burger_media_ms);
                } else {
                    self.audio_buffer.append_pcm(&buffer);
                }""", "desktop_queue")
    patch(client, "    fn try_shrink(&mut self, having: usize) {",
          r"""    fn append_desktop_pcm(&self, pcm: &mut [f32], channels: usize, hz: usize,
                          clock: &BurgerAvClock, stamp: u64) {
        if channels == 0 || hz == 0 { return; }
        let frames = pcm.len() / channels;
        if frames == 0 { return; }
        let target = hz * clock.target_ms(stamp) / 1000;
        {
            let mut slot = clock.pcm.lock().unwrap();
            *slot = Some((Arc::downgrade(&self.0), hz * channels));
        }
        // The real-time output callback never waits for either clock or PCM.
        // Compress only surplus packets, without holding the PCM lock.
        let queued = self.0.lock().unwrap().occupied_len() / channels;
        let total = queued + frames;
        let hard = (hz * 80 / 1000).max(target + hz * 32 / 1000);
        let gently = total > target + hz * 10 / 1000 && total <= hard;
        let kept = if gently && frames >= 67 {
            // Spread ~1.5% catch-up across one block, preserving both endpoints
            // and using identical phase on every output channel.
            let out = frames - frames * 15 / 1000;
            for i in 1..out {
                let pos = i * (frames - 1);
                let a = pos / (out - 1);
                let b = (a + 1).min(frames - 1);
                let w = (pos % (out - 1)) as f32 / (out - 1) as f32;
                for ch in 0..channels {
                    pcm[i * channels + ch] =
                        pcm[a * channels + ch] * (1.0 - w) + pcm[b * channels + ch] * w;
                }
            }
            out
        } else {
            frames
        };
        let mut queue = self.0.lock().unwrap();
        let before = queue.occupied_len() / channels;
        if before + kept > hard {
            // Drop complete old frames only. The existing output writer fades
            // over the discontinuity instead of jumping to the next sample.
            let skip = before.saturating_sub(target.saturating_sub(kept));
            if skip != 0 {
                queue.skip(skip * channels);
                self.signal_discontinuity();
            }
        }
        queue.push_slice_overwrite(&pcm[..kept * channels]);
    }

    fn try_shrink(&mut self, having: usize) {""", "bounded_desktop_pcm")


def apply_burger_video_pacing() -> None:
    """Keep capture on a stable cadence without adding encoder work to the frame period."""
    service = pathlib.Path("src/server/video_service.rs")

    def patch(old, new, label):
        replace_exact(service, old, new, "video13_" + label)

    # One auto-reset high-resolution timer per video service. Older Windows
    # versions fall back to the existing 1 ms clock request and sleep.
    patch("struct VideoFrameController {", r"""#[cfg(windows)]
struct BurgerFrameTimer(*mut std::ffi::c_void);

#[cfg(windows)]
impl BurgerFrameTimer {
    fn new() -> Self {
        #[link(name = "kernel32")]
        extern "system" {
            fn CreateWaitableTimerExW(
                attrs: *const std::ffi::c_void, name: *const u16, flags: u32, access: u32,
            ) -> *mut std::ffi::c_void;
        }
        const HIGH_RESOLUTION: u32 = 2;
        const SYNCHRONIZE: u32 = 0x00100000;
        const TIMER_MODIFY_STATE: u32 = 2;
        Self(unsafe { CreateWaitableTimerExW(
            std::ptr::null(), std::ptr::null(), HIGH_RESOLUTION, SYNCHRONIZE | TIMER_MODIFY_STATE,
        ) })
    }

    fn wait(&self, time: Duration) -> bool {
        if self.0.is_null() || time.is_zero() {
            return false;
        }
        #[link(name = "kernel32")]
        extern "system" {
            fn SetWaitableTimer(
                timer: *mut std::ffi::c_void, due: *const i64, period: i32,
                callback: *const std::ffi::c_void, arg: *mut std::ffi::c_void, resume: i32,
            ) -> i32;
            fn WaitForSingleObject(handle: *mut std::ffi::c_void, timeout: u32) -> u32;
        }
        // Negative values are relative deadlines in 100 ns units.
        let due = -((time.as_nanos() / 100).max(1) as i64);
        unsafe {
            SetWaitableTimer(self.0, &due, 0, std::ptr::null(), std::ptr::null_mut(), 0) != 0
                && WaitForSingleObject(self.0, time.as_millis() as u32 + 2) == 0
        }
    }
}

#[cfg(windows)]
impl Drop for BurgerFrameTimer {
    fn drop(&mut self) {
        #[link(name = "kernel32")]
        extern "system" {
            fn CloseHandle(handle: *mut std::ffi::c_void) -> i32;
        }
        if !self.0.is_null() {
            unsafe { CloseHandle(self.0); }
        }
    }
}

#[derive(Default)]
struct BurgerVideoTiming {
    capture: u32,
    fetch: u32,
    encoder_fps: u32,
}

struct VideoFrameController {""", "frame_timer")
    patch("    static ref BURGER_MAX_ENCODE_MS: Arc<Mutex<HashMap<usize, u32>>> = Default::default();",
          """    static ref BURGER_MAX_ENCODE_MS: Arc<Mutex<HashMap<usize, u32>>> = Default::default();
    static ref BURGER_VIDEO_WAITS: Mutex<HashMap<usize, (u32, u32)>> = Default::default();""",
          "wait_store")
    patch("pub fn burger_max_encode_ms() -> HashMap<u32, u32> {",
          """pub fn burger_capture_wait_ms() -> HashMap<u32, u32> {
    BURGER_VIDEO_WAITS.lock().unwrap().iter()
        .map(|(&idx, &(ms, _))| (idx as u32, ms)).collect()
}

pub fn burger_fetch_wait_ms() -> HashMap<u32, u32> {
    BURGER_VIDEO_WAITS.lock().unwrap().iter()
        .map(|(&idx, &(_, ms))| (idx as u32, ms)).collect()
}

pub fn burger_max_encode_ms() -> HashMap<u32, u32> {""", "wait_stats")
    patch("        BURGER_MAX_ENCODE_MS.lock().unwrap().remove(&self.display_idx);",
          """        BURGER_MAX_ENCODE_MS.lock().unwrap().remove(&self.display_idx);
        BURGER_VIDEO_WAITS.lock().unwrap().remove(&self.display_idx);""", "clear_waits")
    patch("    let mut burger_deadline = Instant::now();",
          """    let burger_service_name = sp.name();
    let mut burger_timing = BurgerVideoTiming::default();
    #[cfg(windows)]
    let burger_timer = BurgerFrameTimer::new();
    let mut burger_deadline = Instant::now();""", "pacing_state")
    patch("""            &mut burger_max_encode_ms,
            &mut second_instant,
            display_idx,
            &sp.name(),""",
          """            &mut burger_max_encode_ms,
            &mut burger_timing,
            &mut second_instant,
            display_idx,
            &burger_service_name,""", "timing_arg")
    patch("""    max_encode_ms: &mut u32,
    second_instant: &mut Instant,""",
          """    max_encode_ms: &mut u32,
    timing: &mut BurgerVideoTiming,
    second_instant: &mut Instant,""", "timing_param")

    # The graphics driver can block when reconfiguring an encoder. The socket
    # writer and other displays also use VIDEO_QOS, so release it first.
    patch("""    allow_err!(encoder.set_framerate(video_qos.highest_fps().clamp(30, 144)));
    if *ratio != video_qos.ratio() {
        *ratio = video_qos.ratio();
        if encoder.support_changing_quality() {
            allow_err!(encoder.set_quality(*ratio));
            video_qos.store_bitrate(encoder.bitrate());
        } else {
            // Now only vaapi doesn't support changing quality
            if !video_qos.in_vbr_state() && !video_qos.latest_quality().is_custom() {
                log::info!("switch to change quality");
                bail!("SWITCH");
            }
        }
    }""",
          """    let encoder_fps = video_qos.highest_fps().clamp(30, 144);
    let target = video_qos.ratio();
    let switch_quality = *ratio != target && !video_qos.in_vbr_state()
        && !video_qos.latest_quality().is_custom();""", "snapshot_qos")
    patch("""        BURGER_CAPTURE_FPS.lock().unwrap().insert(display_idx, cap_fps);
        BURGER_MAX_ENCODE_MS.lock().unwrap().insert(display_idx, enc_peak);
        video_qos.update_display_data(&name, *send_counter);
        *send_counter = 0;
    }
    drop(video_qos);
    Ok(())""",
          """        video_qos.update_display_data(name, *send_counter);
        *send_counter = 0;
        drop(video_qos);
        let waits = (std::mem::take(&mut timing.capture), std::mem::take(&mut timing.fetch));
        BURGER_CAPTURE_FPS.lock().unwrap().insert(display_idx, cap_fps);
        BURGER_MAX_ENCODE_MS.lock().unwrap().insert(display_idx, enc_peak);
        BURGER_VIDEO_WAITS.lock().unwrap().insert(display_idx, waits);
    } else {
        drop(video_qos);
    }
    if timing.encoder_fps != encoder_fps {
        allow_err!(encoder.set_framerate(encoder_fps));
        timing.encoder_fps = encoder_fps;
    }
    if *ratio != target {
        *ratio = target;
        if encoder.support_changing_quality() {
            allow_err!(encoder.set_quality(target));
            let bitrate = encoder.bitrate();
            VIDEO_QOS.lock().unwrap().store_bitrate(bitrate);
        } else if switch_quality {
            log::info!("switch to change quality");
            bail!("SWITCH");
        }
    }
    Ok(())""", "publish_waits")

    # Limit DXGI to the unused part of this slot. Portable capture passes
    # its timeout through shared memory as the producer frame rate instead.
    patch("        let res = match c.frame(spf) {",
          """        let capture_start = Instant::now();
        #[cfg(windows)]
        let capture_timeout = if vs.source.is_monitor() && !last_portable_service_running && !c.is_gdi() {
            (burger_deadline + spf).saturating_duration_since(capture_start)
                .clamp(Duration::from_millis(1), spf)
        } else {
            spf
        };
        #[cfg(not(windows))]
        let capture_timeout = spf;
        let res = match {
            let frame = c.frame(capture_timeout);
            burger_timing.capture = burger_timing.capture.max(capture_start.elapsed().as_millis() as u32);
            frame
        } {""", "capture_budget")
    patch("""                    let frame = frame.to(encoder.yuvfmt(), &mut yuv, &mut mid_data)?;
                    static_refresh.on_frame(&frame);
                    let enc_start = Instant::now();""",
          """                    let enc_start = Instant::now();
                    let frame = frame.to(encoder.yuvfmt(), &mut yuv, &mut mid_data)?;
                    static_refresh.on_frame(&frame);""", "include_conversion")
    patch("""        self.rt.block_on(async {
            let mut receiver_guard = receiver.lock().await;""",
          """        // On direct connections the writer may already have taken this frame.
        // Consume ready acknowledgements without entering the runtime in that case.
        if let Ok(mut ready) = receiver.try_lock() {
            while let Ok((id, _)) = ready.try_recv() {
                if self.send_conn_ids.contains(&id) {
                    fetched_conn_ids.insert(id);
                }
            }
            if fetched_conn_ids.len() >= self.send_conn_ids.len() {
                return;
            }
        }
        self.rt.block_on(async {
            let mut receiver_guard = receiver.lock().await;""", "ready_ack")
    patch("        while wait_begin.elapsed().as_millis() < timeout_millis as _ {",
          """        while !frame_controller.send_conn_ids.is_empty()
            && wait_begin.elapsed().as_millis() < timeout_millis as _
        {""", "skip_empty_wait")
    patch("""        DISPLAY_CONN_IDS.lock().unwrap().remove(&display_idx);

        burger_deadline += spf;
        let end = Instant::now();
        if end > burger_deadline {
            // Do not replay missed slots after a stall or an idle screen.
            burger_deadline = end;
        } else {
            let remaining = burger_deadline.duration_since(end);
            if remaining > Duration::from_millis(1) {
                std::thread::sleep(remaining - Duration::from_micros(850));
            }
            while Instant::now() < burger_deadline {
                std::thread::yield_now();
            }
        }""",
          """        if !frame_controller.send_conn_ids.is_empty() {
            burger_timing.fetch = burger_timing.fetch.max(wait_begin.elapsed().as_millis() as u32);
            DISPLAY_CONN_IDS.lock().unwrap().remove(&display_idx);
        }

        // Keep the absolute phase through small overshoots. No backlog is
        // replayed after a real stall, and the next slot is never < half a frame.
        burger_deadline += spf;
        let end = Instant::now();
        if end.saturating_duration_since(burger_deadline) >= spf / 2 {
            burger_deadline = end;
        } else if end < burger_deadline {
            #[cfg(windows)]
            let waited = burger_timer.wait(
                burger_deadline.duration_since(end).saturating_sub(Duration::from_micros(120)),
            );
            #[cfg(not(windows))]
            let waited = false;
            if !waited {
                let remaining = burger_deadline.saturating_duration_since(Instant::now());
                if remaining > Duration::from_millis(1) {
                    std::thread::sleep(remaining - Duration::from_micros(600));
                }
            }
            while Instant::now() < burger_deadline {
                std::thread::yield_now();
            }
        }""", "stable_phase")

    # Hardware encoders do not accept I444 input. Skip this per-frame peer
    # map lock entirely for them and inspect borrowed entries for VP9/AV1.
    replace_exact(pathlib.Path("libs/scrap/src/common/codec.rs"),
        """    pub fn use_i444(config: &EncoderCfg) -> bool {
        let decodings = PEER_DECODINGS.lock().unwrap().clone();""",
        """    pub fn use_i444(config: &EncoderCfg) -> bool {
        #[cfg(feature = "hwcodec")]
        if matches!(config, EncoderCfg::HWRAM(_)) {
            return false;
        }
        #[cfg(feature = "vram")]
        if matches!(config, EncoderCfg::VRAM(_)) {
            return false;
        }
        let decodings = PEER_DECODINGS.lock().unwrap();""", "video13_skip_hw_i444")


def apply_burger_stream_latency() -> None:
    """Avoid re-opening graphics devices during streaming. Expose actual stage timings."""
    def patch(rel, old, new, label):
        replace_exact(pathlib.Path(rel), old, new, "latency_" + label)

    win = "src/platform/windows.rs"
    display = "src/server/display_service.rs"
    service = "src/server/video_service.rs"
    conn = "src/server/connection.rs"
    io = "src/client/io_loop.rs"
    qos = "src/server/video_qos.rs"

    patch(win, """pub fn desktop_changed() -> bool {
    unsafe { inputDesktopSelected() == FALSE }
}""", r"""pub fn desktop_changed() -> bool {
    // This must inspect the calling capture thread, not the display worker.
    unsafe {
        let desktop = GetThreadDesktop(winapi::um::processthreadsapi::GetCurrentThreadId());
        let mut active: BOOL = FALSE;
        if !desktop.is_null() && GetUserObjectInformationW(
            desktop as HANDLE, UOI_IO as i32, (&mut active as *mut BOOL).cast(),
            mem::size_of::<BOOL>() as DWORD, null_mut(),
        ) != FALSE {
            return active == FALSE;
        }
        inputDesktopSelected() == FALSE
    }
}

pub(crate) type BurgerLayout = Vec<(String, usize, i32, i32, i32, i32, u32)>;

pub(crate) fn burger_layout() -> Option<BurgerLayout> {
    unsafe extern "system" fn monitor(h: HMONITOR, _: HDC, _: *mut RECT, data: LPARAM) -> BOOL {
        let mut m: MONITORINFOEXW = mem::zeroed();
        m.cbSize = mem::size_of::<MONITORINFOEXW>() as DWORD;
        if GetMonitorInfoW(h, (&mut m as *mut MONITORINFOEXW).cast()) == FALSE {
            return FALSE;
        }
        let r = m.rcMonitor;
        let len = m.szDevice.iter().position(|&v| v == 0).unwrap_or(m.szDevice.len());
        let name = String::from_utf16_lossy(&m.szDevice[..len]);
        (*(data as *mut BurgerLayout)).push((name, h as usize, r.left, r.top, r.right, r.bottom, m.dwFlags));
        TRUE
    }
    let mut layout = BurgerLayout::new();
    let ok = unsafe { EnumDisplayMonitors(null_mut(), std::ptr::null(), Some(monitor),
        (&mut layout as *mut BurgerLayout) as LPARAM) };
    if ok == FALSE || layout.is_empty() { return None; }
    layout.sort_unstable();
    Some(layout)
}""", "thread_desktop_topology")

    patch(display, """fn run(sp: EmptyExtraFieldService) -> ResultType<()> {
    while sp.ok() {""", r"""#[cfg(windows)]
lazy_static::lazy_static! {
    static ref BURGER_HZ: Mutex<HashMap<u32, u32>> = Default::default();
}

#[cfg(windows)]
pub(super) fn burger_panel_hz() -> HashMap<u32, u32> {
    BURGER_HZ.try_lock().map(|v| v.clone()).unwrap_or_default()
}

fn run(sp: EmptyExtraFieldService) -> ResultType<()> {
    #[cfg(windows)]
    let mut previous_layout = None;
    #[cfg(windows)]
    let mut last_hz: Option<std::time::Instant> = None;
    while sp.ok() {""", "background_display_state")
    patch(display, """        if let Some(msg_out) = check_get_displays_changed_msg() {
            sp.send(msg_out);""", r"""        #[cfg(not(windows))]
        let changed = check_get_displays_changed_msg();
        #[cfg(windows)]
        let changed = {
            // Preserve the service's hotplug polling interval, but avoid spinning
            // up a DXGI factory and walking every adapter when nothing changed.
            let layout = crate::platform::windows::burger_layout();
            let refresh = layout.is_none() || layout != previous_layout ||
                !SYNC_DISPLAYS.lock().unwrap().is_synced ||
                TEMP_IGNORE_DISPLAYS_CHANGED.load(Ordering::Relaxed);
            let msg = if refresh {
                match try_get_displays() {
                    Ok(displays) => {
                        check_update_displays(&displays);
                        previous_layout = if displays.is_empty() { None } else { layout };
                        get_displays_msg()
                    }
                    Err(_) => { previous_layout = None; None }
                }
            } else {
                get_displays_msg()
            };
            if refresh || last_hz.map_or(true, |at| at.elapsed() >= Duration::from_secs(2)) {
                let displays = get_sync_displays();
                let hz = displays.iter().enumerate().filter_map(|(idx, d)|
                    crate::platform::windows::burger_refresh_rate(&d.name)
                        .map(|value| (idx as u32, value))).collect();
                *BURGER_HZ.lock().unwrap() = hz;
                last_hz = Some(std::time::Instant::now());
            }
            msg
        };
        if let Some(msg_out) = changed {
            sp.send(msg_out);""", "avoid_dxgi_polling")
    patch(conn, """                                for (idx, d) in display_service::get_sync_displays().iter().enumerate() {
                                    if let Some(hz) = crate::platform::windows::burger_refresh_rate(&d.name) {
                                        probe.burger_panel_hz.insert(idx as u32, hz);
                                    }
                                }""", """                                probe.burger_panel_hz = display_service::burger_panel_hz();""", "no_driver_probe_on_writer")

    patch("libs/base/protos/message.proto", "  uint32 burger_tcp_loss_events_plus_one = 108;",
          """  uint32 burger_tcp_loss_events_plus_one = 108;
  map<uint32, uint32> burger_capture_wait_ms = 109;
  map<uint32, uint32> burger_fetch_wait_ms = 110;
  map<uint32, uint32> burger_send_ms = 111;
  map<uint32, uint32> burger_checks_ms = 112;
  map<uint32, uint32> burger_source_gap_ms = 113;""", "video_stages")
    patch(service, "    static ref BURGER_MAX_ENCODE_MS: Arc<Mutex<HashMap<usize, u32>>> = Default::default();",
          """    static ref BURGER_MAX_ENCODE_MS: Arc<Mutex<HashMap<usize, u32>>> = Default::default();
    static ref BURGER_CHECKS: Mutex<HashMap<usize, (u32, u32)>> = Default::default();""", "controls")
    patch(service, "pub fn burger_max_encode_ms() -> HashMap<u32, u32> {", """pub fn burger_checks() -> (HashMap<u32, u32>, HashMap<u32, u32>) {
    let values = BURGER_CHECKS.lock().unwrap();
    (values.iter().map(|(&d, &(ms, _))| (d as u32, ms)).collect(),
     values.iter().filter_map(|(&d, &(_, ms))| (ms > 0).then_some((d as u32, ms))).collect())
}

pub fn burger_max_encode_ms() -> HashMap<u32, u32> {""", "controls_getter")
    patch(service, "        BURGER_MAX_ENCODE_MS.lock().unwrap().remove(&self.display_idx);",
          """        BURGER_MAX_ENCODE_MS.lock().unwrap().remove(&self.display_idx);
        BURGER_CHECKS.lock().unwrap().remove(&self.display_idx);""", "controls_clean")
    patch(service, """    while sp.ok() {
        #[cfg(windows)]
        check_uac_switch(c.privacy_mode_id, c._capturer_privacy_mode_id)?;""",
          """    let mut burger_check_clock = Instant::now();
    let mut burger_pre_peak = 0u32;
    let mut burger_source_gap = 0u32;
    let mut burger_last_source: Option<Instant> = None;
    while sp.ok() {
        let burger_pre_start = Instant::now();
        #[cfg(windows)]
        check_uac_switch(c.privacy_mode_id, c._capturer_privacy_mode_id)?;""", "controls_start")
    patch(service, """        frame_controller.reset();

        let time = now - start;""",
          """        frame_controller.reset();
        burger_pre_peak = burger_pre_peak.max(burger_pre_start.elapsed().as_millis() as u32);
        if burger_check_clock.elapsed() >= Duration::from_secs(1) {
            BURGER_CHECKS.lock().unwrap().insert(display_idx, (burger_pre_peak, burger_source_gap));
            burger_pre_peak = 0;
            burger_source_gap = 0;
            burger_check_clock = Instant::now();
        }

        let time = now - start;""", "controls_peak")
    patch(service, "                    burger_capture_counter += 1;", """                    burger_capture_counter += 1;
                    let captured_at = Instant::now();
                    if let Some(prev) = burger_last_source.replace(captured_at) {
                        let gap = captured_at.duration_since(prev).as_millis();
                        if gap <= 500 { burger_source_gap = burger_source_gap.max(gap as u32); }
                    }""", "source_gap")
    patch(conn, "        let mut burger_window = Instant::now();", """        let mut burger_window = Instant::now();
        let mut burger_send_ms = std::collections::HashMap::<u32, u32>::new();
        let mut burger_slow_writes = 0u32;""", "writer_clock")
    patch(conn, """                Some((instant, value)) = rx_video.recv() => {
                    if !conn.video_ack_required {""",
          """                Some((instant, value)) = rx_video.recv() => {
                    let burger_write_start = Instant::now();
                    if !conn.video_ack_required {""", "writer_start")
    patch(conn, "                        *burger_sent.entry(vf.display as u32).or_default() += 1;",
          """                        *burger_sent.entry(vf.display as u32).or_default() += 1;
                        let ms = burger_write_start.elapsed().as_millis() as u32;
                        let peak = burger_send_ms.entry(vf.display as u32).or_default();
                        *peak = (*peak).max(ms);
                        if ms >= 16 { burger_slow_writes = burger_slow_writes.saturating_add(1); }""", "writer_measure")
    patch(conn, "                            probe.burger_max_encode_ms = video_service::burger_max_encode_ms();",
          """                            probe.burger_max_encode_ms = video_service::burger_max_encode_ms();
                            probe.burger_capture_wait_ms = video_service::burger_capture_wait_ms();
                            probe.burger_fetch_wait_ms = video_service::burger_fetch_wait_ms();
                            probe.burger_send_ms = std::mem::take(&mut burger_send_ms);
                            (probe.burger_checks_ms, probe.burger_source_gap_ms) = video_service::burger_checks();""", "host_stages")
    # Require repeated slow writes, not an isolated keyframe, before limiting bitrate.
    patch(conn, "                            qos.burger_link_sample(id, ppm);",
          """                            let backed_up = std::mem::take(&mut burger_slow_writes) >= 3;
                            qos.burger_link_sample(id, ppm, backed_up);""", "writer_pressure")
    patch(qos, "    pub fn burger_link_sample(&mut self, id: i32, ppm: Option<u32>) {",
          "    pub fn burger_link_sample(&mut self, id: i32, ppm: Option<u32>, backed_up: bool) {", "pressure_arg")
    patch(qos, "            Some(n) if n >= 15_000 => d.burger_loss_streak.saturating_add(1),",
          "            _ if backed_up || ppm.is_some_and(|n| n >= 15_000) => d.burger_loss_streak.saturating_add(1),", "pressure_response")
    patch("src/ui_session_interface.rs", '                    "encode": &t.burger_max_encode_ms,',
          """                    "encode": &t.burger_max_encode_ms,
                    "wait": &t.burger_capture_wait_ms,
                    "fetch": &t.burger_fetch_wait_ms,
                    "send_ms": &t.burger_send_ms,
                    "check": &t.burger_checks_ms,
                    "source_gap": &t.burger_source_gap_ms,""", "host_fields")
    patch(io, '                                "gap": gaps,', """                                "gap": gaps,
                                "audio_ms": self.burger_av.audio_ms(),""", "audio_queue")


    # Arrival is measured on the receiving loop before touching the decode queue.
    patch(io, "    burger_recv_count: Arc<std::sync::atomic::AtomicU32>,",
          """    burger_last_recv: Option<Instant>,
    burger_in_gap: u32,
    burger_recv_count: Arc<std::sync::atomic::AtomicU32>,""", "arrival_state")
    patch(io, "            burger_recv_count,\n            burger_drop_count,",
          """            burger_last_recv: None,
            burger_in_gap: 0,
            burger_recv_count,
            burger_drop_count,""", "arrival_init")
    patch(io, "                burger_recv_count: Default::default(),",
          """                burger_last_recv: None,
                burger_in_gap: 0,
                burger_recv_count: Default::default(),""", "arrival_test")
    patch(io, "                    thread.burger_recv_count.fetch_add(1, Ordering::Relaxed);",
          """                    thread.burger_recv_count.fetch_add(1, Ordering::Relaxed);
                    let incoming = Instant::now();
                    if let Some(last) = thread.burger_last_recv.replace(incoming) {
                        let ms = incoming.duration_since(last).as_millis();
                        if ms <= 500 { thread.burger_in_gap = thread.burger_in_gap.max(ms as u32); }
                    }""", "arrival_time")
    patch(io, "                            let local_stats = serde_json::json!({",
          """                            let incoming: HashMap<_, _> = self.video_threads.iter_mut()
                                .filter_map(|(&k, v)| {
                                    let gap = std::mem::take(&mut v.burger_in_gap);
                                    (gap != 0).then_some((k, gap))
                                }).collect();
                            let local_stats = serde_json::json!({
                                "arrival": incoming,""", "arrival_report")
    patch(io, """                            self.handler.update_quality_status(QualityStatus {
                                burger_local: Some(local_stats.to_string()),""",
          """                            if gaps.values().any(|&v| v >= 80) && recv.values().any(|&n| n >= 20) {
                                log::debug!("Burger video interval: {}", local_stats);
                            }
                            self.handler.update_quality_status(QualityStatus {
                                burger_local: Some(local_stats.to_string()),""", "stall_log")

    model = "flutter/lib/models/model.dart"
    overlay = "flutter/lib/common/widgets/overlay.dart"
    patch(model, "  final int? selected, requested, cap, hz, queue, sent, target;",
          """  final int? selected, requested, cap, hz, queue, sent, target;
  final int? checksMs, captureMs, fetchMs, sendMs, sourceGapMs, arrivalMs, audioMs;""", "sample_fields")
    patch(model, "      this.tcpRtt, this.renderMode, this.gapMs, this.encodeMs, this.lossEvents,",
          """      this.tcpRtt, this.renderMode, this.gapMs, this.encodeMs, this.lossEvents,
      this.checksMs, this.captureMs, this.fetchMs, this.sendMs, this.sourceGapMs, this.arrivalMs, this.audioMs,""", "sample_values")
    patch(model, "      encodeMs: forDisplay(host['encode']),",
          """      encodeMs: forDisplay(host['encode']),
      checksMs: forDisplay(host['check']),
      captureMs: forDisplay(host['wait']),
      fetchMs: forDisplay(host['fetch']),
      sendMs: forDisplay(host['send_ms']),
      sourceGapMs: forDisplay(host['source_gap']),
      arrivalMs: forDisplay(local['arrival']),
      audioMs: number(local['audio_ms']),""", "ingest_stages")
    patch(overlay, "final height = (bounds.height - 64).clamp(1.0, 304.0).toDouble();",
          "final height = (bounds.height - 64).clamp(1.0, 343.0).toDouble();", "stage_height")
    patch(overlay, "child: CustomPaint(size: const Size(326, 304), painter: _BurgerChart(",
          "child: CustomPaint(size: const Size(326, 343), painter: _BurgerChart(", "stage_canvas")
    patch(overlay, """    text('${t("目标", "Tgt")} $target', 313, 290, 10.5, _muted, align: 1, maxWidth: 78);""",
          r"""    text('${t("目标", "Tgt")} $target', 313, 290, 10.5, _muted, align: 1, maxWidth: 78);
    canvas.drawLine(const Offset(12, 301), const Offset(314, 301), ruler);
    // Keep the worst stage timings visible through short stalls. Use the
    // newest PCM depth rather than the maximum, so recovery is visible too.
    int? recentPeak(int? Function(BurgerSample) value) {
      if (last == null) return null;
      int? peak;
      for (final sample in samples.reversed) {
        if (last.timeMs - sample.timeMs > 5000) break;
        final n = value(sample);
        if (n != null && (peak == null || n > peak)) peak = n;
      }
      return peak;
    }
    final stageNames = [t('取帧','Grab'), t('排队','Queue'), t('写入','Write'), t('音频','Audio'),
        t('检查','Check'), t('源间隔','Source'), t('到帧','Arrival'), t('出帧','Output')];
    final stageValues = [recentPeak((p) => p.captureMs), recentPeak((p) => p.fetchMs),
        recentPeak((p) => p.sendMs), last?.audioMs, recentPeak((p) => p.checksMs),
        recentPeak((p) => p.sourceGapMs), recentPeak((p) => p.arrivalMs), recentPeak((p) => p.gapMs)];
    for (var i = 0; i < stageValues.length; i++) {
      final n = stageValues[i];
      final value = n == null ? '—' : '${n}ms';
      text('${stageNames[i]} $value', cols[i % 4], i < 4 ? 313 : 330, 10,
          n != null && n >= (i == 3 ? 80 : 50) ? _colors[2] : _light, maxWidth: 73);
    }""", "stage_panel")


def apply_burger_packaging() -> None:
    """Use the same fast, lossless release packaging in local and CI builds."""
    replace_exact(pathlib.Path("libs/portable/generate.py"),
        'help="compression level, default is 11, highest", default=11)',
        'help="compression level, default is 5", default=5)', "portable_fast_brotli")
    replace_exact(pathlib.Path("res/msi/Package/Package.wxs"),
        'Cabinet="cab1.cab" EmbedCab="yes" CompressionLevel="high"',
        'Cabinet="cab1.cab" EmbedCab="yes" CompressionLevel="medium"', "msi_fast_cabinet")


def apply_burger_session_switch() -> None:
    """Keep the original session and its selected SID across a Windows desktop handoff."""
    model = pathlib.Path("flutter/lib/models/model.dart")
    dialog = pathlib.Path("flutter/lib/common/widgets/dialog.dart")
    replace_exact(pathlib.Path("src/flutter.rs"),
        '''        let mut sessions = sessions;
        for d in sessions.drain(..) {
            let mut h: HashMap<&str, String> = Default::default();
            h.insert("sid", d.sid.to_string());''',
        '''        let current_sid = self.peer_info.read().unwrap().windows_sessions.current_sid;
        for d in sessions {
            let mut h: HashMap<&str, String> = Default::default();
            h.insert("sid", d.sid.to_string());
            h.insert("current", (d.sid == current_sid).to_string());''',
        "burger_session_current_sid")
    replace_exact(dialog,
        '''    String sessions) {
  List<dynamic> sessionsList = [];''',
        '''    String sessions, VoidCallback onSwitch) {
  List<dynamic> sessionsList = [];''', "burger_session_callback")
    replace_exact(dialog,
        '''  String selectedUserValue = sids.first;''',
        '''  if (sids.isEmpty) return;
  final current = sessionsList.indexWhere((s) => s['current'] == 'true');
  String selectedUserValue = current < 0 ? sids.first : sids[current];''',
        "burger_session_default")
    replace_exact(dialog,
        '''      bind.sessionSendSelectedSessionId(
          sessionId: sessionId, sid: selectedUserValue);
      close();''',
        '''      close();
      if (current >= 0 && selectedUserValue != sids[current]) onSwitch();
      bind.sessionSendSelectedSessionId(
          sessionId: sessionId, sid: selectedUserValue);''', "burger_session_submit")
    replace_exact(model, "class CachedPeerData {", r'''// One handoff per viewer. The host replaces its --server process when the
// selected SID differs. A reset, EOF or silent transport is expected then.
class _WindowsSessionSwitch {
  Timer? _timer;
  void Function()? _retry;
  int _attempts = 0;
  bool _scheduled = false;

  void cancel() {
    _timer?.cancel();
    _timer = null;
    _retry = null;
    _attempts = 0;
    _scheduled = false;
  }

  void begin(void Function() retry) {
    cancel();
    _retry = retry;
    // A replaced host may disappear without a TCP reset (e.g. KCP).
    _timer = Timer(const Duration(seconds: 4), _run);
  }

  void _run() {
    _scheduled = false;
    _attempts++;
    _retry?.call();
  }

  bool consume(String type, String title, String text) {
    if (_retry == null) return false;
    final lost = type == 'restarting-show' && title == 'Connecting...';
    final reset = title == 'Connection Error' &&
        (type == 'relay-hint' || type == 'relay-hint2' ||
         text == 'Reset by the peer' || text == 'Timeout' ||
         text.contains('10054') || text.contains('os error 104') ||
         text.toLowerCase().contains('connection reset') ||
         (_attempts > 0 && (text == 'Remote desktop is offline' ||
            text.startsWith('Failed to connect'))));
    if ((!lost && !reset) || _attempts >= 3) {
      // Never hide authentication prompts, refusals or persistent errors.
      cancel();
      return false;
    }
    if (!_scheduled) {
      _scheduled = true;
      _timer?.cancel();
      _timer = Timer(Duration(milliseconds: 1500 + 750 * _attempts), _run);
    }
    return true;
  }
}

class CachedPeerData {''', "burger_session_retry")
    replace_exact(model, "  Timer? _restartReconnectDelayTimer;",
        """  Timer? _restartReconnectDelayTimer;
  final _windowsSwitch = _WindowsSessionSwitch();""", "burger_session_instance")
    replace_exact(model, """  clear() {
    _pi = PeerInfo();""", """  clear() {
    _windowsSwitch.cancel();
    _pi = PeerInfo();""", "burger_session_clear")
    replace_exact(model, """    showWindowsSessionsDialog(
        type, title, text, dialogManager, sessionId, peerId, sessions);""",
        """    showWindowsSessionsDialog(
        type, title, text, dialogManager, sessionId, peerId, sessions, () {
      if (parent.target?.connType != ConnType.defaultConn) return;
      _timer?.cancel();
      waitForImageTimer?.cancel();
      resetRestartReconnectState();
      _cancelPendingMonitorRestore();
      parent.target?.inputModel.setRelativeMouseMode(false);
      _windowsSwitch.begin(() {
        if (parent.target?.closed != false) {
          _windowsSwitch.cancel();
          return;
        }
        // Reuse the session: Rust remembers selected_windows_session_id
        // and confirms it without reopening the picker on a matching SID.
        clearPermissions();
        bind.sessionReconnect(sessionId: sessionId, forceRelay: false);
      });
      dialogManager.dismissAll();
      dialogManager.showLoading('Switching desktop session...', onCancel: () {
        _windowsSwitch.cancel();
        closeConnection();
      });
    });""", "burger_session_rejoin")
    replace_exact(model, """    // The peer-gone detector reconnects under `restarting-show` rather than an error title, so""",
        """    if (_windowsSwitch.consume(type, title, text)) return;

    // The peer-gone detector reconnects under `restarting-show` rather than an error title, so""", "burger_session_error")
    replace_exact(model, """      } else if (name == 'peer_info') {
        handlePeerInfo(evt, peerId, false);""",
        """      } else if (name == 'peer_info') {
        _windowsSwitch.cancel();
        handlePeerInfo(evt, peerId, false);""", "burger_session_success")
    replace_exact(model, """      ffiModel.waitForFirstImage.value = false;""",
        """      ffiModel._windowsSwitch.cancel();
      ffiModel.waitForFirstImage.value = false;""", "burger_session_first_frame")
    replace_exact(pathlib.Path("src/lang/cn.rs"),
        '        ("Multiple Windows sessions found", "发现多个 Windows 会话"),',
        '''        ("Switching desktop session...", "正在切换桌面会话…"),
        ("Multiple Windows sessions found", "发现多个 Windows 会话"),''',
        "burger_session_switch_zh")



def apply_burger_stream_recovery() -> None:
    """Use sender clock differences to distinguish a late burst from a quiet desktop."""
    def patch(file, old, new, label):
        replace_exact(pathlib.Path(file),old,new,"delivery_"+label)
    io = 'src/client/io_loop.rs'
    video = 'src/server/video_service.rs'
    conn = 'src/server/connection.rs'
    proto = 'libs/base/protos/message.proto'
    patch(proto,"  int32 display = 14;\n  uint64 burger_media_ms = 101;",
        "  int32 display = 14;\n  uint64 burger_media_ms = 101;\n  uint64 burger_encoded_ms = 102;",
        "encoded_timestamp")
    patch(video, "            vf.burger_media_ms = burger_media_ms;",
        "            vf.burger_media_ms = burger_media_ms;\n            vf.burger_encoded_ms = crate::server::burger_media_ms();",
        "post_encode_stamp")
    patch(conn, """                    let burger_write_start = Instant::now();
                    if !conn.video_ack_required {""",
        """                    let burger_write_start = Instant::now();
                    // Account for a connection loop that was busy with another message.
                    let burger_wait_ms = instant.elapsed().as_millis().min(u32::MAX as _) as u32;
                    if !conn.video_ack_required {""","writer_wait")
    patch(conn, "                        *peak = (*peak).max(ms);",
        """                        *peak = (*peak).max(ms.saturating_add(burger_wait_ms));""","writer_total")
    patch(io,"struct VideoThread {",r"""// Monotonic timestamps have different epochs at the two endpoints. Only
// differences within one clock are comparable. One observation per display.
#[derive(Default)]
struct BurgerDelivery {
    media: u64,
    encoded: u64,
    dense: u8,
    pending_ms: u32,
    worst_ms: u32,
    recover_until: Option<Instant>,
    present: Arc<BurgerPresentation>,
}

#[derive(Default)]
struct BurgerPresentation {
    until: std::sync::Mutex<Option<Instant>>,
    coalesced: std::sync::atomic::AtomicU32,
}

impl BurgerPresentation {
    fn should_present(&self, now: Instant, last: Option<Instant>, queued: usize) -> bool {
        // Never discard decoder references or the only available image.
        // Always show the first frame after a gap and the tail of each burst.
        if queued == 0 || last.map_or(true, |t| now.saturating_duration_since(t) >= Duration::from_millis(8)) {
            return true;
        }
        let active = self.until.lock().unwrap().is_some_and(|v| v > now);
        if active { self.coalesced.fetch_add(1, Ordering::Relaxed); }
        !active
    }
}

impl BurgerDelivery {
    fn observe(&mut self, now: Instant, gap: u64, media: u64, encoded: u64, display: usize) {
        let old_media = std::mem::replace(&mut self.media, media);
        let old_encoded = std::mem::replace(&mut self.encoded, encoded);
        if media == 0 || old_media == 0 || media < old_media {
            self.dense = 0;
            return;
        }
        let source = media - old_media;
        let sent = if encoded != 0 && old_encoded != 0 && encoded >= old_encoded {
            encoded - old_encoded
        } else {
            source
        };
        let active = self.dense >= 5;
        self.dense = if source <= 48 { self.dense.saturating_add(1) } else { 0 };
        if !active || !(80..=1000).contains(&gap) { return; }
        let extra = gap.saturating_sub(sent.max(source));
        if gap >= 120 {
            log::debug!("Burger frame timing: display={} source={} encoded={} arrival={} added={} ms",
                display, source, sent, gap, extra);
        }
        if source > 48 || sent > 60 || extra < 80 { return; }
        self.worst_ms = self.worst_ms.max(extra as u32);
        let until = now + Duration::from_millis(extra.clamp(90, 320));
        self.recover_until = Some(until);
        *self.present.until.lock().unwrap() = Some(until);
        // A slow encoder on an older host can give the same symptom.
        // Require the post-encode clock for bitrate feedback.
        if old_encoded != 0 && encoded >= old_encoded && extra >= 110 {
            self.pending_ms = self.pending_ms.max(extra as u32);
        }
    }
}

#[cfg(test)]
mod burger_delivery_tests {
    use super::*;

    fn flowing(now: Instant) -> BurgerDelivery {
        let mut delivery = BurgerDelivery::default();
        for i in 0..8 {
            delivery.observe(now, 7, 1000 + i*7, 1004 + i*7, 0);
        }
        delivery
    }

    #[test]
    fn late_burst_keeps_first_and_last_and_stops_coalescing() {
        let now = Instant::now();
        let mut d = flowing(now);
        d.observe(now, 239, 1056, 1060, 0);
        assert_eq!(d.pending_ms, 232);
        let before = now.checked_sub(Duration::from_millis(239));
        assert!(d.present.should_present(now, before, 25));
        assert!(!d.present.should_present(now + Duration::from_millis(2), Some(now), 24));
        assert!(d.present.should_present(now + Duration::from_millis(3), Some(now), 0));
        assert!(d.present.should_present(now + Duration::from_millis(9), Some(now), 4));
        let later = now + Duration::from_millis(350);
        assert!(d.present.should_present(later, Some(later), 10));
        assert_eq!(d.present.coalesced.load(Ordering::Relaxed), 1);
    }

    #[test]
    fn idle_slow_encoder_old_or_reset_clock_never_send_false_feedback() {
        let now = Instant::now();
        for (media, encoded) in [(1288,1292), (1056,1292), (0,0), (2,3), (1056,0)] {
            let mut d = flowing(now);
            d.observe(now, 239, media, encoded, 0);
            assert_eq!(d.pending_ms, 0);
        }
        let mut d = flowing(now);
        d.observe(now, 8, 1056, 1060, 0);
        assert_eq!(d.pending_ms, 0);
        assert!(d.present.should_present(now, Some(now), 5));
    }
}

struct VideoThread {""","recover_helpers")
    patch(io,"    burger_last_recv: Option<Instant>,",
        "    burger_delivery: BurgerDelivery,\n    burger_last_recv: Option<Instant>,","state")
    patch(io,"        let mut burger_last_frame: Option<Instant> = None;",
        """        let mut burger_last_frame: Option<Instant> = None;
        let burger_delivery = BurgerDelivery::default();
        let burger_present = burger_delivery.present.clone();
        let burst_queue = video_queue.clone();""","make_state")
    patch(io,"            frame_count: frame_count.clone(),\n            burger_last_recv: None,",
        "            frame_count: frame_count.clone(),\n            burger_delivery,\n            burger_last_recv: None,","init")
    patch(io,"                frame_count: Default::default(),\n                burger_last_recv: None,",
        "                frame_count: Default::default(),\n                burger_delivery: Default::default(),\n                burger_last_recv: None,","init_test")
    patch(io,"""                    if let Some(last) = thread.burger_last_recv.replace(incoming) {
                        let ms = incoming.duration_since(last).as_millis();""",
        """                    let previous = thread.burger_last_recv.replace(incoming);
                    let gap = previous.map_or(0, |last| incoming.duration_since(last).as_millis() as u64);
                    thread.burger_delivery.observe(incoming, gap, vf.burger_media_ms, vf.burger_encoded_ms, display);
                    if let Some(last) = previous {
                        let ms = incoming.duration_since(last).as_millis();""","arrival")
    patch(io,"""                *frame_count.write().unwrap() += 1;
                let frame_now = Instant::now();""",
        """                let frame_now = Instant::now();
                let depth = burst_queue.read().unwrap().len();
                if !burger_present.should_present(frame_now, burger_last_frame, depth) {
                    return;
                }
                *frame_count.write().unwrap() += 1;""","present")
    patch(io,"""            if len > 3 {
                ctl.idle_counter = 0;""",
        """            // A short burst of delayed frames is not evidence that this
            // decoder cannot sustain the requested rate. Never mask overflow.
            if len > 3 && len < client::VIDEO_QUEUE_SIZE / 2
                && thread.burger_delivery.recover_until.is_some_and(|until| Instant::now() < until) {
                ctl.idle_counter = 0;
                return None;
            }
            if len > 3 {
                ctl.idle_counter = 0;""","avoid_false_fps_cut")
    patch(io,"""                Some(message::Union::TestDelay(t)) => {
                    self.handler.handle_test_delay(t, peer).await;""",
        """                Some(message::Union::TestDelay(mut t)) => {
                    if !t.from_client {
                        t.burger_transit_stall_ms = self.video_threads.values_mut()
                            .map(|v| std::mem::take(&mut v.burger_delivery.pending_ms))
                            .max().unwrap_or(0);
                        if t.burger_transit_stall_ms != 0 {
                            log::debug!("Burger delivery feedback: extra={} source={:?} send={:?} capture={:?} encode={:?} fps={:?}",
                                t.burger_transit_stall_ms, t.burger_source_gap_ms, t.burger_send_ms,
                                t.burger_capture_wait_ms, t.burger_max_encode_ms, t.burger_sent_fps);
                        }
                    }
                    self.handler.handle_test_delay(t, peer).await;""","return_signal")
    patch(io,"""                            let local_stats = serde_json::json!({
                                "arrival": incoming,""",
        """                            let transit: HashMap<_, _> = self.video_threads.iter_mut().map(|(&k,v)|
                                (k, std::mem::take(&mut v.burger_delivery.worst_ms))).collect();
                            let coalesced: HashMap<_, _> = self.video_threads.iter().map(|(&k,v)|
                                (k, v.burger_delivery.present.coalesced.swap(0, Ordering::Relaxed))).collect();
                            let local_stats = serde_json::json!({
                                "transit": transit,
                                "coalesced": coalesced,
                                "arrival": incoming,""","local_metrics")


def apply_burger_delivery_feedback() -> None:
    """One bounded bitrate trial for repeated client-confirmed transit stalls."""
    def patch(path, old, new, label):
        replace_exact(pathlib.Path(path), old, new, "delivery14_" + label)

    qos = "src/server/video_qos.rs"
    conn = "src/server/connection.rs"
    patch("libs/base/protos/message.proto", "  map<uint32, uint32> burger_source_gap_ms = 113;\n}",
          """  map<uint32, uint32> burger_source_gap_ms = 113;
  uint32 burger_transit_stall_ms = 114;
}""", "reply_field")
    # The host's own outgoing frame count gates feedback. Never use an echoed
    # sent-fps map as proof that video is active. A missing field is zero.
    patch(conn, """                            qos.burger_link_sample(id, ppm, backed_up);
                            probe.burger_qos_fps = qos.fps();""",
          """                            qos.burger_link_sample(id, ppm, backed_up);
                            qos.burger_stream_sample(id, elapsed >= 0.5 && elapsed <= 2.5
                                && probe.burger_sent_fps.values().any(|&fps| fps >= 12));
                            probe.burger_qos_fps = qos.fps();""", "activity")
    patch(conn, """                    video_service::VIDEO_QOS
                        .lock()
                        .unwrap()
                        .user_network_delay(self.inner.id(), new_delay);
                    self.network_delay = new_delay;""",
          """                    {
                        let mut qos = video_service::VIDEO_QOS.lock().unwrap();
                        qos.user_network_delay(self.inner.id(), new_delay);
                        if t.burger_transit_stall_ms > 0 && new_delay < 2000 {
                            qos.burger_delivery_feedback(self.inner.id(), t.burger_transit_stall_ms);
                        }
                    }
                    self.network_delay = new_delay;""", "reply_once")
    patch(qos, "    burger_recovery_hold: u8,",
          """    burger_recovery_hold: u8,
    burger_live_windows: u8,
    burger_first_stall: Option<Instant>,""", "viewer_state")
    patch(qos, "// Main QoS controller structure",
          """// One encoder is shared by viewers. Evidence must come from a
// single viewer, but trials must never stack across viewers or displays.
struct BurgerDeliveryTrial {
    owner: i32,
    started: Instant,
    last_report: Instant,
    ceiling: f32,
    ineffective: bool,
}

// Main QoS controller structure""", "trial")
    patch(qos, "    abr_config: bool,",
          "    abr_config: bool,\n    burger_trial: Option<BurgerDeliveryTrial>,", "controller_state")
    patch(qos, "            abr_config: true,",
          "            abr_config: true,\n            burger_trial: None,", "controller_default")
    patch(qos, "        self.users.remove(&id);",
          """        self.users.remove(&id);
        if self.burger_trial.as_ref().is_some_and(|probe| probe.owner == id) {
            self.burger_trial = None;
        }""", "departed_owner")
    patch(qos, """            user.quality = quality;
            // update ratio directly""",
          """            user.quality = quality;
            self.burger_trial = None;
            for viewer in self.users.values_mut() {
                viewer.delay.burger_first_stall = None;
            }
            // update ratio directly""", "manual_quality")
    patch(qos, "    pub fn burger_link_sample(&mut self, id: i32, ppm: Option<u32>, backed_up: bool) {",
          r"""    pub fn burger_stream_sample(&mut self, id: i32, active: bool) {
        let enabled = self.in_vbr_state() && !self.displays.is_empty();
        if !enabled { self.burger_trial = None; }
        let Some(viewer) = self.users.get_mut(&id) else { return; };
        let d = &mut viewer.delay;
        if enabled && active {
            d.burger_live_windows = d.burger_live_windows.saturating_add(1);
        } else {
            d.burger_live_windows = 0;
            d.burger_first_stall = None;
        }
    }

    pub fn burger_delivery_feedback(&mut self, id: i32, stall_ms: u32) {
        if stall_ms < 100 || !self.can_reduce_bitrate() { return; }
        let now = self.now();
        let Some(user) = self.users.get(&id) else { return; };
        if user.delay.burger_live_windows < 2 { return; }
        if let Some(probe) = self.burger_trial.as_mut() {
            if now.saturating_duration_since(probe.last_report) < Duration::from_secs(45) {
                // A failed experiment must not stair-step down on a periodic
                // external stall. Re-arm only after a genuinely quiet interval.
                probe.last_report = now;
                if probe.owner == id && now.saturating_duration_since(probe.started)
                    >= Duration::from_secs(2) {
                    probe.ineffective = true;
                }
                return;
            }
            self.burger_trial = None;
        }
        // Existing congestion recovery always wins. Never compound a cut.
        if self.users.values().any(|u| u.delay.needs_bitrate_reduction()
            || u.delay.burger_recovery_hold > 0 || u.delay.burger_loss_streak >= 2) {
            return;
        }
        let Some(viewer) = self.users.get_mut(&id) else { return; };
        let pending = &mut viewer.delay.burger_first_stall;
        if let Some(first) = *pending {
            let gap = now.saturating_duration_since(first);
            if gap < Duration::from_millis(750) { return; }
            if gap <= Duration::from_secs(8) {
                *pending = None;
                let target = self.latest_quality().ratio();
                let ceiling = (self.ratio * 0.8).max(target * 0.70).max(self.min_ratio());
                if ceiling >= self.ratio * 0.98 { return; }
                self.burger_trial = Some(BurgerDeliveryTrial {
                    owner: id, started: now, last_report: now, ceiling, ineffective: false,
                });
                self.ratio = ceiling;
                log::debug!("Burger delivery bitrate trial: stall_ms={stall_ms}, ratio={ceiling:.3}");
                return;
            }
        }
        *pending = Some(now);
    }

    fn burger_trial_limit(&self, max: f32) -> f32 {
        let Some(probe) = self.burger_trial.as_ref() else { return max; };
        let seconds = if probe.ineffective { 10 } else { 30 };
        if self.since(probe.started) >= Duration::from_secs(seconds) {
            max
        } else {
            max.min(probe.ceiling)
        }
    }

    pub fn burger_link_sample(&mut self, id: i32, ppm: Option<u32>, backed_up: bool) {""", "feedback")
    patch(qos, """        let max = target_ratio * MAX_BR_MULTIPLE;

        let mut v = current_ratio;""", """        // Cap recovery only. Existing loss, RTT and send-backlog reductions
        // remain free to go lower, and retain their original cooldown.
        let max = self.burger_trial_limit(target_ratio * MAX_BR_MULTIPLE).max(min);

        let mut v = current_ratio;""", "hold_only_recovery")
    patch(qos, """    #[test]
    fn occasional_spikes_do_not_accumulate_congestion() {""",
          r"""    fn burger_delivery_session() -> VideoQoS {
        let mut q = stable_qos();
        q.abr_config = true;
        q.new_display("d".to_owned());
        q.set_support_changing_quality("d", true);
        q.burger_stream_sample(1, true);
        q.burger_stream_sample(1, true);
        q
    }

    #[test]
    fn burger_delivery_requires_repeated_live_feedback_from_one_viewer() {
        let mut q = burger_delivery_session();
        let start = q.ratio();
        q.users.insert(2, UserData::default());
        q.burger_stream_sample(2, true);
        q.burger_stream_sample(2, true);
        q.burger_delivery_feedback(1, 200);
        q.burger_delivery_feedback(1, 200);
        q.advance_ms(2500);
        q.burger_delivery_feedback(2, 220);
        q.burger_delivery_feedback(1, 0);
        q.burger_delivery_feedback(1, 99);
        assert_eq!(q.ratio(), start);
        q.burger_stream_sample(1, false);
        q.burger_delivery_feedback(1, 220);
        q.burger_stream_sample(1, true);
        q.burger_stream_sample(1, true);
        q.burger_delivery_feedback(1, 220);
        q.advance_ms(8100);
        q.burger_delivery_feedback(1, 220);
        assert_eq!(q.ratio(), start);
        q.advance_ms(3100);
        q.burger_delivery_feedback(1, 220);
        assert_eq!(q.ratio(), start * 0.8);
        assert_eq!(q.fps(), FPS);
    }

    #[test]
    fn burger_delivery_failed_trial_recovers_without_repeated_cuts() {
        let mut q = burger_delivery_session();
        let start = q.ratio();
        q.burger_delivery_feedback(1, 230);
        q.advance_ms(5000);
        q.burger_delivery_feedback(1, 240);
        assert_eq!(q.ratio(), start * 0.8);
        for i in 1..=18 {
            q.advance_ms(5000);
            q.burger_delivery_feedback(1, 230);
            q.update_display_data("d", 120);
            if i == 1 { assert_eq!(q.ratio(), start * 0.8); }
            if i >= 3 { assert_eq!(q.ratio(), start); }
            assert_eq!(q.fps(), FPS);
        }
    }

    #[test]
    fn burger_delivery_respects_abr_limits_and_real_congestion() {
        let mut q = burger_delivery_session();
        let start = q.ratio();
        q.abr_config = false;
        for _ in 0..3 {
            q.burger_delivery_feedback(1, 250);
            q.advance_ms(2000);
        }
        assert_eq!(q.ratio(), start);
        q.abr_config = true;
        q.ratio = start * 0.8;
        q.burger_delivery_feedback(1, 230);
        q.advance_ms(2000);
        q.burger_delivery_feedback(1, 220);
        assert_eq!(q.ratio(), start * 0.7);
        q.advance_ms(12000);
        q.update_display_data("d", 60);
        assert_eq!(q.ratio(), start * 0.7);
        q.burger_link_sample(1, Some(30000), false);
        q.burger_link_sample(1, Some(30000), false);
        q.advance_ms(2000);
        q.update_display_data("d", 60);
        assert!(q.ratio() < start * 0.7);
        q.user_image_quality(1, ImageQuality::Best.value());
        assert_eq!(q.ratio(), BR_BEST);
        assert!(q.burger_trial.is_none());
    }

    #[test]
    fn occasional_spikes_do_not_accumulate_congestion() {""", "regression_tests")


def apply_burger_capture_continuity() -> None:
    """Keep a healthy Windows GPU encoder alive across same-output DXGI access loss."""
    def patch(file, old, new, label):
        replace_exact(pathlib.Path(file), old, new, "capture15_" + label)

    dxgi = "libs/scrap/src/dxgi/mod.rs"
    service = "src/server/video_service.rs"
    patch("libs/scrap/src/common/mod.rs", "    fn is_gdi(&self) -> bool;", """    fn is_gdi(&self) -> bool;
    #[cfg(windows)]
    fn burger_rebind_dxgi(&mut self) -> bool {
        false
    }""", "trait")
    patch("libs/scrap/src/common/dxgi.rs", """    fn is_gdi(&self) -> bool {
        self.inner.is_gdi()
    }""", """    fn is_gdi(&self) -> bool {
        self.inner.is_gdi()
    }

    fn burger_rebind_dxgi(&mut self) -> bool {
        self.inner.burger_rebind_dxgi()
    }""", "monitor")
    patch(dxgi, """        #[allow(invalid_value)]
        let mut desc = unsafe { mem::MaybeUninit::uninit().assume_init() };""",
          """        let mut desc: DXGI_OUTDUPL_DESC = unsafe { mem::zeroed() };""", "initial_mode")
    patch(dxgi, "    fastlane: bool,", """    fastlane: bool,
    burger_mode: DXGI_OUTDUPL_DESC,""", "mode")
    patch(dxgi, "            fastlane: desc.DesktopImageInSystemMemory == TRUE",
          """            burger_mode: desc,
            fastlane: desc.DesktopImageInSystemMemory == TRUE""", "remember")
    patch(dxgi, "        self.fastlane = desc.DesktopImageInSystemMemory == TRUE;",
          """        self.burger_mode = desc;
        self.fastlane = desc.DesktopImageInSystemMemory == TRUE;""", "hdr_fallback")
    anchor = "    /// Probe duplication access without copying or mapping desktop pixels."
    patch(dxgi, anchor, r"""    // An ACCESS_LOST invalidates the duplication interface, not necessarily
    // the D3D11 device. Never reuse it for a different desktop output.
    fn burger_same_output(a: &DXGI_OUTPUT_DESC, b: &DXGI_OUTPUT_DESC) -> bool {
        let (x, y) = (&a.DesktopCoordinates, &b.DesktopCoordinates);
        a.AttachedToDesktop != FALSE && b.AttachedToDesktop != FALSE
            && !a.Monitor.is_null() && a.Monitor == b.Monitor && a.Rotation == b.Rotation
            && a.DeviceName.split(|c| *c == 0).next() == b.DeviceName.split(|c| *c == 0).next()
            && (x.left, x.top, x.right, x.bottom) == (y.left, y.top, y.right, y.bottom)
    }

    fn burger_same_mode(a: &DXGI_OUTDUPL_DESC, b: &DXGI_OUTDUPL_DESC) -> bool {
        let (x, y) = (&a.ModeDesc, &b.ModeDesc);
        a.Rotation == b.Rotation && x.Width == y.Width && x.Height == y.Height
            && x.Format == y.Format && x.ScanlineOrdering == y.ScanlineOrdering
            && x.Scaling == y.Scaling && x.RefreshRate.Numerator == y.RefreshRate.Numerator
            && x.RefreshRate.Denominator == y.RefreshRate.Denominator
    }

    pub(crate) fn burger_rebind_dxgi(&mut self) -> bool {
        if self.is_gdi() || self.duplication.is_null() || self.device.is_null()
            || self.display.inner.is_null() || self.display.gdi {
            return false;
        }
        unsafe {
            if (*self.device.0).GetDeviceRemovedReason() != S_OK {
                return false;
            }
            // ReleaseFrame itself can report ACCESS_LOST. It has already
            // advanced frame_state even when the error came from Unmap.
            if let Err(e) = self.release_frame() {
                if e.kind() != io::ErrorKind::ConnectionReset {
                    return false;
                }
            }
            self.texture = ComPtr(ptr::null_mut());
            self.surface = ComPtr(ptr::null_mut());
            self.hdr = None;
            self.duplication = ComPtr(ptr::null_mut());

            let mut output: DXGI_OUTPUT_DESC = mem::zeroed();
            if (*self.display.inner.0).GetDesc(&mut output) != S_OK
                || !Self::burger_same_output(&self.display.desc, &output) {
                return false;
            }
            let mut raw = ptr::null_mut();
            let hr = Self::duplicate_output(&self.display, self.device.0, &mut raw);
            let duplicate = ComPtr(raw);
            if hr != S_OK || duplicate.is_null() {
                hbb_common::log::debug!("Burger DXGI rebind unavailable: hr={:#x}", hr as u32);
                return false;
            }
            let mut mode: DXGI_OUTDUPL_DESC = mem::zeroed();
            (*duplicate.0).GetDesc(&mut mode);
            if !Self::burger_same_mode(&self.burger_mode, &mode)
                || (*self.device.0).GetDeviceRemovedReason() != S_OK
                || (*self.display.inner.0).GetDesc(&mut output) != S_OK
                || !Self::burger_same_output(&self.display.desc, &output) {
                return false;
            }
            self.fastlane = mode.DesktopImageInSystemMemory == TRUE
                && mode.ModeDesc.Format != DXGI_FORMAT_R16G16B16A16_FLOAT;
            self.burger_mode = mode;
            self.duplication = duplicate;
            true
        }
    }

""" + anchor, "rebind")
    anchor = "impl Drop for Capturer {"
    patch(dxgi, anchor, r"""#[cfg(test)]
mod burger_dxgi_tests {
    use super::*;

    #[test]
    fn same_monitor_only() {
        let mut a: DXGI_OUTPUT_DESC = unsafe { mem::zeroed() };
        a.AttachedToDesktop = TRUE;
        a.Monitor = 1usize as HMONITOR;
        a.DeviceName[0] = 65;
        a.DesktopCoordinates.right = 2800;
        let mut b = a;
        assert!(Capturer::burger_same_output(&a, &b));
        b.DeviceName[0] = 66;
        assert!(!Capturer::burger_same_output(&a, &b));
        b = a;
        b.Monitor = 2usize as HMONITOR;
        assert!(!Capturer::burger_same_output(&a, &b));
        b = a;
        b.AttachedToDesktop = FALSE;
        assert!(!Capturer::burger_same_output(&a, &b));
        b = a;
        b.DesktopCoordinates.left += 1;
        assert!(!Capturer::burger_same_output(&a, &b));
        b = a;
        b.Rotation = DXGI_MODE_ROTATION_ROTATE90;
        assert!(!Capturer::burger_same_output(&a, &b));
    }

    #[test]
    fn mode_change_forces_rebuild() {
        let mut a: DXGI_OUTDUPL_DESC = unsafe { mem::zeroed() };
        a.ModeDesc.Width = 2800;
        a.ModeDesc.Height = 1968;
        a.ModeDesc.Format = DXGI_FORMAT_B8G8R8A8_UNORM;
        let mut b = a;
        b.DesktopImageInSystemMemory = TRUE;
        assert!(Capturer::burger_same_mode(&a, &b));
        b.ModeDesc.Width = 1920;
        assert!(!Capturer::burger_same_mode(&a, &b));
        b = a;
        b.ModeDesc.Format = DXGI_FORMAT_R16G16B16A16_FLOAT;
        assert!(!Capturer::burger_same_mode(&a, &b));
        b = a;
        b.ModeDesc.RefreshRate.Numerator = 144;
        assert!(!Capturer::burger_same_mode(&a, &b));
    }
}

""" + anchor, "mode_tests")
    anchor = "    let mut burger_last_source: Option<Instant> = None;"
    patch(service, anchor, anchor + """
    #[cfg(windows)]
    let mut burger_rebound: Option<Instant> = None;""", "pending")
    anchor = "                    let captured_at = Instant::now();"
    patch(service, anchor, anchor + r"""
                    #[cfg(windows)]
                    if let Some(started) = burger_rebound.take() {
                        if crate::platform::windows::desktop_changed() {
                            bail!("Desktop changed");
                        }
                        dxgi_recovery_state.lock().unwrap().take_restart_pending();
                        log::debug!(
                            "Burger DXGI resumed: first frame in {} ms, gap {} ms, encoder retained",
                            started.elapsed().as_millis(),
                            burger_last_source.map(|t| captured_at.duration_since(t).as_millis()).unwrap_or(0)
                        );
                    }""", "resume")
    anchor = """            Err(ref e) if e.kind() == WouldBlock => {
                #[cfg(windows)]
                if dxgi_recovery_started"""
    patch(service, anchor, r"""            Err(ref e) if e.kind() == WouldBlock => {
                #[cfg(windows)]
                if let Some(started) = burger_rebound {
                    // Do not drain old YUV or repeat an encoder texture from the
                    // invalidated desktop. A new duplication must yield a frame.
                    if started.elapsed() >= Duration::from_millis(150) {
                        log::warn!("Burger DXGI rebind produced no frame, restart capture");
                        bail!("SWITCH");
                    }
                    burger_deadline = Instant::now();
                    continue;
                }
                #[cfg(windows)]
                if dxgi_recovery_started""", "skip_stale")
    anchor = """                let recovery_attempt = if !c.is_gdi() && err.kind() == ConnectionReset {
                    dxgi_recovery_state.lock().unwrap().next_attempt()
                } else {
                    None
                };"""
    patch(service, anchor, anchor + r"""
                #[cfg(windows)]
                if recovery_attempt.is_some() && burger_rebound.is_none()
                    && vs.source.is_monitor() && !last_portable_service_running
                    && c.privacy_mode_id == INVALID_PRIVACY_MODE_CONN_ID
                    && c._capturer_privacy_mode_id == INVALID_PRIVACY_MODE_CONN_ID
                    && !crate::platform::windows::desktop_changed()
                {
                    // Keep the original restart budget, but avoid a SWITCH,
                    // service sleeps, display scan and encoder reset when only
                    // the duplication object was lost. Do not hold its mutex
                    // over driver calls. A second loss before a frame goes cold.
                    let started = Instant::now();
                    if c.burger_rebind_dxgi() {
                        if crate::platform::windows::desktop_changed() {
                            bail!("Desktop changed");
                        }
                        check_privacy_mode_changed(&sp, display_idx, &c)?;
                        burger_rebound = Some(started);
                        burger_deadline = Instant::now();
                        continue;
                    }
                }""", "in_place")
    anchor = "type FrameFetchedNotifierSender = UnboundedSender<(i32, Option<Instant>)>;"
    patch(service, anchor, r"""#[cfg(all(windows, test))]
mod burger_dxgi_recovery_tests {
    use super::*;

    #[test]
    fn regular_five_second_losses_recover_without_fallback() {
        let mut state = DxgiRecoveryState::new();
        for n in 0..60 {
            if let Some(t) = state.window_started.as_mut() {
                *t -= Duration::from_secs(5);
            }
            assert!(state.next_attempt().is_some(), "loss {}", n);
            assert!(state.take_restart_pending());
            assert!(!state.take_restart_pending());
            assert!(!state.take_fallback_pending());
        }
    }

    #[test]
    fn rapid_failures_cannot_spin() {
        let mut state = DxgiRecoveryState::new();
        for n in 1..=DXGI_RECOVERY_LIMIT {
            assert_eq!(state.next_attempt(), Some(n));
        }
        assert_eq!(state.next_attempt(), None);
        assert!(state.take_fallback_pending());
        assert!(!state.take_fallback_pending());
    }
}

""" + anchor, "recovery_tests")


def apply_burger_high_fps_nvenc() -> None:
    """Compile a private, pinned hwcodec copy for Windows. Never edit Cargo's git cache."""
    if sys.platform != "win32":
        return
    import hashlib
    import io
    import subprocess
    import tempfile
    import zipfile

    def patch(file, old, new, label):
        replace_exact(pathlib.Path(file), old, new, "nvenc16_" + label)

    rev = "ec38ebaf2454269d4c5668a57e3813c6e5541be7"
    subrev = "8903740a1f47884906a6e347ad3d8d56304d9771"
    root = pathlib.Path("libs/burger-hwcodec")
    cargo = pathlib.Path(os.environ.get("CARGO_HOME", pathlib.Path.home() / ".cargo"))
    sources = list((cargo / "git/checkouts").glob("hwcodec-*/" + rev[:7]))
    archives = os.environ.get("BURGER_HWCODEC_ARCHIVES")

    def export(name, sha, paths, digest, dest):
        if archives:
            raw = (pathlib.Path(archives) / (name + ".zip")).read_bytes()
        else:
            def archive(repo):
                return subprocess.check_output([
                    "git", "-C", str(repo), "-c", "core.autocrlf=false",
                    "archive", "--format=zip", sha, *paths,
                ])
            raw = None
            for folder in sources:
                checkout = folder if name == "hwcodec" else folder / "externals"
                if not (checkout / ".git").exists():
                    continue
                try:
                    raw = archive(checkout)
                    break
                except subprocess.CalledProcessError:
                    pass
            if raw is None:
                # Cold GitHub Actions runner. Fetch only the exact pinned revision.
                with tempfile.TemporaryDirectory(dir=".") as tmp:
                    subprocess.run(["git", "init", "-q", tmp], check=True)
                    subprocess.run(["git", "-C", tmp, "fetch", "--quiet", "--no-tags", "--depth=1",
                                    f"https://github.com/rustdesk-org/{name}.git", sha], check=True)
                    raw = archive(tmp)
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            names = sorted(n for n in z.namelist() if not n.endswith("/"))
            h = hashlib.sha256()
            for n in names:
                h.update(n.encode() + b"\0" + hashlib.sha256(z.read(n)).digest())
            if h.hexdigest() != digest:
                raise RuntimeError("Unexpected pinned hwcodec inputs: " + name)
            for n in names:
                f = dest / n
                data = z.read(n)
                if not f.exists() or f.read_bytes() != data:
                    f.parent.mkdir(parents=True, exist_ok=True)
                    f.write_bytes(data)

    export("hwcodec", rev, ["Cargo.toml", "build.rs", "src", "cpp", "dev"],
           "f56943abfa214e72ea1b848254137b02efafd7c2076dffaff75d01c0d6051b81", root)
    export("externals", subrev, ["AMF_v1.4.35/amf/public/common", "AMF_v1.4.35/amf/public/include",
           "MediaSDK_22.5.4/api/include", "nv-codec-headers_n12.1.14.0/include"],
           "db202025b7d164eee3eb0b9dae2b1a89bfd08f65d7536547dd1a0f33dee1baf3", root / "externals")
    patch("Cargo.toml", 'exclude = ["vdi/host"]',
          'exclude = ["vdi/host", "libs/burger-hwcodec"]', "workspace")
    patch("libs/scrap/Cargo.toml", 'git = "https://github.com/rustdesk-org/hwcodec"',
          'path = "../burger-hwcodec"', "path")
    patch("Cargo.lock", f'source = "git+https://github.com/rustdesk-org/hwcodec#{rev}"\n', "", "lock")
    cpp = root / "cpp/ffmpeg_vram/ffmpeg_vram_encode.cpp"
    patch(cpp, "  bool init() {", """  bool burger_fast_requested_ = false;

  bool init(bool allow_fast = true) {""", "init")
    anchor = "    if ((ret = avcodec_open2(c_, codec, NULL)) < 0) {"
    patch(cpp, anchor, r"""    // Apply at session creation, never mutate a live NVENC reference chain.
    if (allow_fast && encoder_->driver_ == EncoderDriver::NVENC &&
        framerate_ >= 120 && framerate_ <= 144) {
      burger_fast_requested_ = true;
      if (av_opt_set(c_->priv_data, "preset", "p1", 0) < 0 ||
          av_opt_set(c_->priv_data, "tune", "ull", 0) < 0 ||
          av_opt_set_int(c_->priv_data, "zerolatency", 1, 0) < 0 ||
          av_opt_set_int(c_->priv_data, "rc-lookahead", 0, 0) < 0 ||
          av_opt_set(c_->priv_data, "multipass", "disabled", 0) < 0) {
        return false;
      }
    }
""" + anchor, "options")
    anchor = """      if (encoder->init()) {
        return encoder.release();
      }"""
    patch(cpp, anchor, """      if (encoder->init()) {
        if (encoder->burger_fast_requested_)
          LOG_INFO(std::string("Burger NVENC P1 low latency active"));
        return encoder.release();
      }
      if (encoder->burger_fast_requested_) {
        LOG_ERROR(std::string("Burger NVENC P1 unavailable, retry default"));
        encoder.reset();
        encoder.reset(new FFmpegVRamEncoder(handle, luid, dataFormat, width,
                                            height, kbs, framerate, gop));
        if (encoder->init(false))
          return encoder.release();
      }""", "driver_fallback")

    # A manual rate selection can arrive after the session has started. A
    # stable change of preset takes effect on a real frame, never a repeat.
    vram = "libs/scrap/src/common/vram.rs"
    anchor = "pub struct VRamEncoder {\n"
    patch(vram, anchor, r"""#[derive(Default)]
struct BurgerPreset {
    fast: bool,
    pending: Option<std::time::Instant>,
}

impl BurgerPreset {
    fn update(&mut self, fps: i32, now: std::time::Instant) {
        if (fps >= 120) == self.fast {
            self.pending = None;
        } else if self.pending.is_none() {
            self.pending = Some(now);
        }
    }

    fn due(&mut self, fps: i32, now: std::time::Instant) -> bool {
        if let Some(start) = self.pending {
            if now.saturating_duration_since(start) >= std::time::Duration::from_millis(750) {
                self.pending = None;
                self.fast = fps >= 120;
                return true;
            }
        }
        false
    }
}

#[cfg(test)]
mod burger_preset_tests {
    use super::*;
    #[test]
    fn high_rate_transition_only_once_on_stable_change() {
        let mut p = BurgerPreset::default();
        let a = std::time::Instant::now();
        let b = a + std::time::Duration::from_millis(800);
        p.update(90, a);
        assert!(!p.due(90, b));
        p.update(120, a);
        assert!(!p.due(120, a));
        p.update(144, a);
        assert!(p.due(144, b));
        p.update(120, b);
        assert!(!p.due(120, b));
        p.update(60, b);
        p.update(144, b);
        assert!(!p.due(144, b + std::time::Duration::from_secs(1)));
        p.update(60, b);
        assert!(p.due(60, b + std::time::Duration::from_secs(1)));
        assert!(!p.due(60, b + std::time::Duration::from_secs(2)));
    }
}

""" + anchor + "    burger_preset: BurgerPreset,\n", "change")
    anchor = "                    Ok(encoder) => Ok(VRamEncoder {\n"
    patch(vram, anchor, anchor + """                        burger_preset: BurgerPreset {
                            fast: config.stream_fps >= 120,
                            pending: None,
                        },
""", "remember")
    anchor = "            self.ctx.d.framerate = fps;"
    patch(vram, anchor, anchor + """
            if self.ctx.f.vendor == Driver::NV {
                self.burger_preset.update(fps, std::time::Instant::now());
            }""", "manual")
    anchor = "        match self.encoder.encode(texture, ms) {"
    patch(vram, anchor, r"""        if self.burger_preset.pending.is_some() &&
            self.burger_preset.due(self.ctx.d.framerate, std::time::Instant::now()) {
            let mut next = self.ctx.clone();
            next.d.kbitrate = self.bitrate as _;
            match Encoder::new(next) {
                Ok(fresh) => self.encoder = fresh,
                Err(_) => log::warn!("Burger NVENC preset change unavailable, keeping live encoder"),
            }
        }
""" + anchor, "reconfigure")
    anchor = "                        let mut encoder = VRamEncoder {\n"
    patch("libs/scrap/src/common/vram/repeat_tests.rs", anchor,
          anchor + "                            burger_preset: super::BurgerPreset::default(),\n", "repeat_test")


def apply_burger_frame_pacing() -> None:
    """Bound phase recovery on high-rate Windows DXGI and smooth compressed arrivals."""
    video = "src/server/video_service.rs"
    io = "src/client/io_loop.rs"
    def patch(file, old, new, label):
        replace_exact(pathlib.Path(file), old, new, "pacing_" + label)

    anchor = "#[derive(Default)]\nstruct BurgerVideoTiming {"
    patch(video, anchor, r"""// Timestamps for the acquisition phase and the earliest permissible poll.
// An occasional slow encode may consume the spare time in the next slot.
// It must not shift the phase forever or create an unbounded catch-up queue.
fn burger_dxgi_step(phase: Instant, captured: Instant, end: Instant, spf: Duration)
    -> (Instant, Instant)
{
    if end.saturating_duration_since(captured) >= spf * 2 {
        return (end, end);
    }
    let next = (phase + spf).max(captured);
    // Do not poll twice back-to-back, even after a late desktop present.
    let earliest = next.max(captured + spf * 11 / 20);
    (next, earliest)
}

#[cfg(test)]
mod burger_pacing_tests {
    use super::*;

    #[test]
    fn a_late_encode_borrows_slack_but_does_not_move_the_clock() {
        let t = Instant::now();
        let p = Duration::from_micros(6944);
        let (phase, wake) = burger_dxgi_step(t, t, t + Duration::from_millis(11), p);
        assert_eq!(phase, t + p);
        assert_eq!(wake, phase);
        let (phase, wake) = burger_dxgi_step(phase, t + Duration::from_millis(11),
            t + Duration::from_micros(13440), p);
        assert_eq!(phase, t + p * 2);
        assert!(wake >= t + Duration::from_millis(11) + p / 2);
        assert!(wake < t + p * 3);
    }
    #[test]
    fn no_replay_or_excess_rate_after_idle_or_long_overrun() {
        for fps in [120, 144] {
            let t = Instant::now();
            let p = Duration::from_secs_f64(1.0 / fps as f64);
            let late = t + Duration::from_millis(340);
            assert_eq!(burger_dxgi_step(t, t, late, p), (late, late));
            let (mut phase, mut wake) = burger_dxgi_step(t, late, late, p);
            assert!(wake >= late + p / 2);
            for i in 1..=500 {
                let prev = wake;
                (phase, wake) = burger_dxgi_step(phase, prev, prev, p);
                assert!(wake >= prev + p / 2);
                assert!(phase >= late + p * i);
            }
        }
    }
}

""" + anchor, "phase")
    patch(video, """        #[cfg(windows)]
        let capture_timeout = if vs.source.is_monitor() && !last_portable_service_running && !c.is_gdi() {
            (burger_deadline + spf).saturating_duration_since(capture_start)""", """        #[cfg(windows)]
        let dxgi_monitor = vs.source.is_monitor() && !last_portable_service_running && !c.is_gdi();
        #[cfg(windows)]
        let paced = dxgi_monitor && spf <= Duration::from_micros(8334);
        #[cfg(windows)]
        let mut fresh = None;
        #[cfg(windows)]
        let capture_timeout = if dxgi_monitor && !paced {
            (burger_deadline + spf).saturating_duration_since(capture_start)""", "timeout")
    patch(video, "                    let captured_at = Instant::now();",
          """                    let captured_at = Instant::now();
                    #[cfg(windows)]
                    if paced { fresh = Some(captured_at); }""", "fresh")
    start = """        // Keep the absolute phase through small overshoots. No backlog is
        // replayed after a real stall, and the next slot is never < half a frame.
        burger_deadline += spf;
        let end = Instant::now();
        if end.saturating_duration_since(burger_deadline) >= spf / 2 {
            burger_deadline = end;
        } else if end < burger_deadline {"""
    patch(video, start, """        let end = Instant::now();
        #[cfg(not(windows))]
        let fresh: Option<Instant> = None;
        let wake = if let Some(captured) = fresh {
            let (next, wake) = burger_dxgi_step(burger_deadline, captured, end, spf);
            burger_deadline = next;
            wake
        } else {
            burger_deadline += spf;
            if end.saturating_duration_since(burger_deadline) >= spf / 2 {
                burger_deadline = end;
            }
            burger_deadline
        };
        if end < wake {""", "wait")
    for i, expr in enumerate(["burger_deadline.duration_since(end).saturating_sub(Duration::from_micros(120))",
                              "burger_deadline.saturating_duration_since(Instant::now())",
                              "while Instant::now() < burger_deadline {"]):
        patch(video, expr, expr.replace("burger_deadline", "wake"), "wake_" + str(i))

    patch(io, "    worst_ms: u32,\n    recover_until: Option<Instant>,",
          """    worst_ms: u32,
    cadence_us: u32,
    peak: [u64; 4],
    recover_until: Option<Instant>,""", "cadence")
    old = """    until: std::sync::Mutex<Option<Instant>>,
    coalesced: std::sync::atomic::AtomicU32,
}

impl BurgerPresentation {
    fn should_present(&self, now: Instant, last: Option<Instant>, queued: usize) -> bool {
        // Never discard decoder references or the only available image.
        // Always show the first frame after a gap and the tail of each burst.
        if queued == 0 || last.map_or(true, |t| now.saturating_duration_since(t) >= Duration::from_millis(8)) {
            return true;
        }
        let active = self.until.lock().unwrap().is_some_and(|v| v > now);
        if active { self.coalesced.fetch_add(1, Ordering::Relaxed); }
        !active
    }
}"""
    patch(io, old, r"""    burst: std::sync::Mutex<Option<BurgerBurst>>,
    coalesced: std::sync::atomic::AtomicU32,
}

struct BurgerBurst {
    until: Instant,
    spacing: Duration,
    tail_available: bool,
}

impl BurgerPresentation {
    // Called only after decoding. None skips an obsolete presentation, never
    // a decoder reference. A single short wait is allowed on a drained burst.
    fn plan(&self, now: Instant, last: Option<Instant>, queued: usize) -> Option<Duration> {
        let Some(last) = last else { return Some(Duration::ZERO) };
        let elapsed = now.saturating_duration_since(last);
        if elapsed >= Duration::from_millis(8) { return Some(Duration::ZERO); }
        let mut slot = self.burst.lock().unwrap();
        let Some(burst) = slot.as_mut() else { return Some(Duration::ZERO) };
        if burst.until <= now {
            *slot = None;
            return Some(Duration::ZERO);
        }
        if elapsed >= burst.spacing { return Some(Duration::ZERO); }
        if queued > 0 {
            self.coalesced.fetch_add(1, Ordering::Relaxed);
            return None;
        }
        if std::mem::take(&mut burst.tail_available) {
            let wait = (burst.spacing - elapsed).min(Duration::from_millis(2));
            if wait >= Duration::from_micros(500) { return Some(wait); }
        }
        Some(Duration::ZERO)
    }

    #[cfg(test)]
    fn should_present(&self, now: Instant, last: Option<Instant>, queued: usize) -> bool {
        self.plan(now, last, queued).is_some()
    }
}""", "present_plan")
    patch(io, """        if media == 0 || old_media == 0 || media < old_media {
            self.dense = 0;
            return;
        }""", """        if media == 0 || old_media == 0 || media < old_media
            || (encoded != 0 && old_encoded != 0 && encoded < old_encoded) {
            self.dense = 0;
            self.cadence_us = 0;
            self.recover_until = None;
            *self.present.burst.lock().unwrap() = None;
            return;
        }""", "reset")
    patch(io, """        if !active || !(80..=1000).contains(&gap) { return; }
        let extra = gap.saturating_sub(sent.max(source));""", """        if source > 48 {
            self.cadence_us = 0;
            self.recover_until = None;
            *self.present.burst.lock().unwrap() = None;
        } else if source >= 4 {
            let sample = source as u32 * 1000;
            self.cadence_us = if self.cadence_us == 0 { sample }
                else { (self.cadence_us * 7 + sample) / 8 };
        }
        if !active || !(24..=1000).contains(&gap) { return; }
        let extra = gap.saturating_sub(sent.max(source));
        if gap > self.peak[2] { self.peak = [source, sent, gap, extra]; }""", "peak")
    patch(io, """        if source > 48 || sent > 60 || extra < 80 { return; }
        self.worst_ms = self.worst_ms.max(extra as u32);
        let until = now + Duration::from_millis(extra.clamp(90, 320));
        self.recover_until = Some(until);
        *self.present.until.lock().unwrap() = Some(until);""", """        if source > 48 || sent > 60 { return; }
        // Only post-encode timestamps from a continuous high-rate source
        // qualify for early recovery. Leave the bitrate thresholds unchanged.
        let early = encoded != 0 && old_encoded != 0 && source > 0 && source <= 25
            && sent <= 30 && extra >= 18 && (4000..=25000).contains(&self.cadence_us);
        if !early && extra < 80 { return; }
        self.worst_ms = self.worst_ms.max(extra as u32);
        let until = now + Duration::from_millis(extra.clamp(45, 320));
        self.recover_until = Some(until);
        let spacing = if self.cadence_us == 0 { 8000 }
            else { (self.cadence_us * 3 / 4).clamp(4000, 8000) };
        *self.present.burst.lock().unwrap() = Some(BurgerBurst {
            until, spacing: Duration::from_micros(spacing as u64), tail_available: early,
        });""", "early")
    patch(io, """                let frame_now = Instant::now();
                let depth = burst_queue.read().unwrap().len();
                if !burger_present.should_present(frame_now, burger_last_frame, depth) {
                    return;
                }""", """                let depth = burst_queue.read().unwrap().len();
                let Some(wait) = burger_present.plan(Instant::now(), burger_last_frame, depth)
                    else { return; };
                // Never hold the queue lock while pacing. The network loop
                // keeps receiving. Skip the wait if a newer frame is ready.
                if cfg!(windows) && !wait.is_zero() && burst_queue.read().unwrap().is_empty() {
                    std::thread::sleep(wait);
                }
                let frame_now = Instant::now();""", "tail")
    anchor = "                            let transit: HashMap<_, _> = self.video_threads.iter_mut().map(|(&k,v)|"
    patch(io, anchor, """                            // At most one matching set of timestamps per display per
                            // sample. Keep the actual arrival and output peaks separate.
                            for (&display, v) in self.video_threads.iter_mut() {
                                let [source, encoded, arrival, extra] = std::mem::take(&mut v.burger_delivery.peak);
                                if arrival >= 32 {
                                    log::debug!("Burger motion peak: display={} source={} encoded={} arrival={} added={} ms",
                                        display, source, encoded, arrival, extra);
                                }
                            }
""" + anchor, "motion_log")
    anchor = "    #[test]\n    fn late_burst_keeps_first_and_last_and_stops_coalescing() {"
    patch(io, anchor, r"""    #[test]
    fn short_jitter_keeps_reference_order_and_never_reduces_bitrate() {
        let now = Instant::now();
        let mut d = flowing(now);
        d.observe(now, 34, 1056, 1060, 0);
        assert_eq!(d.peak, [7, 7, 34, 27]);
        assert_eq!(d.pending_ms, 0);
        assert_eq!(d.present.plan(now, now.checked_sub(Duration::from_millis(34)), 4), Some(Duration::ZERO));
        assert_eq!(d.present.plan(now + Duration::from_millis(2), Some(now), 3), None);
        assert_eq!(d.present.plan(now + Duration::from_millis(6), Some(now), 2), Some(Duration::ZERO));
        assert_eq!(d.present.plan(now + Duration::from_millis(2), Some(now), 0), Some(Duration::from_millis(2)));
        assert_eq!(d.present.plan(now + Duration::from_millis(3), Some(now), 0), Some(Duration::ZERO));
        let later = now + Duration::from_millis(60);
        assert_eq!(d.present.plan(later, Some(later), 4), Some(Duration::ZERO));
    }
    #[test]
    fn quiet_desktop_legacy_clock_and_slow_encoder_do_not_start_short_recovery() {
        let now = Instant::now();
        for (media, encoded) in [(1083,1087), (1056,1087), (1056,0), (1056,20), (0,0)] {
            let mut d = flowing(now);
            d.observe(now, 34, media, encoded, 0);
            assert!(d.recover_until.is_none());
            assert_eq!(d.present.plan(now, Some(now), 3), Some(Duration::ZERO));
        }
        for (media, encoded) in [(0,0), (2000,2004), (1,2)] {
            let mut d = flowing(now);
            d.observe(now, 65, 1056, 1060, 0);
            d.observe(now, 128, media, encoded, 0);
            assert!(d.recover_until.is_none());
            assert_eq!(d.present.plan(now, Some(now), 3), Some(Duration::ZERO));
        }
    }

""" + anchor, "tests")


def apply_burger_busy_gpu() -> None:
    """Limit contention on a DXGI monitor device after repeated late hardware frames."""
    def patch(path, old, new, label):
        replace_exact(pathlib.Path(path), old, new, "busy_gpu_" + label)

    video = "src/server/video_service.rs"
    io = "src/client/io_loop.rs"
    anchor = """    #[cfg(windows)]
    fn burger_rebind_dxgi(&mut self) -> bool {"""
    patch("libs/scrap/src/common/mod.rs", anchor, """    #[cfg(windows)]
    fn burger_gpu_priority(&mut self, _active: bool) -> bool {
        false
    }
""" + anchor, "trait")
    anchor = "    fn burger_rebind_dxgi(&mut self) -> bool {"
    patch("libs/scrap/src/common/dxgi.rs", anchor, """    fn burger_gpu_priority(&mut self, active: bool) -> bool {
        self.inner.burger_gpu_priority(active)
    }

""" + anchor, "forward")
    anchor = "    pub(crate) fn burger_rebind_dxgi(&mut self) -> bool {"
    patch("libs/scrap/src/dxgi/mod.rs", anchor, r"""    // Only the D3D11 device owned by this capturer. Never change the process,
    // game, adapter or global priority. A lost device naturally drops the hint.
    pub(crate) fn burger_gpu_priority(&mut self, active: bool) -> bool {
        if self.device.is_null() || (active && (self.is_gdi() || !self.output_texture
            || self.duplication.is_null())) {
            return false;
        }
        // IDXGIDevice::SetGPUThreadPriority, absolute flag and the lowest
        // soft real-time band. This band still yields to normal rendering.
        const SOFT: i32 = (1 << 30) | 16;
        unsafe {
            let mut raw: *mut IDXGIDevice = ptr::null_mut();
            let hr = (*self.device.0).QueryInterface(
                &IID_IDXGIDevice, &mut raw as *mut _ as *mut *mut _);
            if hr != S_OK || raw.is_null() { return false; }
            let dx = ComPtr(raw);
            if active {
                // Do not override an existing non-default device policy.
                let mut current = 0;
                if (*dx.0).GetGPUThreadPriority(&mut current) != S_OK || current != 0 {
                    return false;
                }
            }
            // GetGPUThreadPriority returns the relative value even after a
            // successful absolute request. Explicitly reset on the way out.
            (*dx.0).SetGPUThreadPriority(if active { SOFT } else { 0 }) == S_OK
        }
    }

""" + anchor, "device")
    anchor = "#[derive(Default)]\nstruct BurgerVideoTiming {"
    patch(video, anchor, r"""#[cfg(all(windows, feature = "vram"))]
#[derive(Default)]
struct BurgerGpuBudget {
    late: u16,
    active: bool,
    disabled: bool,
    last: Option<Instant>,
    last_pressure: Option<Instant>,
}

#[cfg(all(windows, feature = "vram"))]
impl BurgerGpuBudget {
    // Budget only fresh frames. An isolated keyframe, idle desktop, delayed
    // network write or a single DXGI rebind cannot turn on priority.
    fn sample(&mut self, now: Instant, eligible: bool, work: Option<Duration>,
        budget: Duration) -> Option<bool> {
        if self.disabled { return None; }
        let idle = self.last.is_some_and(|t| now.saturating_duration_since(t)
            >= Duration::from_millis(600));
        if idle || !eligible {
            self.late = 0;
            self.last = None;
            self.last_pressure = None;
            if std::mem::take(&mut self.active) { return Some(false); }
        }
        if !eligible { return None; }
        let work = work?;
        self.last = Some(now);
        self.late = (self.late << 1) | u16::from(work >= budget);
        if !self.active && self.late.count_ones() >= 4 {
            self.active = true;
            self.last_pressure = Some(now);
            return Some(true);
        }
        if self.active {
            if work >= budget * 3 / 5 {
                self.last_pressure = Some(now);
            } else if self.last_pressure.is_some_and(|t| now.saturating_duration_since(t)
                >= Duration::from_secs(3)) {
                self.active = false;
                self.late = 0;
                self.last_pressure = None;
                return Some(false);
            }
        }
        None
    }
}

#[cfg(all(test, windows, feature = "vram"))]
mod burger_gpu_tests {
    use super::*;
    fn run(g: &mut BurgerGpuBudget, now: Instant, ms: u64, eligible: bool) -> Option<bool> {
        g.sample(now, eligible, Some(Duration::from_millis(ms)), Duration::from_micros(6944))
    }
    #[test]
    fn gated_by_real_overruns_and_recent_motion() {
        let mut g = BurgerGpuBudget::default();
        let t = Instant::now();
        for i in 0..32 {
            let now = t + Duration::from_millis(9 * i);
            assert_eq!(run(&mut g, now, 16, false), None);
            assert_eq!(run(&mut g, now, if i == 0 { 180 } else { 3 }, true), None);
        }
        for i in 0..4 {
            let now = t + Duration::from_millis(300 + 10*i);
            assert_eq!(run(&mut g, now, 9, true), (i == 3).then_some(true));
        }
        assert_eq!(run(&mut g, t + Duration::from_millis(351), 14, true), None);
        assert_eq!(run(&mut g, t + Duration::from_millis(361), 14, false), Some(false));
        assert_eq!(run(&mut g, t + Duration::from_millis(371), 14, false), None);
    }
    #[test]
    fn idle_and_sustained_headroom_release_priority() {
        let t = Instant::now();
        for idle in [false, true] {
            let mut g = BurgerGpuBudget::default();
            for i in 0..4 {
                run(&mut g, t + Duration::from_millis(i*10), 9, true);
            }
            assert!(g.active);
            if idle {
                assert_eq!(g.sample(t + Duration::from_secs(1), true, None,
                    Duration::from_millis(7)), Some(false));
            } else {
                for i in 1..300 {
                    assert_eq!(run(&mut g, t + Duration::from_millis(30+i*10), 3, true), None);
                }
                assert_eq!(run(&mut g, t + Duration::from_millis(3030), 3, true), Some(false));
            }
            assert!(!g.active);
        }
    }
    #[test]
    fn stalls_cannot_accumulate_across_idle_or_a_disabled_device() {
        let mut g = BurgerGpuBudget::default();
        let t = Instant::now();
        for i in 0..10 { assert_eq!(run(&mut g, t + Duration::from_secs(i), 88, true), None); }
        g.disabled = true;
        for i in 0..20 { assert_eq!(run(&mut g, t + Duration::from_secs(10)
            + Duration::from_millis(8*i), 15, true), None); }
    }
}

""" + anchor, "budget")
    anchor = "    let mut burger_timing = BurgerVideoTiming::default();"
    patch(video, anchor, anchor + """
    #[cfg(all(windows, feature = "vram"))]
    let mut gpu_budget = BurgerGpuBudget::default();""", "state")
    anchor = "        let mut fresh = None;"
    patch(video, anchor, anchor + """
        #[cfg(all(windows, feature = "vram"))]
        let mut gpu_work = None;""", "reset")
    anchor = "                    burger_max_encode_ms = burger_max_encode_ms.max(enc_start.elapsed().as_millis() as u32);"
    patch(video, anchor, """                    let encode_elapsed = enc_start.elapsed();
                    #[cfg(all(windows, feature = "vram"))]
                    if !result.send_conn_ids.is_empty() { gpu_work = Some(encode_elapsed); }
                    burger_max_encode_ms = burger_max_encode_ms.max(encode_elapsed.as_millis() as u32);""", "duration")
    anchor = "        let mut fetched_conn_ids = HashSet::new();"
    patch(video, anchor, r"""        #[cfg(all(windows, feature = "vram"))]
        {
            let candidate = paced && burger_timing.encoder_fps >= 120 && encoder.input_texture()
                && !c.is_gdi() && c.privacy_mode_id == INVALID_PRIVACY_MODE_CONN_ID
                && c._capturer_privacy_mode_id == INVALID_PRIVACY_MODE_CONN_ID;
            if let Some(raise) = gpu_budget.sample(Instant::now(), candidate, gpu_work, spf) {
                let accepted = c.burger_gpu_priority(raise);
                if !accepted {
                    gpu_budget.disabled = true;
                    gpu_budget.active = false;
                }
                let state = if !accepted { 2 } else { raise as u32 };
                BURGER_GPU_STATE.lock().unwrap().insert(display_idx, state);
                log::debug!("Burger GPU scheduling: display={} requested={} accepted={}",
                    display_idx, raise, accepted);
            }
        }

""" + anchor, "apply")
    anchor = "    static ref BURGER_VIDEO_WAITS: Mutex<HashMap<usize, (u32, u32)>> = Default::default();"
    patch(video, anchor, anchor + """
    static ref BURGER_GPU_STATE: Mutex<HashMap<usize, u32>> = Default::default();""", "states")
    anchor = "pub fn burger_capture_wait_ms() -> HashMap<u32, u32> {"
    patch(video, anchor, """pub fn burger_gpu_states() -> HashMap<u32, u32> {
    BURGER_GPU_STATE.lock().unwrap().iter().map(|(&k, &v)| (k as u32, v)).collect()
}

""" + anchor, "report")
    anchor = "        BURGER_VIDEO_WAITS.lock().unwrap().remove(&self.display_idx);"
    patch(video, anchor, anchor + """
        BURGER_GPU_STATE.lock().unwrap().remove(&self.display_idx);""", "clear")
    anchor = "  uint32 burger_transit_stall_ms = 114;"
    patch("libs/base/protos/message.proto", anchor, anchor + """
  // 0 normal, 1 capture device scheduling requested successfully, 2 unavailable
  map<uint32, uint32> burger_gpu_state = 115;""", "proto")
    anchor = "                            probe.burger_capture_fps = video_service::burger_capture_fps();"
    patch("src/server/connection.rs", anchor, anchor + """
                            probe.burger_gpu_state = video_service::burger_gpu_states();""", "probe")
    anchor = "                        if t.burger_transit_stall_ms != 0 {"
    patch(io, anchor, r"""                        // Preserve time-aligned native host counters even if a
                        // stall never reaches the network feedback threshold.
                        if t.burger_max_encode_ms.values().any(|&v| v >= 16)
                            || t.burger_send_ms.values().any(|&v| v >= 32)
                            || t.burger_fetch_wait_ms.values().any(|&v| v >= 32)
                            || t.burger_gpu_state.values().any(|&v| v == 1)
                            || t.burger_capture_fps.iter().any(|(k, &fps)| fps >= 15 &&
                                t.burger_source_gap_ms.get(k).copied().unwrap_or(0) >= 40) {
                            log::debug!("Burger host sample: capture={:?} sent={:?} source={:?} acquire={:?} checks={:?} encode={:?} fetch={:?} write={:?} gpu={:?}",
                                t.burger_capture_fps, t.burger_sent_fps, t.burger_source_gap_ms,
                                t.burger_capture_wait_ms, t.burger_checks_ms, t.burger_max_encode_ms,
                                t.burger_fetch_wait_ms, t.burger_send_ms, t.burger_gpu_state);
                        }
""" + anchor, "log")
    anchor = """                display, source, sent, gap, extra);
        }
        if source > 48 || sent > 60 { return; }"""
    patch(io, anchor, r"""                display, source, sent, gap, extra);
        }
        if gap >= 48 && old_encoded >= old_media && encoded >= media {
            // Before/after timestamps for the same frame use one host clock.
            log::debug!("Burger encode span: display={} previous={} current={} between={} arrival={} ms",
                display, old_encoded - old_media, encoded - media, media.saturating_sub(old_encoded), gap);
        }
        if source > 48 || sent > 60 { return; }""", "span")

    # The SWITCH for a confirmed display geometry change is a planned rebuild.
    # One immediate restart avoids both sleeps. Keep error backoff on repetition.
    anchor = "fn run(vs: VideoService) -> ResultType<()> {"
    patch(video, anchor, r"""#[cfg(windows)]
#[derive(Debug)]
struct BurgerDisplayChanged;
#[cfg(windows)]
impl std::fmt::Display for BurgerDisplayChanged {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("SWITCH")
    }
}
#[cfg(windows)]
impl std::error::Error for BurgerDisplayChanged {}

fn run(vs: VideoService) -> ResultType<()> {
    #[cfg(windows)]
    {
        match run_once(vs.clone()) {
            Err(e) if e.is::<BurgerDisplayChanged>() && vs.source.is_monitor() && vs.sp.ok() => {
                // run_once has already dropped the old encoder and capturer.
                // Re-check desktop, privacy and mode on the normal startup path.
                crate::platform::windows::try_change_desktop();
                log::debug!("Burger display restart: geometry changed");
                run_once(vs)
            }
            result => result,
        }
    }
    #[cfg(not(windows))]
    run_once(vs)
}

fn run_once(vs: VideoService) -> ResultType<()> {""", "display_restart")
    anchor = """            bail!("SWITCH");
        }
    }
    Ok(())
}

pub fn make_display_changed_msg("""
    patch(video, anchor, """            #[cfg(windows)]
            return Err(BurgerDisplayChanged.into());
            #[cfg(not(windows))]
""" + anchor, "display_switch")


def apply_burger_monitor_startup() -> None:
    """Do not lay out the statistics chart while a Windows sub-engine starts."""
    model = pathlib.Path("flutter/lib/models/model.dart")
    overlay = pathlib.Path("flutter/lib/common/widgets/overlay.dart")
    replace_exact(model, """  final List<BurgerSample> points = [];
  Map<String, dynamic> _host = const {};""", """  final List<BurgerSample> points = [];
  // Keep the overlay visible through idle frames after video has started.
  bool hasVideo = false;
  Map<String, dynamic> _host = const {};""", "monitor_video_state")
    replace_exact(model, """  void reset(bool isDirect, String path) {
    points.clear();""", """  void reset(bool isDirect, String path) {
    hasVideo = false;
    points.clear();""", "monitor_reset_on_connection")
    replace_exact(model, """      _display = display;
      points.clear();""", """      _display = display;
      hasVideo = false;
      points.clear();""", "monitor_reset_on_display")
    replace_exact(model, """    points.removeWhere((p) => now - p.timeMs > 60000);""",
                  """    if (direct != null && (points.last.values.first ?? 0) > 0) {
      hasVideo = true;
    }
    points.removeWhere((p) => now - p.timeMs > 60000);""", "monitor_first_decoded_sample")
    replace_exact(model, """    if (_show != show) {
      _show = show;
      notifyListeners();
    }
  }

  updateQualityStatus""", """    if (_show != show) {
      _show = show;
      if (!isWindows || burgerHistory.hasVideo) notifyListeners();
    }
  }

  updateQualityStatus""", "monitor_defer_initial_notification")
    replace_exact(overlay, """      if (!model.show) return const SizedBox.shrink();
      final h = model.burgerHistory;""", """      final h = model.burgerHistory;
      // The saved toggle is available before the new Flutter engine has a
      // video surface. Avoid constructing dozens of empty chart paragraphs
      // in that startup frame, including on rebuilds from unrelated widgets.
      if (!model.show || (isWindows && !h.hasVideo)) {
        return const SizedBox.shrink();
      }""", "monitor_wait_for_video")


def apply_burger_capture_recovery() -> None:
    """Avoid premature DXGI fallback, recover the original path, and cut GDI memory traffic."""
    def patch(path, old, new, label):
        replace_exact(pathlib.Path(path), old, new, "capture_recovery_" + label)

    video = "src/server/video_service.rs"
    dxgi = "libs/scrap/src/dxgi/mod.rs"
    gdi = "libs/scrap/src/dxgi/gdi.rs"
    io = "src/client/io_loop.rs"

    # GetDIBits requires an unselected bitmap. Request a top-down BI_RGB DIB
    # directly instead of mirroring and rotating an entire bottom-up image.
    patch(gdi, """            let res = SelectObject(dc, bmp as _);
            if res.is_null() || res == HGDI_ERROR {
                DeleteDC(screen_dc);
                DeleteDC(dc);
                DeleteObject(bmp as _);
                return Err("Can't select Windows buffer".into());
            }
            Ok(Self {""", "            Ok(Self {", "select_per_blit")
    patch(gdi, """            let res = BitBlt(""", """            let original = SelectObject(self.dc, self.bmp as _);
            if original.is_null() || original == HGDI_ERROR {
                return Err("Can't select Windows buffer".into());
            }
            let res = BitBlt(""", "select")
    patch(gdi, """            if res == 0 {
                return Err("Failed to copy screen to Windows buffer".into());
            }

            let stride = self.width * PIXEL_WIDTH;
            let size: usize = (stride * self.height) as usize;
            let mut data1: Vec<u8> = Vec::with_capacity(size);
            data1.set_len(size);
            data.resize(size, 0);""", """            let restored = SelectObject(self.dc, original);
            if restored.is_null() || restored == HGDI_ERROR || res == 0 {
                return Err("Failed to copy screen to Windows buffer".into());
            }
            let size = self.width as usize * self.height as usize * PIXEL_WIDTH as usize;
            data.resize(size, 0);""", "restore")
    patch(gdi, "                    biHeight: self.height as _,",
          "                    biHeight: -self.height, // top-down BGRA", "top_down")
    patch(gdi, "                    biSizeImage: (self.width * self.height * PIXEL_WIDTH) as _,",
          "                    biSizeImage: size as _,", "image_size")
    patch(gdi, """            if res == 0 {
                return Err("GetDIBits failed".into());
            }
            crate::common::ARGBMirror(
                data.as_ptr(),
                stride,
                data1.as_mut_ptr(),
                stride,
                self.width,
                self.height,
            );
            crate::common::ARGBRotate(
                data1.as_ptr(),
                stride,
                data.as_mut_ptr(),
                stride,
                self.width,
                self.height,
                crate::RotationMode::kRotate180,
            );""", """            if res != self.height {
                return Err("Incomplete GDI screen read".into());
            }""", "complete_scanlines")
    patch(dxgi, """                            crate::would_block_if_equal(
                                &mut self.saved_raw_data,
                                &self.gdi_buffer,
                            )?;
                            &self.gdi_buffer""", """                            if self.saved_raw_data == self.gdi_buffer {
                                return Err(io::ErrorKind::WouldBlock.into());
                            }
                            // Keep the delivered buffer as the comparison image.
                            mem::swap(&mut self.saved_raw_data, &mut self.gdi_buffer);
                            &self.saved_raw_data""", "swap")
    anchor = "impl Drop for CapturerGDI {"
    patch(gdi, anchor, r"""#[cfg(test)]
mod burger_gdi_tests {
    use super::*;

    #[test]
    fn gdi_top_down_graphics_and_buffer_reuse() {
        // Draw into a private compatible bitmap. No desktop pixels are read.
        let name: Vec<u16> = "DISPLAY\0".encode_utf16().collect();
        let mut c = CapturerGDI::new(&name, 7, 5).unwrap();
        unsafe {
            let src = CreateCompatibleDC(c.screen_dc);
            assert!(!src.is_null());
            let bmp = CreateCompatibleBitmap(c.screen_dc, 7, 5);
            assert!(!bmp.is_null());
            let old = SelectObject(src, bmp as _);
            assert!(!old.is_null() && old != HGDI_ERROR);
            DeleteDC(c.screen_dc);
            c.screen_dc = src;
            let mut pixels = Vec::new();
            for n in [17u32, 71, 71, 200] {
                let previous = pixels.as_ptr();
                for y in 0..5 {
                    for x in 0..7 {
                        let color = n | ((x as u32 * 30) << 8) | ((y as u32 * 40) << 16);
                        assert_ne!(winapi::um::wingdi::SetPixelV(src, x, y, color), 0);
                    }
                }
                c.frame(&mut pixels).unwrap();
                assert_eq!(pixels.len(), 7 * 5 * 4);
                if n != 17 { assert_eq!(pixels.as_ptr(), previous); }
                for (i, p) in pixels.chunks_exact(4).enumerate() {
                    assert_eq!(&p[..3], &[(i / 7 * 40) as u8, (i % 7 * 30) as u8, n as u8]);
                }
            }
            SelectObject(src, old);
            DeleteObject(bmp as _);
        }
    }
}

""" + anchor, "test_readback")

    # A timeout only means "nothing changed before this poll deadline". Use
    # elapsed startup time, not a count of fast polls at 120/144 Hz. Probe a
    # fallback at most once per backoff interval, including across SWITCHes.
    anchor = "    #[cfg(windows)]\n    fn burger_rebind_dxgi(&mut self) -> bool {"
    patch("libs/scrap/src/common/mod.rs", anchor, """    #[cfg(windows)]
    fn burger_probe_dxgi(&mut self) -> bool {
        false
    }
""" + anchor, "probe_trait")
    anchor = "    fn burger_rebind_dxgi(&mut self) -> bool {"
    patch("libs/scrap/src/common/dxgi.rs", anchor, """    fn burger_probe_dxgi(&mut self) -> bool {
        self.inner.burger_probe_dxgi()
    }

""" + anchor, "probe_forward")
    anchor = "    pub(crate) fn burger_rebind_dxgi(&mut self) -> bool {"
    patch(dxgi, anchor, r"""    // Keep the GDI context live on every failure. Probe only the output we
    // already own. Do not map, send or record any pixels from the probe.
    pub(crate) fn burger_probe_dxgi(&mut self) -> bool {
        if !self.is_gdi() || self.device.is_null() || self.display.inner.is_null()
            || self.display.gdi || self.output_texture {
            return false;
        }
        unsafe {
            if (*self.device.0).GetDeviceRemovedReason() != S_OK { return false; }
            // One duplication per output per process. Discard the failed one.
            let _ = self.release_frame();
            self.texture = ComPtr(ptr::null_mut());
            self.surface = ComPtr(ptr::null_mut());
            self.hdr = None;
            self.duplication = ComPtr(ptr::null_mut());
            let mut output: DXGI_OUTPUT_DESC = mem::zeroed();
            if (*self.display.inner.0).GetDesc(&mut output) != S_OK
                || !Self::burger_same_output(&self.display.desc, &output) {
                return false;
            }
            let mut raw = ptr::null_mut();
            let hr = Self::duplicate_output(&self.display, self.device.0, &mut raw);
            let probe = ComPtr(raw);
            if hr != S_OK || probe.is_null() { return false; }
            let mut info: DXGI_OUTDUPL_FRAME_INFO = mem::zeroed();
            let mut frame = ptr::null_mut();
            let hr = (*probe.0).AcquireNextFrame(24, &mut info, &mut frame);
            let image = ComPtr(frame);
            if hr != S_OK { return false; }
            let present = !image.is_null() && *info.LastPresentTime.QuadPart() != 0
                && info.AccumulatedFrames != 0;
            drop(image);
            (*probe.0).ReleaseFrame() == S_OK && present
                && (*self.device.0).GetDeviceRemovedReason() == S_OK
                && (*self.display.inner.0).GetDesc(&mut output) == S_OK
                && Self::burger_same_output(&self.display.desc, &output)
        }
    }

""" + anchor, "probe_present")
    anchor = "#[cfg(windows)]\nstruct DxgiRecoveryState {"
    patch(video, anchor, r"""#[cfg(windows)]
fn burger_no_first_frame(polls: u32, waited: Duration, recovering: bool) -> bool {
    let grace = if recovering { DXGI_RECOVERY_FRAME_GRACE } else { Duration::from_millis(500) };
    polls >= 4 && waited >= grace
}

#[cfg(windows)]
#[derive(Default)]
struct BurgerCaptureRetry {
    next: Option<Instant>,
    probes: u32,
}

#[cfg(windows)]
impl BurgerCaptureRetry {
    fn due(&mut self, now: Instant) -> bool {
        let next = self.next.get_or_insert(now + Duration::from_secs(8));
        if now < *next { return false; }
        self.probes = self.probes.saturating_add(1);
        let seconds = match self.probes { 1 => 30, 2 => 90, _ => 300 };
        *next = now + Duration::from_secs(seconds);
        true
    }
}

#[cfg(all(windows, test))]
mod burger_capture_tests {
    use super::*;

    #[test]
    fn first_frame_grace_is_independent_of_fast_polls() {
        for fps in [60, 120, 144] {
            assert!(!burger_no_first_frame(4, Duration::from_millis(4000 / fps), false));
        }
        assert!(!burger_no_first_frame(0, Duration::from_secs(9), false));
        assert!(!burger_no_first_frame(100, Duration::from_millis(499), false));
        assert!(burger_no_first_frame(4, Duration::from_millis(500), false));
        assert!(!burger_no_first_frame(70, Duration::from_millis(1999), true));
        assert!(burger_no_first_frame(70, Duration::from_secs(2), true));
    }

    #[test]
    fn retry_budget_survives_restarts_without_a_probe_loop() {
        let mut r = BurgerCaptureRetry::default();
        let t = Instant::now();
        assert!(!r.due(t));
        for n in [8, 38, 128, 428, 728] {
            assert!(!r.due(t + Duration::from_secs(n - 1)));
            assert!(r.due(t + Duration::from_secs(n)));
            assert!(!r.due(t + Duration::from_secs(n)));
        }
    }
}

""" + anchor, "grace_and_budget")
    patch(video, "    fallback_pending: bool,", """    fallback_pending: bool,
    retry: BurgerCaptureRetry,""", "retry_state")
    patch(video, "            fallback_pending: false,", """            fallback_pending: false,
            retry: BurgerCaptureRetry::default(),""", "retry_init")
    patch(video, """    // ACCESS_LOST marks the next successful capturer creation as a recovery. This timestamp is
    // consumed once and temporarily holds off the normal WouldBlock-to-GDI fallback, giving the
    // replacement DXGI capturer time to produce its first frame. Normal startup is unaffected.
    let dxgi_recovery_started = dxgi_recovery_state
        .lock()
        .unwrap()
        .take_restart_pending()
        .then(Instant::now);""", """    let burger_recovering = dxgi_recovery_state.lock().unwrap().take_restart_pending();""", "recovery_grace")
    patch(video, """    let mut try_gdi = 1;""", """    let mut try_gdi = 1u32;
    #[cfg(windows)]
    let mut burger_retry_clock = start;
    #[cfg(windows)]
    let mut burger_retry_cleared = false;""", "clock")
    patch(video, """            VRamEncoder::set_fallback_gdi(sp.name(), true);""", """            // The next run must actually open GDI before encoder selection.
            // get_encoder_config already disables VRAM for a live GDI source
            // and Raii restores it on drop. A process-wide flag left behind
            // here used to disable texture encoding past the next reconnect.
            dxgi_recovery_state.lock().unwrap().fallback_pending = true;""", "scoped_fallback")
    patch(video, """                    #[cfg(feature = "vram")]
                    if try_gdi == 1 && !c.is_gdi() {
                        VRamEncoder::set_fallback_gdi(sp.name(), false);
                    }
                    try_gdi = 0;""", """                    try_gdi = 0;""", "no_stale_global")
    patch(video, """                if dxgi_recovery_started
                    .map(|started| started.elapsed() >= DXGI_RECOVERY_FRAME_GRACE)
                    .unwrap_or(true)
                {
                    if try_gdi > 0 && !c.is_gdi() {
                        if try_gdi > 3 {
                            c.set_gdi();
                            try_gdi = 0;
                            log::info!("No image, fall back to gdi");
                        }
                        try_gdi += 1;
                    }
                }""", """                if try_gdi != 0 && !c.is_gdi() {
                    if burger_no_first_frame(try_gdi, start.elapsed(), burger_recovering) {
                        if !c.set_gdi() { bail!("SWITCH"); }
                        log::info!("No first image after {:?}, fall back to GDI", start.elapsed());
                        try_gdi = 0;
                    } else {
                        try_gdi = try_gdi.saturating_add(1);
                    }
                }""", "startup_timeout")
    anchor = """        frame_controller.reset();
        burger_pre_peak = burger_pre_peak.max(burger_pre_start.elapsed().as_millis() as u32);"""
    patch(video, anchor, r"""        #[cfg(windows)]
        if vs.source.is_monitor() && !last_portable_service_running
            && c.privacy_mode_id == INVALID_PRIVACY_MODE_CONN_ID
            && c._capturer_privacy_mode_id == INVALID_PRIVACY_MODE_CONN_ID
            && now.duration_since(burger_retry_clock) >= Duration::from_secs(1)
        {
            burger_retry_clock = now;
            if c.is_gdi() {
                burger_retry_cleared = false;
                let due = dxgi_recovery_state.lock().unwrap().retry.due(now);
                if due && scrap::codec::enable_directx_capture()
                    && !crate::platform::windows::desktop_changed()
                    && c.burger_probe_dxgi()
                {
                    if crate::platform::windows::desktop_changed() { bail!("Desktop changed"); }
                    check_privacy_mode_changed(&sp, display_idx, &c)?;
                    log::info!("Burger GDI recovery: DXGI presented a fresh image, reopening video");
                    dxgi_recovery_state.lock().unwrap().restart_pending = true;
                    // Re-enter the same full, bounded setup used for geometry
                    // changes. Never pass a GDI buffer into a texture encoder.
                    return Err(BurgerDisplayChanged.into());
                }
            } else if !burger_retry_cleared && try_gdi == 0 && start.elapsed() >= Duration::from_secs(30) {
                dxgi_recovery_state.lock().unwrap().retry = BurgerCaptureRetry::default();
                burger_retry_cleared = true;
            }
        }

""" + anchor, "reopen_only_on_present")
    patch(video, 'log::debug!("Burger display restart: geometry changed");',
          'log::debug!("Burger display restart: capture path or geometry changed");', "restart_log")

    # Optional per-monitor telemetry. Never infer host capture from viewer GPU decoding.
    anchor = "    static ref BURGER_GPU_STATE: Mutex<HashMap<usize, u32>> = Default::default();"
    patch(video, anchor, anchor + """
    static ref BURGER_CAPTURE_PATH: Mutex<HashMap<usize, u32>> = Default::default();""", "path_map")
    anchor = "pub fn burger_gpu_states() -> HashMap<u32, u32> {"
    patch(video, anchor, """pub fn burger_capture_paths() -> HashMap<u32, u32> {
    BURGER_CAPTURE_PATH.lock().unwrap().iter().map(|(&k, &v)| (k as u32, v)).collect()
}

""" + anchor, "path_get")
    anchor = "        BURGER_GPU_STATE.lock().unwrap().remove(&self.display_idx);"
    patch(video, anchor, anchor + """
        BURGER_CAPTURE_PATH.lock().unwrap().remove(&self.display_idx);""", "path_clear")
    anchor = "    let mut burger_retry_cleared = false;"
    patch(video, anchor, anchor + """
    #[cfg(windows)]
    let mut burger_path = 0u32;""", "path_init")
    anchor = """        #[cfg(windows)]
        let paced = dxgi_monitor && spf <= Duration::from_micros(8334);"""
    patch(video, anchor, """        #[cfg(windows)]
        if vs.source.is_monitor() && !last_portable_service_running
            && c.privacy_mode_id == INVALID_PRIVACY_MODE_CONN_ID
            && c._capturer_privacy_mode_id == INVALID_PRIVACY_MODE_CONN_ID
        {
            #[cfg(feature = "vram")]
            let texture = encoder.input_texture();
            #[cfg(not(feature = "vram"))]
            let texture = false;
            let path = if c.is_gdi() { 3 } else if texture { 1 } else { 2 };
            if path != burger_path {
                BURGER_CAPTURE_PATH.lock().unwrap().insert(display_idx, path);
                burger_path = path;
                log::debug!("Burger monitor capture path: display={} path={}", display_idx, path);
            }
        }
""" + anchor, "path_set")
    anchor = "  map<uint32, uint32> burger_gpu_state = 115;"
    patch("libs/base/protos/message.proto", anchor, anchor + """
  // Windows monitor: 1 DXGI texture, 2 DXGI system memory, 3 GDI. Omitted if unknown.
  map<uint32, uint32> burger_capture_path = 116;""", "proto")
    anchor = "                            probe.burger_gpu_state = video_service::burger_gpu_states();"
    patch("src/server/connection.rs", anchor, anchor + """
                            probe.burger_capture_path = video_service::burger_capture_paths();""", "test_delay")
    patch(io, """                            || t.burger_gpu_state.values().any(|&v| v == 1)""",
          """                            || t.burger_gpu_state.values().any(|&v| v == 1)
                            || t.burger_capture_fps.iter().any(|(k, &fps)| (5..20).contains(&fps) &&
                                t.burger_capture_wait_ms.get(k).copied().unwrap_or(0) >= 32)""", "slow_capture")
    patch(io, 'write={:?} gpu={:?}",', 'write={:?} gpu={:?} path={:?}",', "path_log")
    patch(io, "t.burger_fetch_wait_ms, t.burger_send_ms, t.burger_gpu_state);",
          "t.burger_fetch_wait_ms, t.burger_send_ms, t.burger_gpu_state, t.burger_capture_path);", "path_value")
    anchor = '                    "capture": &t.burger_capture_fps,'
    patch("src/ui_session_interface.rs", anchor, anchor + """
                    "path": &t.burger_capture_path,""", "path_json")
    model = "flutter/lib/models/model.dart"
    patch(model, "final int? selected, requested, cap, hz, queue, sent, target;",
          "final int? selected, requested, cap, hz, queue, sent, target, capturePath;", "sample_path")
    patch(model, "this.sent, this.target, this.capture, this.recv, this.drop,",
          "this.sent, this.target, this.capture, this.recv, this.drop, this.capturePath,", "path_ctor")
    anchor = "      renderMode: forDisplay(local['render']),"
    patch(model, anchor, anchor + """
      capturePath: multi ? null : forDisplay(host['path']),""", "path_sample")
    overlay = "flutter/lib/common/widgets/overlay.dart"
    patch(overlay, """      final format = [d.codecFormat, d.chroma, render]""", """      final capture = const <int, String>{1: 'DXGI', 2: 'DXGI-RAM', 3: 'GDI'}[last?.capturePath];
      final format = [capture, d.codecFormat, d.chroma, render]""", "path_ui")
    patch(overlay, """    text(route, 13, 16, 12, _white, bold: true, maxWidth: 146);
    text(format, 313, 16, 11.5, _muted, align: 1, maxWidth: 152);""", """    text(route, 13, 16, 12, _white, bold: true, maxWidth: 106);
    text(format, 313, 16, 11.5, _muted, align: 1, maxWidth: 190);""", "header_width")


def apply_burger_book_preferences() -> None:
    # An existing RustDesk opt-in must not upload local history to a new Burger account.
    ab = pathlib.Path("flutter/lib/models/ab_model.dart")
    replace_exact(ab, "final syncAbOption = 'sync-ab-with-recent-sessions';",
                  "String get syncAbOption => 'burger-v1-sync-recent-${gFFI.userModel.userName.value}';",
                  "burger_account_sync_opt_in")
    replace_exact(ab, "final sortAbTagsOption = 'sync-ab-tags';",
                  "final sortAbTagsOption = 'burger-v1-sync-ab-tags';", "burger_account_tag_sort")
    replace_exact(ab, "final filterAbTagOption = 'filter-ab-by-intersection';",
                  "final filterAbTagOption = 'burger-v1-filter-ab-by-intersection';", "burger_account_filter")
    replace_exact(pathlib.Path("flutter/lib/consts.dart"), 'kOptionCurrentAbName = "current-ab-name";',
                  'kOptionCurrentAbName = "burger-v1-current-ab-name";', "burger_account_last_book")


def apply_burger_accounts(account_host: str) -> None:
    """Use the build's HTTPS host. Never infer an account API from live ID/relay settings."""
    import re

    if not re.fullmatch(r"[a-zA-Z0-9.-]+", account_host):
        raise RuntimeError("Invalid Burger account host")
    origin = f"https://{account_host}"
    base = origin + "/burger/v1"
    ffi = pathlib.Path("src/flutter_ffi.rs")
    replace_exact(ffi, """pub fn main_get_api_server() -> String {
    get_api_server()
}""", '''pub fn main_get_api_server() -> String {
    "@BASE@".to_owned()
}'''.replace("@BASE@", base), "burger_account_api")

    # LocalConfig is shared with stock installations. Keep unrelated settings intact.
    config = pathlib.Path("libs/hbb_common/src/config.rs")
    replace_exact(config, "impl LocalConfig {", """impl LocalConfig {
    fn burger_account_key(key: &str) -> &str {
        match key {
            "access_token" => "burger_v1_access_token",
            "user_info" => "burger_v1_user_info",
            _ => key,
        }
    }
""", "burger_account_keys")
    for method in ("get_option", "get_option_from_file"):
        signature = f"    pub fn {method}(k: &str) -> String {{\n"
        anchor = "        get_or(\n            &OVERWRITE_LOCAL_SETTINGS,"
        replace_exact(config, signature + anchor,
                      signature + "        let k = Self::burger_account_key(k);\n" + anchor,
                      "burger_account_" + method)
    replace_exact(config, """    pub fn set_option(k: String, v: String) {
        if !is_option_can_save(&OVERWRITE_LOCAL_SETTINGS,""", """    pub fn set_option(k: String, v: String) {
        let k = Self::burger_account_key(&k).to_owned();
        if !is_option_can_save(&OVERWRITE_LOCAL_SETTINGS,""", "burger_account_write")
    for cache in ("ab", "group"):
        replace_exact(config, 'format!("{}_' + cache + '", APP_NAME.read().unwrap().clone())',
                      'format!("{}_burger_v1_' + cache + '", APP_NAME.read().unwrap().clone())',
                      "burger_account_cache_" + cache)

    session = pathlib.Path("src/ui_session_interface.rs")
    replace_exact(session, '    let token = LocalConfig::get_option("access_token");',
                  '    let token = String::new(); // Burger tokens never go to rendezvous or relay.',
                  "burger_no_rendezvous_bearer")
    replace_exact(session, """    pub fn get_audit_server(&self, typ: String) -> String {
        if LocalConfig::get_option("access_token").is_empty() {
            return "".to_owned();
        }
        crate::get_audit_server(
            Config::get_option("api-server"),
            Config::get_option("custom-rendezvous-server"),
            typ,
        )
    }""", """    pub fn get_audit_server(&self, _typ: String) -> String {
        // A separate account service does not grant remote audit permissions.
        String::new()
    }""", "burger_no_external_audit")
    lib = pathlib.Path("flutter/lib")
    # The upstream Rust transport can retry with invalid certificates. Account traffic
    # uses a validating Dart client, never follows redirects and never falls back.
    replace_exact(lib / "utils/http_service.dart",
                  "    // Use Rust HTTP implementation for non-web platforms for consistency.",
                  """    final accountRequest = url.origin == '@ORIGIN@' &&
        url.userInfo.isEmpty && url.path.startsWith('/burger/v1/api/');
    if (headers.values.any((value) => value.startsWith('Bearer br1_')) &&
        !accountRequest) {
      throw StateError('Burger Remote 账户请求地址无效');
    }
    if (accountRequest) {
      final client = http.Client();
      try {
        final req = http.Request(method.toString().split('.').last.toUpperCase(), url)
          ..followRedirects = false
          ..headers.addAll(headers);
        if (body != null) req.body = body as String;
        final res = await client.send(req).timeout(_requestTimeout);
        return await http.Response.fromStream(res).timeout(_requestTimeout);
      } finally {
        client.close();
      }
    }
    // Use Rust HTTP implementation for non-web platforms for consistency.""".replace("@ORIGIN@", origin),
                  "burger_strict_account_http")
    replace_exact(lib / "models/user_model.dart",
                  "    final resp = await http.post(Uri.parse('$url/api/login'),",
                  """    if (url != '@BASE@') throw StateError('Burger Remote 账户地址无效');
    final resp = await http.post(Uri.parse('$url/api/login'),""".replace("@BASE@", base),
                  "burger_account_login_origin")
    replace_exact(lib / "models/ab_model.dart",
                  "        peers.map((e) => e.toCustomJson(includingHash: true)).toList();",
                  "        peers.map((e) => e.toCustomJson(includingHash: false)).toList();",
                  "burger_book_no_peer_credentials")
    import hashlib
    dialog = lib / "common/widgets/login.dart"
    prefix = dialog.read_text(encoding="utf-8").split("void logOutConfirmDialog()")[0]
    if hashlib.sha256(prefix.encode()).hexdigest() != "0c71dda3b75d5d19bf4f067aac9ef48b37242e5eb26b7d21e3a8a50e8e84456c":
        raise RuntimeError("Unexpected upstream login dialog")
    replace_exact(dialog, prefix, r"""import 'dart:async';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_hbb/common/hbbs/hbbs.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import '../../common.dart';

Future<bool?>? _activeLoginDialog;

Future<bool?> loginDialog() => _activeLoginDialog ??=
    _openLoginDialog().whenComplete(() => _activeLoginDialog = null);

Future<bool?> _openLoginDialog() async {
  final email = TextEditingController();
  final code = TextEditingController();
  final focus = FocusNode();
  var busy = false;
  var sending = false;
  var seconds = 0;
  var status = '';
  var failed = false;
  var closed = false;
  Timer? timer;
  try {
    return await gFFI.dialogManager.show<bool>((setState, close, context) {
      Future<void> submit(bool send) async {
        if (busy || closed || (send && seconds > 0)) return;
        final address = email.text.trim();
        setState(() {
          busy = true;
          sending = send;
          status = '';
          failed = false;
        });
        try {
          if (send) {
            await gFFI.userModel.sendBurgerCode(address);
            if (closed) return;
            code.clear();
            focus.requestFocus();
            seconds = 60;
            status = '验证码已发送，5 分钟内有效';
            timer = Timer.periodic(const Duration(seconds: 1), (t) {
              if (closed) return t.cancel();
              setState(() => seconds--);
              if (seconds <= 0) t.cancel();
            });
          } else {
            await gFFI.userModel.loginBurgerEmail(address, code.text);
            if (!closed) close(true);
          }
        } catch (e) {
          failed = true;
          status = e is RequestException ? e.cause : '连接账户服务失败，请稍后重试';
        } finally {
          if (!closed && context.mounted) setState(() => busy = false);
        }
      }

      return CustomAlertDialog(
        title: const Text('登录 / 注册'),
        content: Column(mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start, children: [
          const Text('首次验证邮箱后自动注册 Burger Remote 账户'),
          TextField(controller: email, autofocus: true, readOnly: busy,
            autocorrect: false, keyboardType: TextInputType.emailAddress,
            autofillHints: const [AutofillHints.email],
            decoration: const InputDecoration(labelText: '邮箱地址'),
            onChanged: (_) { code.clear(); setState(() => status = ''); },
            onSubmitted: (_) => submit(true)),
          Row(children: [
            Expanded(child: TextField(controller: code, focusNode: focus,
              readOnly: busy, keyboardType: TextInputType.number,
              autofillHints: const [AutofillHints.oneTimeCode],
              inputFormatters: [FilteringTextInputFormatter.digitsOnly,
                LengthLimitingTextInputFormatter(6)],
              decoration: const InputDecoration(labelText: '6 位验证码'),
              onSubmitted: (_) => submit(false))),
            TextButton(onPressed: busy || seconds > 0 ? null : () => submit(true),
              child: Text(busy && sending ? '发送中' : seconds > 0 ? '$seconds 秒后重发' : '获取验证码')),
          ]),
          if (status.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 10),
            child: Text(status, style: TextStyle(
              color: failed ? Theme.of(context).colorScheme.error : null))),
        ]),
        actions: [
          dialogButton('取消', onPressed: busy ? null : () => close(false), isOutline: true),
          dialogButton(busy && !sending ? '登录中' : '登录 / 注册',
              onPressed: busy ? null : () => submit(false)),
        ],
        onSubmit: () => submit(code.text.isEmpty),
        onCancel: () { if (!busy) close(false); },
      );
    });
  } finally {
    closed = true;
    timer?.cancel();
    email.dispose();
    code.dispose();
    focus.dispose();
  }
}


""", "burger_email_dialog")
    anchor = "  Future<LoginResponse> login(LoginRequest loginRequest) async {"
    replace_exact(lib / "models/user_model.dart", anchor, r"""  String _burgerEmail(String email) {
    final address = email.trim().toLowerCase();
    if (address.length > 254 || !RegExp(r'^[^@\s]+@[^@\s]+\.[^@\s]+$').hasMatch(address)) {
      throw RequestException(400, '请输入有效的邮箱地址');
    }
    return address;
  }

  Future<void> sendBurgerCode(String email) async {
    if (bind.isDisableAccount()) throw RequestException(403, '账户已停用');
    final address = _burgerEmail(email);
    final response = await http.post(Uri.parse('@BASE@/api/email-code'),
        body: jsonEncode({'email': address}));
    if (response.statusCode != 200) {
      final result = jsonDecode(decode_http_response(response));
      throw RequestException(response.statusCode, result['error'] ?? '验证码发送失败');
    }
  }

  Future<void> loginBurgerEmail(String email, String code) async {
    if (bind.isDisableAccount()) throw RequestException(403, '账户已停用');
    final address = _burgerEmail(email);
    if (!RegExp(r'^[0-9]{6}$').hasMatch(code)) {
      throw RequestException(400, '请输入 6 位数字验证码');
    }
    final result = await login(LoginRequest(
      username: address, verificationCode: code,
      id: await bind.mainGetMyId(), uuid: await bind.mainGetUuid(),
      autoLogin: true, type: HttpType.kAuthReqTypeAccount,
    ));
    if (result.type != HttpType.kAuthResTypeToken || result.access_token == null ||
        result.user == null) throw RequestException(400, '登录失败，请重试');
    await bind.mainSetLocalOption(key: 'access_token', value: result.access_token!);
    refreshCurrentUser();
  }


""".replace("@BASE@", base) + anchor, "burger_email_auth")
    replace_exact(lib / "burger_gpui.dart", "@BURGER_PORTAL@", origin + "/", "burger_email_portal")


def apply_burger_nickname(account_host: str) -> None:
    """One optional public name per account. Login, book keys and tokens keep using the original identity."""
    lib = pathlib.Path("flutter/lib")
    model = lib / "models/user_model.dart"
    login = lib / "common/widgets/login.dart"
    mobile = lib / "mobile/pages/settings_page.dart"
    shell = lib / "burger_gpui.dart"
    desktop = pathlib.Path("burger-gpui/src/main.rs")

    # A refresh started before saving must not overwrite the new nickname.
    replace_exact(model, "  void refreshCurrentUser() async {", """  int _burgerProfileRevision = 0;

  void refreshCurrentUser() async {
    final profileRevision = _burgerProfileRevision;""", "nickname_refresh_revision")
    replace_exact(model, "      final status = response.statusCode;", """      if (profileRevision != _burgerProfileRevision ||
          token != bind.mainGetLocalOption(key: 'access_token')) return;
      final status = response.statusCode;""", "nickname_ignore_old_response")
    anchor = "  Future<void> sendBurgerCode(String email) async {"
    replace_exact(model, anchor, r"""  Future<void> setBurgerNickname(String value) async {
    final nickname = value.trim();
    if (nickname.isEmpty || nickname.runes.length > 24) {
      throw RequestException(400, '昵称需为 1 至 24 个字符');
    }
    final token = bind.mainGetLocalOption(key: 'access_token');
    final owner = userName.value;
    if (bind.isDisableAccount() || owner.isEmpty || !token.startsWith('br1_')) {
      throw RequestException(401, '请先登录');
    }
    final response = await http.post(Uri.parse('https://@HOST@/burger/v1/api/nickname'),
        headers: {'Content-Type': 'application/json', 'Authorization': 'Bearer $token'},
        body: jsonEncode({'nickname': nickname}));
    final data = jsonDecode(decode_http_response(response));
    if (response.statusCode != 200 || data['error'] != null) {
      throw RequestException(response.statusCode, data['error'] ?? '昵称保存失败');
    }
    if (userName.value != owner || token != bind.mainGetLocalOption(key: 'access_token')) {
      throw RequestException(401, '登录状态已变化，请重新登录');
    }
    final user = UserPayload.fromJson(data);
    if (user.name != owner || user.displayName.isEmpty) {
      throw RequestException(400, '账户信息无效，请刷新后重试');
    }
    _burgerProfileRevision++;
    _parseAndUpdateUser(user);
  }

""".replace("@HOST@", account_host) + anchor, "nickname_save")
    anchor = "void logOutConfirmDialog() {"
    replace_exact(login, anchor, r"""Future<void> editBurgerNickname() async {
  final model = gFFI.userModel;
  if (!model.isLogin) return;
  final owner = model.userName.value;
  final input = TextEditingController(text: model.displayName.value);
  input.selection = TextSelection(baseOffset: 0, extentOffset: input.text.length);
  var busy = false;
  var closed = false;
  String? error;
  try {
    await gFFI.dialogManager.show<bool>((setState, close, context) {
      Future<void> save() async {
        if (busy || closed) return;
        if (model.userName.value != owner) {
          close(false);
          return;
        }
        setState(() { busy = true; error = null; });
        try {
          await model.setBurgerNickname(input.text);
          if (!closed && context.mounted) close(true);
        } catch (e) {
          if (!closed && context.mounted) {
            setState(() {
              busy = false;
              error = e is RequestException ? e.cause : '保存失败，请稍后重试';
            });
          }
        }
      }

      return CustomAlertDialog(
        title: const Text('修改昵称'),
        content: TextField(controller: input, autofocus: true, readOnly: busy,
          autocorrect: false, textInputAction: TextInputAction.done,
          decoration: InputDecoration(labelText: '昵称', hintText: '1 至 24 个字符',
            errorText: error, errorMaxLines: 2),
          onSubmitted: (_) => save()),
        actions: [
          dialogButton('取消', onPressed: busy ? null : () => close(false), isOutline: true),
          dialogButton(busy ? '保存中' : '保存', onPressed: busy ? null : save),
        ],
        onSubmit: save,
        onCancel: () { if (!busy) close(false); },
      );
    });
  } finally {
    closed = true;
    input.dispose();
  }
}

""" + anchor, "nickname_dialog")
    replace_exact(mobile, r"""                title: Obx(() => Text(gFFI.userModel.userName.value.isEmpty
                    ? translate('Login')
                    : '${translate('Logout')} (${gFFI.userModel.accountLabelWithHandle})')),""", r"""                title: Obx(() {
                  final model = gFFI.userModel;
                  if (!model.isLogin) return const Text('登录 / 注册');
                  return Column(crossAxisAlignment: CrossAxisAlignment.start,
                    mainAxisSize: MainAxisSize.min, children: [
                      Text(model.displayNameOrUserName, maxLines: 1, overflow: TextOverflow.ellipsis),
                      Text('修改昵称', style: TextStyle(fontSize: 13,
                          color: Theme.of(context).colorScheme.primary)),
                    ]);
                }),
                trailing: Obx(() => gFFI.userModel.isLogin
                    ? TextButton(onPressed: logOutConfirmDialog, child: const Text('退出登录'))
                    : const Icon(Icons.chevron_right)),""", "nickname_mobile_tile")
    replace_exact(mobile, """                    loginDialog();
                  } else {
                    logOutConfirmDialog();
                  }""", """                    loginDialog();
                  } else {
                    editBurgerNickname();
                  }""", "nickname_mobile_edit")
    replace_exact(shell, "        case 'emailCode':", """        case 'setNickname':
          await gFFI.userModel.setBurgerNickname(msg['nickname'] as String);
          reply['text'] = '昵称已保存';
          break;
        case 'emailCode':""", "nickname_gpui_command")

    def gpui(old, new, tag):
        replace_exact(desktop, old, new, "nickname_gpui_" + tag)

    gpui("    mail_seconds: u32,", """    mail_seconds: u32,
    nickname: Entity<InputState>,
    editing_nickname: bool,""", "fields")
    gpui('        let login_code = make_input("6 位验证码", 6, false, window, cx);',
         '''        let login_code = make_input("6 位验证码", 6, false, window, cx);
        let nickname = make_input("昵称", 24, false, window, cx);
        cx.subscribe_in(&nickname, window, |this, _, event, _, cx| {
            if matches!(event, InputEvent::PressEnter { .. }) {
                this.submit_nickname(cx);
            }
        }).detach();''', "input")
    gpui("            mail_seconds: 0,", """            mail_seconds: 0,
            nickname,
            editing_nickname: false,""", "init")
    gpui('            "check" | "connect" | "login" | "emailCode" |',
         '            "check" | "connect" | "login" | "emailCode" | "setNickname" |', "pending")
    gpui('if op == "emailCode" || op == "login" { 65 }',
         'if op == "emailCode" || op == "login" || op == "setNickname" { 65 }', "timeout")
    gpui('                self.state = next;', '''                if self.state.account != next.account || next.user_name != self.state.user_name {
                    self.editing_nickname = false;
                    self.confirm_logout = false;
                    self.nickname.update(cx, |i, cx| i.set_value("", window, cx));
                }
                self.state = next;''', "identity")
    gpui('                        "emailCode" => {', '''                        "setNickname" => {
                            self.editing_nickname = false;
                            self.nickname.update(cx, |i, cx| i.set_value("", window, cx));
                        }
                        "emailCode" => {''', "reply")
    gpui('        self.confirm_logout = false;\n        self.search = false;',
         '        self.confirm_logout = false;\n        self.editing_nickname = false;\n        self.search = false;', "navigate")
    gpui('                                this.settings_tab = tab;',
         '                                this.settings_tab = tab;\n                                this.editing_nickname = false;', "tab")
    gpui('                    } else if this.confirm_logout {', '''                    } else if this.editing_nickname {
                        if !this.is_pending("setNickname") { this.editing_nickname = false; }
                    } else if this.confirm_logout {''', "escape")
    anchor = "    fn submit_login(&mut self, cx: &mut Context<Self>) {"
    gpui(anchor, '''    fn submit_nickname(&mut self, cx: &mut Context<Self>) {
        if !self.editing_nickname || !self.state.account || self.is_pending("setNickname") { return; }
        let name = self.nickname.read(cx).value().trim().to_owned();
        if name.is_empty() || name.chars().count() > 24 {
            self.notice("昵称需为 1 至 24 个字符", true, cx);
            return;
        }
        self.command(json!({"op":"setNickname","nickname":name}), cx);
    }

''' + anchor, "submit")
    anchor = '''        if s.account {
            let display = if !s.user_display.is_empty() {'''
    gpui(anchor, '''        if s.account && self.editing_nickname {
            let saving = self.is_pending("setNickname");
            return col().mt(px(8.)).max_w(px(480.)).gap(px(8.))
                .child(label("修改昵称", 14., pal.ink).font_weight(FontWeight::SEMIBOLD))
                .child(row().gap(px(8.))
                    .child(div().flex_1().min_w_0()
                        .when(!saving, |el| el.child(Input::new(&self.nickname)))
                        .when(saving, |el| el.child(label(self.nickname.read(cx).value().to_string(),
                            14., pal.ink).truncate())))
                    .child(self.secondary_btn("nickname-cancel", "",
                        |this, _, cx| {
                            if !this.is_pending("setNickname") {
                                this.editing_nickname = false;
                                cx.notify();
                            }
                        }, cx).h(px(30.)).when(saving, |el| el.opacity(0.55)).child("取消"))
                    .child(self.primary_btn("nickname-save", "",
                        |this, _, cx| this.submit_nickname(cx), cx)
                        .h(px(30.)).when(saving, |el| el.opacity(0.55))
                        .child(if saving { "保存中" } else { "保存" })));
        }
''' + anchor, "editor")
    anchor = '''                    .when(!self.confirm_logout, |el| {
                        el.child(self.secondary_btn(
                            "account-portal",'''
    gpui(anchor, '''                    .when(!self.confirm_logout, |el| {
                        el.child(self.secondary_btn("nickname-edit", "", |this, w, cx| {
                            if this.is_pending("setNickname") || this.is_pending("logout") { return; }
                            let name = this.state.user_display.clone();
                            this.editing_nickname = true;
                            this.nickname.update(cx, |field, cx| {
                                field.set_value(name, w, cx);
                                field.focus(w, cx);
                            });
                            cx.notify();
                        }, cx).h(px(28.)).child("修改昵称"))
                    })
''' + anchor, "edit_button")


def apply_burger_portable_update(update_base_url: str) -> None:
    """Update the downloaded Windows launcher, independently of the MSI/EXE install."""
    def patch(path, old, new, label):
        replace_exact(pathlib.Path(path), old, new, "portable_update_" + label)

    pack = "libs/portable/src/main.rs"
    ffi = "src/flutter_ffi.rs"
    # Never mix a running portable DLL, a previous release, and installer
    # payloads in the upstream shared extraction directory. Do not purge
    # unrelated releases or files selected by the user.
    patch(pack, "            dir.join(app_dir_name(&reader.exe))", """            #[cfg(windows)]
            let dir = dir.join("BurgerRemote").join(if _args.is_empty() {
                "Portable"
            } else {
                "Setup"
            }).join(env!("CARGO_PKG_VERSION"));
            dir.join(app_dir_name(&reader.exe))""", "versioned_extraction")
    patch(pack, """    let mut cmd = Command::new(path);
    cmd.args(args);""", """    let mut cmd = Command::new(path);
    #[cfg(windows)]
    {
        cmd.env_remove("BURGER_PORTABLE_LAUNCHER");
        if args.is_empty() && exe.is_absolute() {
            cmd.env("BURGER_PORTABLE_LAUNCHER", &exe);
        }
    }
    cmd.args(args);""", "remember_outer_exe")
    # Stop before launching an old/partially extracted program if a file was
    # locked, the directory was read-only, or extraction ran out of space.
    patch("libs/portable/src/bin_reader.rs",
          "    pub fn write_to_file(&self, prefix: &Path) {",
          "    pub fn write_to_file(&self, prefix: &Path) -> std::io::Result<()> {", "write_result")
    patch("libs/portable/src/bin_reader.rs", """                println!("skip {}", &self.path);
                return;""", """                println!("skip {}", &self.path);
                return Ok(());""", "skip_matching")
    patch("libs/portable/src/bin_reader.rs", """        let _ = fs::write(p, self.decompress());""",
          """        let bytes = self.decompress();
        if format!("{:x}", md5::compute(&bytes)).as_bytes() != self.md5_code {
            return Err(std::io::Error::new(std::io::ErrorKind::InvalidData, "Invalid package file"));
        }
        fs::write(p, bytes)""", "fail_closed")
    patch(pack, "        file.write_to_file(&dir);", """        if let Err(err) = file.write_to_file(&dir) {
            eprintln!("Burger Remote extraction failed: {err}");
            return None;
        }""", "no_partial_launch")

    # The launcher is gone by the time its extracted GUI checks for updates.
    # Only replace a byte-for-byte official signed launcher, never the running
    # program or a user-provided target. No UAC, external shell or taskkill.
    anchor = "fn create_download_temp_file(final_path: &Path) -> ResultType<(std::fs::File, PathBuf)> {"
    patch("src/updater/download.rs", anchor, r"""#[cfg(windows)]
mod burger_launcher {
    use std::{
        ffi::OsStr,
        fs::{File, OpenOptions},
        io::{self, Read},
        os::windows::{ffi::OsStrExt, fs::{MetadataExt, OpenOptionsExt}},
        path::Path,
    };
    use crate::update_hash::verify_sha256_reader;

    fn checked_file(path: &Path) -> io::Result<File> {
        // Reject reparse points, device paths and alternate data streams.
        use std::path::{Component, Prefix};
        let local = matches!(path.components().next(),
            Some(Component::Prefix(p)) if matches!(p.kind(), Prefix::Disk(_) | Prefix::VerbatimDisk(_)));
        if !local || !path.is_absolute() || path.components().any(|c| match c {
            Component::ParentDir => true,
            Component::Normal(s) => s.to_string_lossy().contains(':'),
            _ => false,
        }) || !path.extension().is_some_and(|ext| ext.eq_ignore_ascii_case("exe")) {
            return Err(io::ErrorKind::InvalidInput.into());
        }
        let f = OpenOptions::new().read(true).share_mode(1 | 4) // read and delete, deny writers
            .custom_flags(0x0020_0000) // FILE_FLAG_OPEN_REPARSE_POINT
            .open(path)?;
        let m = f.metadata()?;
        if !m.is_file() || m.file_attributes() & 0x400 != 0 {
            return Err(io::ErrorKind::InvalidInput.into());
        }
        Ok(f)
    }

    fn matches_file(f: &mut File, size: u64, hash: &str) -> io::Result<bool> {
        Ok(f.metadata()?.len() == size && verify_sha256_reader(f, hash).is_ok())
    }

    fn wide(s: &OsStr) -> Vec<u16> {
        s.encode_wide().chain(Some(0)).collect()
    }

    #[link(name = "kernel32")]
    extern "system" {
        fn ReplaceFileW(target: *const u16, replacement: *const u16, backup: *const u16,
            flags: u32, exclude: *mut std::ffi::c_void, reserved: *mut std::ffi::c_void) -> i32;
    }

    // Keep the original file in place until the full replacement is verified.
    // ReplaceFileW retains its DACL and alternate streams (including Zone.Identifier).
    pub(super) fn replace(target: &Path, download: &Path, before: (u64, &str),
                          after: (u64, &str), nonce: u64) -> io::Result<()> {
        let mut old = checked_file(target)?;
        if matches_file(&mut old, after.0, after.1)? { return Ok(()); }
        if !matches_file(&mut old, before.0, before.1)? {
            return Err(io::ErrorKind::InvalidData.into());
        }
        let mut src = checked_file(download)?;
        let tmp = target.with_file_name(format!(".burger-update-{}-{nonce:016x}.tmp", std::process::id()));
        let mut output = OpenOptions::new().read(true).write(true).share_mode(0)
            .create_new(true).open(&tmp)?;
        let result = (move || -> io::Result<()> {
            if io::copy(&mut (&mut src).take(after.0.saturating_add(1)), &mut output)? != after.0 {
                return Err(io::ErrorKind::InvalidData.into());
            }
            output.sync_all()?;
            if !matches_file(&mut output, after.0, after.1)? {
                return Err(io::ErrorKind::InvalidData.into());
            }
            Ok(())
        })();
        let result = result.and_then(|()| {
            let mut current = checked_file(target)?;
            if !matches_file(&mut current, before.0, before.1)? {
                return Err(io::ErrorKind::InvalidData.into());
            }
            let (a, b) = (wide(target.as_os_str()), wide(tmp.as_os_str()));
            let ok = unsafe { ReplaceFileW(a.as_ptr(), b.as_ptr(), std::ptr::null(), 0,
                                           std::ptr::null_mut(), std::ptr::null_mut()) };
            if ok == 0 { return Err(io::Error::last_os_error()); }
            let mut updated = checked_file(target)?;
            if !matches_file(&mut updated, after.0, after.1)? {
                return Err(io::ErrorKind::InvalidData.into());
            }
            Ok(())
        });
        if result.is_err() { let _ = std::fs::remove_file(&tmp); }
        result
    }

    #[cfg(test)]
    mod tests {
        use super::*;
        use std::fs;
        fn hash(b: &[u8]) -> String {
            crate::update_hash::sha256_reader_hex(&mut io::Cursor::new(b)).unwrap()
        }
        #[test]
        fn portable_reopen_reads_new_bytes_and_never_replaces_another_file() {
            let dir = std::env::temp_dir().join(format!("burger-reopen-test-{}", std::process::id()));
            fs::create_dir(&dir).unwrap();
            let exe = dir.join("汉堡 远程 (1).exe");
            let download = dir.join("new.exe");
            let (v1, v2) = (b"one", b"two");
            let (h1, h2) = (hash(v1), hash(v2));
            let a = (3, h1.as_str());
            let b = (3, h2.as_str());
            fs::write(&exe, v1).unwrap();
            fs::write(&download, v2).unwrap();
            for bad in [(4, h2.as_str()), (2, h2.as_str()), (3, h1.as_str())] {
                assert!(replace(&exe, &download, a, bad, 1).is_err() || bad == a);
                assert_eq!(fs::read(&exe).unwrap(), v1);
            }
            fs::write(&download, b"bad").unwrap();
            assert!(replace(&exe, &download, a, b, 2).is_err());
            fs::write(&download, v2).unwrap();
            fs::write(&exe, b"xyz").unwrap();
            assert!(replace(&exe, &download, a, b, 3).is_err());
            assert_eq!(fs::read(&exe).unwrap(), b"xyz");
            fs::write(&exe, v1).unwrap();
            let lock = OpenOptions::new().read(true).share_mode(1).open(&exe).unwrap();
            assert!(replace(&exe, &download, a, b, 4).is_err());
            drop(lock);
            assert_eq!(fs::read(&exe).unwrap(), v1);
            replace(&exe, &download, a, b, 5).unwrap();
            assert_eq!(fs::read(&exe).unwrap(), v2);
            replace(&exe, &download, a, b, 6).unwrap();
            assert_eq!(fs::read_dir(&dir).unwrap().count(), 2);
            fs::remove_file(exe).unwrap();
            fs::remove_file(download).unwrap();
            fs::remove_dir(dir).unwrap();
        }
    }
}

#[cfg(windows)]
pub(super) fn burger_replace_launcher(target: &Path, download: &Path,
    old: &crate::update_metadata::VerifiedUpdateArtifact, new: &crate::update_metadata::VerifiedUpdateArtifact,
) -> ResultType<()> {
    burger_launcher::replace(target, download, (old.size, &old.sha256),
        (new.size, &new.sha256), hbb_common::rand::random())?;
    Ok(())
}

""" + anchor, "verified_replace")

    # Resolve the signed descriptor for the original package independently
    # of the pending download. Reusing the one-entry cache for both would
    # accidentally invalidate the approved new URL.
    anchor = "mod artifact;\nmod download;"
    patch("src/updater.rs", anchor, anchor + r"""

#[cfg(windows)]
pub(crate) fn burger_portable_path() -> Option<std::path::PathBuf> {
    let path = std::path::PathBuf::from(std::env::var_os("BURGER_PORTABLE_LAUNCHER")?);
    let name = std::env::var_os(crate::common::PORTABLE_APPNAME_RUNTIME_ENV_KEY)?;
    if path.is_absolute() && path.file_name()? == name.as_os_str()
        && !crate::platform::windows::is_cur_exe_the_installed() {
        Some(path)
    } else {
        None
    }
}

#[cfg(windows)]
pub(crate) fn burger_update_portable(download_url: &str) -> hbb_common::ResultType<()> {
    let Some(target) = burger_portable_path() else { hbb_common::bail!("Portable launcher missing"); };
    if crate::platform::windows::is_root() || crate::platform::windows::is_elevated(None)? {
        hbb_common::bail!("Run the portable launcher as a regular user");
    }
    let next = artifact::verified_update_artifact_for_download_url(download_url)?;
    if hbb_common::get_version_number(&next.version) <= hbb_common::get_version_number(crate::VERSION)
        || !next.url.ends_with("-windows-x86_64.exe") {
        hbb_common::bail!("Expected newer Windows x64 executable");
    }
    let Some(download) = artifact::get_update_download_file_from_url(&next.url) else {
        hbb_common::bail!("Invalid update path");
    };
    let page = format!("@ORIGIN@/releases/tag/{}", crate::VERSION);
    let old = artifact::verified_update_artifact_from_release_page_url(
        &page, &artifact::current_update_artifact_query(false))?;
    if old.version != crate::VERSION || !old.url.ends_with("-windows-x86_64.exe") {
        hbb_common::bail!("Not an official portable release");
    }
    download::burger_replace_launcher(&target, &download, &old, &next)?;
    log::info!("Burger portable launcher updated to {} for next launch", next.version);
    Ok(())
}
""".replace("@ORIGIN@", update_base_url), "validate_original")
    # Native Windows selection must not probe an absent uninstall key for
    # a portable copy, even if a separate installed copy exists on this PC.
    patch(ffi, """    let update_msi = crate::platform::windows::is_msi_installed()? && !crate::is_custom_client();""",
          """    let update_msi = crate::updater::burger_portable_path().is_none()
        && crate::platform::windows::is_installed() && !crate::is_custom_client()
        && crate::platform::windows::is_msi_installed()?;""", "format")
    anchor = "pub fn main_get_common(key: String) -> String {"
    patch(ffi, anchor, anchor + r"""
    #[cfg(windows)]
    {
        if key == "burger-portable-launch" {
            return crate::updater::burger_portable_path().is_some().to_string();
        }
        if key == "burger-latest-verified-url" {
            // Refresh on click as well as startup. Do not let a stale banner
            // select an intermediate version or trust a URL from the shell.
            if let Err(e) = crate::common::do_check_software_update() {
                log::warn!("Burger latest version unavailable: {e}");
                return "error:check".to_owned();
            }
            let latest = crate::common::SOFTWARE_UPDATE_URL.lock().unwrap().clone();
            if latest.is_empty() { return "current".to_owned(); }
            return match verified_update_artifact_for_release_page_url(&latest) {
                Ok(a) if hbb_common::get_version_number(&a.version)
                    > hbb_common::get_version_number(crate::VERSION) => a.url,
                _ => "error:verification".to_owned(),
            };
        }
        if let Some(url) = key.strip_prefix("burger-portable-apply-") {
            return match crate::updater::burger_update_portable(url) {
                Ok(()) => "applied".to_owned(),
                Err(e) => {
                    log::warn!("Burger portable update failed: {e}");
                    "error:portable".to_owned()
                }
            };
        }
    }""", "latest_verified")
    patch(ffi, """    if key.starts_with("verified-download-url-") {""", """    if key.starts_with("verified-download-url-") || key == "burger-latest-verified-url"
        || key.starts_with("burger-portable-apply-") {""", "no_sync_io")
    patch("src/common.rs", """    if get_version_number(&latest_release_version) > get_version_number(crate::VERSION) {
        #[cfg(feature = "flutter")]""", """    if get_version_number(&latest_release_version) > get_version_number(crate::VERSION) {
        // Reads triggered by the event must see the same version as the URL.
        *SOFTWARE_UPDATE_URL.lock().unwrap() = response_url.clone();
        #[cfg(feature = "flutter")]""", "publish_before_event")
    patch("src/common.rs", """        *SOFTWARE_UPDATE_URL.lock().unwrap() = response_url;
    } else {
        clear_software_update_url();""", """    } else {
        clear_software_update_url();""", "avoid_stale_write")
    # Ensure later installation attempts cannot overwrite newer bits using
    # a file kept in a download directory while an old shell was open.
    patch("src/common.rs", "    let latest_release_response: ResultType<_> = match client.post(&url).json(&request).send().await",
          """    let latest_release_response: ResultType<_> = match client.post(&url)
        .header("Cache-Control", "no-cache")
        .timeout(std::time::Duration::from_secs(12)).json(&request).send().await""", "refresh_tag")
    patch("src/common.rs", "                match client.post(&url).json(&request).send().await {",
          """                match client.post(&url).header("Cache-Control", "no-cache")
                    .timeout(std::time::Duration::from_secs(12)).json(&request).send().await {""", "refresh_tag_retry")

# BEGIN GPUI DESKTOP
# Keep the native shell in its own Cargo workspace. The main engine, bridge
# generator, Android and portable packer must continue to use Rust 1.75.
def apply_burger_desktop_host(generate) -> None:
    """Keep Flutter window services and shared dialogs without building a second desktop home."""
    import hashlib

    lib = pathlib.Path("flutter/lib")
    home = lib / "desktop/pages/desktop_home_page.dart"
    connection = lib / "desktop/pages/connection_page.dart"
    progress = lib / "desktop/widgets/update_progress.dart"
    tabs = lib / "desktop/pages/desktop_tab_page.dart"

    # Pin the complete upstream files before moving code out of them. Never
    # remove a file whose contents changed, even if the markers still match.
    expected = {
        home: "ec6f1c0a02957e8959944a7d827003e06c35723036cafe2a413eacb4ad5d951f",
        connection: "5e9cc68c820b4f3ad65645701387710de1fbdbaa96632d9376e4266b32ddb332",
        progress: "73793571af1175f9bc47834a23058751929339c046c2c19d80ea09c3e557cc03",
        tabs: "fac626f31e59978d36abb32d3322ef59978f37e265b9d150db7d155b90f1d8a9",
    }
    texts = {}
    for path, digest in expected.items():
        source = path.read_text(encoding="utf-8")
        if hashlib.sha256(source.encode("utf-8")).hexdigest() != digest:
            raise RuntimeError(f"[desktop_host] unexpected upstream contents in {path}")
        texts[path] = source

    # The shared password dialog is also used by Android. It must not import
    # any desktop pages, including the host that owns the settings dialog.
    original = texts[home]
    dialog = original[original.index("void setPasswordDialog("):]
    generate("flutter/lib/common/widgets/permanent_password.dart", """import 'package:flutter/material.dart';
import 'package:flutter_hbb/common.dart';
import 'package:flutter_hbb/common/widgets/custom_password.dart';
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:get/get.dart';

""" + dialog)
    for page in ("desktop/pages/desktop_setting_page.dart", "mobile/pages/server_page.dart"):
        replace_exact(lib / page,
                      "import 'package:flutter_hbb/desktop/pages/desktop_home_page.dart';",
                      "import 'package:flutter_hbb/common/widgets/permanent_password.dart';",
                      "shared_password_dialog_" + pathlib.Path(page).stem)

    # Keep the complete upstream multi-window dispatch. In particular do not
    # log call.arguments, which can contain passwords and connection tokens.
    screen = original[original.index("    screenToMap(window_size.Screen screen)"):
                      original.index("    bool isChattyMethod(")]
    dispatch = original[original.index("      } else if (call.method == kWindowRefreshCurrentUser)"):
                        original.index("    _uniLinksSubscription = listenUniLinks();")]
    desktop = """import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_hbb/common.dart';
import 'package:flutter_hbb/common/shared_state.dart';
import 'package:flutter_hbb/consts.dart';
import 'package:flutter_hbb/desktop/pages/desktop_setting_page.dart';
import 'package:flutter_hbb/desktop/widgets/tabbar_widget.dart';
import 'package:flutter_hbb/main.dart' show burgerDesktop;
import 'package:flutter_hbb/models/platform_model.dart';
import 'package:flutter_hbb/models/state_model.dart';
import 'package:flutter_hbb/utils/multi_window_manager.dart';
import 'package:flutter_hbb/utils/platform_channel.dart';
import 'package:get/get.dart';
import 'package:window_manager/window_manager.dart';
import 'package:window_size/window_size.dart' as window_size;

// This hidden host owns the main engine. GPUI owns the desktop UI.
class DesktopTabPage extends StatefulWidget {
  const DesktopTabPage({super.key});

  static final _settings = ValueNotifier<SettingsTabKey?>(null);

  static void onAddSetting({SettingsTabKey initialPage = SettingsTabKey.general}) {
    if (bind.isDisableSettings()) return;
    if (bind.isIncomingOnly() && _settings.value == null) {
      windowManager.setSize(getIncomingOnlySettingsSize());
      setResizable(true);
    }
    _settings.value = initialPage;
  }

  static void dismissSettings() => _settings.value = null;

  @override
  State<DesktopTabPage> createState() => _DesktopTabPageState();
}

class _DesktopTabPageState extends State<DesktopTabPage> with WindowListener {
  final _controller = DesktopTabController(tabType: DesktopTabType.main);
  final _serviceStopped = false.obs;
  StreamSubscription? _uniLinks;
  Timer? _statusTimer;
  bool _checking = false;
  bool _statusFailed = false;
  bool _minimized = false;

  @override
  void initState() {
    super.initState();
    RemoteCountState.init();
    Get.put<DesktopTabController>(_controller);
    Get.put<RxBool>(_serviceStopped, tag: 'stop-service');
    _controller.add(TabInfo(
      key: kTabLabelSettingPage,
      label: kTabLabelSettingPage,
      closable: false,
      page: const _AuxiliaryContent(),
    ));
    windowManager.addListener(this);
    _statusTimer = periodic_immediate(const Duration(seconds: 1), _pollStatus);
    rustDeskWinManager.registerActiveWindowListener(onActiveWindowChanged);

""" + screen + """    rustDeskWinManager.setMethodHandler((call, fromWindowId) async {
      if (call.method == kWindowMainWindowOnTop) {
        if (isWindows && await burgerDesktop.showOrRestart()) {
          await rustDeskWinManager.registerActiveWindow(kWindowMainId);
        } else {
          await windowOnTop(null);
        }
""" + dispatch + """    _uniLinks = listenUniLinks();
  }

  Future<void> _pollStatus() async {
    if (!mounted || _checking) return;
    _checking = true;
    try {
      // Both queries must run even if one temporarily loses the service.
      await Future.wait<dynamic>([
        gFFI.serverModel.fetchID(),
        mainGetBoolOption(kOptionStopService).then((stopped) {
          if (mounted) _serviceStopped.value = stopped;
        }),
      ]);
      _statusFailed = false;
    } catch (error) {
      if (mounted && !_statusFailed) {
        debugPrint('Desktop status refresh failed (${error.runtimeType}), retrying');
      }
      _statusFailed = true;
    } finally {
      _checking = false;
    }
  }

  @override
  void onWindowEvent(String eventName) {
    if (eventName == 'minimize') {
      _minimized = true;
    } else if (eventName == 'maximize' || eventName == 'restore') {
      if (_minimized && isWindows) Get.forceAppUpdate();
      _minimized = false;
    }
  }

  @override
  void onWindowEnterFullScreen() => stateGlobal.resizeEdgeSize.value = 0;

  @override
  void onWindowLeaveFullScreen() {
    stateGlobal.resizeEdgeSize.value = stateGlobal.isMaximized.isTrue
        ? kMaximizeEdgeSize
        : windowResizeEdgeSize;
  }

  @override
  void onWindowClose() {
    if (!burgerDesktop.active) bind.mainOnMainWindowClose();
  }

  @override
  void dispose() {
    _statusTimer?.cancel();
    _uniLinks?.cancel();
    windowManager.removeListener(this);
    rustDeskWinManager.unregisterActiveWindowListener(onActiveWindowChanged);
    rustDeskWinManager.setMethodHandler(null);
    Get.delete<RxBool>(tag: 'stop-service');
    Get.delete<DesktopTabController>();
    RemoteCountState.delete();
    _controller.state.value.pageController.dispose();
    DesktopTabPage.dismissSettings();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final window = Scaffold(body: DesktopTab(controller: _controller));
    return isMacOS || kUseCompatibleUiMode
        ? window
        : Obx(() => DragToResizeArea(
              resizeEdgeSize: stateGlobal.resizeEdgeSize.value,
              enableResizeEdges: windowManagerEnableResizeEdges,
              child: window,
            ));
  }
}

// Create the settings controls only for an explicit request. The recovery
// screen is separate from settings and never substitutes the old home page.
class _AuxiliaryContent extends StatelessWidget {
  const _AuxiliaryContent();

  @override
  Widget build(BuildContext context) {
    return ValueListenableBuilder<bool>(
      valueListenable: burgerDesktop.launchFailed,
      builder: (context, failed, _) {
        if (failed) {
          return burgerDesktop.recoveryHome();
        }
        return ValueListenableBuilder<SettingsTabKey?>(
          valueListenable: DesktopTabPage._settings,
          builder: (context, tab, _) => tab == null
              ? const SizedBox.shrink()
              : DesktopSettingPage(initialTabkey: tab),
        );
      },
    );
  }
}
"""
    replace_exact(tabs, texts[tabs], desktop, "desktop_window_services")
    # The only remaining host tab is the auxiliary pane. Index zero is no
    # longer a fixed-size incoming-only home. Remove its legacy restrictions.
    common = lib / "common.dart"
    tabbar = lib / "desktop/widgets/tabbar_widget.dart"
    replace_exact(common, """var imcomingOnlyHomeSize = Size(280, 300);
Size getIncomingOnlyHomeSize() {
  final magicWidth = isWindows ? 11.0 : 2.0;
  final magicHeight = 10.0;
  return imcomingOnlyHomeSize +
      Offset(magicWidth, kDesktopRemoteTabBarHeight + magicHeight);
}

""", "", "remove_legacy_home_size")
    replace_exact(common, """bool isInHomePage() {
  final controller = Get.find<DesktopTabController>();
  return controller.state.value.selected == 0;
}

""", "", "remove_legacy_home_index")
    replace_exact(tabbar,
                  "    final isIncomingHomePage = bind.isIncomingOnly() && isInHomePage();\n",
                  "", "remove_legacy_home_bar")
    replace_exact(tabbar, "onTap: !isIncomingHomePage && showMaximize",
                  "onTap: showMaximize", "auxiliary_title_maximize")
    replace_exact(tabbar,
                  ": (isIncomingHomePage ? () {} : null), // Keep tap recognizer for Windows touch.",
                  ": null,", "remove_legacy_home_tap")
    replace_exact(tabbar, """onTap: bind.isIncomingOnly() && isInHomePage()
                          ? null
                          : _toggleMaximize,""", "onTap: _toggleMaximize,",
                  "auxiliary_button_maximize")

    # If a requested category is hidden, pick an available category before
    # showing the host. Do not open a blank window or instantiate another tab.
    settings = lib / "desktop/pages/desktop_setting_page.dart"
    replace_exact(settings, """      int index = tabKeys.indexOf(page);
      if (index == -1) {
        return;
      }""", """      if (!tabKeys.contains(page)) page = tabKeys.first;
      final index = tabKeys.indexOf(page);""", "auxiliary_visible_section")
    replace_exact(settings, """        selected.value = page;
        controller.jumpToPage(index);""", """        selected.value = page;
        if (controller.hasClients) {
          controller.jumpToPage(index);
        } else {
          WidgetsBinding.instance.addPostFrameCallback((_) {
            if (controller.hasClients && selected.value == page) {
              controller.jumpToPage(index);
            }
          });
        }""", "auxiliary_wait_for_page_attachment")
    for path in (home, connection, progress):
        replace_exact(path, texts[path], "", "remove_legacy_" + path.stem)
        path.unlink()




def _burger_windows_gpui_vendor() -> None:
    # Only the Windows x64 native shell uses this Rust workspace.
    if os.name != "nt" and os.environ.get("BURGER_TEST_GPUI_VENDOR") != "1":
        return
    import hashlib
    import io
    import tarfile
    import urllib.request

    root = pathlib.Path("burger-gpui")
    name = "gpui-0.2.2"
    checksum = "979b45cfa6ec723b6f42330915a1b3769b930d02b2d505f9697f8ca602bee707"
    cargo_home = pathlib.Path(os.environ.get("CARGO_HOME") or pathlib.Path.home() / ".cargo")
    cached = root / "vendor" / (name + ".crate")
    candidates = [
        cached,
        pathlib.Path(".work/gpui.crate"),
        pathlib.Path(__file__).resolve().parents[1] / ".work/gpui.crate",
        *(parent / "gpui.crate" for parent in pathlib.Path.cwd().parents if parent.name == ".work"),
        *sorted((cargo_home / "registry/cache").glob("*/" + name + ".crate")),
    ]
    for source in candidates:
        if source.is_file():
            archive = source.read_bytes()
            if hashlib.sha256(archive).hexdigest() == checksum:
                break
    else:
        with urllib.request.urlopen(
            "https://static.crates.io/crates/gpui/gpui-0.2.2.crate", timeout=45
        ) as response:
            archive = response.read(8 * 1024 * 1024)
        if hashlib.sha256(archive).hexdigest() != checksum:
            raise RuntimeError("gpui 0.2.2 archive checksum mismatch")

    cached.parent.mkdir(parents=True, exist_ok=True)
    if not cached.is_file() or cached.read_bytes() != archive:
        cached.write_bytes(archive)
    # Restore pristine sources on each invocation. Never edit Cargo's registry.
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as package:
        for item in package:
            parts = pathlib.PurePosixPath(item.name).parts
            if not parts or parts[0] != name or ".." in parts:
                raise RuntimeError("unexpected gpui archive path")
            if item.isdir():
                continue
            if not item.isfile():
                raise RuntimeError("unexpected gpui archive member")
            target = cached.parent.joinpath(*parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            content = package.extractfile(item).read()
            if not target.is_file() or target.read_bytes() != content:
                target.write_bytes(content)

    replace_exact(root / "Cargo.toml", "[workspace]\n",
                  '[workspace]\nexclude = ["vendor/gpui-0.2.2"]\n\n'
                  '[patch.crates-io]\ngpui = { path = "vendor/gpui-0.2.2" }\n',
                  "gpui_windows_vendor_manifest")
    entry = 'name = "gpui"\nversion = "0.2.2"\n'
    replace_exact(root / "Cargo.lock",
                  entry + 'source = "registry+https://github.com/rust-lang/crates.io-index"\n'
                  + f'checksum = "{checksum}"\n', entry, "gpui_windows_vendor_lock")
    platform = cached.parent / name / "src/platform"
    win = platform / "windows"
    for filename, count in (("directx_devices.rs", 4), ("directx_renderer.rs", 3)):
        path = win / filename
        text = path.read_text(encoding="utf-8")
        if text.count("IDXGIFactory6") != count:
            raise RuntimeError("unexpected GPUI DXGI factory references")
        replace_exact(path, text, text.replace("IDXGIFactory6", "IDXGIFactory4"),
                      "gpui_dxgi_factory_" + filename)
    signature = "fn get_adapter(dxgi_factory: &IDXGIFactory4, debug_layer_available: bool) -> Result<IDXGIAdapter1> {"
    replace_exact(win / "directx_devices.rs", signature, signature + """
    if std::env::var("BURGER_GPUI_WARP").as_deref() == Ok("1") {
        return unsafe { dxgi_factory.EnumWarpAdapter::<IDXGIAdapter1>() }
            .context("Selecting the Windows software renderer");
    }""", "gpui_explicit_warp_adapter")
    replace_exact(win / "destination_list.rs", "        Globalization::u_strlen,\n",
                  "", "gpui_remove_icuuc_import")
    replace_exact(win / "destination_list.rs", "let len = unsafe { u_strlen(buffer.as_ptr()) };",
                  "let len = buffer.iter().position(|&c| c == 0).unwrap_or(buffer.len());",
                  "gpui_utf16_shell_description")
    replace_exact(platform.with_suffix(".rs"),
                  '.inspect_err(|err| show_error("Failed to launch", err.to_string()))',
                  """.inspect_err(|err| {
                if std::env::args_os().nth(1).is_some_and(|arg| arg == "--hosted") {
                    std::process::exit(71);
                }
                show_error("Failed to launch", err.to_string())
            })""", "gpui_fail_fast_when_hosted")

    _burger_gpui_startup(win)


def _burger_gpui_startup(win: pathlib.Path) -> None:
    # The vendor tree was verified against the pinned crate hash above.
    def section(path: pathlib.Path, start: str, end: str, body: str, label: str) -> None:
        text = path.read_text(encoding="utf-8")
        i = text.index(start)
        replace_exact(path, text[i:text.index(end, i)], body, label)

    # Win32 can synchronously re-enter the window procedure during a DXGI
    # resize/present. Never borrow the same RefCell again to answer a query.
    events = win / "events.rs"
    replace_exact(events, "        let handled = match msg {", """        if matches!(msg, WM_NCHITTEST | WM_GETMINMAXINFO | WM_NCCALCSIZE |
            WM_SETCURSOR | WM_PAINT | WM_SHOWWINDOW | WM_MOUSEMOVE | WM_NCMOUSEMOVE |
            WM_GPUI_FORCE_UPDATE_WINDOW) && self.state.try_borrow_mut().is_err() {
            // Normal paints are scheduled by the next vsync.
            return unsafe { DefWindowProcW(handle, msg, wparam, lparam) };
        }
        let handled = match msg {""", "gpui_reentrant_window_queries")

    # Use one checked path for enumeration, primary selection and hotplug.
    display = win / "display.rs"
    section(display, "        let info = get_monitor_info(screen)", "    pub fn primary_monitor()",
            """        Self::new_with_handle_and_id(screen, display_id)
    }

    pub fn new_with_handle(monitor: HMONITOR) -> Option<Self> {
        let id = available_monitors().iter().position(|h| h.0 == monitor.0)?;
        Self::new_with_handle_and_id(monitor, DisplayId(id as _))
    }

    fn new_with_handle_and_id(handle: HMONITOR, display_id: DisplayId) -> Option<Self> {
        let info = get_monitor_info(handle).log_err()?;
        let rect = info.monitorInfo.rcMonitor;
        if rect.right <= rect.left || rect.bottom <= rect.top {
            return None;
        }
        let scale_factor = get_scale_factor_for_monitor(handle).unwrap_or(1.0);
        let physical = size(DevicePixels(rect.right - rect.left), DevicePixels(rect.bottom - rect.top));
        Some(Self {
            handle,
            display_id,
            scale_factor,
            bounds: Bounds {
                origin: logical_point(rect.left as f32, rect.top as f32, scale_factor),
                size: physical.to_pixels(scale_factor),
            },
            physical_bounds: Bounds {
                origin: point(rect.left.into(), rect.top.into()),
                size: physical,
            },
            uuid: generate_uuid(&info.szDevice),
        })
    }

""", "gpui_checked_monitor_snapshot")
    replace_exact(display, "    assert_eq!(dpi_x, dpi_y);",
                  "    if dpi_x == 0 { dpi_x = dpi_y.max(USER_DEFAULT_SCREEN_DPI); }",
                  "gpui_monitor_dpi_fallback")
    replace_exact(display, "Some(WindowsDisplay::new_with_handle(monitor))",
                  "WindowsDisplay::new_with_handle(monitor).or_else(|| Self::new(DisplayId(0)))",
                  "gpui_primary_monitor_refresh")
    replace_exact(display, """            let display = WindowsDisplay::new_with_handle(monitor);
            display.uuid == self.uuid""",
                  """            Self::new_with_handle(monitor).is_some_and(|display| display.uuid == self.uuid)""",
                  "gpui_check_monitor_bounds")
    section(display, "            .map(|(id, handle)| {", "            .collect()",
            """            .filter_map(|(id, handle)| {
                let screen = Self::new_with_handle_and_id(handle, DisplayId(id as _))?;
                Some(Rc::new(screen) as Rc<dyn PlatformDisplay>)
            })
""", "gpui_skip_detached_monitors")
    replace_exact(events, "lock.display = WindowsDisplay::new_with_handle(monitor);",
                  "lock.display = WindowsDisplay::new_with_handle(monitor).unwrap_or(lock.display);",
                  "gpui_keep_last_display")
    replace_exact(events, "let new_display = WindowsDisplay::new_with_handle(new_monitor);",
                  "let new_display = WindowsDisplay::new_with_handle(new_monitor)?;",
                  "gpui_during_display_change")
    section(win / "window.rs", "        let display = if let Some(display_id) = params.display_id",
            "        let appearance = system_appearance()", """        let display = params.display_id
            .and_then(WindowsDisplay::new)
            .or_else(WindowsDisplay::primary_monitor)
            .context("No active display")?;
""", "gpui_window_monitor")
    for name in ("window.rs", "platform.rs"):
        replace_exact(win / name, "context.inner.take().unwrap()?",
                      'context.inner.take().context("Window creation was interrupted")??',
                      "gpui_check_creation_" + name)

    # DirectWrite may return an unavailable system font, a substituted family,
    # or a localised name with neither the user locale nor en-US.
    dw = win / "direct_write.rs"
    replace_exact(dw, 'anyhow::ensure!(exists.as_bool(), "No localised string for {locale}");',
                  """if !exists.as_bool() {
            anyhow::ensure!(unsafe { string.GetCount() } > 0, "Empty font name list");
            locale_name_index = 0;
        }""", "gpui_first_localised_font_name")
    replace_exact(dw, "let font_id = lock.select_font(font);",
                  'let font_id = lock.select_font(font).context("No matching font")?;',
                  "gpui_fallible_font_lookup")
    section(dw, "    fn select_font(&mut self, target_font:", "    unsafe fn find_font_id(",
            """    fn select_font(&mut self, target_font: &Font) -> Option<FontId> {
        let system = self.system_ui_font_name.clone();
        let requested = font_name_with_fallbacks(target_font.family.as_ref(), system.as_ref());
        let choices = [requested, system.as_ref(), "Segoe UI", "Microsoft YaHei UI",
                       "Microsoft YaHei", "Arial", "Tahoma"];
        for (index, family) in choices.iter().copied().enumerate() {
            if family.is_empty() || choices[..index].contains(&family) {
                continue;
            }
            if let Some(id) = unsafe {
                self.find_font_id(family, target_font.weight, target_font.style,
                    &target_font.features, target_font.fallbacks.as_ref())
            } {
                return Some(id);
            }
        }
        None
    }

""", "gpui_windows_font_candidates")
    replace_exact(dw, "let font_face = &font_face.cast::<IDWriteFontFace3>().unwrap();",
                  "let font_face = &font_face.cast::<IDWriteFontFace3>()?;",
                  "gpui_fallible_glyph_face")
    replace_exact(dw, "            context.text_system.select_font(&font_struct)",
                  """            // Use the actual face selected by DirectWrite. Rematching its
            // family can pick a different face with incompatible glyph indices.
            let system = &mut *context.text_system;
            let Ok(features) = (unsafe { system.generate_font_features(&font_struct.features) }) else {
                return Ok(());
            };
            let id = FontId(system.fonts.len());
            system.fonts.push(FontInfo {
                font_family: font_struct.family.to_string(),
                font_face: font_face.clone(),
                features,
                fallbacks: None,
                is_system_font: true,
            });
            system.font_id_by_identifier.insert(font_identifier, id);
            id""", "gpui_directwrite_resolved_face")

    # A failed ResizeBuffers previously left a dropped back buffer and an
    # absent view. Keep the resources explicitly empty until a retry succeeds.
    dx = win / "directx_renderer.rs"
    source = dx.read_text(encoding="utf-8")
    if source.count("ManuallyDrop<ID3D11Texture2D>") != 3:
        raise RuntimeError("unexpected GPUI render target ownership")
    replace_exact(dx, source, source.replace("ManuallyDrop<ID3D11Texture2D>", "Option<ID3D11Texture2D>"),
                  "gpui_optional_back_buffer")
    section(dx, "impl Drop for DirectXResources {", "#[inline]\nfn get_comp_device", "",
            "gpui_drop_back_buffer_once")
    replace_exact(dx, """        ManuallyDrop::new(render_target),
        [Some(render_target_view.unwrap())],""", """        Some(render_target),
        [Some(render_target_view.context("Missing back buffer view")?)],""", "gpui_checked_buffer_view")
    replace_exact(dx, """        unsafe { ManuallyDrop::drop(&mut self.resources.render_target) };
        drop(self.resources.render_target_view[0].take().unwrap());""",
                  """        self.resources.render_target_view[0] = None;
        self.resources.render_target = None;""", "gpui_clear_back_buffer")
    replace_exact(dx, "if self.resources.width == width && self.resources.height == height {",
                  """if self.resources.width == width && self.resources.height == height
            && self.resources.render_target_view[0].is_some() {""", "gpui_allow_resize_retry")
    replace_exact(dx, "        self.pre_draw()?;", """        if self.resources.render_target_view[0].is_none() {
            let pending = size(DevicePixels(self.resources.width as i32),
                               DevicePixels(self.resources.height as i32));
            self.resize(pending)?;
        }
        self.pre_draw()?;""", "gpui_recover_back_buffer")
    replace_exact(dx, "self.resources.render_target_view[0].as_ref().unwrap(),",
                  'self.resources.render_target_view[0].as_ref().context("Back buffer not ready")?,',
                  "gpui_pre_draw_checked")


def apply_gpui_desktop(version: str) -> None:
    import base64

    def generate(rel: str, content: str) -> None:
        path = pathlib.Path(rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{{BURGER_SOURCE}}", encoding="utf-8")
        replace_exact(path, "{{BURGER_SOURCE}}", content, "burger_" + path.name)

    generate("burger-gpui/Cargo.toml", GPUI_MANIFEST.replace("@VERSION@", version))
    generate("burger-gpui/build.rs", GPUI_BUILD)
    generate("burger-gpui/src/main.rs", GPUI_DESKTOP)
    lock = zlib.decompress(base64.b64decode(GPUI_CARGO_LOCK)).decode("utf-8")
    generate("burger-gpui/Cargo.lock", lock.replace("@VERSION@", version))
    _burger_windows_gpui_vendor()
    generate(
        "flutter/lib/burger_gpui.dart",
        GPUI_HOST,
    )
    main = pathlib.Path("flutter/lib/main.dart")
    replace_exact(
        main,
        "/// Basic window and launch properties.",
        """import 'package:url_launcher/url_launcher.dart' as gpui_url;
import 'common/hbbs/hbbs.dart' as gpui_hbbs;
import 'common/widgets/keyboard_shortcuts/shortcut_constants.dart' as gpui_sc_const;
import 'common/widgets/keyboard_shortcuts/shortcut_utils.dart' as gpui_sc_utils;
import 'common/widgets/peer_card.dart' as gpui_cards;
import 'common/widgets/setting_widgets.dart' as gpui_defaults;
import 'desktop/pages/desktop_setting_page.dart' as gpui_settings;
import 'models/peer_model.dart' as gpui_peer;
import 'models/peer_tab_model.dart' as gpui_tabs;
import 'models/server_model.dart' as gpui_server;
import 'models/shortcut_model.dart' as gpui_shortcuts;

part 'burger_gpui.dart';

/// Basic window and launch properties.""",
        "gpui_main_window_host",
    )
    replace_exact(
        main,
        """      windowManager.show();
      windowManager.focus();
      // Move registration of active main window here to prevent from async visible check.""",
        """      if (isWindows && await burgerDesktop.start()) {
        await windowManager.hide();
      } else {
        windowManager.show();
        windowManager.focus();
      }
      // Move registration of active main window here to prevent from async visible check.""",
        "gpui_windows_start_and_fallback",
    )
    # Match the runner's actual HWND title for --connect without changing
    # the RustDesk service name or configuration identity.
    replace_exact(
        pathlib.Path("src/core_main.rs"),
        """            &crate::platform::FLUTTER_RUNNER_WIN32_WINDOW_CLASS,
            &crate::get_app_name(),""",
        """            &crate::platform::FLUTTER_RUNNER_WIN32_WINDOW_CLASS,
            "Burger Remote",""",
        "gpui_invoke_connection_title",
    )
    main_cpp = pathlib.Path("flutter/windows/runner/main.cpp")
    replace_exact(
        main_cpp,
        """        // Not called with arguments, or just open the app shortcut on desktop.
        // So we just show the main window instead.
        ::ShowWindow(hwnd, SW_NORMAL);
        ::SetForegroundWindow(hwnd);""",
        """        // Not called with arguments, or just open the app shortcut/tray.
        // Focus the native GPUI window directly to avoid flashing the hidden host HWND.
        HWND gpui_hwnd = ::FindWindowW(L"Zed::Window", app_name.c_str());
        if (gpui_hwnd != NULL) {
          ::ShowWindow(gpui_hwnd, ::IsIconic(gpui_hwnd) ? SW_RESTORE : SW_SHOW);
          ::SetForegroundWindow(gpui_hwnd);
        } else {
          ::ShowWindow(hwnd, SW_NORMAL);
          ::SetForegroundWindow(hwnd);
        }""",
        "gpui_win_main_cpp_zero_flash_focus",
    )
    tabs = pathlib.Path("flutter/lib/desktop/widgets/tabbar_widget.dart")
    replace_exact(
        tabs,
        """  void onWindowFocus() {
    stateGlobal.isFocused.value = true;""",
        """  void onWindowFocus() {
    if (tabType == DesktopTabType.main && isWindows) {
      burgerDesktop.onFocus();
    }
    stateGlobal.isFocused.value = true;""",
        "gpui_reactivate_from_tray",
    )
    replace_exact(
        tabs,
        """    // hide window on close
    if (isMainWindow) {""",
        """    // Closing the auxiliary Flutter page must not terminate the GPUI home.
    if (tabType == DesktopTabType.main && isWindows && burgerDesktop.closeAuxiliary()) {
      return;
    }
    // hide window on close
    if (isMainWindow) {""",
        "gpui_auxiliary_close",
    )
    apply_burger_desktop_host(generate)

    # Keep the session renderer, mobile views, and auxiliary dialogs on the
    # same Codex-inspired neutral surfaces. Warm amber stays on the app icon.
    import re
    palette = {
        "FAF8F5": "FFFFFF", "F2EDE6": "F7F7F7", "EFEAE2": "F4F4F4",
        "EDE6DC": "EEEEEE", "EBE4DB": "EAEAEA", "EAE2D8": "EAEAEA",
        "E5DED4": "E8E8E8", "E2DAD0": "DEDEDE", "DDD4C8": "DADADA",
        "D3C9BC": "CECECE", "D0C6B9": "C7C7C7", "1C1A22": "202020",
        "DF6322": "272727", "FF8A4C": "878787", "FF804A": "3B3B3B",
        "FF9256": "BDBDBD", "FF9A62": "E4E4E4", "FF843D": "8B8B8B",
        "FFF4EC": "F0F0F0", "281E18": "303030", "1E1108": "101010",
        "101015": "171717", "121218": "191919", "14141B": "1B1B1B",
        "16161D": "202020", "1B1B23": "242424", "23232E": "292929",
        "242430": "303030", "252532": "303030", "282834": "333333",
        "2B2B37": "353535", "2C2C38": "373737", "2E2E3B": "383838",
        "2F2F3D": "3A3A3A", "343442": "414141", "444456": "494949",
        "525165": "626262", "666373": "666666", "6B6878": "696969",
        "736F80": "686868", "777382": "737373", "7D798A": "777777",
        "8B8A9C": "9E9E9E", "8F8E9F": "ABABAB", "F5F4FB": "F4F4F4",
    }
    for rel in (
        "common.dart", "consts.dart", "desktop/pages/desktop_setting_page.dart",
        "desktop/widgets/tabbar_widget.dart", "desktop/widgets/remote_toolbar.dart",
        "mobile/pages/home_page.dart", "mobile/pages/connection_page.dart",
        "mobile/pages/server_page.dart", "mobile/pages/settings_page.dart",
        "common/widgets/peer_card.dart", "common/widgets/peer_tab_page.dart",
        "common/widgets/setting_widgets.dart", "desktop/widgets/titlebar_widget.dart",
        "desktop/pages/remote_tab_page.dart", "desktop/pages/server_page.dart",
        "common/widgets/toolbar.dart",
    ):
        path = pathlib.Path("flutter/lib") / rel
        original = path.read_text(encoding="utf-8")
        adjusted = re.sub(
            r"Color\(0x([0-9A-F]{2})([0-9A-F]{6})\)",
            lambda m: "Color(0x" + m[1] + palette.get(m[2], m[2]) + ")",
            original,
        )
        if adjusted != original:
            replace_exact(path, original, adjusted, "gpui_companion_palette_" + rel)


GPUI_MANIFEST = r'''[package]
name = "burger-gpui"
version = "@VERSION@"
edition = "2024"
publish = false

[workspace]

[dependencies]
gpui = { version = "=0.2.2", default-features = false, features = ["windows-manifest"] }
gpui-component = "=0.5.1"
gpui-component-assets = "=0.5.1"
serde = { version = "1", features = ["derive"] }
serde_json = "1"
async-channel = "=2.5.0"

[profile.release]
opt-level = 2
strip = "debuginfo"
'''


GPUI_BUILD = r'''use std::{env, fs, path::PathBuf, process::Command};

fn main() {
    let dir = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    let rc = dir.join("burger.rc");
    let res = dir.join("burger.res");
    let ver = env::var("CARGO_PKG_VERSION").unwrap_or_else(|_| "1.5.11".into());
    let mut parts = ver.split('.').map(|s| s.parse::<u16>().unwrap_or(0));
    let major = parts.next().unwrap_or(1);
    let minor = parts.next().unwrap_or(5);
    let patch = parts.next().unwrap_or(0);
    let rc_body = format!(
        r#"1 ICON "../res/icon.ico"

1 VERSIONINFO
FILEVERSION {major},{minor},{patch},0
PRODUCTVERSION {major},{minor},{patch},0
FILEFLAGSMASK 0x3fL
FILEFLAGS 0x0L
FILEOS 0x40004L
FILETYPE 0x1L
FILESUBTYPE 0x0L
BEGIN
    BLOCK "StringFileInfo"
    BEGIN
        BLOCK "040904b0"
        BEGIN
            VALUE "CompanyName", "Burger Remote\0"
            VALUE "FileDescription", "Burger Remote\0"
            VALUE "FileVersion", "{ver}\0"
            VALUE "InternalName", "burger-gpui\0"
            VALUE "OriginalFilename", "burger-gpui.exe\0"
            VALUE "ProductName", "Burger Remote\0"
            VALUE "ProductVersion", "{ver}\0"
        END
    END
    BLOCK "VarFileInfo"
    BEGIN
        VALUE "Translation", 0x409, 1200
    END
END
"#
    );
    fs::write(&rc, rc_body).unwrap();
    let status = Command::new("rc.exe")
        .args(["/nologo", "/fo"])
        .arg(&res)
        .arg(&rc)
        .status()
        .expect("Windows x64 SDK is required");
    assert!(status.success());
    println!("cargo:rustc-link-arg={}", res.display());
    println!("cargo:rerun-if-changed=../res/icon.ico");
}
'''


GPUI_DESKTOP = r'''#![windows_subsystem = "windows"]

use gpui::{prelude::*, *};
use gpui_component::{
    Root, Theme, ThemeMode, TitleBar,
    input::{Input, InputEvent, InputState},
    tooltip::Tooltip,
};
use gpui_component_assets::Assets as ComponentAssets;
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    borrow::Cow,
    collections::HashSet,
    io::{self, BufRead, Write},
    sync::Arc,
    time::Duration,
};

#[cfg(not(all(windows, target_arch = "x86_64")))]
compile_error!("Burger Remote desktop requires Windows x64");

// ---------------------------------------------------------------------------
// Crisp Lucide-style custom SVG icons merged with gpui-component-assets so we
// never rely on mismatched Segoe MDL2 font glyphs.
// ---------------------------------------------------------------------------
struct BurgerAssets;

fn custom_svg(path: &str) -> Option<&'static [u8]> {
    match path {
        "burger/monitor.svg" => Some(br##"<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><rect width="20" height="14" x="2" y="3" rx="2"/><line x1="8" x2="16" y1="21" y2="21"/><line x1="12" x2="12" y1="17" y2="21"/></svg>"##),
        "burger/laptop.svg" => Some(br##"<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M20 16V7a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v9m16 0H4m16 0 1.28 2.55a1 1 0 0 1-.9 1.45H3.62a1 1 0 0 1-.9-1.45L4 16"/></svg>"##),
        "burger/smartphone.svg" => Some(br##"<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><rect width="14" height="20" x="5" y="2" rx="2" ry="2"/><path d="M12 18h.01"/></svg>"##),
        "burger/video.svg" => Some(br##"<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="m16 13 5.223 3.482a.5.5 0 0 0 .777-.416V7.87a.5.5 0 0 0-.752-.432L16 10.5"/><rect x="2" y="6" width="14" height="12" rx="2"/></svg>"##),
        "burger/network.svg" => Some(br##"<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><rect x="16" y="16" width="6" height="6" rx="1"/><rect x="2" y="16" width="6" height="6" rx="1"/><rect x="9" y="2" width="6" height="6" rx="1"/><path d="M5 16v-3a1 1 0 0 1 1-1h12a1 1 0 0 1 1 1v3"/><path d="M12 12V8"/></svg>"##),
        "burger/wifi.svg" => Some(br##"<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20h.01"/><path d="M2 8.82a15 15 0 0 1 20 0"/><path d="M5 12.859a10 10 0 0 1 14 0"/><path d="M8.5 16.429a5 5 0 0 1 7 0"/></svg>"##),
        "burger/refresh.svg" => Some(br##"<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/></svg>"##),
        "burger/star-filled.svg" => Some(br##"<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="currentColor" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/></svg>"##),
        "burger/shield.svg" => Some(br##"<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/></svg>"##),
        "burger/lock.svg" => Some(br##"<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><rect width="18" height="11" x="3" y="11" rx="2" ry="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>"##),
        "burger/key.svg" => Some(br##"<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="m15.5 7.5 2.3 2.3a1 1 0 0 0 1.4 0l2.1-2.1a1 1 0 0 0 0-1.4L19 4"/><path d="m21 2-9.6 9.6"/><circle cx="7.5" cy="15.5" r="5.5"/></svg>"##),
        "burger/keyboard.svg" => Some(br##"<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M10 8h.01"/><path d="M12 12h.01"/><path d="M14 8h.01"/><path d="M16 12h.01"/><path d="M18 8h.01"/><path d="M6 8h.01"/><path d="M7 16h10"/><path d="M8 12h.01"/><rect width="20" height="16" x="2" y="4" rx="2"/></svg>"##),
        "burger/server.svg" => Some(br##"<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><rect width="20" height="8" x="2" y="2" rx="2" ry="2"/><rect width="20" height="8" x="2" y="14" rx="2" ry="2"/><line x1="6" x2="6.01" y1="6" y2="6"/><line x1="6" x2="6.01" y1="18" y2="18"/></svg>"##),
        "burger/sliders.svg" => Some(br##"<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><line x1="21" x2="14" y1="4" y2="4"/><line x1="10" x2="3" y1="4" y2="4"/><line x1="21" x2="12" y1="12" y2="12"/><line x1="8" x2="3" y1="12" y2="12"/><line x1="21" x2="16" y1="20" y2="20"/><line x1="12" x2="3" y1="20" y2="20"/><line x1="14" x2="14" y1="2" y2="6"/><line x1="8" x2="8" y1="10" y2="14"/><line x1="16" x2="16" y1="18" y2="22"/></svg>"##),
        "burger/download.svg" => Some(br##"<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" x2="12" y1="15" y2="3"/></svg>"##),
        "burger/log-out.svg" => Some(br##"<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" x2="9" y1="12" y2="12"/></svg>"##),
        _ => None,
    }
}

impl AssetSource for BurgerAssets {
    fn load(&self, path: &str) -> gpui::Result<Option<Cow<'static, [u8]>>> {
        if let Some(bytes) = custom_svg(path) {
            return Ok(Some(Cow::Borrowed(bytes)));
        }
        ComponentAssets.load(path)
    }

    fn list(&self, path: &str) -> gpui::Result<Vec<SharedString>> {
        ComponentAssets.list(path)
    }
}

// ---------------------------------------------------------------------------
// IPC Protocol Types
// ---------------------------------------------------------------------------
fn send(msg: Value) {
    let mut out = io::stdout().lock();
    let _ = writeln!(out, "{msg}").and_then(|_| out.flush());
}

#[derive(Default, Clone, Deserialize)]
#[serde(default)]
struct Peer {
    id: String,
    // Backward-compatible with legacy mock payloads that send `name`.
    name: String,
    alias: String,
    hostname: String,
    username: String,
    platform: String,
    favorite: bool,
    recent: bool,
    lan: bool,
    book: bool,
    group: bool,
    online: bool,
}

impl Peer {
    fn effective_alias(&self) -> &str {
        if !self.alias.is_empty() {
            &self.alias
        } else if self.hostname.is_empty() && !self.name.is_empty() {
            &self.name
        } else {
            ""
        }
    }

    fn display_title(&self) -> String {
        if !self.alias.is_empty() {
            self.alias.clone()
        } else if !self.hostname.is_empty() {
            self.hostname.clone()
        } else if !self.name.is_empty() {
            self.name.clone()
        } else {
            fmt_id(&self.id)
        }
    }

    fn subtitle(&self) -> String {
        let mut parts = Vec::new();
        let has_label =
            !self.alias.is_empty() || !self.hostname.is_empty() || !self.name.is_empty();
        if has_label {
            parts.push(fmt_id(&self.id));
        }
        if !self.alias.is_empty() && !self.hostname.is_empty() && self.hostname != self.alias {
            parts.push(self.hostname.clone());
        }
        if !self.platform.is_empty() {
            parts.push(self.platform.clone());
        }
        parts.join("   ")
    }
}

#[derive(Default, Clone, Deserialize)]
#[serde(default)]
struct Preference {
    key: String,
    label: String,
    enabled: bool,
    locked: bool,
}

#[derive(Default, Clone, Deserialize)]
#[serde(default)]
struct BookInfo {
    id: String,
    name: String,
}

#[derive(Clone, Copy, Debug, Default, Deserialize, Eq, PartialEq)]
#[serde(rename_all = "snake_case")]
enum UpdatePhase {
    Verifying,
    Downloading,
    Ready,
    Installing,
    Applied,
    Error,
    #[default]
    #[serde(other)]
    Idle,
}

impl UpdatePhase {
    fn actions(self) -> (Option<(&'static str, &'static str)>, Option<(&'static str, &'static str)>) {
        match self {
            Self::Verifying | Self::Downloading => (Some(("取消", "update_cancel")), None),
            Self::Ready => (Some(("稍后", "update_close")), Some(("立即安装", "update_install"))),
            Self::Error => (Some(("关闭", "update_close")), Some(("重试", "update"))),
            Self::Applied => (Some(("知道了", "update_close")), None),
            Self::Installing | Self::Idle => (None, None),
        }
    }
}

#[derive(Default, Deserialize)]
#[serde(default)]
struct State {
    id: String,
    status: String,
    password: bool,
    preset: bool,
    permanent_password_set: bool,
    incoming: bool,
    outgoing: bool,
    settings: bool,
    install: bool,
    installed: bool,
    portable_update: bool,
    version: String,
    build_date: String,
    fingerprint: String,
    license: String,
    update: String,
    update_phase: UpdatePhase,
    update_percent: Option<i32>,
    update_error: String,
    theme: String,
    dark: bool,
    modes: Vec<String>,
    tabs: Vec<bool>,
    peers: Vec<Peer>,
    loaded: bool,
    fixed: Vec<String>,

    // Account & address books
    account_disabled: bool,
    account: bool,
    user_name: String,
    user_display: String,
    book_name: String,
    book_id: String,
    books: Vec<BookInfo>,
    book_busy: bool,
    group_busy: bool,
    book_error: Value,
    group_error: Value,

    // Display & streaming
    fps: String,
    quality: String,
    bitrate: i32,
    codec: String,
    codecs: Vec<String>,
    view: String,
    scroll: String,
    keyboard: String,
    defaults: Vec<Preference>,

    // General & shortcuts
    general: Vec<Preference>,
    shortcuts_enabled: bool,
    shortcuts_passthrough: bool,
    fullscreen_shortcut: String,

    // Security
    security_locked: bool,
    security_pin: bool,
    access_mode: String,
    approve_mode: String,
    verification: String,
    otp_length: String,
    otp_numeric: bool,
    direct_ip: bool,
    direct_port: String,
    deny_lan: bool,
    keep_awake_in: bool,
    permissions: Vec<Preference>,

    // Network
    server_id: String,
    server_relay: String,
    server_api: String,
    server_key: String,
    use_websocket: bool,
    disable_udp: bool,
    proxy_host: String,
    proxy_user: String,
}

impl State {
    fn native_update(&self) -> UpdatePhase {
        if self.portable_update {
            // Portable updates never launch the system installer.
            if self.update_phase == UpdatePhase::Ready { UpdatePhase::Idle } else { self.update_phase }
        } else if self.installed { self.update_phase } else { UpdatePhase::Idle }
    }

    fn download_progress(&self) -> Option<i32> {
        if self.native_update() != UpdatePhase::Downloading {
            return None;
        }
        self.update_percent.filter(|v| *v >= 0).map(|v| v.min(100))
    }

    fn update_status(&self, phase: UpdatePhase) -> String {
        let version = self.update.trim();
        let suffix = if version.is_empty() { String::new() } else { format!(" {version}") };
        match phase {
            UpdatePhase::Verifying => format!("正在校验更新{suffix}"),
            UpdatePhase::Downloading => format!("正在下载{suffix}"),
            UpdatePhase::Ready => format!("版本{suffix} 已就绪，安装将重启应用"),
            UpdatePhase::Installing if self.portable_update => format!("正在更新便携版{suffix}"),
            UpdatePhase::Installing => format!("正在安装{suffix}"),
            UpdatePhase::Applied => format!("原 EXE 已更新{suffix}，下次打开生效"),
            UpdatePhase::Error => {
                let reason = self.update_error.split_whitespace().collect::<Vec<_>>().join(" ");
                if reason.is_empty() { "更新失败，请重试".into() } else { reason }
            }
            UpdatePhase::Idle => String::new(),
        }
    }

    fn has_book_error(&self) -> bool {
        match &self.book_error {
            Value::Bool(b) => *b,
            Value::String(s) => !s.is_empty(),
            _ => false,
        }
    }

    fn has_group_error(&self) -> bool {
        match &self.group_error {
            Value::Bool(b) => *b,
            Value::String(s) => !s.is_empty(),
            _ => false,
        }
    }

    fn is_fixed(&self, key: &str) -> bool {
        self.fixed.iter().any(|k| k == key)
    }
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Page {
    Connect,
    Favorites,
    Lan,
    Book,
    Group,
    Settings,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum SettingsTab {
    General,
    Display,
    Security,
    Network,
    Account,
    About,
}

// ---------------------------------------------------------------------------
// Codex Desktop Palette (Restrained neutral surfaces + proper elevation)
// ---------------------------------------------------------------------------
#[derive(Clone, Copy)]
struct Palette {
    canvas: u32,
    rail: u32,
    surface: u32,
    well: u32,
    hover: u32,
    active: u32,
    ink: u32,
    ink_soft: u32,
    muted: u32,
    hairline: u32,
    border: u32,
    border_focus: u32,
    good: u32,
    warn: u32,
    warn_bg: u32,
    danger: u32,
    danger_bg: u32,
    danger_solid: u32,
    inverse: u32,
}

fn palette(dark: bool) -> Palette {
    if dark {
        Palette {
            canvas: 0x1e1e1e,
            rail: 0x171717,
            surface: 0x262626,
            well: 0x151515,
            hover: 0x282828,
            active: 0x313131,
            ink: 0xf3f3f3,
            ink_soft: 0xc8c8c8,
            muted: 0x8e8e8e,
            hairline: 0x2a2a2a,
            border: 0x363636,
            border_focus: 0x626262,
            good: 0x34d399,
            warn: 0xfbbf24,
            warn_bg: 0x332813,
            danger: 0xf87171,
            danger_bg: 0x361c1c,
            danger_solid: 0xb91c1c,
            inverse: 0x171717,
        }
    } else {
        Palette {
            canvas: 0xffffff,
            rail: 0xf9f9f9,
            surface: 0xffffff,
            well: 0xf2f2f2,
            hover: 0xf4f4f4,
            active: 0xeaeaea,
            ink: 0x171717,
            ink_soft: 0x454545,
            muted: 0x737373,
            hairline: 0xededed,
            border: 0xdfdfdf,
            border_focus: 0xa3a3a3,
            good: 0x10a37f,
            warn: 0xb45309,
            warn_bg: 0xfef3c7,
            danger: 0xb91c1c,
            danger_bg: 0xfee2e2,
            danger_solid: 0xb91c1c,
            inverse: 0xffffff,
        }
    }
}

fn safe_start() -> bool {
    static SAFE: std::sync::OnceLock<bool> = std::sync::OnceLock::new();
    *SAFE.get_or_init(|| std::env::var("BURGER_GPUI_WARP").as_deref() == Ok("1"))
}

fn ui_font() -> &'static str {
    if safe_start() { ".SystemUIFont" } else { "Microsoft YaHei UI" }
}
const FONT_MONO: &str = "Consolas";

// ---------------------------------------------------------------------------
// Layout & Formatting Helpers
// ---------------------------------------------------------------------------
fn row() -> Div {
    div().flex().flex_row().items_center()
}
fn col() -> Div {
    div().flex().flex_col()
}
fn fill() -> Div {
    div().flex_1().min_w_0()
}
fn icon(name: &'static str, s: f32, color: u32) -> AnyElement {
    let path = if name.starts_with("burger/") {
        format!("{name}.svg")
    } else {
        format!("icons/{name}.svg")
    };
    svg()
        .path(path)
        .size(px(s))
        .flex_none()
        .text_color(rgb(color))
        .into_any_element()
}
fn label(text: impl Into<SharedString>, size: f32, color: u32) -> Div {
    div()
        .text_size(px(size))
        .text_color(rgb(color))
        .whitespace_nowrap()
        .child(text.into())
}
fn mono(text: impl Into<SharedString>, size: f32, color: u32) -> Div {
    div()
        .font_family(FONT_MONO)
        .text_size(px(size))
        .text_color(rgb(color))
        .whitespace_nowrap()
        .child(text.into())
}
fn fmt_id(id: &str) -> String {
    if !id.bytes().all(|b| b.is_ascii_digit()) {
        return id.into();
    }
    id.chars()
        .enumerate()
        .fold(String::new(), |mut s, (i, ch)| {
            if i > 0 && (id.len() - i) % 3 == 0 {
                s.push(' ');
            }
            s.push(ch);
            s
        })
}
fn clean_id(text: &str) -> String {
    text.split_whitespace().collect()
}
fn valid_target(text: &str, local: &str) -> Result<String, &'static str> {
    let id = clean_id(text);
    if id.is_empty() {
        return Err("请输入远程设备 ID");
    }
    if id.len() > 256 || id.chars().any(char::is_control) {
        return Err("设备 ID 格式有误");
    }
    if !local.is_empty() && id.trim_end_matches("/r").trim_end_matches("\\r") == clean_id(local) {
        return Err("不能连接本机");
    }
    Ok(id)
}
fn mode_info(mode: &str) -> (&'static str, &'static str) {
    match mode {
        "file" => ("folder", "文件传输"),
        "terminal" => ("square-terminal", "终端"),
        "camera" => ("burger/video", "摄像头"),
        "tcp" => ("burger/network", "TCP 隧道"),
        _ => ("burger/monitor", "远程桌面"),
    }
}
fn device_icon(platform: &str) -> &'static str {
    match platform.to_lowercase().as_str() {
        "android" | "ios" => "burger/smartphone",
        "macos" | "mac os" | "darwin" => "burger/laptop",
        _ => "burger/monitor",
    }
}
fn codec_label(codec: &str) -> &'static str {
    match codec {
        "vp8" => "VP8",
        "vp9" => "VP9",
        "av1" => "AV1",
        "h264" => "H.264",
        "h265" => "H.265",
        _ => "自动",
    }
}

fn match_peers<'a>(peers: &'a [Peer], query: &str) -> Vec<&'a Peer> {
    let q = query.trim().to_lowercase();
    if q.is_empty() {
        return Vec::new();
    }
    let q_id = clean_id(&q);
    let mut hits: Vec<&Peer> = peers
        .iter()
        .filter(|p| {
            p.alias.to_lowercase().contains(&q)
                || p.hostname.to_lowercase().contains(&q)
                || p.name.to_lowercase().contains(&q)
                || p.id.to_lowercase().contains(&q_id)
                || p.platform.to_lowercase().contains(&q)
        })
        .collect();
    hits.sort_by_key(|p| {
        let exact = p.id == q_id;
        (!exact, !p.favorite, !p.online)
    });
    hits.truncate(5);
    hits
}

// ---------------------------------------------------------------------------
// Desktop App View
// ---------------------------------------------------------------------------
struct Desktop {
    state: State,
    page: Page,
    settings_tab: SettingsTab,
    mode: String,
    approval: bool,
    menu: bool,
    book_menu: bool,

    // Inputs
    target: Entity<InputState>,
    filter: Entity<InputState>,
    alias: Entity<InputState>,
    pin_input: Entity<InputState>,
    perm_pw1: Entity<InputState>,
    perm_pw2: Entity<InputState>,
    direct_port: Entity<InputState>,
    srv_id: Entity<InputState>,
    srv_relay: Entity<InputState>,
    srv_api: Entity<InputState>,
    srv_key: Entity<InputState>,
    proxy_host: Entity<InputState>,
    proxy_user: Entity<InputState>,
    proxy_pass: Entity<InputState>,
    login_email: Entity<InputState>,
    login_code: Entity<InputState>,
    mail_seconds: u32,

    // UI transient state
    edit: Option<String>,
    confirm_delete: bool,
    confirm_logout: bool,
    perm_pw_open: bool,
    perms_open: bool,
    defaults_open: bool,
    autocomplete_open: bool,
    update_dismissed: String,
    network_synced: bool,
    port_synced: bool,

    // Non-blocking per-operation pending tracking
    req_seq: u64,
    pending_ops: HashSet<String>,

    secret: String,
    message: String,
    error: bool,
    stamp: u64,
    reveal: u64,
    logo: Arc<Image>,
    search: bool,
    rail: bool,
    system_dark: bool,
}

impl Desktop {
    fn new(window: &mut Window, cx: &mut Context<Self>) -> Self {
        let make_input = |hint: &'static str,
                          max: usize,
                          masked: bool,
                          window: &mut Window,
                          cx: &mut Context<Self>| {
            cx.new(|cx| {
                let st = InputState::new(window, cx)
                    .placeholder(hint)
                    .validate(move |s, _| s.chars().count() <= max);
                if masked { st.masked(true) } else { st }
            })
        };

        let target = make_input("输入远程设备 ID、名称或 IP 地址", 256, false, window, cx);
        let filter = make_input("搜索名称或 ID", 128, false, window, cx);
        let alias = make_input("输入设备备注", 64, false, window, cx);
        let pin_input = make_input("输入解锁 PIN 码", 64, true, window, cx);
        let perm_pw1 = make_input("新固定密码（至少 8 位含大小写与数字）", 128, true, window, cx);
        let perm_pw2 = make_input("再次输入确认密码", 128, true, window, cx);
        let direct_port = make_input("21118", 5, false, window, cx);
        let srv_id = make_input("留空使用内置默认服务器", 256, false, window, cx);
        let srv_relay = make_input("留空自动匹配中继服务器", 256, false, window, cx);
        let srv_api = make_input("可选：http(s)://...", 256, false, window, cx);
        let srv_key = make_input("留空使用内置公钥", 256, false, window, cx);
        let proxy_host = make_input("例如 socks5://127.0.0.1:1080", 256, false, window, cx);
        let proxy_user = make_input("可选用户名", 128, false, window, cx);
        let proxy_pass = make_input("可选密码", 128, true, window, cx);
        let login_email = make_input("邮箱地址", 254, false, window, cx);
        let login_code = make_input("6 位验证码", 6, false, window, cx);

        cx.subscribe_in(&target, window, |this, field, event, _, cx| match event {
            InputEvent::PressEnter { .. } => {
                this.autocomplete_open = false;
                this.connect_with(field.read(cx).value().to_string(), None, None, None, cx);
            }
            InputEvent::Change => {
                this.message.clear();
                this.autocomplete_open = !field.read(cx).value().trim().is_empty();
                cx.notify();
            }
            InputEvent::Focus => {
                cx.notify();
            }
            InputEvent::Blur => {
                this.autocomplete_open = false;
                cx.notify();
            }
        })
        .detach();
        cx.subscribe_in(&filter, window, |_, _, _: &InputEvent, _, cx| cx.notify())
            .detach();
        cx.subscribe_in(&alias, window, |this, _, event, _, cx| {
            if matches!(event, InputEvent::PressEnter { .. }) {
                this.save_alias(cx);
            }
        })
        .detach();
        cx.subscribe_in(&login_email, window, |this, _, event, window, cx| {
            match event {
                InputEvent::Change => this.login_code.update(cx, |i, cx| i.set_value("", window, cx)),
                InputEvent::PressEnter { .. } => this.send_email_code(cx),
                _ => {}
            }
        }).detach();
        cx.subscribe_in(&login_code, window, |this, _, event, _, cx| {
            if matches!(event, InputEvent::PressEnter { .. }) {
                this.submit_login(cx);
            }
        })
        .detach();
        cx.subscribe_in(&pin_input, window, |this, _, event, _, cx| {
            if matches!(event, InputEvent::PressEnter { .. }) {
                this.submit_unlock(cx);
            }
        })
        .detach();

        cx.observe_window_activation(window, |this, window, cx| {
            if !window.is_window_active() {
                this.hide_password();
                this.confirm_delete = false;
                this.confirm_logout = false;
                this.menu = false;
                this.book_menu = false;
                this.autocomplete_open = false;
                cx.notify();
            }
        })
        .detach();

        let initial_dark = matches!(
            window.appearance(),
            WindowAppearance::Dark | WindowAppearance::VibrantDark
        );
        cx.observe_window_appearance(window, |this, window, cx| {
            let dark = matches!(
                window.appearance(),
                WindowAppearance::Dark | WindowAppearance::VibrantDark
            );
            this.system_dark = dark;
            if this.state.theme == "system" || this.state.theme.is_empty() {
                this.apply_theme(dark, window, cx);
                cx.notify();
            }
        })
        .detach();

        let (tx, rx) = async_channel::bounded::<Value>(32);
        std::thread::spawn(move || {
            for line in io::stdin().lock().lines().map_while(Result::ok) {
                if let Ok(msg) = serde_json::from_str::<Value>(&line) {
                    if tx.send_blocking(msg).is_err() {
                        return;
                    }
                }
            }
            std::process::exit(0);
        });
        cx.spawn_in(window, async move |this, cx| {
            while let Ok(msg) = rx.recv().await {
                if this
                    .update_in(cx, |this, window, cx| this.receive(msg, window, cx))
                    .is_err()
                {
                    break;
                }
            }
        })
        .detach();

        cx.on_next_frame(window, move |this, window, cx| {
            this.apply_theme(initial_dark, window, cx);
            // On a software retry let the user activate the IME with a click.
            if !safe_start() {
                this.target.update(cx, |input, cx| input.focus(window, cx));
            }
            send(json!({"op":"ready"}));
        });

        Self {
            state: State::default(),
            page: Page::Connect,
            settings_tab: SettingsTab::General,
            mode: "desktop".into(),
            approval: false,
            menu: false,
            book_menu: false,
            target,
            filter,
            alias,
            pin_input,
            perm_pw1,
            perm_pw2,
            direct_port,
            srv_id,
            srv_relay,
            srv_api,
            srv_key,
            proxy_host,
            proxy_user,
            proxy_pass,
            login_email,
            login_code,
            mail_seconds: 0,
            edit: None,
            confirm_delete: false,
            confirm_logout: false,
            perm_pw_open: false,
            perms_open: false,
            defaults_open: false,
            autocomplete_open: false,
            update_dismissed: String::new(),
            network_synced: false,
            port_synced: false,
            req_seq: 0,
            pending_ops: HashSet::new(),
            secret: String::new(),
            message: String::new(),
            error: false,
            stamp: 0,
            reveal: 0,
            search: false,
            rail: true,
            system_dark: initial_dark,
            logo: Arc::new(Image::from_bytes(
                ImageFormat::Png,
                include_bytes!("../../res/64x64.png").to_vec(),
            )),
        }
    }

    fn effective_dark(&self) -> bool {
        match self.state.theme.as_str() {
            "dark" => true,
            "light" => false,
            "system" => {
                if self.state.version.is_empty() {
                    self.system_dark
                } else {
                    self.state.dark || self.system_dark
                }
            }
            _ => self.state.dark,
        }
    }

    fn p(&self) -> Palette {
        palette(self.effective_dark())
    }

    fn apply_theme(&self, dark: bool, window: &mut Window, cx: &mut Context<Self>) {
        let pal = palette(dark);
        Theme::change(
            if dark {
                ThemeMode::Dark
            } else {
                ThemeMode::Light
            },
            Some(window),
            cx,
        );
        let theme = Theme::global_mut(cx);
        theme.font_family = ui_font().into();
        theme.background = rgb(pal.canvas).into();
        theme.foreground = rgb(pal.ink).into();
        theme.muted_foreground = rgb(pal.muted).into();
        theme.border = rgb(pal.border).into();
        theme.input = rgb(pal.border).into();
        theme.secondary = rgb(pal.well).into();
        theme.ring = rgb(pal.border_focus).into();
    }

    fn hide_password(&mut self) {
        self.reveal += 1;
        self.secret.clear();
    }

    fn sync_network_inputs(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let s = &self.state;
        let id = s.server_id.clone();
        let relay = s.server_relay.clone();
        let api = s.server_api.clone();
        let key = s.server_key.clone();
        let ph = s.proxy_host.clone();
        let pu = s.proxy_user.clone();
        self.srv_id.update(cx, |i, cx| i.set_value(id, window, cx));
        self.srv_relay
            .update(cx, |i, cx| i.set_value(relay, window, cx));
        self.srv_api
            .update(cx, |i, cx| i.set_value(api, window, cx));
        self.srv_key
            .update(cx, |i, cx| i.set_value(key, window, cx));
        self.proxy_host
            .update(cx, |i, cx| i.set_value(ph, window, cx));
        self.proxy_user
            .update(cx, |i, cx| i.set_value(pu, window, cx));
        self.network_synced = true;
    }

    fn sync_port_input(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let port = self.state.direct_port.clone();
        self.direct_port
            .update(cx, |i, cx| i.set_value(port, window, cx));
        self.port_synced = true;
    }

    fn receive(&mut self, msg: Value, window: &mut Window, cx: &mut Context<Self>) {
        match msg["event"].as_str().unwrap_or("") {
            "state" => {
                let Ok(next) = serde_json::from_value::<State>(msg["data"].clone()) else {
                    return;
                };
                let prev_dark = self.effective_dark();
                let first_load = self.state.version.is_empty();
                if !next.password || msg["changed"] == true {
                    self.hide_password();
                }
                if (!next.settings && self.page == Page::Settings)
                    || (self.page == Page::Book
                        && (!next.account || next.tabs.get(3) != Some(&true)))
                    || (self.page == Page::Group
                        && (!next.account || next.tabs.get(4) != Some(&true)))
                {
                    self.page = Page::Connect;
                }
                if !next.modes.is_empty() && !next.modes.contains(&self.mode) {
                    self.mode = "desktop".into();
                }
                // The host owns the long-running transfer. Once it has acknowledged
                // a phase change, its state supersedes the local button press.
                if next.native_update() != self.state.native_update() {
                    for op in ["update", "update_install", "update_cancel", "update_close"] {
                        self.pending_ops.remove(op);
                    }
                }
                if next.update != self.update_dismissed && next.update.is_empty() {
                    self.update_dismissed.clear();
                }
                self.state = next;
                let now_dark = self.effective_dark();
                if now_dark != prev_dark || first_load {
                    self.apply_theme(now_dark, window, cx);
                }
                if !self.network_synced && !self.state.version.is_empty() {
                    self.sync_network_inputs(window, cx);
                }
                if !self.port_synced && !self.state.version.is_empty() {
                    self.sync_port_input(window, cx);
                }
            }
            "reply" => {
                let op = msg["op"].as_str().unwrap_or("").to_owned();
                self.pending_ops.remove(&op);
                let error = msg["error"] == true;
                if !error {
                    match op.as_str() {
                        "rename" | "remove" => {
                            self.edit = None;
                            self.confirm_delete = false;
                        }
                        "logout" => {
                            self.confirm_logout = false;
                        }
                        "setPermanentPassword" => {
                            self.perm_pw_open = false;
                            self.perm_pw1
                                .update(cx, |i, cx| i.set_value("", window, cx));
                            self.perm_pw2
                                .update(cx, |i, cx| i.set_value("", window, cx));
                        }
                        "unlockSecurity" => {
                            self.pin_input
                                .update(cx, |i, cx| i.set_value("", window, cx));
                        }
                        "emailCode" => {
                            self.login_code.update(cx, |i, cx| i.set_value("", window, cx));
                            self.mail_seconds = 60;
                            cx.spawn(async move |this, cx| {
                                for _ in 0..60 {
                                    Timer::after(Duration::from_secs(1)).await;
                                    if this.update(cx, |this, cx| {
                                        this.mail_seconds = this.mail_seconds.saturating_sub(1);
                                        cx.notify();
                                    }).is_err() { break; }
                                }
                            }).detach();
                        }
                        "login" => {
                            self.login_code
                                .update(cx, |i, cx| i.set_value("", window, cx));
                        }
                        _ => {}
                    }
                }
                if let Some(text) = msg["text"].as_str() {
                    if !text.is_empty() {
                        self.notice(text, error, cx);
                    }
                }
                if let Some(pw) = msg["password"].as_str() {
                    if window.is_window_active() && msg["request"].as_u64() == Some(self.reveal) {
                        self.secret = pw.to_string();
                        let token = self.reveal;
                        cx.spawn(async move |this, cx| {
                            Timer::after(Duration::from_secs(15)).await;
                            let _ = this.update(cx, |this, cx| {
                                if this.reveal == token {
                                    this.hide_password();
                                    cx.notify();
                                }
                            });
                        })
                        .detach();
                    }
                }
            }
            "focus" => window.activate_window(),
            "quit" => cx.quit(),
            _ => return,
        }
        cx.notify();
    }

    fn notice(&mut self, text: &str, error: bool, cx: &mut Context<Self>) {
        self.stamp += 1;
        self.message = text.to_owned();
        self.error = error;
        let stamp = self.stamp;
        cx.spawn(async move |this, cx| {
            Timer::after(Duration::from_secs(4)).await;
            let _ = this.update(cx, |this, cx| {
                if this.stamp == stamp {
                    this.message.clear();
                    cx.notify();
                }
            });
        })
        .detach();
        cx.notify();
    }

    fn is_pending(&self, op: &str) -> bool {
        self.pending_ops.contains(op)
    }

    fn command(&mut self, mut msg: Value, cx: &mut Context<Self>) {
        let op = msg["op"].as_str().unwrap_or("").to_owned();
        if op.is_empty() {
            return;
        }
        // Only deduplicate identical in-flight operations; never lock out the whole UI.
        if matches!(
            op.as_str(),
            "check" | "connect" | "login" | "emailCode" | "saveNetwork" | "unlockSecurity" | "setPermanentPassword"
                | "update" | "update_cancel" | "update_close" | "update_install"
        ) && self.pending_ops.contains(&op)
        {
            return;
        }
        self.req_seq += 1;
        let req = self.req_seq;
        if let Some(obj) = msg.as_object_mut() {
            obj.insert("req".into(), json!(req));
        }
        self.pending_ops.insert(op.clone());
        send(msg);

        // Allow the account request to complete before enabling a retry.
        let timeout = if op == "emailCode" || op == "login" { 65 } else { 12 };
        cx.spawn(async move |this, cx| {
            Timer::after(Duration::from_secs(timeout)).await;
            let _ = this.update(cx, |this, cx| {
                if this.pending_ops.remove(&op) {
                    cx.notify();
                }
            });
        })
        .detach();
        cx.notify();
    }

    fn connect_with(
        &mut self,
        id: String,
        mode_override: Option<&str>,
        approval_override: Option<bool>,
        source_override: Option<&str>,
        cx: &mut Context<Self>,
    ) {
        if self.state.version.is_empty() || self.state.incoming {
            return;
        }
        let mode = mode_override.unwrap_or(&self.mode).to_owned();
        let approval = approval_override.unwrap_or(self.approval);
        let source = source_override.unwrap_or(match self.page {
            Page::Book => "book",
            Page::Group => "group",
            _ => "local",
        });
        match valid_target(&id, &self.state.id) {
            Ok(clean) => self.command(
                json!({
                    "op": "connect",
                    "id": clean,
                    "mode": mode,
                    "approval": approval,
                    "source": source,
                }),
                cx,
            ),
            Err(reason) => self.notice(reason, true, cx),
        }
    }

    fn save_alias(&mut self, cx: &mut Context<Self>) {
        if let Some(id) = self.edit.clone() {
            self.command(
                json!({"op":"rename","id":id,"value":self.alias.read(cx).value().trim()}),
                cx,
            );
        }
    }

    fn submit_unlock(&mut self, cx: &mut Context<Self>) {
        let pin = self.pin_input.read(cx).value().trim().to_string();
        self.command(json!({"op":"unlockSecurity","pin":pin}), cx);
    }

    fn submit_permanent_password(&mut self, clear: bool, cx: &mut Context<Self>) {
        if clear {
            self.command(json!({"op":"setPermanentPassword","password":""}), cx);
            return;
        }
        let p1 = self.perm_pw1.read(cx).value().trim().to_string();
        let p2 = self.perm_pw2.read(cx).value().trim().to_string();
        if p1.is_empty() {
            self.notice("请输入新的固定密码", true, cx);
            return;
        }
        if p1 != p2 {
            self.notice("两次输入的密码不一致", true, cx);
            return;
        }
        self.command(json!({"op":"setPermanentPassword","password":p1}), cx);
    }

    fn submit_network(&mut self, reset_default: bool, window: &mut Window, cx: &mut Context<Self>) {
        if reset_default {
            self.srv_id.update(cx, |i, cx| i.set_value("", window, cx));
            self.srv_relay
                .update(cx, |i, cx| i.set_value("", window, cx));
            self.srv_api.update(cx, |i, cx| i.set_value("", window, cx));
            self.srv_key.update(cx, |i, cx| i.set_value("", window, cx));
            self.command(
                json!({"op":"saveNetwork","id_server":"","relay_server":"","api_server":"","key":""}),
                cx,
            );
            return;
        }
        self.command(
            json!({
                "op": "saveNetwork",
                "id_server": self.srv_id.read(cx).value().trim(),
                "relay_server": self.srv_relay.read(cx).value().trim(),
                "api_server": self.srv_api.read(cx).value().trim(),
                "key": self.srv_key.read(cx).value().trim(),
            }),
            cx,
        );
    }

    fn submit_proxy(&mut self, cx: &mut Context<Self>) {
        self.command(
            json!({
                "op": "saveProxy",
                "host": self.proxy_host.read(cx).value().trim(),
                "user": self.proxy_user.read(cx).value().trim(),
                "pass": self.proxy_pass.read(cx).value().trim(),
            }),
            cx,
        );
    }

    fn send_email_code(&mut self, cx: &mut Context<Self>) {
        if self.mail_seconds > 0 || self.is_pending("emailCode") || self.is_pending("login") { return; }
        let email = self.login_email.read(cx).value().trim().to_string();
        if !email.contains('@') {
            self.notice("请输入有效的邮箱地址", true, cx);
            return;
        }
        self.command(json!({"op":"emailCode","email":email}), cx);
    }

    fn submit_login(&mut self, cx: &mut Context<Self>) {
        if self.is_pending("emailCode") || self.is_pending("login") { return; }
        let email = self.login_email.read(cx).value().trim().to_string();
        let code = self.login_code.read(cx).value().trim().to_string();
        if !email.contains('@') || code.len() != 6 || !code.bytes().all(|v| v.is_ascii_digit()) {
            self.notice("请输入邮箱和 6 位数字验证码", true, cx);
            return;
        }
        self.command(json!({"op":"login","email":email,"code":code}), cx);
    }

    fn navigate(&mut self, page: Page, window: &mut Window, cx: &mut Context<Self>) {
        self.page = page;
        self.menu = false;
        self.book_menu = false;
        self.autocomplete_open = false;
        if page != Page::Connect {
            self.mode = "desktop".into();
            self.approval = false;
        }
        self.edit = None;
        self.confirm_delete = false;
        self.confirm_logout = false;
        self.search = false;
        self.hide_password();
        self.filter.update(cx, |s, cx| s.set_value("", window, cx));
        if page == Page::Book {
            self.command(json!({"op":"loadBook"}), cx);
        } else if page == Page::Group {
            self.command(json!({"op":"loadGroup"}), cx);
        } else if page == Page::Lan {
            self.command(json!({"op":"discover"}), cx);
        } else if page == Page::Connect {
            self.target.update(cx, |s, cx| s.focus(window, cx));
        } else if page == Page::Settings {
            self.sync_network_inputs(window, cx);
            self.sync_port_input(window, cx);
        }
        cx.notify();
    }

    // -----------------------------------------------------------------------
    // Base Controls (Convex = Click, Concave = Input, Flat = Read-only)
    // -----------------------------------------------------------------------
    fn btn(
        &self,
        id: impl Into<ElementId>,
        hint: impl Into<SharedString>,
        action: impl Fn(&mut Self, &mut Window, &mut Context<Self>) + 'static,
        cx: &Context<Self>,
    ) -> Stateful<Div> {
        let pal = self.p();
        let hint = hint.into();
        row()
            .id(id)
            .flex_none()
            .h(px(30.))
            .justify_center()
            .rounded(px(7.))
            .cursor_pointer()
            .hover(move |s| s.bg(rgb(pal.hover)))
            .active(move |s| s.bg(rgb(pal.active)))
            .when(!hint.is_empty(), |el| {
                el.tooltip(move |w, cx| Tooltip::new(hint.clone()).build(w, cx))
            })
            .on_click(cx.listener(move |this, _, window, cx| {
                cx.stop_propagation();
                action(this, window, cx);
                cx.notify();
            }))
    }

    fn primary_btn(
        &self,
        id: impl Into<ElementId>,
        hint: impl Into<SharedString>,
        action: impl Fn(&mut Self, &mut Window, &mut Context<Self>) + 'static,
        cx: &Context<Self>,
    ) -> Stateful<Div> {
        let pal = self.p();
        self.btn(id, hint, action, cx)
            .bg(rgb(pal.ink))
            .text_color(rgb(pal.inverse))
            .hover(move |s| s.bg(rgb(pal.ink_soft)))
            .active(move |s| s.bg(rgb(pal.muted)))
            .px(px(13.))
            .text_size(px(13.))
            .font_weight(FontWeight::MEDIUM)
    }

    fn secondary_btn(
        &self,
        id: impl Into<ElementId>,
        hint: impl Into<SharedString>,
        action: impl Fn(&mut Self, &mut Window, &mut Context<Self>) + 'static,
        cx: &Context<Self>,
    ) -> Stateful<Div> {
        let pal = self.p();
        self.btn(id, hint, action, cx)
            .bg(rgb(pal.surface))
            .border_1()
            .border_color(rgb(pal.border))
            .text_color(rgb(pal.ink))
            .hover(move |s| s.bg(rgb(pal.hover)))
            .active(move |s| s.bg(rgb(pal.active)))
            .px(px(11.))
            .text_size(px(12.5))
    }

    fn toggle_switch(&self, enabled: bool, locked: bool) -> Div {
        let pal = self.p();
        let track = if enabled {
            if locked { pal.muted } else { pal.ink }
        } else {
            pal.border
        };
        let knob = if enabled { pal.inverse } else { pal.surface };
        row()
            .w(px(34.))
            .h(px(19.))
            .px(px(3.))
            .rounded_full()
            .flex_none()
            .bg(rgb(track))
            .when(enabled, |el| el.justify_end())
            .child(div().size(px(13.)).rounded_full().bg(rgb(knob)))
    }

    fn nav_item(
        &self,
        page: Page,
        glyph: &'static str,
        title: &'static str,
        cx: &Context<Self>,
    ) -> Stateful<Div> {
        let pal = self.p();
        let selected = page == self.page
            && !(page == Page::Settings && self.settings_tab == SettingsTab::Account);
        self.btn(
            ("nav", page as usize),
            if page == Page::Connect {
                "连接设备  Ctrl+L"
            } else {
                ""
            },
            move |this, w, cx| {
                if page == Page::Settings && this.settings_tab == SettingsTab::Account {
                    this.settings_tab = SettingsTab::General;
                }
                this.navigate(page, w, cx);
            },
            cx,
        )
        .w_full()
        .h(px(33.))
        .justify_start()
        .px(px(10.))
        .gap(px(9.))
        .text_size(px(13.5))
        .text_color(rgb(if selected { pal.ink } else { pal.ink_soft }))
        .when(selected, |s| {
            s.bg(rgb(pal.active)).font_weight(FontWeight::MEDIUM)
        })
        .child(icon(glyph, 15., if selected { pal.ink } else { pal.muted }))
        .child(title)
    }

    // -----------------------------------------------------------------------
    // Sidebar (Unified 44px Header + Navigation + Local Device + Settings)
    // -----------------------------------------------------------------------
    fn sidebar(&self, width: f32, cx: &Context<Self>) -> Div {
        let pal = self.p();
        let s = &self.state;
        let loaded = !s.version.is_empty();
        let (status_text, status_color, abnormal) = match s.status.as_str() {
            "ready" => ("就绪", pal.good, false),
            "stopped" => ("服务已暂停", pal.danger, true),
            "offline" => ("未连接", pal.danger, true),
            "connecting" => ("连接中", pal.warn, true),
            _ => ("—", pal.muted, false),
        };
        let id_display = if s.id.is_empty() {
            "—".to_string()
        } else {
            fmt_id(&s.id)
        };
        let pw_text = if !s.password {
            if !loaded {
                "—"
            } else if s.status == "stopped" {
                "服务已暂停"
            } else if s.approve_mode == "click" {
                "需手动批准"
            } else if s.verification == "use-permanent-password" {
                "使用固定密码"
            } else {
                "未启用"
            }
        } else if self.secret.is_empty() {
            "••••••"
        } else {
            &self.secret
        };

        col()
            .flex_none()
            .w(px(width))
            .h_full()
            .bg(rgb(pal.rail))
            .border_r_1()
            .border_color(rgb(pal.hairline))
            // Unified 44px Header matching TitleBar height
            .child(
                row()
                    .flex_none()
                    .h(px(44.))
                    .px(px(12.))
                    .gap(px(8.))
                    .window_control_area(WindowControlArea::Drag)
                    .child(img(self.logo.clone()).size(px(20.)).rounded(px(4.)))
                    .child(
                        label("Burger Remote", 13.5, pal.ink)
                            .font_weight(FontWeight::SEMIBOLD)
                            .flex_1()
                            .min_w_0()
                            .truncate(),
                    )
                    .child(
                        self.btn(
                            "collapse-rail",
                            "收起侧栏",
                            |this, _, _| this.rail = false,
                            cx,
                        )
                        .size(px(26.))
                        .child(icon("panel-left-close", 15., pal.muted)),
                    ),
            )
            // Navigation List
            .child(
                col()
                    .id("navigation")
                    .min_h_0()
                    .px(px(8.))
                    .pt(px(6.))
                    .gap(px(2.))
                    .overflow_y_scroll()
                    .child(self.nav_item(
                        Page::Connect,
                        if s.incoming { "burger/monitor" } else { "plus" },
                        if s.incoming { "本机" } else { "新建连接" },
                        cx,
                    ))
                    .when(!s.incoming && s.tabs.get(1) != Some(&false), |el| {
                        el.child(self.nav_item(Page::Favorites, "star", "收藏", cx))
                    })
                    .when(!s.incoming && s.tabs.get(2) != Some(&false), |el| {
                        el.child(self.nav_item(Page::Lan, "burger/wifi", "局域网", cx))
                    })
                    .when(s.account && s.tabs.get(3) == Some(&true), |el| {
                        el.child(self.nav_item(Page::Book, "book-open", "通讯录", cx))
                    })
                    .when(s.account && s.tabs.get(4) == Some(&true), |el| {
                        el.child(self.nav_item(Page::Group, "building-2", "可访问设备", cx))
                    }),
            )
            .child(fill())
            // Local Device Panel (clean, direct, tabular ID)
            .when(!s.outgoing, |el| {
                el.child(
                    col()
                        .mx(px(10.))
                        .mb(px(8.))
                        .pt(px(12.))
                        .border_t_1()
                        .border_color(rgb(pal.hairline))
                        .gap(px(2.))
                        // ID Label + Status
                        .child(
                            row()
                                .h(px(22.))
                                .px(px(4.))
                                .gap(px(6.))
                                .child(label("本机 ID", 11.5, pal.muted))
                                .child(fill())
                                .when(abnormal, |el| {
                                    el.child(
                                        row()
                                            .px(px(6.))
                                            .h(px(18.))
                                            .rounded(px(4.))
                                            .gap(px(4.))
                                            .bg(rgb(if s.status == "connecting" {
                                                pal.warn_bg
                                            } else {
                                                pal.danger_bg
                                            }))
                                            .child(
                                                div()
                                                    .size(px(5.))
                                                    .rounded_full()
                                                    .bg(rgb(status_color)),
                                            )
                                            .child(label(status_text, 11., status_color)),
                                    )
                                })
                                .when(!abnormal && loaded, |el| {
                                    el.child(
                                        div()
                                            .size(px(6.))
                                            .rounded_full()
                                            .bg(rgb(status_color))
                                            .id("ready-dot")
                                            .tooltip(|w, cx| {
                                                Tooltip::new("服务已就绪").build(w, cx)
                                            }),
                                    )
                                }),
                        )
                        // Clickable full-row ID copy
                        .child(
                            self.btn(
                                "copy-id-row",
                                "点击复制本机 ID",
                                |this, _, cx| {
                                    if !this.state.id.is_empty() {
                                        this.command(json!({"op":"copyId"}), cx);
                                    }
                                },
                                cx,
                            )
                            .w_full()
                            .h(px(30.))
                            .px(px(4.))
                            .justify_start()
                            .gap(px(6.))
                            .child(
                                label(id_display.clone(), 16.5, pal.ink)
                                    .font_weight(FontWeight::SEMIBOLD)
                                    .flex_1()
                                    .min_w_0()
                                    .truncate(),
                            )
                            .when(!s.id.is_empty(), |el| {
                                el.child(icon("copy", 13.5, pal.muted))
                            }),
                        )
                        // Password Header + Compact Actions
                        .child(
                            row()
                                .mt(px(8.))
                                .h(px(22.))
                                .px(px(4.))
                                .child(label("一次性密码", 11.5, pal.muted))
                                .child(fill())
                                .when(s.password, |el| {
                                    el.child(
                                        self.btn(
                                            "eye",
                                            if self.secret.is_empty() {
                                                "显示 15 秒"
                                            } else {
                                                "隐藏密码"
                                            },
                                            |this, _, cx| {
                                                if this.secret.is_empty() {
                                                    this.reveal += 1;
                                                    this.command(
                                                        json!({"op":"reveal","request":this.reveal}),
                                                        cx,
                                                    );
                                                } else {
                                                    this.hide_password();
                                                }
                                            },
                                            cx,
                                        )
                                        .size(px(22.))
                                        .child(icon(
                                            if self.secret.is_empty() {
                                                "eye"
                                            } else {
                                                "eye-off"
                                            },
                                            13.5,
                                            pal.muted,
                                        )),
                                    )
                                    .child(
                                        self.btn(
                                            "copy-password",
                                            "复制一次性密码",
                                            |this, _, cx| {
                                                this.command(json!({"op":"copyPassword"}), cx)
                                            },
                                            cx,
                                        )
                                        .size(px(22.))
                                        .child(icon("copy", 13., pal.muted)),
                                    )
                                    .child(
                                        self.btn(
                                            "refresh-password",
                                            "刷新一次性密码",
                                            |this, _, cx| {
                                                this.hide_password();
                                                this.command(json!({"op":"refreshPassword"}), cx);
                                            },
                                            cx,
                                        )
                                        .size(px(22.))
                                        .child(icon("burger/refresh", 13., pal.muted)),
                                    )
                                }),
                        )
                        // Password Value
                        .child(
                            row().h(px(24.)).px(px(4.)).child(
                                mono(
                                    pw_text.to_owned(),
                                    if self.secret.is_empty() {
                                        13.5
                                    } else if width < 210. {
                                        12.
                                    } else {
                                        13.5
                                    },
                                    if s.password { pal.ink } else { pal.muted },
                                )
                                .flex_1()
                                .min_w_0()
                                .truncate(),
                            ),
                        )
                        .when(s.preset, |el| {
                            el.child(
                                label("使用预设密码", 11.5, pal.warn)
                                    .px(px(4.))
                                    .mt(px(2.)),
                            )
                        })
                        .when(
                            s.status == "stopped" && s.settings && !s.is_fixed("stop-service"),
                            |el| {
                                el.child(
                                    self.secondary_btn(
                                        "resume",
                                        "启动后台服务以接收远控连接",
                                        |this, _, cx| {
                                            this.command(
                                                json!({"op":"serviceToggle","start":true}),
                                                cx,
                                            )
                                        },
                                        cx,
                                    )
                                    .w_full()
                                    .mt(px(8.))
                                    .h(px(30.))
                                    .child("启动服务"),
                                )
                            },
                        ),
                )
            })
            // Bottom Footer Navigation
            .child(
                col()
                    .px(px(8.))
                    .pb(px(10.))
                    .pt(px(6.))
                    .border_t_1()
                    .border_color(rgb(pal.hairline))
                    .gap(px(2.))
                    .when(s.settings, |el| {
                        el.child(self.nav_item(Page::Settings, "settings", "设置", cx))
                    })
                    .when(s.settings && !s.account_disabled, |el| {
                        let acct_label = if s.account {
                            if !s.user_display.is_empty() {
                                s.user_display.clone()
                            } else {
                                s.user_name.clone()
                            }
                        } else {
                            "账户".to_string()
                        };
                        let acct_active = self.page == Page::Settings
                            && self.settings_tab == SettingsTab::Account;
                        el.child(
                            self.btn(
                                "nav-account",
                                if s.account { "管理账户" } else { "登录账户" },
                                |this, w, cx| {
                                    this.settings_tab = SettingsTab::Account;
                                    this.navigate(Page::Settings, w, cx);
                                },
                                cx,
                            )
                            .w_full()
                            .h(px(33.))
                            .justify_start()
                            .px(px(10.))
                            .gap(px(9.))
                            .text_size(px(13.5))
                            .text_color(rgb(if acct_active { pal.ink } else { pal.ink_soft }))
                            .when(acct_active, |s| s.bg(rgb(pal.active)))
                            .child(icon(
                                "circle-user",
                                15.,
                                if s.account { pal.ink } else { pal.muted },
                            ))
                            .child(label(acct_label, 13.5, if acct_active { pal.ink } else { pal.ink_soft }).flex_1().min_w_0().truncate()),
                        )
                    })
                    .when(s.install, |el| {
                        el.child(
                            self.btn(
                                "install-rail",
                                "将 Burger Remote 安装到此计算机",
                                |this, _, cx| this.command(json!({"op":"install"}), cx),
                                cx,
                            )
                            .w_full()
                            .h(px(33.))
                            .justify_start()
                            .px(px(10.))
                            .gap(px(9.))
                            .text_size(px(13.))
                            .text_color(rgb(pal.muted))
                            .child(icon("burger/download", 14., pal.muted))
                            .child("安装到本机"),
                        )
                    }),
            )
    }

    // -----------------------------------------------------------------------
    // Connect Composer (Codex-refined input surface + autocomplete + mode menu)
    // -----------------------------------------------------------------------
    fn composer(&self, window: &Window, cx: &Context<Self>) -> Div {
        let pal = self.p();
        let active = self.target.focus_handle(cx).is_focused(window);
        let (mode_glyph, mode_title) = mode_info(&self.mode);
        let query = self.target.read(cx).value().to_string();
        let filled = !query.trim().is_empty();
        let waiting = self.is_pending("connect");
        let enabled = filled && !waiting && !self.state.version.is_empty();
        let suggestions = if self.autocomplete_open && !self.menu {
            match_peers(&self.state.peers, &query)
        } else {
            Vec::new()
        };

        let mode_items = self.state.modes.iter().enumerate().map(|(mi, mode)| {
            let (glyph, title) = mode_info(mode);
            let value = mode.clone();
            let current = self.mode == *mode;
            self.btn(
                ("mode-opt", mi),
                "",
                move |this, _, _| {
                    this.mode = value.clone();
                    this.menu = false;
                },
                cx,
            )
            .w_full()
            .h(px(32.))
            .justify_start()
            .px(px(9.))
            .gap(px(9.))
            .text_size(px(13.))
            .text_color(rgb(pal.ink))
            .when(current, |el| el.bg(rgb(pal.hover)))
            .child(icon(glyph, 14.5, if current { pal.ink } else { pal.muted }))
            .child(title)
            .child(fill())
            .when(current, |el| el.child(icon("check", 14., pal.ink)))
        });

        col()
            .flex_none()
            .gap(px(12.))
            .child(
                label("连接设备", 21., pal.ink)
                    .font_weight(FontWeight::SEMIBOLD),
            )
            .child(
                col()
                    .relative()
                    .bg(rgb(pal.surface))
                    .rounded(px(14.))
                    .border_1()
                    .border_color(rgb(if active {
                        pal.border_focus
                    } else {
                        pal.border
                    }))
                    .when(!self.effective_dark(), |el| el.shadow_sm())
                    .px(px(10.))
                    .pt(px(8.))
                    .pb(px(9.))
                    .gap(px(6.))
                    .child(
                        Input::new(&self.target)
                            .appearance(false)
                            .cleanable(true)
                            .text_size(px(15.5))
                            .h(px(36.))
                            .px(px(6.)),
                    )
                    .child(
                        row()
                            .h(px(32.))
                            .gap(px(6.))
                            // Mode Dropdown Trigger (anchored container!)
                            .child(
                                div()
                                    .relative()
                                    .child(
                                        self.btn(
                                            "mode",
                                            "选择连接方式",
                                            |this, _, _| {
                                                this.menu = !this.menu;
                                                this.autocomplete_open = false;
                                            },
                                            cx,
                                        )
                                        .h(px(30.))
                                        .gap(px(6.))
                                        .px(px(9.))
                                        .when(self.menu, |el| el.bg(rgb(pal.active)))
                                        .child(icon(mode_glyph, 14.5, pal.muted))
                                        .child(label(mode_title, 13., pal.ink))
                                        .child(icon("chevron-down", 13., pal.muted)),
                                    )
                                    .when(self.menu, |el| {
                                        el.child(
                                            deferred(
                                                col()
                                                    .id("mode-list")
                                                    .occlude()
                                                    .absolute()
                                                    .top(px(36.))
                                                    .left(px(0.))
                                                    .w(px(172.))
                                                    .p(px(4.))
                                                    .rounded(px(10.))
                                                    .bg(rgb(pal.surface))
                                                    .shadow_lg()
                                                    .border_1()
                                                    .border_color(rgb(pal.border))
                                                    .on_mouse_down_out(cx.listener(
                                                        |this, _, _, cx| {
                                                            this.menu = false;
                                                            cx.notify();
                                                        },
                                                    ))
                                                    .children(mode_items),
                                            )
                                            .with_priority(2),
                                        )
                                    }),
                            )
                            // Request Approval Toggle
                            .child(
                                self.btn(
                                    "approval",
                                    "连接时请求对方手动批准",
                                    |this, _, _| this.approval = !this.approval,
                                    cx,
                                )
                                .h(px(30.))
                                .px(px(9.))
                                .gap(px(6.))
                                .when(self.approval, |el| {
                                    el.bg(rgb(pal.active))
                                        .border_1()
                                        .border_color(rgb(pal.border))
                                })
                                .child(icon(
                                    if self.approval {
                                        "circle-check"
                                    } else {
                                        "bell"
                                    },
                                    14.,
                                    if self.approval { pal.ink } else { pal.muted },
                                ))
                                .child(label(
                                    "请求批准",
                                    12.5,
                                    if self.approval { pal.ink } else { pal.muted },
                                )),
                            )
                            .child(fill())
                            // Primary Connect CTA (Clear right-arrow + "连接")
                            .child(
                                self.btn(
                                    "connect",
                                    "发起连接  Enter",
                                    |this, _, cx| {
                                        this.autocomplete_open = false;
                                        this.connect_with(
                                            this.target.read(cx).value().to_string(),
                                            None,
                                            None,
                                            None,
                                            cx,
                                        );
                                    },
                                    cx,
                                )
                                .h(px(32.))
                                .px(px(13.))
                                .gap(px(6.))
                                .rounded(px(9.))
                                .bg(rgb(if enabled { pal.ink } else { pal.well }))
                                .hover(move |el| {
                                    el.bg(rgb(if enabled { pal.ink_soft } else { pal.active }))
                                })
                                .child(
                                    label(
                                        if waiting { "连接中" } else { "连接" },
                                        13.,
                                        if enabled { pal.inverse } else { pal.muted },
                                    )
                                    .font_weight(FontWeight::MEDIUM),
                                )
                                .child(icon(
                                    if waiting { "loader-circle" } else { "arrow-right" },
                                    14.5,
                                    if enabled { pal.inverse } else { pal.muted },
                                )),
                            ),
                    )
                    // Inline Autocomplete Popover
                    .when(!suggestions.is_empty(), |el| {
                        let items = suggestions.into_iter().enumerate().map(|(i, p)| {
                            let peer_id = p.id.clone();
                            let title = p.display_title();
                            let sub = p.subtitle();
                            let online = p.online;
                            let dev = device_icon(&p.platform);
                            self.btn(
                                ("auto-peer", i),
                                "",
                                move |this, w, cx| {
                                    this.target.update(cx, |inp, cx| {
                                        inp.set_value(fmt_id(&peer_id), w, cx);
                                    });
                                    this.autocomplete_open = false;
                                    this.connect_with(peer_id.clone(), None, None, None, cx);
                                },
                                cx,
                            )
                            .w_full()
                            .h(px(44.))
                            .px(px(10.))
                            .gap(px(10.))
                            .justify_start()
                            .child(icon(dev, 15., pal.muted))
                            .child(
                                col()
                                    .flex_1()
                                    .min_w_0()
                                    .child(
                                        label(title, 13., pal.ink)
                                            .font_weight(FontWeight::MEDIUM)
                                            .truncate(),
                                    )
                                    .when(!sub.is_empty(), |el| {
                                        el.child(label(sub, 11.5, pal.muted).truncate())
                                    }),
                            )
                            .when(online, |el| {
                                el.child(div().size(px(6.)).rounded_full().bg(rgb(pal.good)))
                            })
                        });
                        el.child(
                            deferred(
                                col()
                                    .id("autocomplete-list")
                                    .occlude()
                                    .absolute()
                                    .top(px(92.))
                                    .left(px(0.))
                                    .right(px(0.))
                                    .p(px(5.))
                                    .rounded(px(11.))
                                    .bg(rgb(pal.surface))
                                    .shadow_lg()
                                    .border_1()
                                    .border_color(rgb(pal.border))
                                    .on_mouse_down_out(cx.listener(|this, _, _, cx| {
                                        this.autocomplete_open = false;
                                        cx.notify();
                                    }))
                                    .children(items),
                            )
                            .with_priority(1),
                        )
                    }),
            )
    }

    // -----------------------------------------------------------------------
    // Device Row (54px crisp density + icon online dot + quick modes inline)
    // -----------------------------------------------------------------------
    fn peer_row(&self, n: usize, p: &Peer, cx: &Context<Self>) -> Div {
        let pal = self.p();
        let editing = self.edit.as_ref() == Some(&p.id);
        let id = p.id.clone();
        let fav_id = id.clone();
        let edit_id = id.clone();
        let del_id = id.clone();
        let copy_id = id.clone();
        let fav = p.favorite;
        let title = p.display_title();
        let sub = p.subtitle();
        let dev = device_icon(&p.platform);
        let alias_val = p.effective_alias().to_string();
        let hint = if title == fmt_id(&id) {
            id.clone()
        } else {
            format!("{}  ({})", title, fmt_id(&id))
        };
        let is_directory = matches!(self.page, Page::Book | Page::Group);

        let connect_id = id.clone();
        let quick_modes: Vec<_> = self
            .state
            .modes
            .iter()
            .enumerate()
            .map(|(mi, m)| {
                let (glyph, m_title) = mode_info(m);
                let mode_str = m.clone();
                let pid = id.clone();
                self.secondary_btn(
                    ("quick-mode", n * 16 + mi),
                    format!("以{m_title}方式连接"),
                    move |this, _, cx| {
                        this.connect_with(pid.clone(), Some(&mode_str), Some(false), None, cx);
                    },
                    cx,
                )
                .h(px(26.))
                .px(px(8.))
                .gap(px(5.))
                .text_size(px(12.))
                .child(icon(glyph, 13., pal.muted))
                .child(m_title)
            })
            .collect();

        col()
            .flex_none()
            .w_full()
            .when(editing, |el| {
                el.bg(rgb(pal.hover))
                    .rounded(px(10.))
                    .border_1()
                    .border_color(rgb(pal.hairline))
                    .my(px(2.))
            })
            .child(
                self.btn(
                    ("peer", n),
                    hint,
                    move |this, _, cx| this.connect_with(connect_id.clone(), None, None, None, cx),
                    cx,
                )
                .w_full()
                .h(px(54.))
                .justify_start()
                .rounded(px(9.))
                .px(px(10.))
                .gap(px(11.))
                .hover(move |s| s.bg(rgb(pal.hover)))
                // Device badge with integrated online indicator dot (no floating text!)
                .child(
                    div()
                        .relative()
                        .flex_none()
                        .size(px(32.))
                        .rounded(px(8.))
                        .bg(rgb(pal.well))
                        .flex()
                        .items_center()
                        .justify_center()
                        .child(icon(dev, 16., pal.ink_soft))
                        .when(p.online, |el| {
                            el.child(
                                div()
                                    .absolute()
                                    .bottom(px(-1.))
                                    .right(px(-1.))
                                    .size(px(9.))
                                    .rounded_full()
                                    .bg(rgb(pal.good))
                                    .border_2()
                                    .border_color(rgb(if editing { pal.hover } else { pal.canvas })),
                            )
                        }),
                )
                // Title + ID / Hostname / OS
                .child(
                    col()
                        .min_w_0()
                        .flex_1()
                        .pr(px(6.))
                        .gap(px(1.))
                        .child(
                            label(title, 13.5, pal.ink)
                                .font_weight(FontWeight::MEDIUM)
                                .truncate(),
                        )
                        .when(!sub.is_empty(), |el| {
                            el.child(label(sub, 12., pal.muted).truncate())
                        }),
                )
                // Action Buttons (stop propagation handled in self.btn)
                .when(!is_directory, |el| {
                    el.child(
                        self.btn(
                            ("fav", n),
                            if fav { "取消收藏" } else { "加入收藏" },
                            move |this, _, cx| {
                                this.command(json!({"op":"favorite","id":fav_id,"add":!fav}), cx)
                            },
                            cx,
                        )
                        .size(px(28.))
                        .child(if fav {
                            icon("burger/star-filled", 14.5, pal.ink)
                        } else {
                            icon("star", 15., pal.muted)
                        }),
                    )
                })
                .child(
                    self.btn(
                        ("edit", n),
                        if editing { "收起" } else { "更多操作" },
                        move |this, w, cx| {
                            this.confirm_delete = false;
                            if editing {
                                this.edit = None;
                            } else {
                                this.edit = Some(edit_id.clone());
                                this.alias.update(cx, |s, cx| {
                                    s.set_value(alias_val.clone(), w, cx);
                                    if !is_directory {
                                        s.focus(w, cx);
                                    }
                                });
                            }
                        },
                        cx,
                    )
                    .size(px(28.))
                    .child(icon(
                        if editing { "close" } else { "ellipsis" },
                        15.5,
                        pal.muted,
                    )),
                ),
            )
            // Expanded Inline Drawer: Quick Connect Modes + Rename + Two-Step Delete
            .when(editing, |el| {
                el.child(
                    col()
                        .mx(px(10.))
                        .mb(px(10.))
                        .pt(px(8.))
                        .border_t_1()
                        .border_color(rgb(pal.hairline))
                        .gap(px(8.))
                        // Row 1: Quick Mode Launchers & Copy ID
                        .child(
                            div()
                                .flex()
                                .flex_row()
                                .flex_wrap()
                                .items_center()
                                .gap(px(6.))
                                .children(quick_modes)
                                .child(
                                    self.secondary_btn(
                                        ("quick-approve", n),
                                        "请求对方手动批准后连接",
                                        {
                                            let pid = copy_id.clone();
                                            move |this, _, cx| {
                                                this.connect_with(
                                                    pid.clone(),
                                                    Some("desktop"),
                                                    Some(true),
                                                    None,
                                                    cx,
                                                );
                                            }
                                        },
                                        cx,
                                    )
                                    .h(px(26.))
                                    .px(px(8.))
                                    .gap(px(5.))
                                    .text_size(px(12.))
                                    .child(icon("bell", 12.5, pal.muted))
                                    .child("请求批准"),
                                )
                                .child(
                                    self.secondary_btn(
                                        ("quick-copy", n),
                                        "复制设备 ID",
                                        move |this, _, cx| {
                                            this.command(
                                                json!({"op":"copyText","text":copy_id,"label":"已复制设备 ID"}),
                                                cx,
                                            );
                                        },
                                        cx,
                                    )
                                    .h(px(26.))
                                    .px(px(8.))
                                    .gap(px(5.))
                                    .text_size(px(12.))
                                    .child(icon("copy", 12.5, pal.muted))
                                    .child("复制 ID"),
                                ),
                        )
                        // Row 2: Inline Alias & Far-Left Two-Step Delete (local devices)
                        .when(!is_directory, |el| {
                            el.child(
                                row()
                                    .gap(px(8.))
                                    .when(p.recent, |el| {
                                        el.child(
                                            self.btn(
                                                ("remove", n),
                                                "删除此设备的连接记录与保存配置",
                                                move |this, _, cx| {
                                                    if this.confirm_delete {
                                                        this.command(
                                                            json!({"op":"remove","id":del_id}),
                                                            cx,
                                                        );
                                                    } else {
                                                        this.confirm_delete = true;
                                                    }
                                                },
                                                cx,
                                            )
                                            .px(px(10.))
                                            .h(px(30.))
                                            .text_size(px(12.5))
                                            .text_color(rgb(if self.confirm_delete {
                                                0xffffff
                                            } else {
                                                pal.danger
                                            }))
                                            .bg(rgb(if self.confirm_delete {
                                                pal.danger_solid
                                            } else {
                                                pal.danger_bg
                                            }))
                                            .hover(move |e| {
                                                e.bg(rgb(if self.confirm_delete {
                                                    0x991b1b
                                                } else {
                                                    pal.danger_bg
                                                }))
                                            })
                                            .child(if self.confirm_delete {
                                                "确认删除"
                                            } else {
                                                "删除"
                                            }),
                                        )
                                    })
                                    .when(self.confirm_delete, |el| {
                                        el.child(fill()).child(
                                            self.secondary_btn(
                                                ("cancel-del", n),
                                                "",
                                                |this, _, _| this.confirm_delete = false,
                                                cx,
                                            )
                                            .h(px(30.))
                                            .child("取消"),
                                        )
                                    })
                                    .when(!self.confirm_delete, |el| {
                                        el.child(fill().child(Input::new(&self.alias).cleanable(true)))
                                            .child(
                                                self.primary_btn(
                                                    ("save-alias", n),
                                                    "保存备注名",
                                                    |this, _, cx| this.save_alias(cx),
                                                    cx,
                                                )
                                                .h(px(30.))
                                                .child("保存"),
                                            )
                                    }),
                            )
                        }),
                )
            })
    }

    // -----------------------------------------------------------------------
    // Device List Container
    // -----------------------------------------------------------------------
    fn devices(&self, cx: &Context<Self>) -> Div {
        let pal = self.p();
        let query = self.filter.read(cx).value().trim().to_lowercase();
        let list = self
            .state
            .peers
            .iter()
            .filter(|p| {
                let show = match self.page {
                    Page::Favorites => p.favorite,
                    Page::Lan => p.lan,
                    Page::Book => p.book,
                    Page::Group => p.group,
                    _ => p.recent,
                };
                show && (query.is_empty()
                    || p.alias.to_lowercase().contains(&query)
                    || p.hostname.to_lowercase().contains(&query)
                    || p.name.to_lowercase().contains(&query)
                    || p.id.to_lowercase().contains(&clean_id(&query))
                    || p.platform.to_lowercase().contains(&query))
            })
            .collect::<Vec<_>>();

        let (heading, empty) = match self.page {
            Page::Favorites => ("收藏", "还没有收藏的设备"),
            Page::Lan => ("局域网", "暂未发现局域网设备"),
            Page::Book => ("通讯录", "当前通讯录暂无设备"),
            Page::Group => ("可访问设备", "暂无可访问设备"),
            _ => ("最近连接", "暂无连接记录"),
        };
        let home = self.page == Page::Connect;
        let fetching = match self.page {
            Page::Book => self.state.book_busy || self.is_pending("loadBook"),
            Page::Group => self.state.group_busy || self.is_pending("loadGroup"),
            _ => !self.state.loaded,
        };
        let loaded = !fetching || !list.is_empty();
        let sync_err = (self.page == Page::Book && self.state.has_book_error())
            || (self.page == Page::Group && self.state.has_group_error());

        col()
            .min_h_0()
            .flex_1()
            .gap(px(6.))
            .child(
                row()
                    .flex_none()
                    .h(px(36.))
                    .gap(px(8.))
                    .child(
                        label(
                            heading,
                            if home { 13.5 } else { 21. },
                            if home { pal.muted } else { pal.ink },
                        )
                        .font_weight(if home {
                            FontWeight::MEDIUM
                        } else {
                            FontWeight::SEMIBOLD
                        }),
                    )
                    // Address Book Selector (when multiple books exist or name is set)
                    .when(
                        self.page == Page::Book
                            && !self.search
                            && !self.state.book_name.is_empty(),
                        |el| {
                            let multi = self.state.books.len() > 1;
                            let book_label = self.state.book_name.clone();
                            let book_items = self.state.books.iter().enumerate().map(|(i, b)| {
                                let bid = b.id.clone();
                                let bname = b.name.clone();
                                let active = b.id == self.state.book_id;
                                self.btn(
                                    ("book-item", i),
                                    "",
                                    move |this, _, cx| {
                                        this.book_menu = false;
                                        this.command(json!({"op":"selectBook","name":bid}), cx);
                                    },
                                    cx,
                                )
                                .w_full()
                                .h(px(30.))
                                .px(px(8.))
                                .justify_start()
                                .gap(px(6.))
                                .text_size(px(12.5))
                                .child(label(bname, 12.5, pal.ink).flex_1().min_w_0().truncate())
                                .when(active, |el| el.child(icon("check", 13., pal.ink)))
                            });
                            el.child(
                                div()
                                    .relative()
                                    .child(
                                        self.btn(
                                            "book-picker",
                                            if multi { "切换通讯录" } else { "" },
                                            move |this, _, _| {
                                                if multi {
                                                    this.book_menu = !this.book_menu;
                                                }
                                            },
                                            cx,
                                        )
                                        .h(px(26.))
                                        .px(px(8.))
                                        .gap(px(4.))
                                        .bg(rgb(pal.well))
                                        .child(
                                            label(book_label, 12., pal.ink_soft)
                                                .max_w(px(150.))
                                                .truncate(),
                                        )
                                        .when(multi, |el| {
                                            el.child(icon("chevron-down", 12., pal.muted))
                                        }),
                                    )
                                    .when(self.book_menu && multi, |el| {
                                        el.child(
                                            deferred(
                                                col()
                                                    .id("book-dropdown")
                                                    .occlude()
                                                    .absolute()
                                                    .top(px(30.))
                                                    .left(px(0.))
                                                    .w(px(190.))
                                                    .p(px(4.))
                                                    .rounded(px(9.))
                                                    .bg(rgb(pal.surface))
                                                    .shadow_lg()
                                                    .border_1()
                                                    .border_color(rgb(pal.border))
                                                    .on_mouse_down_out(cx.listener(
                                                        |this, _, _, cx| {
                                                            this.book_menu = false;
                                                            cx.notify();
                                                        },
                                                    ))
                                                    .children(book_items),
                                            )
                                            .with_priority(2),
                                        )
                                    }),
                            )
                        },
                    )
                    .when(sync_err && !self.search, |el| {
                        el.child(
                            row()
                                .px(px(7.))
                                .h(px(20.))
                                .rounded(px(5.))
                                .bg(rgb(pal.danger_bg))
                                .child(label("同步失败", 11.5, pal.danger)),
                        )
                    })
                    .child(fill())
                    .when(self.search, |el| {
                        el.child(
                            div()
                                .w(px(190.))
                                .child(Input::new(&self.filter).cleanable(true)),
                        )
                    })
                    .child(
                        self.btn(
                            "search",
                            "搜索设备  Ctrl+F",
                            |this, w, cx| {
                                this.search = !this.search;
                                this.filter.update(cx, |s, cx| {
                                    if this.search {
                                        s.focus(w, cx);
                                    } else {
                                        s.set_value("", w, cx);
                                    }
                                });
                            },
                            cx,
                        )
                        .size(px(28.))
                        .child(icon(
                            if self.search { "close" } else { "search" },
                            15.,
                            pal.muted,
                        )),
                    )
                    .when(
                        matches!(self.page, Page::Lan | Page::Book | Page::Group),
                        |el| {
                            let op = match self.page {
                                Page::Book => "loadBook",
                                Page::Group => "loadGroup",
                                _ => "discover",
                            };
                            el.child(
                                self.btn(
                                    "refresh-list",
                                    "刷新列表",
                                    move |this, _, cx| this.command(json!({"op":op}), cx),
                                    cx,
                                )
                                .size(px(28.))
                                .child(icon("burger/refresh", 14.5, pal.muted)),
                            )
                        },
                    ),
            )
            // Scrollable Peer List with clean bottom padding (zero clipped rows!)
            .child(
                col()
                    .id(("devices", self.page as usize))
                    .mx(px(-10.))
                    .px(px(2.))
                    .pb(px(32.))
                    .min_h_0()
                    .flex_1()
                    .overflow_y_scroll()
                    .when(!loaded, |el| {
                        el.children((0..3).map(|_| {
                            row()
                                .flex_none()
                                .h(px(54.))
                                .px(px(10.))
                                .gap(px(11.))
                                .child(div().size(px(32.)).rounded(px(8.)).bg(rgb(pal.well)))
                                .child(
                                    col()
                                        .gap(px(7.))
                                        .child(
                                            div()
                                                .w(px(130.))
                                                .h(px(11.))
                                                .rounded(px(3.))
                                                .bg(rgb(pal.well)),
                                        )
                                        .child(
                                            div()
                                                .w(px(95.))
                                                .h(px(9.))
                                                .rounded(px(3.))
                                                .bg(rgb(pal.well)),
                                        ),
                                )
                        }))
                    })
                    .when(loaded && list.is_empty(), |el| {
                        el.child(
                            col()
                                .h(px(140.))
                                .flex_none()
                                .items_center()
                                .justify_center()
                                .gap(px(8.))
                                .child(icon(
                                    if self.search { "search" } else { "inbox" },
                                    22.,
                                    pal.muted,
                                ))
                                .child(label(
                                    if query.is_empty() {
                                        empty
                                    } else {
                                        "没有匹配的设备"
                                    },
                                    13.,
                                    pal.muted,
                                )),
                        )
                    })
                    .when(loaded, |el| {
                        el.children(
                            list.into_iter()
                                .enumerate()
                                .map(|(n, p)| self.peer_row(n, p, cx)),
                        )
                    }),
            )
    }

    // -----------------------------------------------------------------------
    // Settings Building Blocks (Proper Raised Thumb in Both Light & Dark!)
    // -----------------------------------------------------------------------
    fn section_heading(&self, title: &'static str) -> Div {
        let pal = self.p();
        label(title, 12., pal.muted)
            .font_weight(FontWeight::MEDIUM)
            .mt(px(16.))
            .mb(px(4.))
    }

    fn segmented_row(
        &self,
        title: &'static str,
        key: &'static str,
        current: &str,
        values: &[(&'static str, &'static str)],
        op: &'static str,
        disabled: bool,
        cx: &Context<Self>,
    ) -> Div {
        let pal = self.p();
        let locked = disabled || self.state.is_fixed(key);
        row()
            .min_h(px(52.))
            .py(px(8.))
            .flex_none()
            .border_b_1()
            .border_color(rgb(pal.hairline))
            .gap(px(12.))
            .child(label(title, 13.5, pal.ink))
            .child(fill())
            .when(self.state.is_fixed(key), |el| {
                el.child(label("已锁定", 11.5, pal.muted))
            })
            .child(
                row()
                    .rounded(px(8.))
                    .bg(rgb(pal.well))
                    .border_1()
                    .border_color(rgb(pal.hairline))
                    .p(px(2.))
                    .gap(px(2.))
                    .children(values.iter().enumerate().map(|(i, &(value, text))| {
                        let selected = current == value;
                        self.btn(
                            (key, i),
                            "",
                            move |this, _, cx| {
                                if !selected && !locked {
                                    this.command(
                                        json!({"op":op,"key":key,"value":value}),
                                        cx,
                                    );
                                }
                            },
                            cx,
                        )
                        .h(px(26.))
                        .min_w(px(44.))
                        .px(px(10.))
                        .rounded(px(6.))
                        .text_size(px(12.5))
                        .text_color(rgb(if selected { pal.ink } else { pal.muted }))
                        .when(selected, |el| {
                            el.bg(rgb(pal.surface))
                                .font_weight(FontWeight::MEDIUM)
                                .border_1()
                                .border_color(rgb(pal.border))
                                .when(!self.effective_dark(), |e| e.shadow_xs())
                        })
                        .when(locked, |el| el.cursor_default())
                        .child(text)
                    })),
            )
    }

    fn switch_row(
        &self,
        id: impl Into<ElementId>,
        title: impl Into<SharedString>,
        enabled: bool,
        disabled: bool,
        policy_fixed: bool,
        action: impl Fn(&mut Self, &mut Window, &mut Context<Self>) + 'static,
        cx: &Context<Self>,
    ) -> Stateful<Div> {
        let pal = self.p();
        let title = title.into();
        let locked = disabled || policy_fixed;
        self.btn(
            id,
            "",
            move |this, w, cx| {
                if !locked {
                    action(this, w, cx);
                }
            },
            cx,
        )
        .w_full()
        .h(px(42.))
        .px(px(6.))
        .gap(px(12.))
        .justify_start()
        .border_b_1()
        .border_color(rgb(pal.hairline))
        .rounded(px(6.))
        .when(locked, |el| el.cursor_default())
        .child(
            label(title, 13.5, if locked { pal.muted } else { pal.ink })
                .flex_1()
                .min_w_0()
                .truncate(),
        )
        .when(policy_fixed, |el| el.child(label("已锁定", 11.5, pal.muted)))
        .child(self.toggle_switch(enabled, locked))
    }

    fn security_lock_banner(&self, cx: &Context<Self>) -> Div {
        let pal = self.p();
        let unlocking = self.is_pending("unlockSecurity");
        row()
            .flex_none()
            .mt(px(4.))
            .mb(px(12.))
            .p(px(10.))
            .rounded(px(10.))
            .bg(rgb(pal.well))
            .border_1()
            .border_color(rgb(pal.border))
            .gap(px(10.))
            .child(icon("burger/lock", 15., pal.muted))
            .child(
                label("修改安全与网络设置需要先解锁权限", 13., pal.ink)
                    .flex_1()
                    .min_w_0()
                    .truncate(),
            )
            .when(self.state.security_pin, |el| {
                el.child(div().w(px(140.)).child(Input::new(&self.pin_input)))
            })
            .child(
                self.primary_btn(
                    "unlock-sec",
                    "验证管理员或 PIN 权限",
                    |this, _, cx| this.submit_unlock(cx),
                    cx,
                )
                .h(px(28.))
                .child(if unlocking { "验证中" } else { "解锁" }),
            )
    }

    // -----------------------------------------------------------------------
    // Full Native Settings Workspace (6 Sub-Tabs)
    // -----------------------------------------------------------------------
    fn settings(&self, cx: &Context<Self>) -> Div {
        let pal = self.p();
        let s = &self.state;
        let tabs: Vec<(SettingsTab, &'static str)> = vec![
            (SettingsTab::General, "常规"),
            if !s.incoming {
                (SettingsTab::Display, "显示与串流")
            } else {
                (SettingsTab::Display, "")
            },
            if !s.outgoing {
                (SettingsTab::Security, "安全")
            } else {
                (SettingsTab::Security, "")
            },
            (SettingsTab::Network, "网络"),
            if !s.account_disabled {
                (SettingsTab::Account, "账户")
            } else {
                (SettingsTab::Account, "")
            },
            (SettingsTab::About, "关于"),
        ]
        .into_iter()
        .filter(|(_, t)| !t.is_empty())
        .collect();

        let active_tab = if tabs.iter().any(|(t, _)| *t == self.settings_tab) {
            self.settings_tab
        } else {
            SettingsTab::General
        };

        col()
            .flex_1()
            .min_h_0()
            .child(
                label("设置", 21., pal.ink)
                    .font_weight(FontWeight::SEMIBOLD)
                    .mb(px(12.)),
            )
            // Compact Sub-Tab Strip
            .child(
                row()
                    .flex_none()
                    .gap(px(4.))
                    .pb(px(10.))
                    .border_b_1()
                    .border_color(rgb(pal.hairline))
                    .children(tabs.into_iter().map(|(tab, title)| {
                        let sel = tab == active_tab;
                        self.btn(
                            ("stab", tab as usize),
                            "",
                            move |this, w, cx| {
                                this.settings_tab = tab;
                                this.confirm_logout = false;
                                if tab == SettingsTab::Network {
                                    this.sync_network_inputs(w, cx);
                                } else if tab == SettingsTab::Security {
                                    this.sync_port_input(w, cx);
                                }
                            },
                            cx,
                        )
                        .h(px(30.))
                        .px(px(11.))
                        .rounded(px(7.))
                        .text_size(px(13.))
                        .text_color(rgb(if sel { pal.ink } else { pal.muted }))
                        .when(sel, |el| {
                            el.bg(rgb(pal.active)).font_weight(FontWeight::MEDIUM)
                        })
                        .child(title)
                    })),
            )
            // Scrollable Settings Body with clean bottom breathing room
            .child(
                col()
                    .id(("settings-body", active_tab as usize))
                    .flex_1()
                    .min_h_0()
                    .pt(px(6.))
                    .pb(px(36.))
                    .overflow_y_scroll()
                    .child(match active_tab {
                        SettingsTab::General => self.settings_general(cx),
                        SettingsTab::Display => self.settings_display(cx),
                        SettingsTab::Security => self.settings_security(cx),
                        SettingsTab::Network => self.settings_network(cx),
                        SettingsTab::Account => self.settings_account(cx),
                        SettingsTab::About => self.settings_about(cx),
                    }),
            )
    }

    fn settings_general(&self, cx: &Context<Self>) -> Div {
        let pal = self.p();
        let s = &self.state;
        let stopped = s.status == "stopped";
        col()
            .child(self.segmented_row(
                "外观",
                "theme",
                &s.theme,
                &[("system", "跟随系统"), ("light", "浅色"), ("dark", "深色")],
                "setting",
                false,
                cx,
            ))
            // Background Service Toggle
            .when(!s.outgoing && !s.is_fixed("stop-service"), |el| {
                el.child(
                    row()
                        .h(px(52.))
                        .flex_none()
                        .border_b_1()
                        .border_color(rgb(pal.hairline))
                        .gap(px(10.))
                        .child(label("后台服务", 13.5, pal.ink))
                        .when(stopped, |el| {
                            el.child(
                                row()
                                    .px(px(6.))
                                    .h(px(20.))
                                    .rounded(px(5.))
                                    .bg(rgb(pal.danger_bg))
                                    .child(label("已暂停", 11.5, pal.danger)),
                            )
                        })
                        .child(fill())
                        .child(
                            self.secondary_btn(
                                "svc-toggle",
                                "",
                                move |this, _, cx| {
                                    this.command(
                                        json!({"op":"serviceToggle","start":stopped}),
                                        cx,
                                    )
                                },
                                cx,
                            )
                            .h(px(28.))
                            .child(if stopped { "启动服务" } else { "停止服务" }),
                        ),
                )
            })
            // Keyboard Shortcuts Section (Ctrl+Alt+F!)
            .when(!s.incoming, |el| {
                let sc_label = if s.fullscreen_shortcut.is_empty() {
                    "Ctrl + Alt + F".to_string()
                } else {
                    s.fullscreen_shortcut.clone()
                };
                el.child(self.section_heading("会话快捷键"))
                    .child(self.switch_row(
                        "sc-enable",
                        "在远控会话中启用键盘快捷键",
                        s.shortcuts_enabled,
                        false,
                        false,
                        |this, _, cx| {
                            let next = !this.state.shortcuts_enabled;
                            this.command(
                                json!({"op":"shortcutOption","kind":"enabled","value":next}),
                                cx,
                            );
                        },
                        cx,
                    ))
                    .when(s.shortcuts_enabled, |el| {
                        el.child(self.switch_row(
                            "sc-pass",
                            "按键透传至远端（临时暂停本地快捷键）",
                            s.shortcuts_passthrough,
                            false,
                            false,
                            |this, _, cx| {
                                let next = !this.state.shortcuts_passthrough;
                                this.command(
                                    json!({"op":"shortcutOption","kind":"passthrough","value":next}),
                                    cx,
                                );
                            },
                            cx,
                        ))
                        .child(
                            row()
                                .h(px(46.))
                                .px(px(6.))
                                .border_b_1()
                                .border_color(rgb(pal.hairline))
                                .gap(px(8.))
                                .child(label("切换全屏快捷键", 13.5, pal.ink))
                                .child(fill())
                                .child(
                                    row()
                                        .h(px(24.))
                                        .px(px(8.))
                                        .rounded(px(6.))
                                        .bg(rgb(pal.well))
                                        .border_1()
                                        .border_color(rgb(pal.border))
                                        .child(mono(sc_label, 12., pal.ink)),
                                )
                                .child(
                                    self.secondary_btn(
                                        "sc-reset",
                                        "恢复默认快捷键 Ctrl + Alt + F",
                                        |this, _, cx| {
                                            this.command(
                                                json!({"op":"shortcutOption","kind":"reset"}),
                                                cx,
                                            )
                                        },
                                        cx,
                                    )
                                    .h(px(26.))
                                    .px(px(9.))
                                    .text_size(px(12.))
                                    .child("重置"),
                                )
                                .child(
                                    self.secondary_btn(
                                        "sc-edit",
                                        "打开快捷键录制器自定义任意组合键",
                                        |this, _, cx| {
                                            this.command(
                                                json!({"op":"shortcutOption","kind":"configure"}),
                                                cx,
                                            )
                                        },
                                        cx,
                                    )
                                    .h(px(26.))
                                    .px(px(9.))
                                    .text_size(px(12.))
                                    .gap(px(4.))
                                    .child("自定义")
                                    .child(icon("external-link", 11.5, pal.muted)),
                                ),
                        )
                    })
            })
            // General Engine / Network / Render Toggles
            .when(!s.general.is_empty(), |el| {
                el.child(self.section_heading("性能与行为")).children(
                    s.general.iter().enumerate().map(|(i, pref)| {
                        let key = pref.key.clone();
                        let enabled = pref.enabled;
                        let locked = pref.locked;
                        self.switch_row(
                            ("gen", i),
                            pref.label.clone(),
                            enabled,
                            false,
                            locked,
                            move |this, _, cx| {
                                this.command(
                                    json!({"op":"generalToggle","key":key,"enabled":!enabled}),
                                    cx,
                                );
                            },
                            cx,
                        )
                    }),
                )
            })
    }

    fn settings_display(&self, cx: &Context<Self>) -> Div {
        let pal = self.p();
        let s = &self.state;
        let codecs: Vec<&str> = if s.codecs.is_empty() {
            vec!["auto", "vp8", "vp9", "av1"]
        } else {
            s.codecs.iter().map(String::as_str).collect()
        };
        let codec_locked = s.is_fixed("codec-preference");

        col()
            .child(self.segmented_row(
                "默认帧率 (Hz)",
                "custom-fps",
                &s.fps,
                &[("30", "30"), ("60", "60"), ("120", "120"), ("144", "144")],
                "setting",
                false,
                cx,
            ))
            .child(self.segmented_row(
                "默认画质",
                "image_quality",
                &s.quality,
                &[
                    ("low", "流畅"),
                    ("balanced", "均衡"),
                    ("best", "高清"),
                    ("custom", "自定义"),
                ],
                "setting",
                false,
                cx,
            ))
            .when(s.quality == "custom", |el| {
                let locked = s.is_fixed("custom_image_quality");
                el.child(
                    row()
                        .flex_none()
                        .h(px(48.))
                        .px(px(6.))
                        .border_b_1()
                        .border_color(rgb(pal.hairline))
                        .gap(px(8.))
                        .child(label("自定义码率比例", 13., pal.ink_soft))
                        .child(fill())
                        .when(!locked, |el| {
                            el.child(
                                self.secondary_btn(
                                    "rate-less",
                                    "降低码率",
                                    |this, _, cx| {
                                        let v = this.state.bitrate;
                                        let next =
                                            (v - if v > 100 { 10 } else { 5 }).clamp(10, 2000);
                                        this.command(
                                            json!({"op":"bitrate","value":next.to_string()}),
                                            cx,
                                        );
                                    },
                                    cx,
                                )
                                .size(px(28.))
                                .px(px(0.))
                                .child(icon("minus", 13., pal.ink)),
                            )
                        })
                        .child(
                            row()
                                .w(px(58.))
                                .justify_center()
                                .child(mono(format!("{}%", s.bitrate), 13.5, pal.ink)),
                        )
                        .when(!locked, |el| {
                            el.child(
                                self.secondary_btn(
                                    "rate-more",
                                    "提高码率",
                                    |this, _, cx| {
                                        let v = this.state.bitrate;
                                        let next =
                                            (v + if v >= 100 { 10 } else { 5 }).clamp(10, 2000);
                                        this.command(
                                            json!({"op":"bitrate","value":next.to_string()}),
                                            cx,
                                        );
                                    },
                                    cx,
                                )
                                .size(px(28.))
                                .px(px(0.))
                                .child(icon("plus", 13., pal.ink)),
                            )
                        }),
                )
            })
            // Codec Selector (supports Auto/VP8/VP9/AV1/H.264/H.265)
            .child(
                row()
                    .min_h(px(52.))
                    .py(px(8.))
                    .flex_none()
                    .border_b_1()
                    .border_color(rgb(pal.hairline))
                    .gap(px(12.))
                    .child(label("默认编解码器", 13.5, pal.ink))
                    .child(fill())
                    .child(
                        row()
                            .rounded(px(8.))
                            .bg(rgb(pal.well))
                            .border_1()
                            .border_color(rgb(pal.hairline))
                            .p(px(2.))
                            .gap(px(2.))
                            .children(codecs.into_iter().enumerate().map(|(i, val)| {
                                let selected = s.codec == val;
                                let owned = val.to_string();
                                self.btn(
                                    ("codec", i),
                                    "",
                                    move |this, _, cx| {
                                        if !selected && !codec_locked {
                                            this.command(
                                                json!({"op":"setting","key":"codec-preference","value":owned}),
                                                cx,
                                            );
                                        }
                                    },
                                    cx,
                                )
                                .h(px(26.))
                                .px(px(9.))
                                .rounded(px(6.))
                                .text_size(px(12.))
                                .text_color(rgb(if selected { pal.ink } else { pal.muted }))
                                .when(selected, |el| {
                                    el.bg(rgb(pal.surface))
                                        .font_weight(FontWeight::MEDIUM)
                                        .border_1()
                                        .border_color(rgb(pal.border))
                                })
                                .child(codec_label(val))
                            })),
                    ),
            )
            .child(self.segmented_row(
                "画面缩放",
                "view_style",
                &s.view,
                &[("original", "原始大小"), ("adaptive", "自适应")],
                "setting",
                false,
                cx,
            ))
            .child(self.segmented_row(
                "滚动方式",
                "scroll_style",
                &s.scroll,
                &[
                    ("scrollauto", "自动"),
                    ("scrollbar", "滚动条"),
                    ("scrolledge", "边缘"),
                ],
                "setting",
                false,
                cx,
            ))
            .child(self.segmented_row(
                "键盘模式",
                "keyboard_mode",
                &s.keyboard,
                &[("map", "映射"), ("translate", "翻译"), ("legacy", "兼容")],
                "setting",
                false,
                cx,
            ))
            // Collapsible Session Defaults
            .when(!s.defaults.is_empty(), |el| {
                el.child(
                    self.btn(
                        "defaults-expand",
                        "",
                        |this, _, _| this.defaults_open = !this.defaults_open,
                        cx,
                    )
                    .w_full()
                    .h(px(46.))
                    .px(px(6.))
                    .justify_start()
                    .border_b_1()
                    .border_color(rgb(pal.hairline))
                    .child(
                        label("会话默认选项", 13.5, pal.ink)
                            .font_weight(FontWeight::MEDIUM),
                    )
                    .child(fill())
                    .child(label(
                        format!("{} 项", s.defaults.len()),
                        12.,
                        pal.muted,
                    ))
                    .child(
                        icon(
                            if self.defaults_open {
                                "chevron-up"
                            } else {
                                "chevron-down"
                            },
                            15.,
                            pal.muted,
                        )
                        .into_any_element(),
                    ),
                )
                .when(self.defaults_open, |el| {
                    el.children(s.defaults.iter().enumerate().map(|(i, pref)| {
                        let key = pref.key.clone();
                        let enabled = pref.enabled;
                        let locked = pref.locked;
                        self.switch_row(
                            ("def", i),
                            pref.label.clone(),
                            enabled,
                            false,
                            locked,
                            move |this, _, cx| {
                                this.command(
                                    json!({"op":"toggle","key":key,"enabled":!enabled}),
                                    cx,
                                );
                            },
                            cx,
                        )
                    }))
                })
            })
    }

    fn settings_security(&self, cx: &Context<Self>) -> Div {
        let pal = self.p();
        let s = &self.state;
        let locked = s.security_locked;
        let access_cur = match s.access_mode.as_str() {
            "full" => "full",
            "view" => "view",
            _ => "",
        };
        let approve_cur = match s.approve_mode.as_str() {
            "password" => "password",
            "click" => "click",
            _ => "",
        };
        let verify_cur = match s.verification.as_str() {
            "use-temporary-password" => "use-temporary-password",
            "use-permanent-password" => "use-permanent-password",
            _ => "use-both-passwords",
        };
        let otp_cur = match s.otp_length.as_str() {
            "8" => "8",
            "10" => "10",
            _ => "6",
        };

        col()
            .when(locked, |el| el.child(self.security_lock_banner(cx)))
            .child(self.segmented_row(
                "访问权限模式",
                "access-mode",
                access_cur,
                &[("full", "完全访问"), ("view", "仅观看"), ("", "自定义")],
                "securityOption",
                locked,
                cx,
            ))
            .when(!s.permissions.is_empty() && access_cur.is_empty(), |el| {
                el.child(
                    self.btn(
                        "perms-toggle",
                        "",
                        |this, _, _| this.perms_open = !this.perms_open,
                        cx,
                    )
                    .w_full()
                    .h(px(42.))
                    .px(px(6.))
                    .justify_start()
                    .border_b_1()
                    .border_color(rgb(pal.hairline))
                    .child(label("细分权限项", 13., pal.ink_soft))
                    .child(fill())
                    .child(icon(
                        if self.perms_open {
                            "chevron-up"
                        } else {
                            "chevron-down"
                        },
                        15.,
                        pal.muted,
                    )),
                )
                .when(self.perms_open, |el| {
                    el.children(s.permissions.iter().enumerate().map(|(i, p)| {
                        let key = p.key.clone();
                        let enabled = p.enabled;
                        let policy_fixed = p.locked;
                        self.switch_row(
                            ("perm", i),
                            p.label.clone(),
                            enabled,
                            locked,
                            policy_fixed,
                            move |this, _, cx| {
                                this.command(
                                    json!({"op":"securityOption","key":key,"value":if !enabled {"Y"} else {"N"}}),
                                    cx,
                                );
                            },
                            cx,
                        )
                    }))
                })
            })
            .child(self.section_heading("密码与批准"))
            .child(self.segmented_row(
                "连接批准方式",
                "approve-mode",
                approve_cur,
                &[("password", "密码"), ("click", "点击批准"), ("", "两者")],
                "securityOption",
                locked,
                cx,
            ))
            .when(approve_cur != "click", |el| {
                el.child(self.segmented_row(
                    "密码验证策略",
                    "verification-method",
                    verify_cur,
                    &[
                        ("use-temporary-password", "一次性"),
                        ("use-permanent-password", "固定"),
                        ("use-both-passwords", "两者"),
                    ],
                    "securityOption",
                    locked,
                    cx,
                ))
                .when(verify_cur != "use-permanent-password", |el| {
                    el.child(self.segmented_row(
                        "一次性密码长度",
                        "temporary-password-length",
                        otp_cur,
                        &[("6", "6 位"), ("8", "8 位"), ("10", "10 位")],
                        "securityOption",
                        locked,
                        cx,
                    ))
                    .child(self.switch_row(
                        "otp-numeric",
                        "仅使用数字一次性密码",
                        s.otp_numeric,
                        locked,
                        s.is_fixed("allow-numeric-one-time-password"),
                        |this, _, cx| {
                            let next = !this.state.otp_numeric;
                            this.command(
                                json!({"op":"securityOption","key":"allow-numeric-one-time-password","value":if next {"Y"} else {"N"}}),
                                cx,
                            );
                        },
                        cx,
                    ))
                })
                // Inline Set Permanent Password Row
                .child(
                    col()
                        .border_b_1()
                        .border_color(rgb(pal.hairline))
                        .child(
                            row()
                                .h(px(48.))
                                .px(px(6.))
                                .gap(px(8.))
                                .child(label("固定密码", 13.5, pal.ink))
                                .when(s.permanent_password_set, |el| {
                                    el.child(label("已设置", 12., pal.muted))
                                })
                                .child(fill())
                                .child(
                                    self.secondary_btn(
                                        "toggle-perm-pw",
                                        "",
                                        move |this, w, cx| {
                                            if locked {
                                                this.notice("请先解锁安全设置", true, cx);
                                                return;
                                            }
                                            this.perm_pw_open = !this.perm_pw_open;
                                            if this.perm_pw_open {
                                                this.perm_pw1.update(cx, |i, cx| i.focus(w, cx));
                                            }
                                        },
                                        cx,
                                    )
                                    .h(px(28.))
                                    .child(if self.perm_pw_open {
                                        "收起"
                                    } else if s.permanent_password_set {
                                        "修改固定密码"
                                    } else {
                                        "设置固定密码"
                                    }),
                                ),
                        )
                        .when(self.perm_pw_open && !locked, |el| {
                            el.child(
                                col()
                                    .mx(px(4.))
                                    .mb(px(12.))
                                    .p(px(12.))
                                    .rounded(px(10.))
                                    .bg(rgb(pal.well))
                                    .border_1()
                                    .border_color(rgb(pal.hairline))
                                    .gap(px(8.))
                                    .child(Input::new(&self.perm_pw1).mask_toggle())
                                    .child(Input::new(&self.perm_pw2).mask_toggle())
                                    .child(
                                        row()
                                            .gap(px(8.))
                                            .when(s.permanent_password_set, |el| {
                                                el.child(
                                                    self.btn(
                                                        "clear-perm-pw",
                                                        "清除已设置的固定密码",
                                                        |this, _, cx| {
                                                            this.submit_permanent_password(
                                                                true, cx,
                                                            )
                                                        },
                                                        cx,
                                                    )
                                                    .px(px(10.))
                                                    .h(px(28.))
                                                    .text_size(px(12.5))
                                                    .text_color(rgb(pal.danger))
                                                    .bg(rgb(pal.danger_bg))
                                                    .child("清除固定密码"),
                                                )
                                            })
                                            .child(fill())
                                            .child(
                                                self.primary_btn(
                                                    "save-perm-pw",
                                                    "",
                                                    |this, _, cx| {
                                                        this.submit_permanent_password(false, cx)
                                                    },
                                                    cx,
                                                )
                                                .h(px(28.))
                                                .child("保存密码"),
                                            ),
                                    ),
                            )
                        }),
                )
            })
            .child(self.section_heading("连接防护"))
            .child(self.switch_row(
                "deny-lan",
                "禁止局域网发现本机",
                s.deny_lan,
                locked,
                s.is_fixed("enable-lan-discovery"),
                |this, _, cx| {
                    let next = !this.state.deny_lan;
                    this.command(
                        json!({"op":"securityOption","key":"enable-lan-discovery","value":if next {"Y"} else {"N"}}),
                        cx,
                    );
                },
                cx,
            ))
            .child(self.switch_row(
                "direct-ip",
                "允许直接 IP 访问",
                s.direct_ip,
                locked,
                s.is_fixed("direct-server"),
                |this, _, cx| {
                    let next = !this.state.direct_ip;
                    this.command(
                        json!({"op":"securityOption","key":"direct-server","value":if next {"Y"} else {"N"}}),
                        cx,
                    );
                },
                cx,
            ))
            .when(s.direct_ip, |el| {
                el.child(
                    row()
                        .h(px(46.))
                        .px(px(6.))
                        .border_b_1()
                        .border_color(rgb(pal.hairline))
                        .gap(px(8.))
                        .child(label("直连监听端口", 13., pal.ink_soft))
                        .child(fill())
                        .child(div().w(px(90.)).child(Input::new(&self.direct_port)))
                        .child(
                            self.secondary_btn(
                                "save-port",
                                "",
                                move |this, _, cx| {
                                    if !locked {
                                        let v = this.direct_port.read(cx).value().trim().to_string();
                                        this.command(
                                            json!({"op":"securityOption","key":"direct-access-port","value":v}),
                                            cx,
                                        );
                                    }
                                },
                                cx,
                            )
                            .h(px(28.))
                            .child("应用"),
                        ),
                )
            })
            .child(self.switch_row(
                "keep-awake-in",
                "被控期间保持屏幕常亮",
                s.keep_awake_in,
                locked,
                s.is_fixed("keep-awake-during-incoming-sessions"),
                |this, _, cx| {
                    let next = !this.state.keep_awake_in;
                    this.command(
                        json!({"op":"securityOption","key":"keep-awake-during-incoming-sessions","value":if next {"Y"} else {"N"}}),
                        cx,
                    );
                },
                cx,
            ))
    }

    fn settings_network(&self, cx: &Context<Self>) -> Div {
        let pal = self.p();
        let s = &self.state;
        let locked = s.security_locked;
        let saving = self.is_pending("saveNetwork");

        let field_row = |lbl: &'static str, input: &Entity<InputState>| {
            row()
                .h(px(42.))
                .gap(px(12.))
                .child(label(lbl, 13., pal.ink_soft).w(px(96.)).flex_none())
                .child(fill().child(Input::new(input).cleanable(true)))
        };

        col()
            .when(locked, |el| el.child(self.security_lock_banner(cx)))
            .child(self.section_heading("ID / 中继服务器"))
            .child(
                col()
                    .p(px(12.))
                    .rounded(px(10.))
                    .bg(rgb(pal.well))
                    .border_1()
                    .border_color(rgb(pal.hairline))
                    .gap(px(6.))
                    .child(field_row("ID 服务器", &self.srv_id))
                    .child(field_row("中继服务器", &self.srv_relay))
                    .child(field_row("API 服务器", &self.srv_api))
                    .child(field_row("公钥 Key", &self.srv_key))
                    .child(
                        row()
                            .mt(px(6.))
                            .gap(px(8.))
                            .child(
                                self.secondary_btn(
                                    "net-reset",
                                    "清空自定义配置，使用内置服务器",
                                    move |this, w, cx| {
                                        if locked {
                                            this.notice("请先解锁网络设置", true, cx);
                                        } else {
                                            this.submit_network(true, w, cx);
                                        }
                                    },
                                    cx,
                                )
                                .h(px(28.))
                                .child("恢复默认"),
                            )
                            .child(fill())
                            .child(
                                self.primary_btn(
                                    "net-save",
                                    "",
                                    move |this, w, cx| {
                                        if locked {
                                            this.notice("请先解锁网络设置", true, cx);
                                        } else {
                                            this.submit_network(false, w, cx);
                                        }
                                    },
                                    cx,
                                )
                                .h(px(28.))
                                .child(if saving { "保存中" } else { "保存配置" }),
                            ),
                    ),
            )
            .child(self.section_heading("传输协议"))
            .child(self.switch_row(
                "net-ws",
                "使用 WebSocket 传输",
                s.use_websocket,
                locked,
                s.is_fixed("allow-websocket"),
                |this, _, cx| {
                    let next = !this.state.use_websocket;
                    this.command(
                        json!({"op":"networkToggle","key":"allow-websocket","enabled":next}),
                        cx,
                    );
                },
                cx,
            ))
            .when(!s.outgoing, |el| {
                el.child(self.switch_row(
                    "net-udp",
                    "禁用 UDP（仅使用 TCP）",
                    s.disable_udp,
                    locked,
                    s.is_fixed("disable-udp"),
                    |this, _, cx| {
                        let next = !this.state.disable_udp;
                        this.command(
                            json!({"op":"networkToggle","key":"disable-udp","enabled":next}),
                            cx,
                        );
                    },
                    cx,
                ))
            })
            .child(self.section_heading("代理服务器"))
            .child(
                col()
                    .p(px(12.))
                    .rounded(px(10.))
                    .bg(rgb(pal.well))
                    .border_1()
                    .border_color(rgb(pal.hairline))
                    .gap(px(6.))
                    .child(field_row("代理地址", &self.proxy_host))
                    .child(field_row("用户名", &self.proxy_user))
                    .child(
                        row()
                            .h(px(42.))
                            .gap(px(12.))
                            .child(label("密码", 13., pal.ink_soft).w(px(96.)).flex_none())
                            .child(fill().child(Input::new(&self.proxy_pass).mask_toggle())),
                    )
                    .child(
                        row()
                            .mt(px(6.))
                            .child(fill())
                            .child(
                                self.primary_btn(
                                    "proxy-save",
                                    "",
                                    move |this, _, cx| {
                                        if locked {
                                            this.notice("请先解锁网络设置", true, cx);
                                        } else {
                                            this.submit_proxy(cx);
                                        }
                                    },
                                    cx,
                                )
                                .h(px(28.))
                                .child("保存代理"),
                            ),
                    ),
            )
    }

    fn settings_account(&self, cx: &Context<Self>) -> Div {
        let pal = self.p();
        let s = &self.state;
        if s.account {
            let display = if !s.user_display.is_empty() {
                s.user_display.clone()
            } else {
                s.user_name.clone()
            };
            col().mt(px(8.)).child(
                row()
                    .p(px(14.))
                    .rounded(px(11.))
                    .bg(rgb(pal.well))
                    .border_1()
                    .border_color(rgb(pal.hairline))
                    .gap(px(12.))
                    .child(
                        div()
                            .size(px(38.))
                            .rounded_full()
                            .bg(rgb(pal.active))
                            .flex()
                            .items_center()
                            .justify_center()
                            .child(icon("user", 18., pal.ink)),
                    )
                    .child(
                        col()
                            .flex_1()
                            .min_w_0()
                            .child(
                                label(display, 14.5, pal.ink)
                                    .font_weight(FontWeight::SEMIBOLD)
                                    .truncate(),
                            ),
                    )
                    .when(!self.confirm_logout, |el| {
                        el.child(self.secondary_btn(
                            "account-portal", "管理登录设备和通讯录",
                            |this, _, cx| this.command(json!({"op":"accountPortal"}), cx), cx,
                        ).h(px(28.)).child("账户中心"))
                    })
                    .when(self.confirm_logout, |el| {
                        el.child(
                            self.secondary_btn(
                                "cancel-logout",
                                "",
                                |this, _, _| this.confirm_logout = false,
                                cx,
                            )
                            .h(px(28.))
                            .child("取消"),
                        )
                    })
                    .child(
                        self.btn(
                            "logout-btn",
                            "",
                            |this, _, cx| {
                                if this.confirm_logout {
                                    this.command(json!({"op":"logout"}), cx);
                                } else {
                                    this.confirm_logout = true;
                                }
                            },
                            cx,
                        )
                        .h(px(28.))
                        .px(px(10.))
                        .gap(px(5.))
                        .text_size(px(12.5))
                        .text_color(rgb(if self.confirm_logout {
                            0xffffff
                        } else {
                            pal.danger
                        }))
                        .bg(rgb(if self.confirm_logout {
                            pal.danger_solid
                        } else {
                            pal.danger_bg
                        }))
                        .child(icon(
                            "burger/log-out",
                            13.,
                            if self.confirm_logout {
                                0xffffff
                            } else {
                                pal.danger
                            },
                        ))
                        .child(if self.confirm_logout {
                            "确认退出"
                        } else {
                            "退出登录"
                        }),
                    ),
            )
        } else {
            let logging_in = self.is_pending("login");
            let sending = self.is_pending("emailCode");
            let send_label = if sending { "发送中".to_owned() }
                else if self.mail_seconds > 0 { format!("{} 秒后重发", self.mail_seconds) }
                else { "获取验证码".to_owned() };
            col()
                .mt(px(8.))
                .max_w(px(420.))
                .p(px(14.))
                .rounded(px(11.))
                .bg(rgb(pal.well))
                .border_1()
                .border_color(rgb(pal.hairline))
                .gap(px(10.))
                .child(
                    label("登录 / 注册", 14., pal.ink)
                        .font_weight(FontWeight::SEMIBOLD),
                )
                .child(Input::new(&self.login_email).cleanable(true))
                .child(row().gap(px(8.))
                    .child(div().flex_1().min_w_0().child(Input::new(&self.login_code)))
                    .child(self.secondary_btn("email-code", "",
                        |this, _, cx| this.send_email_code(cx), cx)
                        .h(px(30.)).when(self.mail_seconds > 0 || sending || logging_in, |el| el.opacity(0.55))
                        .child(send_label)))
                .child(row().mt(px(2.)).gap(px(8.))
                    .child(label("首次验证邮箱后自动注册", 12., pal.muted))
                    .child(fill())
                    .child(self.primary_btn("submit-login", "",
                        |this, _, cx| this.submit_login(cx), cx)
                        .h(px(30.)).when(sending || logging_in, |el| el.opacity(0.55))
                        .child(if logging_in { "登录中" } else { "登录 / 注册" })))
        }
    }

    fn visible_update(&self) -> UpdatePhase {
        let phase = self.state.native_update();
        if !self.state.installed && !self.state.portable_update {
            return UpdatePhase::Idle;
        }
        if self.is_pending("update") && matches!(phase, UpdatePhase::Idle | UpdatePhase::Error) {
            return UpdatePhase::Verifying;
        }
        if self.is_pending("update_install") && phase == UpdatePhase::Ready {
            return UpdatePhase::Installing;
        }
        phase
    }

    fn native_update_panel(&self, phase: UpdatePhase, cx: &Context<Self>) -> Div {
        let pal = self.p();
        let failed = phase == UpdatePhase::Error;
        let pending_cancel = self.is_pending("update_cancel") || self.is_pending("update_close");
        let progress = self.state.download_progress();
        let (secondary, primary) = phase.actions();
        let detail = if pending_cancel {
            if self.is_pending("update_close") { "正在关闭".into() } else { "正在取消".into() }
        } else {
            self.state.update_status(phase)
        };
        let hint = detail.clone();
        let status_icon = match phase {
            UpdatePhase::Ready | UpdatePhase::Applied => icon("circle-check", 16., pal.good),
            UpdatePhase::Error => icon("triangle-alert", 16., pal.danger),
            UpdatePhase::Downloading if progress.is_some() => icon("burger/download", 16., pal.ink_soft),
            _ => gpui_component::spinner::Spinner::new().color(rgb(pal.ink_soft).into()).into_any_element(),
        };
        row()
            .flex_none()
            .mb(px(12.))
            .px(px(12.))
            .h(px(54.))
            .rounded(px(9.))
            .bg(rgb(if failed { pal.danger_bg } else { pal.well }))
            .border_1()
            .border_color(rgb(if failed { pal.danger } else { pal.border }))
            .gap(px(10.))
            .child(status_icon)
            .child(
                col()
                    .flex_1()
                    .min_w_0()
                    .gap(px(5.))
                    .child(
                        row()
                            .w_full()
                            .gap(px(8.))
                            .child(
                                label(detail, 13., if failed { pal.danger } else { pal.ink })
                                    .flex_1()
                                    .min_w_0()
                                    .truncate()
                                    .id("native-update-status")
                                    .tooltip(move |w, cx| Tooltip::new(hint.clone()).build(w, cx)),
                            )
                            .when_some(progress, |el, percent| {
                                el.child(mono(format!("{percent}%"), 13., pal.ink).flex_none())
                            }),
                    )
                    .when_some(progress, |el, percent| {
                        el.child(
                            gpui_component::progress::Progress::new()
                                .h(px(4.))
                                .bg(rgb(pal.ink))
                                .value(percent as f32),
                        )
                    }),
            )
            .when(!pending_cancel, |el| {
                el.when_some(secondary, |el, (caption, op)| {
                    el.child(
                        self.secondary_btn(
                            "native-update-secondary", "",
                            move |this, _, cx| this.command(json!({"op":op}), cx), cx,
                        ).h(px(28.)).child(caption),
                    )
                })
                .when_some(primary, |el, (caption, op)| {
                    el.child(
                        self.primary_btn(
                            "native-update-primary", "",
                            move |this, _, cx| this.command(json!({"op":op}), cx), cx,
                        ).h(px(28.)).child(caption),
                    )
                })
            })
    }

    fn settings_about(&self, cx: &Context<Self>) -> Div {
        let pal = self.p();
        let s = &self.state;
        let checking = self.is_pending("check");

        let meta_row = |title: &'static str, val: String, copy_id: Option<&'static str>| {
            let copy_val = val.clone();
            row()
                .h(px(42.))
                .px(px(6.))
                .border_b_1()
                .border_color(rgb(pal.hairline))
                .gap(px(10.))
                .child(label(title, 13., pal.muted).w(px(88.)).flex_none())
                .child(mono(val, 12.5, pal.ink).flex_1().min_w_0().truncate())
                .when_some(copy_id, |el, cid| {
                    el.when(!copy_val.is_empty() && copy_val != "—", |el| {
                        el.child(
                            self.btn(
                                cid,
                                "复制",
                                move |this, _, cx| {
                                    this.command(
                                        json!({"op":"copyText","text":copy_val,"label":"已复制"}),
                                        cx,
                                    )
                                },
                                cx,
                            )
                            .size(px(26.))
                            .child(icon("copy", 13.5, pal.muted)),
                        )
                    })
                })
        };

        col()
            .mt(px(8.))
            .child(
                row()
                    .p(px(14.))
                    .mb(px(8.))
                    .rounded(px(11.))
                    .bg(rgb(pal.well))
                    .border_1()
                    .border_color(rgb(pal.hairline))
                    .gap(px(12.))
                    .child(img(self.logo.clone()).size(px(36.)).rounded(px(8.)))
                    .child(
                        col()
                            .flex_1()
                            .min_w_0()
                            .child(
                                label("Burger Remote", 15., pal.ink)
                                    .font_weight(FontWeight::SEMIBOLD),
                            )
                            .child(label(
                                format!("版本 {}", if s.version.is_empty() { "—" } else { &s.version }),
                                12.5,
                                pal.muted,
                            )),
                    )
                    .when(self.visible_update() == UpdatePhase::Idle && !s.update.is_empty(), |el| {
                        el.child(
                            self.primary_btn(
                                "about-update",
                                "",
                                |this, _, cx| this.command(json!({"op":"update"}), cx),
                                cx,
                            )
                            .h(px(30.))
                            .child(format!("{} {}", if s.installed || s.portable_update { "升级至" } else { "下载" }, s.update)),
                        )
                    })
                    .when(self.visible_update() == UpdatePhase::Idle, |el| {
                        el.child(
                            self.secondary_btn(
                                "about-check",
                                "",
                                |this, _, cx| this.command(json!({"op":"check"}), cx),
                                cx,
                            )
                            .h(px(30.))
                            .min_w(px(84.))
                            .child(if checking { "检查中" } else { "检查更新" }),
                        )
                    }),
            )
            .child(meta_row(
                "本机 ID",
                if s.id.is_empty() {
                    "—".into()
                } else {
                    fmt_id(&s.id)
                },
                Some("copy-about-id"),
            ))
            .child(meta_row(
                "构建日期",
                if s.build_date.is_empty() {
                    "—".into()
                } else {
                    s.build_date.clone()
                },
                None,
            ))
            .child(meta_row(
                "设备指纹",
                if s.fingerprint.is_empty() {
                    "—".into()
                } else {
                    s.fingerprint.clone()
                },
                Some("copy-fp"),
            ))
            .child(meta_row(
                "开源协议",
                if s.license.is_empty() {
                    "AGPL-3.0".into()
                } else {
                    s.license.clone()
                },
                None,
            ))
            // Additional tools and settings
            .child(
                row()
                    .mt(px(14.))
                    .px(px(6.))
                    .gap(px(8.))
                    .child(
                        self.secondary_btn(
                            "open-printer",
                            "远程打印机驱动与打印任务配置",
                            |this, _, cx| {
                                this.command(json!({"op":"advanced","tab":"printer"}), cx)
                            },
                            cx,
                        )
                        .h(px(28.))
                        .gap(px(5.))
                        .child("远程打印机")
                        .child(icon("external-link", 12., pal.muted)),
                    )
                    .child(
                        self.secondary_btn(
                            "open-advanced",
                            "打开高级设置（2FA / 音频输入 / 录像目录）",
                            |this, _, cx| {
                                this.command(json!({"op":"advanced","tab":"general"}), cx)
                            },
                            cx,
                        )
                        .h(px(28.))
                        .gap(px(5.))
                        .child("高级设置")
                        .child(icon("external-link", 12., pal.muted)),
                    ),
            )
    }
}

impl Render for Desktop {
    fn render(&mut self, window: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let pal = self.p();
        let size = window.viewport_size();
        let compact = size.width < px(860.);
        let width = if compact { 198. } else { 228. };
        let inset = if compact { 20. } else { 36. };
        let short = size.height < px(560.);
        let home = self.page == Page::Connect;
        let update_phase = self.visible_update();
        let show_update = update_phase == UpdatePhase::Idle
            && !(self.page == Page::Settings && self.settings_tab == SettingsTab::About)
            && !self.state.update.is_empty()
            && self.state.update != self.update_dismissed;

        row()
            .size_full()
            .bg(rgb(pal.canvas))
            .text_color(rgb(pal.ink))
            .text_size(px(13.5))
            .font_family(ui_font())
            .line_height(px(19.))
            .capture_key_down(cx.listener(|this, ev: &KeyDownEvent, w, cx| {
                let key = &ev.keystroke;
                if key.modifiers.control && key.key == "l" && !this.state.incoming {
                    this.navigate(Page::Connect, w, cx);
                } else if key.modifiers.control
                    && key.key == "f"
                    && this.page != Page::Settings
                    && !this.state.incoming
                {
                    this.search = true;
                    this.filter.update(cx, |s, cx| s.focus(w, cx));
                } else if key.key == "escape" {
                    if this.menu {
                        this.menu = false;
                    } else if this.book_menu {
                        this.book_menu = false;
                    } else if this.autocomplete_open {
                        this.autocomplete_open = false;
                    } else if this.confirm_delete {
                        this.confirm_delete = false;
                    } else if this.confirm_logout {
                        this.confirm_logout = false;
                    } else if this.edit.is_some() {
                        this.edit = None;
                    } else if this.search {
                        this.search = false;
                        this.filter.update(cx, |s, cx| s.set_value("", w, cx));
                    } else if !this.message.is_empty() {
                        this.message.clear();
                    } else {
                        this.hide_password();
                    }
                } else {
                    return;
                }
                cx.stop_propagation();
                cx.notify();
            }))
            .when(self.rail, |el| el.child(self.sidebar(width, cx)))
            .child(
                col()
                    .relative()
                    .min_w_0()
                    .flex_1()
                    .h_full()
                    // Unified 44px TitleBar aligned with Sidebar Header
                    .child(
                        TitleBar::new()
                            .h(px(44.))
                            .bg(rgb(pal.canvas))
                            .border_b_0()
                            .child(
                                row()
                                    .gap(px(8.))
                                    .when(!self.rail, |el| {
                                        el.child(
                                            self.btn(
                                                "expand-rail",
                                                "展开侧栏",
                                                |this, _, _| this.rail = true,
                                                cx,
                                            )
                                            .size(px(28.))
                                            .child(icon("panel-left-open", 15.5, pal.muted)),
                                        )
                                        .child(
                                            img(self.logo.clone())
                                                .size(px(18.))
                                                .rounded(px(4.)),
                                        )
                                        .child(
                                            label("Burger Remote", 13., pal.ink)
                                                .font_weight(FontWeight::SEMIBOLD),
                                        )
                                    }),
                            ),
                    )
                    // Main Workspace Area
                    .child(
                        col()
                            .flex_1()
                            .min_h_0()
                            .items_center()
                            .px(px(inset))
                            .pt(px(if short { 6. } else { 18. }))
                            .child(
                                col()
                                    .w_full()
                                    .max_w(px(if self.page == Page::Settings {
                                        760.
                                    } else {
                                        700.
                                    }))
                                    .flex_1()
                                    .min_h_0()
                                    .when(update_phase != UpdatePhase::Idle, |el| {
                                        el.child(self.native_update_panel(update_phase, cx))
                                    })
                                    .when(show_update, |el| {
                                        let ver = self.state.update.clone();
                                        let dismiss_ver = ver.clone();
                                        el.child(
                                            row()
                                                .flex_none()
                                                .mb(px(14.))
                                                .px(px(11.))
                                                .h(px(36.))
                                                .rounded(px(9.))
                                                .bg(rgb(pal.well))
                                                .border_1()
                                                .border_color(rgb(pal.border))
                                                .gap(px(8.))
                                                .child(icon("info", 14.5, pal.ink_soft))
                                                .child(
                                                    label(
                                                        format!("发现新版本 {ver}"),
                                                        13.,
                                                        pal.ink,
                                                    )
                                                    .flex_1()
                                                    .min_w_0()
                                                    .truncate(),
                                                )
                                                .child(
                                                    self.primary_btn(
                                                        "banner-update",
                                                        "",
                                                        |this, _, cx| {
                                                            this.command(json!({"op":"update"}), cx)
                                                        },
                                                        cx,
                                                    )
                                                    .h(px(24.))
                                                    .px(px(10.))
                                                    .text_size(px(12.))
                                                    .child(if self.state.installed || self.state.portable_update { "更新" } else { "下载" }),
                                                )
                                                .child(
                                                    self.btn(
                                                        "banner-dismiss",
                                                        "忽略提示",
                                                        move |this, _, _| {
                                                            this.update_dismissed =
                                                                dismiss_ver.clone();
                                                        },
                                                        cx,
                                                    )
                                                    .size(px(24.))
                                                    .child(icon("close", 13., pal.muted)),
                                                ),
                                        )
                                    })
                                    .when(home && !self.state.incoming, |el| {
                                        el.child(self.composer(window, cx))
                                    })
                                    .when(home && self.state.incoming, |el| {
                                        el.child(
                                            col()
                                                .gap(px(8.))
                                                .child(label("本机 ID", 14., pal.muted))
                                                .child(
                                                    mono(fmt_id(&self.state.id), 30., pal.ink)
                                                        .font_weight(FontWeight::SEMIBOLD),
                                                ),
                                        )
                                    })
                                    .when(home, |el| {
                                        el.child(div().flex_none().h(px(if short {
                                            14.
                                        } else {
                                            24.
                                        })))
                                    })
                                    .when(self.page == Page::Settings, |el| {
                                        el.child(self.settings(cx))
                                    })
                                    .when(
                                        self.page != Page::Settings
                                            && !self.state.incoming
                                            && (!home || self.state.tabs.first() != Some(&false)),
                                        |el| el.child(self.devices(cx)),
                                    ),
                            ),
                    )
                    // Floating Contextual Toast Pill (never shifts layout or clips lists!)
                    .when(!self.message.is_empty(), |el| {
                        let is_err = self.error;
                        el.child(
                            deferred(
                                row()
                                    .id("toast-pill")
                                    .occlude()
                                    .absolute()
                                    .bottom(px(16.))
                                    .right(px(20.))
                                    .max_w(px(380.))
                                    .px(px(12.))
                                    .py(px(7.))
                                    .rounded(px(9.))
                                    .bg(rgb(if is_err {
                                        pal.danger_bg
                                    } else {
                                        pal.surface
                                    }))
                                    .border_1()
                                    .border_color(rgb(if is_err {
                                        pal.danger
                                    } else {
                                        pal.border
                                    }))
                                    .shadow_md()
                                    .gap(px(8.))
                                    .child(icon(
                                        if is_err {
                                            "triangle-alert"
                                        } else {
                                            "circle-check"
                                        },
                                        14.,
                                        if is_err { pal.danger } else { pal.good },
                                    ))
                                    .child(
                                        label(
                                            self.message.clone(),
                                            12.5,
                                            if is_err { pal.danger } else { pal.ink },
                                        )
                                        .flex_1()
                                        .min_w_0()
                                        .truncate(),
                                    )
                                    .child(
                                        self.btn(
                                            "toast-close",
                                            "",
                                            |this, _, _| this.message.clear(),
                                            cx,
                                        )
                                        .size(px(20.))
                                        .child(icon(
                                            "close",
                                            12.,
                                            if is_err { pal.danger } else { pal.muted },
                                        )),
                                    ),
                            )
                            .with_priority(3),
                        )
                    }),
            )
    }
}

fn main() {
    if std::env::args().nth(1).as_deref() != Some("--hosted") {
        return;
    }
    // Emit a source location only. No panic payloads, full paths or IPC data.
    // A second panic on the FFI boundary must not overwrite the first one.
    std::panic::set_hook(Box::new(|info| {
        static SENT: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
        if let Some(loc) = info.location() {
            let name = loc.file().rsplit(['/', '\\']).next().unwrap_or("");
            if name.ends_with(".rs") && name.len() <= 64
                && name.bytes().all(|c| c.is_ascii_alphanumeric() || b"_-.".contains(&c))
                && !SENT.swap(true, std::sync::atomic::Ordering::Relaxed)
            {
                let _ = writeln!(io::stderr(), "BR_SITE {}:{}", name, loc.line());
            }
        }
    }));
    Application::new().with_assets(BurgerAssets).run(|cx| {
        gpui_component::init(cx);
        let bounds = Bounds::centered(None, size(px(1020.), px(680.)), cx);
        let options = WindowOptions {
            window_bounds: Some(WindowBounds::Windowed(bounds)),
            window_min_size: Some(size(px(720.), px(480.))),
            titlebar: Some(TitleBar::title_bar_options()),
            ..Default::default()
        };
        cx.on_window_closed(|cx| {
            send(json!({"op":"closed"}));
            cx.quit();
        })
        .detach();
        if cx
            .open_window(options, |window, cx| {
                window.set_window_title("Burger Remote");
                let view = cx.new(|cx| Desktop::new(window, cx));
                cx.new(|cx| Root::new(view, window, cx))
            })
            .is_err()
        {
            std::process::exit(1);
        }
        cx.activate(true);
    });
}

#[cfg(test)]
mod tests {
    use super::{Peer, State, fmt_id, match_peers, valid_target};
    use serde_json::json;

    #[test]
    fn update_controls_are_host_authorized_and_portable_safe() {
        use super::UpdatePhase::*;
        let old: State = serde_json::from_value(json!({"installed":true,"update":"2.0.0"})).unwrap();
        assert_eq!(old.native_update(), Idle);
        let portable: State = serde_json::from_value(json!({"installed":false,"update_phase":"ready"})).unwrap();
        assert_eq!(portable.native_update(), Idle);
        for installed in [true, false] {
            for (phase, expected) in [("downloading", Downloading), ("ready", Idle),
                                      ("installing", Installing), ("applied", Applied), ("error", Error)] {
                let s: State = serde_json::from_value(json!({
                    "installed":installed, "portable_update":true, "update_phase":phase
                })).unwrap();
                let flow = s.native_update();
                assert_eq!(flow, expected);
                assert_ne!(flow.actions().1.map(|v| v.1), Some("update_install"));
                if flow == Applied {
                    assert!(s.update_status(flow).contains("下次打开生效"));
                    assert_eq!(flow.actions().0.map(|v| v.1), Some("update_close"));
                }
            }
        }
        for phase in ["idle", "unknown", "verifying", "downloading", "ready", "installing", "error"] {
            let s: State = serde_json::from_value(json!({"installed":true, "update_phase":phase})).unwrap();
            let (secondary, primary) = s.native_update().actions();
            assert_eq!(primary.map(|p| p.1), match phase {
                "ready" => Some("update_install"),
                "error" => Some("update"),
                _ => None,
            });
            assert_eq!(secondary.map(|p| p.1), match phase {
                "verifying" | "downloading" => Some("update_cancel"),
                "ready" | "error" => Some("update_close"),
                _ => None,
            });
        }
    }

    #[test]
    fn download_progress_handles_missing_length_and_rounding() {
        for (value, expected) in [(-1, None), (0, Some(0)), (54, Some(54)), (101, Some(100))] {
            let mut s: State = serde_json::from_value(json!({
                "installed":true,"update_phase":"downloading","update_percent":value
            })).unwrap();
            assert_eq!(s.download_progress(), expected);
            s.update_phase = super::UpdatePhase::Ready;
            assert_eq!(s.download_progress(), None);
        }
    }

    #[test]
    fn update_error_uses_readable_detail_and_fallback() {
        let mut s: State = serde_json::from_value(json!({
            "installed":true, "update_phase":"error", "update_error":"  下载失败  请重试  "
        })).unwrap();
        assert_eq!(s.update_status(s.native_update()), "下载失败 请重试");
        s.update_error.clear();
        assert!(!s.update_status(s.native_update()).is_empty());
    }

    #[test]
    fn parses_host_and_preserves_missing_state() {
        let state: State = serde_json::from_value(json!({
            "peers": [{"id": "987654321", "alias": "工作室", "hostname": "PC-01", "book": true}],
            "account": true,
            "tabs": [true, true, true, true, false],
            "defaults": [{"label": "静音", "key": "disable_audio", "enabled": true, "locked": true}]
        }))
        .unwrap();
        assert!(state.peers[0].book && !state.peers[0].recent);
        assert_eq!(state.peers[0].display_title(), "工作室");
        assert!(state.peers[0].subtitle().contains("PC-01"));
        assert!(!state.loaded && !state.password && !state.settings);
        assert!(state.defaults[0].locked && state.defaults[0].enabled);
    }

    #[test]
    fn handles_pasted_ids_and_addresses() {
        assert_eq!(
            valid_target(" 12 345\u{a0}678\n", "1"),
            Ok("12345678".into())
        );
        assert_eq!(
            valid_target("10.0.0.1:21118", "1"),
            Ok("10.0.0.1:21118".into())
        );
        assert_eq!(fmt_id("1234567890"), "1 234 567 890");
        assert_eq!(fmt_id("lab/r"), "lab/r");
        assert!(valid_target("\n", "123").is_err());
        assert!(valid_target("12 3/r", "123").is_err());
        assert!(valid_target("x\0", "123").is_err());
    }

    #[test]
    fn ranks_autocomplete_matches_and_preserves_empty_alias() {
        let peers = vec![
            Peer {
                id: "803512674".into(),
                hostname: "WORKSTATION".into(),
                platform: "Windows".into(),
                online: true,
                ..Default::default()
            },
            Peer {
                id: "593216078".into(),
                alias: "主力机".into(),
                hostname: "MBP".into(),
                platform: "macOS".into(),
                favorite: true,
                ..Default::default()
            },
        ];
        assert_eq!(peers[0].effective_alias(), "");
        assert_eq!(peers[0].display_title(), "WORKSTATION");
        let hits = match_peers(&peers, "803 512");
        assert_eq!(hits.len(), 1);
        assert_eq!(hits[0].id, "803512674");
    }
}
'''

GPUI_HOST = r'''part of 'main.dart';

// Only the Windows main window owns this native GPUI shell. Other engines
// (--cm, --install, service, remote session subwindows, and Android) stay on
// their existing proven paths.
final burgerDesktop = _BurgerDesktop();

class _BurgerDesktop {
  static const _portableAutoKey = 'enable-burger-portable-auto-update';
  bool _portableLauncher = false;
  String _attemptedPortablePage = '';
  String _appliedPortablePage = '';
  DateTime _nextUpdateCheck = DateTime.now().add(const Duration(hours: 4));

  bool get _autoPortable => _portableLauncher &&
      mainGetLocalBoolOptionSync(kOptionEnableCheckUpdate) &&
      mainGetLocalBoolOptionSync(_portableAutoKey);

  void _checkPortableUpdate() {
    if (!active || !_portableLauncher || _updatePhase != 'idle') return;
    if (DateTime.now().isAfter(_nextUpdateCheck)) {
      _nextUpdateCheck = DateTime.now().add(const Duration(hours: 4));
      if (mainGetLocalBoolOptionSync(kOptionEnableCheckUpdate)) {
        bind.mainGetSoftwareUpdateUrl();
      }
    }
    final page = stateGlobal.updateUrl.value;
    if (page.isNotEmpty && _autoPortable && _appliedPortablePage.isEmpty &&
        page != _attemptedPortablePage) {
      _beginUpdate(page, automatic: true);
    }
  }

  Process? _process;
  Timer? _timer;
  Timer? _debounce;
  final launchFailed = ValueNotifier<bool>(false);
  final _failure = ValueNotifier<String>('');
  bool _preferSoftware = false;
  Widget recoveryHome() => const _BurgerRecoveryHome();
  Future<bool>? _starting;
  DateTime? _lastRecovery;
  bool _auxiliary = false;
  bool _loading = false;
  bool _loaded = false;
  bool _closed = false;
  bool _listenersAttached = false;
  bool _securityUnlocked = false;
  String _lastFrame = '';
  String _lastPassword = '';
  String _cachedBuildDate = '';
  String _cachedFingerprint = '';
  String _cachedLicense = '';
  int _tick = 0;
  final List<Worker> _rxWorkers = [];

  String _updatePhase = 'idle';
  int _updatePercent = -1;
  String _updateError = '';
  int _updateEpoch = 0;
  String? _updateJob;
  String? _readyUpdateUrl;
  Future<void> _updateCommands = Future<void>.value();
  Future<void> _updateTask = Future<void>.value();
  Timer? _installWatchdog;
  static const _installHandler = 'burger-gpui-install';

  void _setUpdate(String phase, {int percent = -1, String error = ''}) {
    _updatePhase = phase;
    _updatePercent = percent;
    _updateError = error;
    if (phase == 'idle' || phase == 'error') _readyUpdateUrl = null;
    _scheduleRefresh();
  }

  void _stopInstallListener() {
    _installWatchdog?.cancel();
    _installWatchdog = null;
    platformFFI.unregisterEventHandler('update-me', _installHandler);
  }

  void _resetUpdate() {
    ++_updateEpoch;
    if (_updatePhase == 'installing') _stopInstallListener();
    _setUpdate('idle');
  }

  // The Rust worker owns its partial file. Do not remove a live job from
  // the map: cancellation is asynchronous and its ID is reused on retry.
  Future<void> _cancelUpdateJob() async {
    final job = _updateJob;
    if (job == null) return;
    await bind.mainSetCommon(key: 'cancel-downloader', value: job);
    for (var i = 0; i < 40; i++) {
      final raw = await bind.mainGetCommon(key: 'download-data-$job');
      if (raw == 'error:Downloader not found') {
        _updateJob = null;
        return;
      }
      final data = jsonDecode(raw) as Map<String, dynamic>;
      if (data['finished'] == true || data['error'] != null) {
        await bind.mainSetCommon(key: 'remove-downloader', value: job);
        _updateJob = null;
        return;
      }
      await Future<void>.delayed(const Duration(milliseconds: 100));
    }
    // Leave the ID tracked. A retry must finish cleanup before reusing it.
    throw TimeoutException('cancel');
  }

  void _beginUpdate(String releasePage, {bool automatic = false}) {
    if (_updatePhase != 'idle' && _updatePhase != 'error') return;
    if (_portableLauncher) _attemptedPortablePage = releasePage;
    final epoch = ++_updateEpoch;
    _setUpdate('verifying');
    // Rust caches the last signed artifact and keys downloads by URL.
    // Serialize retries, including a cancelled metadata request still in FFI.
    _updateTask = _updateTask.then((_) => _downloadUpdate(epoch, automatic));
  }

  Future<void> _downloadUpdate(int epoch, bool automatic) async {
    bool current() => active && epoch == _updateEpoch;
    if (!current()) return;
    var failure = '上次下载尚未结束，请稍后重试';
    try {
      await _cancelUpdateJob();
      if (!current()) return;
      failure = '无法验证更新信息，请检查网络后重试';
      final url = await bind.mainGetCommon(key: 'burger-latest-verified-url');
      if (!current()) return;
      if (url == 'current') {
        _setUpdate('idle');
        return;
      }
      if (_portableLauncher && stateGlobal.updateUrl.value.isNotEmpty) {
        _attemptedPortablePage = stateGlobal.updateUrl.value;
      }
      final uri = Uri.tryParse(url);
      if (uri == null || !uri.hasAuthority || uri.host.isEmpty ||
          (uri.scheme != 'https' && uri.scheme != 'http')) {
        throw StateError('metadata');
      }
      // download_file registers the signed URL as its ID before the setter
      // returns. Ignore unrelated global download-new-version notifications.
      failure = '更新包下载失败，请检查网络和磁盘空间后重试';
      _updateJob = url;
      _setUpdate('downloading', percent: 0);
      await bind.mainSetCommon(key: 'download-new-version', value: url);
      final stalled = Stopwatch()..start();
      var previous = 0;
      while (current()) {
        final raw = await bind.mainGetCommon(key: 'download-data-$url');
        if (!current()) return;
        final data = jsonDecode(raw) as Map<String, dynamic>;
        final total = data['total_size'];
        final received = data['downloaded_size'];
        if (data['error'] != null || total is! int || total <= 0 ||
            received is! int || received < previous || received > total) {
          throw StateError('download');
        }
        if (data['finished'] == true) {
          if (received != total) throw StateError('size');
          await bind.mainSetCommon(key: 'remove-downloader', value: url);
          _updateJob = null;
          if (!current()) return;
          if (_portableLauncher) {
            if (automatic && !_autoPortable) {
              _setUpdate('idle');
              return;
            }
            failure = '无法替换原 EXE，请确认文件可写并用普通权限运行';
            _setUpdate('installing', percent: 100);
            final result = await bind.mainGetCommon(key: 'burger-portable-apply-$url');
            if (!current()) return;
            if (result != 'applied') throw StateError('portable');
            _appliedPortablePage = _attemptedPortablePage;
            _setUpdate('applied', percent: 100);
            return;
          }
          _readyUpdateUrl = url;
          _setUpdate('ready', percent: 100);
          return;
        }
        if (received > previous) {
          previous = received;
          stalled.reset();
        } else if (stalled.elapsed >= const Duration(seconds: 45)) {
          failure = '下载长时间没有进展，请检查网络后重试';
          throw TimeoutException('download');
        }
        final percent = (received * 100 ~/ total).clamp(0, 99).toInt();
        if (percent != _updatePercent) {
          _setUpdate('downloading', percent: percent);
        }
        await Future<void>.delayed(const Duration(milliseconds: 250));
      }
    } catch (_) {
      if (current()) _setUpdate('error', error: failure);
    } finally {
      if (_updateJob != null) {
        try {
          await _cancelUpdateJob();
        } catch (_) {
          // Keep the ID for cleanup before a subsequent retry.
        }
      }
    }
  }

  Future<void> _installUpdate() async {
    final url = _readyUpdateUrl;
    if (_portableLauncher || _updatePhase != 'ready' ||
        url == null || !bind.mainIsInstalled()) {
      return;
    }
    final epoch = ++_updateEpoch;
    _setUpdate('installing', percent: 100);
    void failed() {
      if (epoch != _updateEpoch || _updatePhase != 'installing') return;
      _stopInstallListener();
      _setUpdate('error', error: '未能完成更新，请重试并允许 Windows 安装请求');
    }

    try {
      final latest = await bind.mainGetCommon(key: 'burger-latest-verified-url');
      if (!active || epoch != _updateEpoch) return;
      if (latest != url) {
        if (latest == 'current') {
          _setUpdate('idle');
        } else if (latest.startsWith('http://') || latest.startsWith('https://')) {
          _setUpdate('idle');
          _beginUpdate(stateGlobal.updateUrl.value);
        } else {
          _setUpdate('error', error: '无法验证最新版本，请重试');
        }
        return;
      }
      // Only errors are sent as global events. A successful installation
      // normally exits this process. Never accept a URL or path from GPUI.
      platformFFI.registerEventHandler('update-me', _installHandler, (evt) async {
        if (evt.containsKey('error')) Timer.run(failed);
      }, replace: true);
      await bind.mainSetCommon(key: 'update-me', value: url);
      if (epoch == _updateEpoch && _updatePhase == 'installing') {
        _installWatchdog = Timer(const Duration(seconds: 90), failed);
      }
    } catch (_) {
      failed();
    }
  }

  bool get active => _process != null && !_closed;

  Future<bool> start() {
    if (!isWindows) return Future.value(false);
    final pending = _starting;
    if (pending != null) return pending;
    if (active) {
      _write({'event': 'focus'});
      return Future.value(true);
    }
    return _starting = _openNative().then((ok) {
      launchFailed.value = !ok;
      return ok;
    }).whenComplete(() => _starting = null);
  }

  Future<bool> _openNative() async {
    if (!_preferSoftware && await _launchShell(software: false)) return true;
    return _launchShell(software: true);
  }

  Future<bool> _launchShell({required bool software}) async {
    final ready = Completer<bool>();
    Process? child;
    try {
      final dir = File(Platform.resolvedExecutable).parent.path;
      final exe = '$dir${Platform.pathSeparator}burger-gpui.exe';
      if (!await File(exe).exists()) {
        _failure.value = '缺少 burger-gpui.exe，请重新安装';
        return false;
      }
      // A delayed updater query must not prevent the home window from starting.
      try {
        _portableLauncher = await bind.mainGetCommon(key: 'burger-portable-launch')
            .timeout(const Duration(seconds: 2)) == 'true';
      } catch (_) {
        _portableLauncher = false;
      }
      // Software rendering is scoped to this shell. Keep the remote video
      // decoder and the user's GPU settings unchanged.
      child = await Process.start(exe, ['--hosted'], runInShell: false,
          environment: software ? const {
            'BURGER_GPUI_WARP': '1',
            'GPUI_DISABLE_DIRECT_COMPOSITION': '1',
          } : null);
      final process = child;
      _process = process;
      _failure.value = software ? '软件渲染启动失败' : '图形界面启动失败';
      // The only diagnostic accepted from the child is a Rust source site.
      // Never persist stderr, IPC or credentials.
      final sitePattern = RegExp(r'^BR_SITE ([a-zA-Z0-9_.-]{1,61}\.rs:[0-9]{1,9})$');
      String? site;
      final diagnostics = process.stderr
          .transform(const Utf8Decoder(allowMalformed: true))
          .transform(const LineSplitter())
          .forEach((line) {
        site ??= sitePattern.firstMatch(line)?.group(1);
      }).catchError((_) {});
      _closed = false;
      _auxiliary = false;
      _lastFrame = '';
      _lastPassword = '';
      _securityUnlocked = !bind.mainIsInstalled();
      process.stdin.done.catchError((_) {});
      process.stdout
          .transform(const Utf8Decoder(allowMalformed: true))
          .transform(const LineSplitter())
          .listen((line) {
        if (_process != process || line.length > 16384) {
          return;
        }
        try {
          final msg = jsonDecode(line) as Map<String, dynamic>;
          final op = msg['op'];
          if (op == 'ready') {
            if (!ready.isCompleted) {
              ready.complete(true);
            }
          } else if (op == 'closed') {
            _closed = true;
            if (_updatePhase != 'installing') _resetUpdate();
          } else if (ready.isCompleted && active) {
            if (op == 'update' || op == 'update_cancel' ||
                op == 'update_install' || op == 'update_close') {
              // Preserve click order across the async local-input check.
              // Downloads and installer handoff run outside this short queue.
              _updateCommands = _updateCommands.then((_) async {
                if (_process == process && active) await _handle(process, msg);
              }).catchError((_) {});
            } else {
              _handle(process, msg);
            }
          }
        } catch (_) {
          // Ignore unexpected lines. Never log credentials or raw frames.
        }
      }, onError: (_) {
        process.kill();
      }, onDone: () async {
        if (_process != process) {
          return;
        }
        _timer?.cancel();
        _timer = null;
        _debounce?.cancel();
        _debounce = null;
        _detachListeners();
        final installing = _updatePhase == 'installing';
        if (!_closed) {
          final code = await process.exitCode.timeout(const Duration(milliseconds: 400), onTimeout: () => 0);
          if (_process != process) return;
          await diagnostics.timeout(const Duration(milliseconds: 200), onTimeout: () {});
          if (_process != process) return;
          final status = code == 0
              ? '界面进程已断开'
              : '界面进程退出 0x${code.toUnsigned(32).toRadixString(16).padLeft(8, '0').toUpperCase()}';
          _failure.value = site == null ? status : '$status · $site';
          if (!software) _preferSoftware = true;
        }
        _process = null;
        _resetUpdate();
        if (_updateJob != null) {
          // Give the native worker time to cancel before the host may exit.
          await _updateTask.timeout(const Duration(seconds: 5), onTimeout: () {});
          if (_process != null) return;
        }
        _lastFrame = '';
        _lastPassword = '';
        if (!ready.isCompleted) {
          ready.complete(false);
        } else if (installing) {
          // The installer can terminate the shell before replacing its files.
          return;
        } else if (!_closed) {
          // Recover once after an unexpected exit. Never spin on a bad driver.
          if (_auxiliary) return;
          final pending = _starting;
          if (pending != null) {
            await pending;
            if (active || launchFailed.value || _auxiliary) return;
          }
          final now = DateTime.now();
          if (_lastRecovery == null ||
              now.difference(_lastRecovery!) > const Duration(minutes: 1)) {
            _lastRecovery = now;
            if (await showOrRestart()) return;
          }
          launchFailed.value = true;
          await windowOnTop(null);
        } else if (!_auxiliary) {
          // Keep RustDesk's active-window policy: exits if no remote sessions
          // remain open, or hides to keep active remote sessions alive.
          await windowManager.close();
        }
      });

      final ok = await ready.future.timeout(
        const Duration(seconds: 12),
        onTimeout: () {
          _failure.value = '界面启动超时';
          return false;
        },
      );
      if (!ok || !active) {
        child.kill();
        if (_process == child) {
          _process = null;
        }
        return false;
      }

      _attachListeners();
      bind.mainLoadRecentPeers();
      bind.mainLoadFavPeers();
      if (_lanEnabled) {
        bind.mainLoadLanPeers();
      }
      _timer = Timer.periodic(const Duration(seconds: 2), (_) {
        _checkPortableUpdate();
        _refresh();
      });
      unawaited(_refresh());
      return true;
    } catch (error) {
      _failure.value = error is ProcessException
          ? '无法启动界面 · Windows ${error.errorCode}'
          : '界面初始化失败 · ${error.runtimeType}';
      _process = null;
      child?.kill();
      _detachListeners();
      return false;
    }
  }

  void _attachListeners() {
    if (_listenersAttached) {
      return;
    }
    _listenersAttached = true;
    gFFI.recentPeersModel.addListener(_onRecentPeersChanged);
    gFFI.favoritePeersModel.addListener(_scheduleRefresh);
    gFFI.lanPeersModel.addListener(_scheduleRefresh);
    gFFI.serverModel.addListener(_scheduleRefresh);
    _rxWorkers.addAll([
      ever<SvcStatus>(stateGlobal.svcStatus, (_) => _scheduleRefresh()),
      ever<String>(stateGlobal.updateUrl, (_) => _scheduleRefresh()),
      ever<String>(gFFI.userModel.userName, (_) => _scheduleRefresh()),
      ever<String>(gFFI.userModel.displayName, (_) => _scheduleRefresh()),
      ever<String>(gFFI.abModel.currentName, (_) => _scheduleRefresh()),
      ever<bool>(gFFI.abModel.currentAbLoading, (_) => _scheduleRefresh()),
      ever<bool>(gFFI.groupModel.groupLoading, (_) => _scheduleRefresh()),
    ]);
  }

  void _detachListeners() {
    if (!_listenersAttached) {
      return;
    }
    _listenersAttached = false;
    gFFI.recentPeersModel.removeListener(_onRecentPeersChanged);
    gFFI.favoritePeersModel.removeListener(_scheduleRefresh);
    gFFI.lanPeersModel.removeListener(_scheduleRefresh);
    gFFI.serverModel.removeListener(_scheduleRefresh);
    for (final w in _rxWorkers) {
      w.dispose();
    }
    _rxWorkers.clear();
  }

  void _onRecentPeersChanged() {
    _loaded = true;
    _scheduleRefresh();
  }

  void _scheduleRefresh() {
    if (!active) {
      return;
    }
    _debounce?.cancel();
    _debounce = Timer(const Duration(milliseconds: 60), () {
      if (active) {
        unawaited(_refresh());
      }
    });
  }

  void _write(Map<String, dynamic> data) {
    if (active) {
      _process!.stdin.add(utf8.encode('${jsonEncode(data)}\n'));
    }
  }

  Future<bool> showOrRestart() async {
    if (!isWindows) {
      return false;
    }
    if (active) {
      if (_auxiliary) {
        _auxiliary = false;
        DesktopTabPage.dismissSettings();
        await windowManager.hide();
      }
      _write({'event': 'focus'});
      return true;
    }
    final restarted = await start();
    if (restarted) {
      await windowManager.hide();
    }
    return restarted;
  }

  // Fallback when Windows activates the hidden Flutter HWND (e.g., if GPUI had
  // been closed while a remote session stayed open and user clicked tray/icon).
  void onFocus() {
    if (!isWindows || _auxiliary || _starting != null || launchFailed.value) {
      return;
    }
    if (active) {
      windowManager.hide();
      _write({'event': 'focus'});
    } else {
      windowManager.hide();
      unawaited(start().then((ok) async {
        if (ok) {
          await rustDeskWinManager.registerActiveWindow(kWindowMainId);
        } else {
          await windowOnTop(null);
        }
      }));
    }
  }

  bool closeAuxiliary() {
    if (!_auxiliary && !active) return false;
    _auxiliary = false;
    DesktopTabPage.dismissSettings();
    if (!active) {
      unawaited(showOrRestart().then((ok) async {
        if (!ok) await windowOnTop(null);
      }));
      return true;
    }
    windowManager.hide();
    _write({'event': 'focus'});
    _scheduleRefresh();
    return true;
  }

  bool get _lanEnabled =>
      !bind.isIncomingOnly() && gFFI.peerTabModel.isVisibleEnabled[2];
  bool get _canChange => !bind.isDisableSettings();
  bool get _passwordAllowed =>
      !bind.isOutgoingOnly() &&
      !mainGetBoolOptionSync(kOptionStopService) &&
      bind.mainGetOptionSync(key: kOptionApproveMode) != 'click' &&
      bind.mainGetOptionSync(key: kOptionVerificationMethod) !=
          'use-permanent-password';

  List<String> get _modes => [
        'desktop',
        'file',
        if (!isTerminalMenuHidden()) 'terminal',
        if (!isViewCameraMenuHidden()) 'camera',
        if (!isTcpTunnelingMenuHidden()) 'tcp',
      ];

  static const Map<String, List<String>> choices = {
    kCommConfKeyTheme: ['system', 'light', 'dark'],
    kOptionKeyboardMode: [kKeyMapMode, kKeyTranslateMode, kKeyLegacyMode],
    'custom-fps': ['30', '60', '120', '144'],
    kOptionImageQuality: ['low', 'balanced', 'best', 'custom'],
    kOptionViewStyle: ['original', 'adaptive'],
    kOptionScrollStyle: [
      kRemoteScrollStyleAuto,
      kRemoteScrollStyleBar,
      kRemoteScrollStyleEdge,
    ],
    kOptionCodecPreference: ['auto', 'vp8', 'vp9', 'av1', 'h264', 'h265'],
  };

  static const List<(String key, String label, bool server)> _generalToggles = [
    (kOptionEnableHwcodec, '启用硬件编解码', true),
    (kOptionDirectxCapture, '使用 DirectX 屏幕采集', true),
    (kOptionEnableAbr, '自适应码率 (ABR)', true),
    (kOptionTextureRender, '使用纹理渲染', false),
    (kOptionD3DRender, '使用 D3D 硬件渲染', false),
    (kOptionEnableTcpPunch, '启用 TCP 打洞直连', false),
    (kOptionEnableUdpPunch, '启用 UDP 打洞直连', false),
    (kOptionEnableIpv6Punch, '启用 IPv6 P2P 直连', false),
    (kOptionEnableWebrtc, '启用 WebRTC P2P 直连', false),
    (kOptionOpenNewConnInTabs, '在新标签页打开连接', false),
    (kOptionEnableConfirmClosingTabs, '关闭多个标签页前确认', false),
    (kOptionAllowUnicodeInput, '启用 Unicode 输入', false),
    (kOptionAllowSyncClipboardBetweenSessions, '多会话间同步剪贴板', false),
    (kOptionKeepAwakeDuringOutgoingSessions, '发起远控时保持屏幕常亮', false),
    (kOptionEnableCheckUpdate, '启动时检查更新', false),
    (kOptionAllowAutoUpdate, '自动安装更新', true),
    (_portableAutoKey, '自动更新便携版（下次打开生效）', false),
  ];

  static const List<(String key, String label)> _permissionToggles = [
    (kOptionEnableKeyboard, '允许键鼠控制'),
    (kOptionEnableClipboard, '允许同步剪贴板'),
    (kOptionEnableFileTransfer, '允许文件传输'),
    (kOptionEnableAudio, '允许音频传输'),
    (kOptionEnableCamera, '允许访问摄像头'),
    (kOptionEnableTerminal, '允许远程终端'),
    (kOptionEnableTunnel, '允许 TCP 隧道'),
    (kOptionEnableRemoteRestart, '允许远程重启'),
    (kOptionEnableRecordSession, '允许录制会话'),
    (kOptionEnableBlockInput, '允许阻止本机键鼠输入'),
    (kOptionAllowRemoteConfigModification, '允许远程修改本机配置'),
  ];

  String _normalizeOption(String raw, List<String> allowed, String fallback) {
    final trimmed = raw.trim();
    if (allowed.contains(trimmed)) {
      return trimmed;
    }
    return fallback;
  }

  List<String> _availableCodecs() {
    final list = <String>['auto', 'vp8', 'vp9', 'av1'];
    try {
      final raw = bind.mainSupportedHwdecodings();
      if (raw.isNotEmpty) {
        final decoded = jsonDecode(raw);
        if (decoded is Map) {
          if (decoded['h264'] == true) {
            list.add('h264');
          }
          if (decoded['h265'] == true) {
            list.add('h265');
          }
        }
      }
    } catch (_) {}
    return list;
  }

  String _formatFullscreenShortcut() {
    final bindings = gpui_shortcuts.ShortcutModel.readBindings();
    for (final b in bindings) {
      if (b['action'] == gpui_sc_const.kShortcutActionToggleFullscreen) {
        final mods = (b['mods'] is List)
            ? (b['mods'] as List).whereType<String>().toList()
            : <String>[];
        final key = (b['key'] as String? ?? '').toUpperCase();
        if (key.isEmpty) {
          return '未绑定';
        }
        final parts = <String>[
          for (final m in mods)
            if (m == 'primary' || m == 'ctrl')
              'Ctrl'
            else if (m == 'alt')
              'Alt'
            else if (m == 'shift')
              'Shift',
          key.replaceFirst('DIGIT', ''),
        ];
        return parts.join(' + ');
      }
    }
    return '未绑定';
  }

  Future<void> _refresh() async {
    if (_loading || !active) {
      return;
    }
    final process = _process;
    _loading = true;
    try {
      final model = gFFI.serverModel;
      final stopped = mainGetBoolOptionSync(kOptionStopService);
      SvcStatus status = stateGlobal.svcStatus.value;
      try {
        final rawStatus =
            jsonDecode(await bind.mainGetConnectStatus()) as Map<String, dynamic>;
        final numVal = rawStatus['status_num'] as int? ?? -1;
        status = numVal == 1
            ? SvcStatus.ready
            : numVal == 0
                ? SvcStatus.connecting
                : SvcStatus.notReady;
        if (stateGlobal.svcStatus.value != status) {
          stateGlobal.svcStatus.value = status;
        }
      } catch (_) {}

      final localId = model.serverId.text;
      final password = _passwordAllowed ? model.serverPasswd.text : '';
      final changed = _lastPassword != password;
      _lastPassword = password;

      final favs = (await bind.mainGetFav()).toSet();
      final peers = <String, Map<String, dynamic>>{};
      void collect(List<gpui_peer.Peer> list, String source) {
        for (final p in list) {
          if (p.id.isEmpty || p.id == '...') {
            continue;
          }
          final item = peers.putIfAbsent(
            p.id,
            () => <String, dynamic>{
              'id': p.id,
              'alias': p.alias,
              'hostname': p.hostname,
              'username': p.username,
              'platform': p.platform,
              'favorite': favs.contains(p.id),
            },
          );
          if ((item['alias'] as String? ?? '').isEmpty && p.alias.isNotEmpty) {
            item['alias'] = p.alias;
          }
          if ((item['hostname'] as String? ?? '').isEmpty &&
              p.hostname.isNotEmpty) {
            item['hostname'] = p.hostname;
          }
          if ((item['username'] as String? ?? '').isEmpty &&
              p.username.isNotEmpty) {
            item['username'] = p.username;
          }
          if ((item['platform'] as String? ?? '').isEmpty &&
              p.platform.isNotEmpty) {
            item['platform'] = p.platform;
          }
          item[source] = true;
          if (p.online) {
            item['online'] = true;
          }
        }
      }

      if (!bind.isIncomingOnly()) {
        collect(gFFI.recentPeersModel.peers, 'recent');
        collect(gFFI.favoritePeersModel.peers, 'saved');
        if (_lanEnabled) {
          collect(gFFI.lanPeersModel.peers, 'lan');
        }
        for (final id in favs) {
          peers.putIfAbsent(
            id,
            () => <String, dynamic>{
              'id': id,
              'alias': '',
              'hostname': '',
              'username': '',
              'platform': '',
              'favorite': true,
            },
          );
        }
      }

      final tabs = gFFI.peerTabModel.isVisibleEnabled;
      final signedIn = !bind.isIncomingOnly() && gFFI.userModel.isLogin;
      if (signedIn && tabs[3]) {
        collect(gFFI.abModel.currentAbPeers, 'book');
      }
      if (signedIn && tabs[4]) {
        collect(gFFI.groupModel.peers, 'group');
      }
      if (_tick % 10 == 1 && peers.isNotEmpty) {
        bind.queryOnlines(ids: peers.keys.take(100).toList(growable: false));
      }

      if (_cachedBuildDate.isEmpty) {
        _cachedBuildDate = await bind.mainGetBuildDate();
      }
      if (_cachedFingerprint.isEmpty) {
        _cachedFingerprint = await bind.mainGetFingerprint();
      }
      if (_cachedLicense.isEmpty) {
        _cachedLicense = await bind.mainGetLicense();
      }

      final installed = bind.mainIsInstalled();
      final incomingOnly = bind.isIncomingOnly();
      final outgoingOnly = bind.isOutgoingOnly();
      final hwcodecAvailable = bind.mainHasHwcodec() || bind.mainHasVram();

      final generalList = <Map<String, dynamic>>[];
      for (final item in _generalToggles) {
        final key = item.$1;
        final label = item.$2;
        final isServer = item.$3;
        if (key == kOptionEnableHwcodec && !hwcodecAvailable) {
          continue;
        }
        if ((key == kOptionAllowAutoUpdate && (!installed || _portableLauncher)) ||
            (key == _portableAutoKey && !_portableLauncher)) {
          continue;
        }
        if (outgoingOnly &&
            (key == kOptionEnableAbr || key == kOptionDirectxCapture)) {
          continue;
        }
        if (incomingOnly &&
            (key == kOptionTextureRender ||
                key == kOptionD3DRender ||
                key == kOptionEnableTcpPunch ||
                key == kOptionEnableUdpPunch ||
                key == kOptionEnableIpv6Punch ||
                key == kOptionEnableWebrtc ||
                key == kOptionOpenNewConnInTabs ||
                key == kOptionEnableConfirmClosingTabs ||
                key == kOptionAllowUnicodeInput ||
                key == kOptionAllowSyncClipboardBetweenSessions ||
                key == kOptionKeepAwakeDuringOutgoingSessions)) {
          continue;
        }
        final enabled = key == kOptionTextureRender
            ? bind.mainGetUseTextureRender()
            : isServer
                ? mainGetBoolOptionSync(key)
                : mainGetLocalBoolOptionSync(key);
        generalList.add({
          'key': key,
          'label': label,
          'enabled': enabled,
          'locked': isOptionFixed(key),
        });
      }

      final permList = <Map<String, dynamic>>[
        for (final p in _permissionToggles)
          {
            'key': p.$1,
            'label': p.$2,
            'enabled': mainGetBoolOptionSync(p.$1),
            'locked': isOptionFixed(p.$1),
          },
      ];

      Map<String, dynamic> serverOpts = {};
      try {
        serverOpts = jsonDecode(await bind.mainGetOptions()) as Map<String, dynamic>;
      } catch (_) {}
      final srvCfg = ServerConfig.fromOptions(serverOpts);
      final socks = await bind.mainGetSocks();
      final proxyHost = socks.isNotEmpty ? socks[0] : '';
      final proxyUser = socks.length >= 2 ? socks[1] : '';

      final books = <Map<String, String>>[];
      if (signedIn && tabs[3]) {
        for (final name in gFFI.abModel.addressbooks.keys) {
          books.add({
            'id': name,
            'name': gFFI.abModel.translatedName(name),
          });
        }
      }

      final rawFps = bind.mainGetUserDefaultOption(key: 'custom-fps');
      final fpsInt = double.tryParse(rawFps)?.round().toString() ?? '60';
      final fpsNorm = _normalizeOption(fpsInt, choices['custom-fps']!, '60');
      final qualityNorm = _normalizeOption(
        bind.mainGetUserDefaultOption(key: kOptionImageQuality),
        choices[kOptionImageQuality]!,
        'balanced',
      );
      final codecs = _availableCodecs();
      final codecNorm = _normalizeOption(
        bind.mainGetUserDefaultOption(key: kOptionCodecPreference),
        codecs,
        'auto',
      );
      final viewNorm = _normalizeOption(
        bind.mainGetUserDefaultOption(key: kOptionViewStyle),
        choices[kOptionViewStyle]!,
        'original',
      );
      final scrollNorm = _normalizeOption(
        bind.mainGetUserDefaultOption(key: kOptionScrollStyle),
        choices[kOptionScrollStyle]!,
        kRemoteScrollStyleAuto,
      );
      final keyboardNorm = _normalizeOption(
        bind.mainGetUserDefaultOption(key: kOptionKeyboardMode),
        choices[kOptionKeyboardMode]!,
        kKeyMapMode,
      );

      final data = <String, dynamic>{
        'id': outgoingOnly || localId == translate('Generating ...')
            ? ''
            : localId.replaceAll(RegExp(r'\s'), ''),
        'status': stopped
            ? 'stopped'
            : status == SvcStatus.ready
                ? 'ready'
                : status == SvcStatus.connecting
                    ? 'connecting'
                    : 'offline',
        'password': password.isNotEmpty &&
            password != '-' &&
            password != translate('Generating ...'),
        'preset': !outgoingOnly && await bind.isPresetPassword(),
        'permanent_password_set': !outgoingOnly &&
            (await bind.mainGetCommon(key: 'permanent-password-set')) == 'true',
        'incoming': incomingOnly,
        'outgoing': outgoingOnly,
        'settings': _canChange,
        'install': !bind.isDisableInstallation() && !installed,
        'installed': installed,
        'portable_update': _portableLauncher,
        'version': await bind.mainGetVersion(),
        'build_date': _cachedBuildDate,
        'fingerprint': _cachedFingerprint,
        'license': _cachedLicense,
        'update':
            stateGlobal.updateUrl.value.isEmpty ||
            (_appliedPortablePage.isNotEmpty && _updatePhase != 'applied')
                ? '' : bind.mainGetNewVersion(),
        'theme': MyTheme.getThemeModePreference().name,
        'dark': MyTheme.currentThemeMode() == ThemeMode.dark,
        'modes': _modes,
        'tabs': tabs,
        'account_disabled': bind.isDisableAccount(),
        'account': signedIn,
        'user_name': signedIn ? gFFI.userModel.userName.value : '',
        'user_display': signedIn ? gFFI.userModel.displayNameOrUserName : '',
        'book_name': signedIn && tabs[3]
            ? gFFI.abModel.translatedName(gFFI.abModel.currentName.value)
            : '',
        'book_id': signedIn && tabs[3] ? gFFI.abModel.currentName.value : '',
        'books': books,
        'book_busy': signedIn && tabs[3] && gFFI.abModel.currentAbLoading.value,
        'group_busy': signedIn && tabs[4] && gFFI.groupModel.groupLoading.value,
        'book_error': signedIn && tabs[3]
            ? (gFFI.abModel.abPullError.value.isNotEmpty
                ? gFFI.abModel.abPullError.value
                : gFFI.userModel.networkError.value)
            : '',
        'group_error': signedIn && tabs[4]
            ? (gFFI.groupModel.groupLoadError.value.isNotEmpty
                ? gFFI.groupModel.groupLoadError.value
                : gFFI.userModel.networkError.value)
            : '',
        'peers': peers.values.toList(),
        'loaded': _loaded || incomingOnly,
        'quality': qualityNorm,
        'bitrate': double.tryParse(
                    bind.mainGetUserDefaultOption(key: 'custom_image_quality'))
                ?.round() ??
            50,
        'codec': codecNorm,
        'codecs': codecs,
        'keyboard': keyboardNorm,
        'fps': fpsNorm,
        'view': viewNorm,
        'scroll': scrollNorm,
        'defaults': [
          for (final option in gpui_defaults.otherDefaultSettings())
            {
              'key': option.$2,
              'label': translate(option.$1),
              'enabled':
                  gpui_defaults.getOtherDefaultSettingOption(option.$2) == 'Y',
              'locked': gpui_defaults.isOtherDefaultSettingReadOnly(option.$2),
            },
        ],
        'general': generalList,
        'shortcuts_enabled': gpui_shortcuts.ShortcutModel.isEnabled(),
        'shortcuts_passthrough': gpui_shortcuts.ShortcutModel.isPassThrough(),
        'fullscreen_shortcut': _formatFullscreenShortcut(),
        'security_locked': installed && !_securityUnlocked,
        'security_pin': installed &&
            !isUnlockPinDisabled() &&
            bind.mainGetUnlockPin().isNotEmpty,
        'access_mode': bind.mainGetOptionSync(key: kOptionAccessMode),
        'approve_mode': model.approveMode,
        'verification': model.verificationMethod,
        'otp_length': model.temporaryPasswordLength,
        'otp_numeric': model.allowNumericOneTimePassword,
        'direct_ip': mainGetBoolOptionSync(kOptionDirectServer),
        'direct_port': bind.mainGetOptionSync(key: kOptionDirectAccessPort),
        'deny_lan': !mainGetBoolOptionSync(kOptionEnableLanDiscovery),
        'keep_awake_in':
            mainGetBoolOptionSync(kOptionKeepAwakeDuringIncomingSessions),
        'permissions': permList,
        'server_id': srvCfg.idServer,
        'server_relay': srvCfg.relayServer,
        'server_api': srvCfg.apiServer,
        'server_key': srvCfg.key,
        'use_websocket': mainGetBoolOptionSync(kOptionAllowWebSocket),
        'disable_udp': bind.mainGetOptionSync(key: kOptionDisableUdp) == 'Y',
        'proxy_host': proxyHost,
        'proxy_user': proxyUser,
        'fixed': [
          ...choices.keys,
          kOptionStopService,
          'custom_image_quality',
          kOptionAccessMode,
          kOptionApproveMode,
          kOptionVerificationMethod,
          kOptionAllowNumericOneTimePassword,
          kOptionDirectServer,
          kOptionDirectAccessPort,
          kOptionEnableLanDiscovery,
          kOptionKeepAwakeDuringIncomingSessions,
          kOptionAllowWebSocket,
          kOptionDisableUdp,
        ].where((k) => isOptionFixed(k)).toList(),
      };
      data['update_phase'] = _updatePhase;
      data['update_percent'] = _updatePercent;
      data['update_error'] = _updateError;
      if (!active || _process != process) return;
      final frame = jsonEncode(data);
      if (frame != _lastFrame || changed) {
        _write({'event': 'state', 'data': data, 'changed': changed});
        _lastFrame = frame;
      }
      if ((_tick++ % 15 == 1) && !_loaded) {
        bind.mainLoadRecentPeers();
      }
    } catch (error) {
      // A startup IPC race must never terminate the shell. The timer retries.
      if (active && _process == process && _lastFrame.isEmpty) {
        debugPrint('Burger desktop state pending: ${error.runtimeType}');
      }
    } finally {
      _loading = false;
    }
  }

  Future<bool> _allowed() async {
    if (!await canBeBlocked()) {
      return true;
    }
    final start = DateTime.now().millisecondsSinceEpoch;
    await bind.mainCheckMouseTime();
    await Future.delayed(const Duration(milliseconds: 120));
    return start - await bind.mainGetMouseTime() >= 120;
  }

  Future<void> _handle(Process sender, Map<String, dynamic> msg) async {
    final op = msg['op'];
    final reply = <String, dynamic>{
      'event': 'reply',
      'op': op,
      if (msg['req'] != null) 'req': msg['req'],
    };
    try {
      final isReadOnly = op == 'discover' ||
          op == 'loadBook' ||
          op == 'selectBook' ||
          op == 'loadGroup' ||
          op == 'check' ||
          op == 'copyId' ||
          op == 'copyText';
      if (!isReadOnly && !await _allowed()) {
        reply.addAll({'error': true, 'text': '当前远程会话无权操作本机设置'});
        return;
      }
      if (_process != sender || !active) {
        return;
      }
      final id = (msg['id'] as String? ?? '').replaceAll(RegExp(r'\s'), '');
      final value = (msg['value'] as String? ?? '').trim();
      final key = msg['key'] as String? ?? '';
      final mode = msg['mode'] as String? ?? '';
      final known = id.isNotEmpty &&
          [gFFI.recentPeersModel, gFFI.favoritePeersModel, gFFI.lanPeersModel]
              .any((m) => m.peers.any((p) => p.id == id));

      switch (op) {
        case 'connect':
          if (bind.isIncomingOnly() ||
              !_modes.contains(mode) ||
              id.isEmpty ||
              id.length > 256 ||
              id.contains(RegExp(r'[\x00-\x1f]'))) {
            throw StateError('id');
          }
          final source = msg['source'];
          if (source == 'book' || source == 'group') {
            final book = source == 'book';
            if (!gFFI.userModel.isLogin ||
                !gFFI.peerTabModel.isVisibleEnabled[book ? 3 : 4]) {
              throw StateError('disabled');
            }
            final list =
                book ? gFFI.abModel.currentAbPeers : gFFI.groupModel.peers;
            final peer = list.firstWhere((p) => p.id == id);
            gpui_cards.connectInPeerTab(
              Get.context!,
              peer,
              book ? gpui_tabs.PeerTabIndex.ab : gpui_tabs.PeerTabIndex.group,
              isFileTransfer: mode == 'file',
              isTerminal: mode == 'terminal',
              isTcpTunneling: mode == 'tcp',
              isViewCamera: mode == 'camera',
              loginMethod: msg['approval'] == true ? 'request-approval' : '',
            );
            break;
          }
          await connect(
            Get.context!,
            id,
            isFileTransfer: mode == 'file',
            isTerminal: mode == 'terminal',
            isViewCamera: mode == 'camera',
            isTcpTunneling: mode == 'tcp',
            loginMethod: msg['approval'] == true ? 'request-approval' : '',
          );
          break;
        case 'loadBook':
        case 'loadGroup':
          final book = op == 'loadBook';
          if (bind.isIncomingOnly() ||
              !gFFI.userModel.isLogin ||
              !gFFI.peerTabModel.isVisibleEnabled[book ? 3 : 4]) {
            throw StateError('disabled');
          }
          if (book) {
            await gFFI.abModel.pullAb(force: null, quiet: true);
          } else {
            await gFFI.groupModel.pull(force: false, quiet: true);
          }
          break;
        case 'selectBook':
          if (bind.isIncomingOnly() ||
              !gFFI.userModel.isLogin ||
              !gFFI.peerTabModel.isVisibleEnabled[3]) {
            throw StateError('disabled');
          }
          final name = msg['name'] as String? ?? '';
          if (name.isEmpty) {
            throw StateError('name');
          }
          await gFFI.abModel.setCurrentName(name);
          break;
        case 'discover':
          if (!_lanEnabled) {
            throw StateError('lan');
          }
          await bind.mainLoadLanPeers();
          await bind.mainDiscover();
          break;
        case 'favorite':
          final favs = (await bind.mainGetFav()).toList();
          if (msg['add'] == true) {
            if (!known) {
              throw StateError('unknown');
            }
            if (!favs.contains(id)) {
              favs.add(id);
            }
          } else {
            favs.remove(id);
          }
          await bind.mainStoreFav(favs: favs);
          await bind.mainLoadFavPeers();
          break;
        case 'rename':
          if (!known || value.length > 128) {
            throw StateError('alias');
          }
          await bind.mainSetPeerAlias(id: id, alias: value);
          await bind.mainLoadRecentPeers();
          await bind.mainLoadFavPeers();
          reply['text'] = value.isEmpty ? '已清除备注' : '已保存备注';
          break;
        case 'remove':
          if (!gFFI.recentPeersModel.peers.any((p) => p.id == id)) {
            throw StateError('missing');
          }
          await bind.mainRemovePeer(id: id);
          await bind.mainLoadRecentPeers();
          await bind.mainLoadFavPeers();
          reply['text'] = '已删除设备记录';
          break;
        case 'copyId':
          if (bind.isOutgoingOnly()) {
            throw StateError('outgoing');
          }
          final myId = await bind.mainGetMyId();
          if (myId.isEmpty) {
            throw StateError('empty');
          }
          await Clipboard.setData(ClipboardData(text: myId));
          reply['text'] = '已复制本机 ID';
          break;
        case 'copyText':
          final text = msg['text'] as String? ?? '';
          final label = msg['label'] as String? ?? '已复制';
          if (text.isEmpty || text.length > 512) {
            throw StateError('copy');
          }
          await Clipboard.setData(ClipboardData(text: text));
          reply['text'] = label;
          break;
        case 'copyPassword':
        case 'reveal':
        case 'refreshPassword':
          if (!_passwordAllowed) {
            throw StateError('disabled');
          }
          if (op == 'refreshPassword') {
            await bind.mainUpdateTemporaryPassword();
            reply['text'] = '已刷新一次性密码';
          } else {
            final pass = await bind.mainGetTemporaryPassword();
            if (!_passwordAllowed || pass.isEmpty || pass == '-') {
              throw StateError('unavailable');
            }
            if (op == 'copyPassword') {
              await Clipboard.setData(ClipboardData(text: pass));
              reply['text'] = '已复制一次性密码';
            } else {
              reply['password'] = pass;
              reply['request'] = msg['request'];
            }
          }
          break;
        case 'resume':
        case 'serviceToggle':
          if (!_canChange ||
              isOptionFixed(kOptionStopService) ||
              bind.isOutgoingOnly()) {
            throw StateError('disabled');
          }
          final startSvc = op == 'resume' ? true : (msg['start'] == true);
          await start_service(startSvc);
          reply['text'] = startSvc ? '正在启动服务' : '已请求停止服务';
          break;
        case 'toggle':
          if (!_canChange ||
              bind.isIncomingOnly() ||
              !gpui_defaults
                  .otherDefaultSettings()
                  .any((item) => item.$2 == key) ||
              gpui_defaults.isOtherDefaultSettingReadOnly(key) ||
              msg['enabled'] is! bool) {
            throw StateError('toggle');
          }
          await gpui_defaults.setOtherDefaultSettingOption(
            key,
            msg['enabled'] == true
                ? 'Y'
                : key == kOptionEnableFileCopyPaste
                    ? 'N'
                    : defaultOptionNo,
          );
          break;
        case 'generalToggle':
          if (!_canChange || msg['enabled'] is! bool || isOptionFixed(key)) {
            throw StateError('generalToggle');
          }
          final match =
              _generalToggles.where((e) => e.$1 == key).toList(growable: false);
          if (match.isEmpty) {
            throw StateError('generalToggle');
          }
          final enabled = msg['enabled'] as bool;
          final isServer = match.first.$3;
          if (key == kOptionTextureRender) {
            await bind.mainSetLocalOption(
              key: key,
              value: enabled ? 'Y' : 'N',
            );
          } else if (isServer) {
            await mainSetBoolOption(key, enabled);
            if (key == kOptionEnableHwcodec && enabled) {
              bind.mainCheckHwcodec();
            }
          } else {
            await mainSetLocalBoolOption(key, enabled);
          }
          break;
        case 'shortcutOption':
          if (!_canChange || bind.isIncomingOnly()) {
            throw StateError('shortcut');
          }
          final kind = msg['kind'] as String? ?? '';
          if (kind == 'enabled' && msg['value'] is bool) {
            await gpui_shortcuts.ShortcutModel.setEnabled(msg['value'] as bool);
          } else if (kind == 'passthrough' && msg['value'] is bool) {
            await gpui_shortcuts.ShortcutModel.setPassThrough(
              msg['value'] as bool,
            );
          } else if (kind == 'reset') {
            final raw = bind.mainGetLocalOption(
              key: gpui_sc_const.kShortcutLocalConfigKey,
            );
            Map<String, dynamic> obj = {};
            if (raw.isNotEmpty) {
              try {
                obj = jsonDecode(raw) as Map<String, dynamic>;
              } catch (_) {
                obj = {};
              }
            }
            obj['enabled'] = true;
            obj['bindings'] = gpui_sc_utils.filterDefaultBindingsForPlatform(
              jsonDecode(bind.mainGetDefaultKeyboardShortcuts()) as List,
              gpui_shortcuts.ShortcutModel.currentPlatformCapabilities(),
            );
            await bind.mainSetLocalOption(
              key: gpui_sc_const.kShortcutLocalConfigKey,
              value: jsonEncode(obj),
            );
            bind.mainReloadKeyboardShortcuts();
            reply['text'] = '快捷键已恢复默认 (Ctrl + Alt + F)';
          } else if (kind == 'configure') {
            _auxiliary = true;
            gpui_settings.DesktopSettingPage.switch2page(
              gpui_settings.SettingsTabKey.general,
            );
            await windowOnTop(null);
          } else {
            throw StateError('shortcut');
          }
          break;
        case 'unlockSecurity':
          if (!_canChange) {
            throw StateError('disabled');
          }
          if (!bind.mainIsInstalled() || _securityUnlocked) {
            _securityUnlocked = true;
            break;
          }
          final unlockPin = bind.mainGetUnlockPin();
          if (unlockPin.isEmpty || isUnlockPinDisabled()) {
            final ok = await callMainCheckSuperUserPermission();
            if (ok) {
              _securityUnlocked = true;
              reply['text'] = '已解锁安全与网络设置';
            } else {
              reply.addAll({'error': true, 'text': '未通过管理员权限验证'});
            }
          } else {
            final entered = (msg['pin'] as String? ?? '').trim();
            if (entered.isNotEmpty && entered == unlockPin) {
              _securityUnlocked = true;
              reply['text'] = '已解锁安全与网络设置';
            } else {
              reply.addAll({'error': true, 'text': 'PIN 码验证失败'});
            }
          }
          break;
        case 'securityOption':
          if (!_canChange ||
              bind.isOutgoingOnly() ||
              (bind.mainIsInstalled() && !_securityUnlocked)) {
            throw StateError('locked');
          }
          if (key == kOptionAccessMode) {
            if (!['', 'full', 'view'].contains(value) || isOptionFixed(key)) {
              throw StateError('access_mode');
            }
            await bind.mainSetOption(key: kOptionAccessMode, value: value);
          } else if (key == kOptionApproveMode) {
            if (!['password', 'click', defaultOptionApproveMode]
                    .contains(value) ||
                isOptionFixed(key)) {
              throw StateError('approve_mode');
            }
            await gFFI.serverModel.setApproveMode(value);
            await gFFI.serverModel.updatePasswordModel();
          } else if (key == kOptionVerificationMethod) {
            if (![
                  gpui_server.kUseTemporaryPassword,
                  gpui_server.kUsePermanentPassword,
                  gpui_server.kUseBothPasswords,
                ].contains(value) ||
                isOptionFixed(key)) {
              throw StateError('verification');
            }
            await gFFI.serverModel.setVerificationMethod(value);
            await gFFI.serverModel.updatePasswordModel();
          } else if (key == 'temporary-password-length') {
            if (!['6', '8', '10'].contains(value)) {
              throw StateError('otp_length');
            }
            await gFFI.serverModel.setTemporaryPasswordLength(value);
            await gFFI.serverModel.updatePasswordModel();
          } else if (key == kOptionAllowNumericOneTimePassword) {
            if (isOptionFixed(key)) {
              throw StateError('fixed');
            }
            await mainSetBoolOption(key, value == 'Y');
            await gFFI.serverModel.updatePasswordModel();
          } else if (key == kOptionDirectServer ||
              key == kOptionKeepAwakeDuringIncomingSessions) {
            if (isOptionFixed(key)) {
              throw StateError('fixed');
            }
            await mainSetBoolOption(key, value == 'Y');
          } else if (key == kOptionEnableLanDiscovery) {
            if (isOptionFixed(key)) {
              throw StateError('fixed');
            }
            // UI sends deny_lan = true -> enable-lan-discovery = false
            await mainSetBoolOption(key, value != 'Y');
          } else if (key == kOptionDirectAccessPort) {
            if (isOptionFixed(key)) {
              throw StateError('fixed');
            }
            final port = int.tryParse(value);
            if (value.isNotEmpty &&
                (port == null || port < 1 || port > 65535)) {
              reply.addAll({'error': true, 'text': '端口号须在 1–65535 之间'});
              return;
            }
            await bind.mainSetOption(key: key, value: value);
            reply['text'] = '已保存直连端口';
          } else if (_permissionToggles.any((p) => p.$1 == key)) {
            if (isOptionFixed(key)) {
              throw StateError('fixed');
            }
            await mainSetBoolOption(key, value == 'Y');
          } else {
            throw StateError('securityOption');
          }
          break;
        case 'setPermanentPassword':
          if (!_canChange ||
              bind.isOutgoingOnly() ||
              isChangePermanentPasswordDisabled() ||
              (bind.mainIsInstalled() && !_securityUnlocked)) {
            throw StateError('locked');
          }
          final pass = (msg['password'] as String? ?? '').trim();
          if (pass.isNotEmpty) {
            final hasUpper = RegExp(r'[A-Z]').hasMatch(pass);
            final hasLower = RegExp(r'[a-z]').hasMatch(pass);
            final hasDigit = RegExp(r'[0-9]').hasMatch(pass);
            if (pass.length < 8 || !hasUpper || !hasLower || !hasDigit) {
              reply.addAll({
                'error': true,
                'text': '固定密码需至少 8 位，且包含大小写字母与数字',
              });
              return;
            }
          }
          final ok =
              await bind.mainSetPermanentPasswordWithResult(password: pass);
          if (!ok) {
            reply.addAll({'error': true, 'text': '设置固定密码失败'});
            return;
          }
          await gFFI.serverModel.updatePasswordModel();
          reply['text'] = pass.isEmpty ? '已清除固定密码' : '固定密码已更新';
          break;
        case 'saveNetwork':
          if (!_canChange || (bind.mainIsInstalled() && !_securityUnlocked)) {
            throw StateError('locked');
          }
          final idSrv = (msg['id_server'] as String? ?? '').trim();
          final relaySrv = (msg['relay_server'] as String? ?? '').trim();
          final apiSrv = (msg['api_server'] as String? ?? '').trim();
          final srvKey = (msg['key'] as String? ?? '').trim();
          final errs = [RxString(''), RxString(''), RxString('')];
          final ok = await setServerConfig(
            null,
            errs,
            ServerConfig(
              idServer: idSrv,
              relayServer: relaySrv,
              apiServer: apiSrv,
              key: srvKey,
            ),
          );
          if (!ok) {
            final firstErr = errs
                .map((e) => e.value.trim())
                .firstWhere((e) => e.isNotEmpty, orElse: () => '服务器配置无效');
            reply.addAll({'error': true, 'text': firstErr});
            return;
          }
          reply['text'] = idSrv.isEmpty && relaySrv.isEmpty && srvKey.isEmpty
              ? '已恢复默认服务器配置'
              : '网络服务器配置已保存';
          break;
        case 'networkToggle':
          if (!_canChange ||
              (bind.mainIsInstalled() && !_securityUnlocked) ||
              msg['enabled'] is! bool ||
              isOptionFixed(key)) {
            throw StateError('networkToggle');
          }
          final enabled = msg['enabled'] as bool;
          if (key == kOptionAllowWebSocket) {
            await mainSetBoolOption(key, enabled);
          } else if (key == kOptionDisableUdp) {
            await bind.mainSetOption(key: key, value: enabled ? 'Y' : 'N');
          } else {
            throw StateError('networkToggle');
          }
          break;
        case 'saveProxy':
          if (!_canChange || (bind.mainIsInstalled() && !_securityUnlocked)) {
            throw StateError('locked');
          }
          final host = (msg['host'] as String? ?? '').trim();
          final user = (msg['user'] as String? ?? '').trim();
          final pass = (msg['pass'] as String? ?? '').trim();
          if (host.isNotEmpty) {
            final domainPort =
                host.contains('://') ? host.split('://')[1] : host;
            final err = await bind.mainTestIfValidServer(
              server: domainPort,
              testWithProxy: false,
            );
            if (err.isNotEmpty) {
              reply.addAll({'error': true, 'text': translate(err)});
              return;
            }
          }
          await bind.mainSetSocks(proxy: host, username: user, password: pass);
          reply['text'] = host.isEmpty ? '已清除代理设置' : '代理设置已保存';
          break;
        case 'accountPortal':
          if (bind.isDisableAccount()) throw StateError('disabled');
          if (!await gpui_url.launchUrl(Uri.parse('@BURGER_PORTAL@'),
              mode: gpui_url.LaunchMode.externalApplication)) {
            throw StateError('无法打开账户中心');
          }
          break;
        case 'emailCode':
          await gFFI.userModel.sendBurgerCode(msg['email'] as String);
          reply['text'] = '验证码已发送，5 分钟内有效';
          break;
        case 'login':
          await gFFI.userModel.loginBurgerEmail(msg['email'] as String, msg['code'] as String);
          reply['text'] = '登录成功';
          break;
        case 'logout':
          if (!gFFI.userModel.isLogin) {
            break;
          }
          await gFFI.userModel.logOut();
          reply['text'] = '已退出登录';
          break;
        case 'bitrate':
          final amount = int.tryParse(value);
          if (!_canChange ||
              bind.isIncomingOnly() ||
              isOptionFixed('custom_image_quality') ||
              amount == null ||
              amount < kMinQuality ||
              amount > kMaxMoreQuality) {
            throw StateError('quality');
          }
          await bind.mainSetUserDefaultOption(
            key: 'custom_image_quality',
            value: amount.toString(),
          );
          break;
        case 'setting':
          if (!_canChange ||
              choices[key]?.contains(value) != true ||
              isOptionFixed(key)) {
            throw StateError('setting');
          }
          if (key == kCommConfKeyTheme) {
            await MyTheme.changeDarkMode(ThemeMode.values.byName(value));
          } else {
            if (bind.isIncomingOnly()) {
              throw StateError('incoming');
            }
            await bind.mainSetUserDefaultOption(key: key, value: value);
          }
          break;
        case 'check':
          if (_appliedPortablePage.isNotEmpty) {
            reply['text'] = '原 EXE 已更新，退出后重新打开即可';
            break;
          }
          final result = await triggerManualUpdateCheck();
          reply['error'] = result == null;
          reply['text'] = result == null
              ? '检查更新超时'
              : result.isEmpty
                  ? '已是最新版本'
                  : '发现新版本 ${bind.mainGetNewVersion()}';
          break;
        case 'update_cancel':
        case 'update_close':
          if (_updatePhase != 'installing') _resetUpdate();
          break;
        case 'update_install':
          unawaited(_installUpdate());
          break;
        case 'update':
          if (stateGlobal.updateUrl.value.isEmpty) {
            reply['text'] = '已是最新版本';
            break;
          }
          if (_portableLauncher || bind.mainIsInstalled()) {
            _beginUpdate(stateGlobal.updateUrl.value);
          } else {
            reply.addAll({'error': true, 'text': '请从下载的 Burger Remote EXE 启动更新'});
          }
          break;
        case 'advanced':
          if (!_canChange) {
            throw StateError('disabled');
          }
          _auxiliary = true;
          {
            final tabName = msg['tab'] as String? ?? '';
            final target = switch (tabName) {
              'safety' => gpui_settings.SettingsTabKey.safety,
              'network' => gpui_settings.SettingsTabKey.network,
              'display' => gpui_settings.SettingsTabKey.display,
              'account' => gpui_settings.SettingsTabKey.account,
              'printer' => gpui_settings.SettingsTabKey.printer,
              'about' => gpui_settings.SettingsTabKey.about,
              _ => gpui_settings.DesktopSettingPage.tabKeys.first,
            };
            gpui_settings.DesktopSettingPage.switch2page(target);
          }
          await windowOnTop(null);
          break;
        case 'install':
          if (bind.isDisableInstallation() || bind.mainIsInstalled()) {
            throw StateError('disabled');
          }
          await rustDeskWinManager.closeAllSubWindows();
          if (!bind.mainGotoInstall()) {
            throw StateError('install');
          }
          break;
        default:
          throw StateError('unsupported');
      }
    } on gpui_hbbs.RequestException catch (e) {
      reply.addAll({
        'error': true,
        'text': e.cause.isNotEmpty ? e.cause : '请求失败 (${e.statusCode})',
      });
    } catch (_) {
      reply.addAll({'error': true, 'text': '操作未完成，请重试'});
    } finally {
      if (_process == sender && active) {
        _write(reply);
        // Opening a remote engine changes no home settings. Its peer event
        // and the periodic refresh will deliver any new state.
        if (op != 'connect') unawaited(_refresh());
      }
    }
  }
}

// The Flutter host already has an active engine when the separate shell fails.
// Keep the same access checks as GPUI, including the local-input check.
class _BurgerRecoveryHome extends StatefulWidget {
  const _BurgerRecoveryHome();
  @override
  State<_BurgerRecoveryHome> createState() => _BurgerRecoveryHomeState();
}

class _BurgerRecoveryHomeState extends State<_BurgerRecoveryHome> with WindowListener {
  final _peer = TextEditingController();
  Timer? _hide;
  Timer? _poll;
  String _password = '';
  String _notice = '';
  bool _busy = false;
  bool _canReveal = false;
  int _epoch = 0;

  @override
  void initState() {
    super.initState();
    windowManager.addListener(this);
    _canReveal = burgerDesktop._passwordAllowed;
    _poll = Timer.periodic(const Duration(seconds: 1), (_) {
      final allowed = burgerDesktop._passwordAllowed;
      if (allowed != _canReveal) {
        _conceal();
        setState(() => _canReveal = allowed);
      }
    });
  }

  void _conceal() {
    ++_epoch;
    _hide?.cancel();
    if (mounted && _password.isNotEmpty) setState(() => _password = '');
  }

  @override
  void onWindowBlur() => _conceal();

  @override
  void dispose() {
    ++_epoch;
    windowManager.removeListener(this);
    _hide?.cancel();
    _poll?.cancel();
    _peer.dispose();
    super.dispose();
  }

  Future<void> _run(Future<void> Function() action, {bool check = true}) async {
    if (_busy) return;
    _conceal();
    setState(() { _busy = true; _notice = ''; });
    try {
      if (check && !await burgerDesktop._allowed()) {
        if (mounted) setState(() => _notice = '请在本机操作');
        return;
      }
      if (mounted && burgerDesktop.launchFailed.value) await action();
    } catch (_) {
      if (mounted) setState(() => _notice = '操作未完成，请重试');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  void _reveal() {
    if (_password.isNotEmpty) { _conceal(); return; }
    _run(() async {
      final request = _epoch;
      if (!burgerDesktop._passwordAllowed) return;
      final value = await bind.mainGetTemporaryPassword();
      if (!mounted || request != _epoch || !burgerDesktop._passwordAllowed) return;
      if (value.isEmpty || value == '-') {
        setState(() => _notice = '一次性密码暂不可用');
        return;
      }
      setState(() => _password = value);
      _hide = Timer(const Duration(seconds: 15), _conceal);
    });
  }

  void _connect() {
    final id = _peer.text.trim().replaceAll(' ', '');
    if (id.isEmpty || id.length > 256 || id.contains(RegExp(r'[\x00-\x1f]'))) {
      setState(() => _notice = '请输入远程设备 ID');
      return;
    }
    _run(() async {
      if (!bind.isIncomingOnly()) await connect(context, id);
    });
  }

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    final label = theme.textTheme.bodySmall;
    return Center(child: SingleChildScrollView(
      padding: const EdgeInsets.all(24),
      child: ConstrainedBox(constraints: const BoxConstraints(maxWidth: 440),
        child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Row(children: [
            Expanded(child: Text('Burger Remote', style: theme.textTheme.titleLarge)),
            Text('兼容模式', style: label),
          ]),
          if (!bind.isOutgoingOnly()) ...[
            const SizedBox(height: 24),
            Text('本机 ID', style: label),
            Row(children: [
              Expanded(child: ValueListenableBuilder<TextEditingValue>(
                valueListenable: gFFI.serverModel.serverId,
                builder: (_, value, __) => SelectableText(value.text,
                    style: theme.textTheme.headlineSmall),
              )),
              IconButton(tooltip: '复制本机 ID', icon: const Icon(Icons.copy, size: 19),
                onPressed: _busy ? null : () => _run(() async {
                  final id = await bind.mainGetMyId();
                  if (id.isEmpty || bind.isOutgoingOnly()) return;
                  await Clipboard.setData(ClipboardData(text: id));
                  if (mounted) setState(() => _notice = '已复制本机 ID');
                }, check: false)),
            ]),
            if (_canReveal) Row(children: [
              Text('一次性密码', style: label),
              const SizedBox(width: 12),
              Expanded(child: Text(_password.isEmpty ? '••••••' : _password)),
              TextButton(onPressed: _busy ? null : _reveal,
                  child: Text(_password.isEmpty ? '显示' : '隐藏')),
            ]),
            Obx(() => Get.find<RxBool>(tag: 'stop-service').value
                ? const Text('远控服务已停止') : const SizedBox.shrink()),
          ],
          if (!bind.isIncomingOnly()) ...[
            const SizedBox(height: 20),
            Row(children: [
              Expanded(child: TextField(controller: _peer, onSubmitted: (_) => _connect(),
                  decoration: const InputDecoration(hintText: '远程设备 ID',
                      border: OutlineInputBorder(), isDense: true))),
              const SizedBox(width: 10),
              FilledButton(onPressed: _busy ? null : _connect, child: const Text('连接')),
            ]),
          ],
          if (_notice.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 8), child: Text(_notice)),
          const SizedBox(height: 22),
          const Divider(),
          Row(children: [
            Expanded(child: ValueListenableBuilder<String>(
              valueListenable: burgerDesktop._failure,
              builder: (_, value, __) => Text(value, style: label),
            )),
            TextButton(onPressed: _busy ? null : () => _run(() async {
              burgerDesktop._preferSoftware = false;
              if (await burgerDesktop.showOrRestart()) {
                await rustDeskWinManager.registerActiveWindow(kWindowMainId);
              }
            }, check: false), child: Text(_busy ? '请稍候' : '重试主界面')),
          ]),
        ]),
      ),
    ));
  }
}
'''

GPUI_CARGO_LOCK = (
    "eNrMvdtuY8mSJfieXxHIfqzDKL9fBmiggEY/9EsPMDOYl8KB4O5mLvEERSpJKm5fP8s2SYkiuSlF5GZhsupkiqQu293NzdZyN1v2"
    "3z79Pw/zzac+X/An/Lc8b1ePZTtvZbH48ek/7nnJ67Jl+lR/fPofZX2/+vzHf/v0v7byrcsV/rPc8pLwcV+tPz2W5XNZfGKab+fL"
    "+89/fOX1Zr5afvrvn9wff/znfz6V9qXc8z//+ceyPDLe/bMQrc1ivuQ/j773T/XZuM/mzz82q+d1G75vzffzzXb9498ettunzf/x"
    "7/9+P98+PNfPbfX47+vnzXa2KMv7f2/yoJvP89Vsjkf6/ucf7YHbl83zo/wK6pVNjOxDsTEopVKMKisqCS+Dqs6ZWAp5q9gqk8g5"
    "VrV3dj3lopv+8w/iJxnqss15g9/4n398+vN+/riY//mPP/45NrwFr82bsZnP6rOeeGjWKK2zj7m3QrkZnZLrvrkUNOmgoyPFKhgv"
    "/zMhdK86h5STdapU7uXPkafnzcmypM9u4kevOuQeSyAXnTE2FFWUat7pmpzPWZMqzVn2LiSrS9fG5ehtqa7ZUmxRF1el9fvZvGNZ"
    "8OX86YHXuy+fnjuX7fMaw5LXP3m9mv/kK6v3UDYPZzOgpzZMX7TvOuZGQTXnk6uppOZzyINBNhcMDLebVqJqClapos7BlWhriSX6"
    "d6dgtcRzrMuSVo/DG6tl47vGi8Xwaj+8u+GRXiamrZ5+XJuZ1ayt1mUzx48cT5D+rD/biecncVBkncW/SsgupkIqZ9t1NjaRoZ5j"
    "8yoqlYs31Tat4FUaxR5qq1mHi/PzyI/tYX1lhIv5/ZJp9pXbiQWEyfcAtZSVTa6loEy3NqcY4FGTsi1HeCSTOz41pZaMQdmMQVIt"
    "ikhHHUOuFwfIfz2X7eraCJcE+6fZ9ieVbTkZpJ7cR3HGP9jWxrputdVVqdq0bcaQCgx77z2aQLoGq1NpkavB2HKstbrOXf15dRR3"
    "mx+bLT/ePa1XT7zezs88l/7spzZLnTkanamS08rZ0kzMVcOrqm64Y02j9sEhwsROgQssMYqfjswBY7wcTxbz2q4t2Y+H1beTDac+"
    "5zy1U1YhuqKJmFuNSucYk+bsPLGrtqbea9C9ZIsd57FErbvklY0SSK1Wo2u1rvPtuqx/nIzATW5seHKjsEuUCYgZtvugK5Hq2jN1"
    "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"
)
# END GPUI DESKTOP


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
