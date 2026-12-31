#!/usr/bin/env python3
"""Apply Burger Remote v1.5.10 customizations to RustDesk 1.5.5 before building:
1. Bump version to 1.5.10 (Cargo.toml, Cargo.lock, pubspec.yaml, portable) for clean semver auto-updates.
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
            px = (0, 0, 0, 0)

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


def _encode_png(width: int, height: int, rgba: bytes) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    raw = bytearray()
    stride = width * 4
    for y in range(height):
        raw.append(0)  # Filter type 0 (None)
        raw.extend(rgba[y * stride : (y + 1) * stride])

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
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
    # D. Desktop Home Left Rail (gui-craft: zero left stripes, cut prose walls,
    #    1:1 skeleton placeholders, full-row click-to-copy, soft dismissible alert)
    # -------------------------------------------------------------------------
    desktop_home = pathlib.Path("flutter/lib/desktop/pages/desktop_home_page.dart")
    replace_exact(
        desktop_home,
        "import 'dart:async';",
        "import 'dart:async';\nimport 'dart:ui' show FontFeature;",
        "desktop_home_import_font_feature",
    )
    replace_exact(
        desktop_home,
        "const borderColor = Color(0xFF2F65BA);",
        "const borderColor = MyTheme.accent;",
        "desktop_home_border_color",
    )
    replace_exact(
        desktop_home,
        """      Align(
        alignment: Alignment.center,
        child: loadLogo(),
      ),
      buildTip(context),""",
        """      buildBrandHeader(context),
      Align(
        alignment: Alignment.center,
        child: loadLogo(),
      ),
      buildTip(context),""",
        "desktop_home_insert_brand_header",
    )
    replace_exact(
        desktop_home,
        """      child: Container(
        width: isIncomingOnly ? 280.0 : 200.0,
        color: Theme.of(context).colorScheme.background,
        child: Stack(
          children: [
            Column(
              children: [
                SingleChildScrollView(
                  controller: _leftPaneScrollController,
                  child: Column(
                    key: _childKey,
                    children: children,
                  ),
                ),
                Expanded(child: Container())
              ],
            ),""",
        """      child: Container(
        width: isIncomingOnly ? 280.0 : 240.0,
        color: Theme.of(context).colorScheme.background,
        child: Stack(
          children: [
            Column(
              children: [
                Expanded(
                  child: SingleChildScrollView(
                    controller: _leftPaneScrollController,
                    child: Column(
                      key: _childKey,
                      crossAxisAlignment: CrossAxisAlignment.stretch,
                      children: children,
                    ),
                  ),
                ),
                if (!isIncomingOnly) buildLeftFooter(context),
              ],
            ),""",
        "desktop_home_left_rail_structure",
    )

    replace_exact(
        desktop_home,
        """  buildIDBoard(BuildContext context) {
    final model = gFFI.serverModel;
    return Container(
      margin: const EdgeInsets.only(left: 20, right: 11),
      height: 57,
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.baseline,
        textBaseline: TextBaseline.alphabetic,
        children: [
          Container(
            width: 2,
            decoration: const BoxDecoration(color: MyTheme.accent),
          ).marginOnly(top: 5),
          Expanded(
            child: Padding(
              padding: const EdgeInsets.only(left: 7),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Container(
                    height: 25,
                    child: Row(
                      mainAxisAlignment: MainAxisAlignment.spaceBetween,
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          translate("ID"),
                          style: TextStyle(
                              fontSize: 14,
                              color: Theme.of(context)
                                  .textTheme
                                  .titleLarge
                                  ?.color
                                  ?.withOpacity(0.5)),
                        ).marginOnly(top: 5),
                        buildPopupMenu(context)
                      ],
                    ),
                  ),
                  Flexible(
                    child: GestureDetector(
                      onDoubleTap: () {
                        Clipboard.setData(
                            ClipboardData(text: model.serverId.text));
                        showToast(translate("Copied"));
                      },
                      child: TextFormField(
                        controller: model.serverId,
                        readOnly: true,
                        decoration: InputDecoration(
                          border: InputBorder.none,
                          contentPadding: EdgeInsets.only(top: 10, bottom: 10),
                        ),
                        style: TextStyle(
                          fontSize: 22,
                        ),
                      ).workaroundFreezeLinuxMint(),
                    ),
                  )
                ],
              ),
            ),
          ),
        ],
      ),
    );
  }""",
        """  Widget buildBrandHeader(BuildContext context) {
    final isDark = Theme.of(context).brightness == Brightness.dark;
    final hairline = isDark ? const Color(0xFF282834) : const Color(0xFFE2DAD0);
    final accentColor = isDark ? MyTheme.accent : MyTheme.accentLight;
    final fgColor = isDark ? const Color(0xFFF5F4FB) : const Color(0xFF1C1A22);
    return Container(
      height: 54,
      padding: const EdgeInsets.symmetric(horizontal: 14),
      decoration: BoxDecoration(
        border: Border(bottom: BorderSide(color: hairline, width: 1)),
      ),
      child: Row(
        children: [
          loadIcon(24),
          const SizedBox(width: 9),
          Expanded(
            child: RichText(
              overflow: TextOverflow.ellipsis,
              text: TextSpan(
                style: TextStyle(
                  fontSize: 14,
                  fontWeight: FontWeight.w800,
                  letterSpacing: 0.6,
                  color: fgColor,
                ),
                children: [
                  const TextSpan(text: 'BURGER '),
                  TextSpan(
                    text: 'REMOTE',
                    style: TextStyle(color: accentColor),
                  ),
                ],
              ),
            ),
          ),
          if (!bind.isDisableSettings()) buildPopupMenu(context),
        ],
      ),
    );
  }

  Widget buildLeftFooter(BuildContext context) {
    final isDark = Theme.of(context).brightness == Brightness.dark;
    final hairline = isDark ? const Color(0xFF282834) : const Color(0xFFE2DAD0);
    final muted = isDark ? const Color(0xFF7B7A8C) : const Color(0xFF8A8596);
    final accentColor = isDark ? MyTheme.accent : MyTheme.accentLight;
    return Container(
      height: 36,
      padding: const EdgeInsets.symmetric(horizontal: 14),
      decoration: BoxDecoration(
        border: Border(top: BorderSide(color: hairline, width: 1)),
      ),
      child: Row(
        children: [
          Text(
            'v""" + version + """',
            style: TextStyle(
              fontSize: 12,
              color: muted,
              fontFeatures: const [FontFeature.tabularFigures()],
            ),
          ),
          const Spacer(),
          InkWell(
            borderRadius: BorderRadius.circular(6),
            onTap: () async {
              final url = await triggerManualUpdateCheck();
              if (url != null && url.isNotEmpty && mounted) {
                setState(() {
                  isCardClosed = false;
                });
              }
            },
            child: Padding(
              padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 3),
              child: Text(
                '检查更新',
                style: TextStyle(
                  fontSize: 12,
                  color: accentColor,
                  fontWeight: FontWeight.w500,
                ),
              ),
            ),
          ),
        ],
      ),
    );
  }

  buildIDBoard(BuildContext context) {
    final model = gFFI.serverModel;
    final isDark = Theme.of(context).brightness == Brightness.dark;
    final wellBg = isDark ? const Color(0xFF121218) : const Color(0xFFFAF8F5);
    final wellBorder =
        isDark ? const Color(0xFF2C2C38) : const Color(0xFFE2DAD0);
    final labelColor =
        isDark ? const Color(0xFF8F8E9F) : const Color(0xFF736F80);
    final valueColor =
        isDark ? const Color(0xFFF5F4FB) : const Color(0xFF1C1A22);

    return Padding(
      padding: const EdgeInsets.fromLTRB(14, 14, 14, 0),
      child: ValueListenableBuilder<TextEditingValue>(
        valueListenable: model.serverId,
        builder: (context, val, _) {
          final idText = val.text.trim();
          final hasId = idText.isNotEmpty;
          return Material(
            color: wellBg,
            shape: RoundedRectangleBorder(
              borderRadius: BorderRadius.circular(12),
              side: BorderSide(color: wellBorder, width: 1),
            ),
            clipBehavior: Clip.antiAlias,
            child: InkWell(
              onTap: hasId
                  ? () {
                      Clipboard.setData(ClipboardData(text: idText));
                      showToast(translate("Copied"));
                    }
                  : null,
              child: Container(
                height: 76,
                padding: const EdgeInsets.fromLTRB(12, 10, 10, 10),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    Row(
                      children: [
                        Tooltip(
                          message: translate("desk_tip"),
                          child: Text(
                            translate("ID"),
                            style: TextStyle(
                              fontSize: 12,
                              fontWeight: FontWeight.w500,
                              color: labelColor,
                            ),
                          ),
                        ),
                        const Spacer(),
                        Icon(
                          Icons.copy_rounded,
                          size: 14,
                          color: hasId ? labelColor : labelColor.withOpacity(0.35),
                        ),
                      ],
                    ),
                    Text(
                      hasId ? idText : '—',
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(
                        fontSize: 22,
                        fontWeight: FontWeight.w700,
                        letterSpacing: 1.0,
                        color: hasId ? valueColor : labelColor,
                        fontFeatures: const [FontFeature.tabularFigures()],
                      ),
                    ),
                  ],
                ),
              ),
            ),
          );
        },
      ),
    );
  }""",
        "desktop_home_id_board_gui_craft",
    )

    replace_exact(
        desktop_home,
        """  Widget buildPopupMenu(BuildContext context) {
    final textColor = Theme.of(context).textTheme.titleLarge?.color;
    RxBool hover = false.obs;
    return InkWell(
      onTap: DesktopTabPage.onAddSetting,
      child: Tooltip(
        message: translate('Settings'),
        child: Obx(
          () => CircleAvatar(
            radius: 15,
            backgroundColor: hover.value
                ? Theme.of(context).scaffoldBackgroundColor
                : Theme.of(context).colorScheme.background,
            child: Icon(
              Icons.more_vert_outlined,
              size: 20,
              color: hover.value ? textColor : textColor?.withOpacity(0.5),
            ),
          ),
        ),
      ),
      onHover: (value) => hover.value = value,
    );
  }""",
        """  Widget buildPopupMenu(BuildContext context) {
    final isDark = Theme.of(context).brightness == Brightness.dark;
    final muted = isDark ? const Color(0xFF9C9BAE) : const Color(0xFF6B6778);
    final active = isDark ? const Color(0xFFF5F4FB) : const Color(0xFF1C1A22);
    RxBool hover = false.obs;
    return InkWell(
      borderRadius: BorderRadius.circular(8),
      onTap: DesktopTabPage.onAddSetting,
      onHover: (value) => hover.value = value,
      child: Tooltip(
        message: translate('Settings'),
        child: Obx(
          () => Container(
            width: 30,
            height: 30,
            decoration: BoxDecoration(
              color: hover.value
                  ? Theme.of(context).hoverColor
                  : Colors.transparent,
              borderRadius: BorderRadius.circular(8),
            ),
            child: Icon(
              Icons.settings_outlined,
              size: 18,
              color: hover.value ? active : muted,
            ),
          ),
        ),
      ),
    );
  }""",
        "desktop_home_settings_button",
    )

    replace_exact(
        desktop_home,
        """  buildPasswordBoard2(BuildContext context, ServerModel model) {
    RxBool refreshHover = false.obs;
    RxBool editHover = false.obs;
    final textColor = Theme.of(context).textTheme.titleLarge?.color;
    final showOneTime = model.approveMode != 'click' &&
        model.verificationMethod != kUsePermanentPassword;
    return Container(
      margin: EdgeInsets.only(left: 20.0, right: 16, top: 13, bottom: 13),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.baseline,
        textBaseline: TextBaseline.alphabetic,
        children: [
          Container(
            width: 2,
            height: 52,
            decoration: BoxDecoration(color: MyTheme.accent),
          ),
          Expanded(
            child: Padding(
              padding: const EdgeInsets.only(left: 7),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  AutoSizeText(
                    translate("One-time Password"),
                    style: TextStyle(
                        fontSize: 14, color: textColor?.withOpacity(0.5)),
                    maxLines: 1,
                  ),
                  Row(
                    children: [
                      Expanded(
                        child: GestureDetector(
                          onDoubleTap: () {
                            if (showOneTime) {
                              Clipboard.setData(
                                  ClipboardData(text: model.serverPasswd.text));
                              showToast(translate("Copied"));
                            }
                          },
                          child: TextFormField(
                            controller: model.serverPasswd,
                            readOnly: true,
                            decoration: InputDecoration(
                              border: InputBorder.none,
                              contentPadding:
                                  EdgeInsets.only(top: 14, bottom: 10),
                            ),
                            style: TextStyle(fontSize: 15),
                          ).workaroundFreezeLinuxMint(),
                        ),
                      ),
                      if (showOneTime)
                        AnimatedRotationWidget(
                          onPressed: () => bind.mainUpdateTemporaryPassword(),
                          child: Tooltip(
                            message: translate('Refresh Password'),
                            child: Obx(() => RotatedBox(
                                quarterTurns: 2,
                                child: Icon(
                                  Icons.refresh,
                                  color: refreshHover.value
                                      ? textColor
                                      : Color(0xFFDDDDDD),
                                  size: 22,
                                ))),
                          ),
                          onHover: (value) => refreshHover.value = value,
                        ).marginOnly(right: 8, top: 4),
                      if (!bind.isDisableSettings())
                        InkWell(
                          child: Tooltip(
                            message: translate('Change Password'),
                            child: Obx(
                              () => Icon(
                                Icons.edit,
                                color: editHover.value
                                    ? textColor
                                    : Color(0xFFDDDDDD),
                                size: 22,
                              ).marginOnly(right: 8, top: 4),
                            ),
                          ),
                          onTap: () => DesktopSettingPage.switch2page(
                              SettingsTabKey.safety),
                          onHover: (value) => editHover.value = value,
                        ),
                    ],
                  ),
                ],
              ),
            ),
          ),
        ],
      ),
    );
  }""",
        """  buildPasswordBoard2(BuildContext context, ServerModel model) {
    RxBool refreshHover = false.obs;
    RxBool editHover = false.obs;
    final isDark = Theme.of(context).brightness == Brightness.dark;
    final wellBg = isDark ? const Color(0xFF121218) : const Color(0xFFFAF8F5);
    final wellBorder =
        isDark ? const Color(0xFF2C2C38) : const Color(0xFFE2DAD0);
    final labelColor =
        isDark ? const Color(0xFF8F8E9F) : const Color(0xFF736F80);
    final valueColor =
        isDark ? const Color(0xFFF5F4FB) : const Color(0xFF1C1A22);
    final showOneTime = model.approveMode != 'click' &&
        model.verificationMethod != kUsePermanentPassword;

    return Padding(
      padding: const EdgeInsets.fromLTRB(14, 10, 14, 0),
      child: ValueListenableBuilder<TextEditingValue>(
        valueListenable: model.serverPasswd,
        builder: (context, val, _) {
          final pwText = val.text.trim();
          final canCopy = showOneTime && pwText.isNotEmpty;
          return Material(
            color: wellBg,
            shape: RoundedRectangleBorder(
              borderRadius: BorderRadius.circular(12),
              side: BorderSide(color: wellBorder, width: 1),
            ),
            clipBehavior: Clip.antiAlias,
            child: InkWell(
              onTap: canCopy
                  ? () {
                      Clipboard.setData(ClipboardData(text: pwText));
                      showToast(translate("Copied"));
                    }
                  : null,
              child: Container(
                height: 76,
                padding: const EdgeInsets.fromLTRB(12, 8, 8, 10),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  mainAxisAlignment: MainAxisAlignment.spaceBetween,
                  children: [
                    Row(
                      children: [
                        Expanded(
                          child: AutoSizeText(
                            translate("One-time Password"),
                            maxLines: 1,
                            style: TextStyle(
                              fontSize: 12,
                              fontWeight: FontWeight.w500,
                              color: labelColor,
                            ),
                          ),
                        ),
                        if (showOneTime)
                          AnimatedRotationWidget(
                            onPressed: () =>
                                bind.mainUpdateTemporaryPassword(),
                            child: Tooltip(
                              message: translate('Refresh Password'),
                              child: Obx(() => Padding(
                                    padding: const EdgeInsets.all(4),
                                    child: RotatedBox(
                                      quarterTurns: 2,
                                      child: Icon(
                                        Icons.refresh_rounded,
                                        color: refreshHover.value
                                            ? valueColor
                                            : labelColor,
                                        size: 16,
                                      ),
                                    ),
                                  )),
                            ),
                            onHover: (value) => refreshHover.value = value,
                          ),
                        if (!bind.isDisableSettings())
                          InkWell(
                            borderRadius: BorderRadius.circular(6),
                            onTap: () => DesktopSettingPage.switch2page(
                                SettingsTabKey.safety),
                            onHover: (value) => editHover.value = value,
                            child: Tooltip(
                              message: translate('Change Password'),
                              child: Obx(
                                () => Padding(
                                  padding: const EdgeInsets.all(4),
                                  child: Icon(
                                    Icons.edit_outlined,
                                    color: editHover.value
                                        ? valueColor
                                        : labelColor,
                                    size: 16,
                                  ),
                                ),
                              ),
                            ),
                          ),
                      ],
                    ),
                    Text(
                      pwText.isEmpty ? '—' : pwText,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(
                        fontSize: 16,
                        fontWeight: FontWeight.w600,
                        letterSpacing: 0.8,
                        color: canCopy ? valueColor : labelColor,
                        fontFeatures: const [FontFeature.tabularFigures()],
                      ),
                    ),
                  ],
                ),
              ),
            ),
          );
        },
      ),
    );
  }""",
        "desktop_home_password_board_gui_craft",
    )

    # Cut redundant explanatory prose wall (Rule 2)
    replace_exact(
        desktop_home,
        """  buildTip(BuildContext context) {
    final isOutgoingOnly = bind.isOutgoingOnly();
    return Padding(
      padding:
          const EdgeInsets.only(left: 20.0, right: 16, top: 16.0, bottom: 5),
      child: Column(
        mainAxisAlignment: MainAxisAlignment.start,
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Column(
            children: [
              if (!isOutgoingOnly)
                Align(
                  alignment: Alignment.centerLeft,
                  child: Text(
                    translate("Your Desktop"),
                    style: Theme.of(context).textTheme.titleLarge,
                  ),
                ),
            ],
          ),
          SizedBox(
            height: 10.0,
          ),
          if (!isOutgoingOnly)
            Text(
              translate("desk_tip"),
              overflow: TextOverflow.clip,
              style: Theme.of(context).textTheme.bodySmall,
            ),
          if (isOutgoingOnly)
            Text(
              translate("outgoing_only_desk_tip"),
              overflow: TextOverflow.clip,
              style: Theme.of(context).textTheme.bodySmall,
            ),
        ],
      ),
    );
  }""",
        """  buildTip(BuildContext context) {
    if (bind.isOutgoingOnly()) {
      return Padding(
        padding: const EdgeInsets.fromLTRB(14, 14, 14, 4),
        child: Text(
          translate("outgoing_only_desk_tip"),
          style: Theme.of(context).textTheme.bodySmall,
        ),
      );
    }
    return const SizedBox.shrink();
  }""",
        "desktop_home_cut_redundant_prose",
    )

    # Replace screaming pink/magenta billboard card with soft-tinted dismissible banner
    replace_exact(
        desktop_home,
        """    return Stack(
      children: [
        Container(
          margin: EdgeInsets.fromLTRB(
              0, marginTop, 0, bind.isIncomingOnly() ? marginTop : 0),
          child: Container(
              decoration: BoxDecoration(
                  gradient: LinearGradient(
                begin: Alignment.centerLeft,
                end: Alignment.centerRight,
                colors: [
                  Color.fromARGB(255, 226, 66, 188),
                  Color.fromARGB(255, 244, 114, 124),
                ],
              )),
              padding: EdgeInsets.all(20),
              child: Column(
                  mainAxisAlignment: MainAxisAlignment.start,
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: (title.isNotEmpty
                          ? <Widget>[
                              Center(
                                  child: Text(
                                translate(title),
                                style: TextStyle(
                                    color: Colors.white,
                                    fontWeight: FontWeight.bold,
                                    fontSize: 15),
                              ).marginOnly(bottom: 6)),
                            ]
                          : <Widget>[]) +
                      <Widget>[
                        if (content.isNotEmpty)
                          Text(
                            translate(content),
                            style: TextStyle(
                                height: 1.5,
                                color: Colors.white,
                                fontWeight: FontWeight.normal,
                                fontSize: 13),
                          ).marginOnly(bottom: 20)
                      ] +
                      (btnText.isNotEmpty
                          ? <Widget>[
                              Row(
                                  mainAxisAlignment: MainAxisAlignment.center,
                                  children: [
                                    FixedWidthButton(
                                      width: 150,
                                      padding: 8,
                                      isOutline: true,
                                      text: translate(btnText),
                                      textColor: Colors.white,
                                      borderColor: Colors.white,
                                      textSize: 20,
                                      radius: 10,
                                      onTap: onPressed,
                                    )
                                  ])
                            ]
                          : <Widget>[]) +
                      (help != null
                          ? <Widget>[
                              Center(
                                  child: InkWell(
                                      onTap: () async =>
                                          await launchUrl(Uri.parse(link!)),
                                      child: Text(
                                        translate(help),
                                        style: TextStyle(
                                            decoration:
                                                TextDecoration.underline,
                                            color: Colors.white,
                                            fontSize: 12),
                                      )).marginOnly(top: 6)),
                            ]
                          : <Widget>[]))),
        ),
        if (closeButton != null && closeButton == true)
          Positioned(
            top: 18,
            right: 0,
            child: IconButton(
              icon: Icon(
                Icons.close,
                color: Colors.white,
                size: 20,
              ),
              onPressed: closeCard,
            ),
          ),
      ],
    );""",
        """    final isDark = Theme.of(context).brightness == Brightness.dark;
    final tintBg = isDark ? const Color(0xFF281E18) : const Color(0xFFFFF4EC);
    final tintBorder = isDark
        ? MyTheme.accent.withOpacity(0.45)
        : MyTheme.accentLight.withOpacity(0.35);
    final titleColor = isDark ? MyTheme.accent : MyTheme.accentLight;
    final bodyColor =
        isDark ? const Color(0xFFE7E4EE) : const Color(0xFF332F3B);

    return Container(
      margin: EdgeInsets.fromLTRB(
          14, marginTop > 14 ? 14 : marginTop, 14, bind.isIncomingOnly() ? 14 : 0),
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: tintBg,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: tintBorder, width: 1),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          if (title.isNotEmpty || (closeButton ?? false))
            Row(
              children: [
                Icon(Icons.info_outline_rounded, size: 15, color: titleColor),
                const SizedBox(width: 6),
                Expanded(
                  child: Text(
                    title.isNotEmpty ? translate(title) : '提示',
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: TextStyle(
                      color: titleColor,
                      fontWeight: FontWeight.w600,
                      fontSize: 12.5,
                    ),
                  ),
                ),
                if (closeButton == true)
                  InkWell(
                    borderRadius: BorderRadius.circular(6),
                    onTap: closeCard,
                    child: Padding(
                      padding: const EdgeInsets.all(2),
                      child: Icon(Icons.close_rounded,
                          size: 16, color: bodyColor.withOpacity(0.7)),
                    ),
                  ),
              ],
            ).marginOnly(bottom: 6),
          if (content.isNotEmpty)
            Text(
              translate(content),
              style: TextStyle(
                height: 1.4,
                color: bodyColor,
                fontSize: 12.5,
              ),
            ).marginOnly(bottom: btnText.isNotEmpty ? 10 : 0),
          if (btnText.isNotEmpty)
            SizedBox(
              width: double.infinity,
              height: 34,
              child: ElevatedButton(
                onPressed: onPressed,
                style: ElevatedButton.styleFrom(
                  padding: const EdgeInsets.symmetric(horizontal: 12),
                ),
                child: Text(translate(btnText),
                    style: const TextStyle(fontSize: 13)),
              ),
            ),
          if (help != null && link != null)
            Center(
              child: InkWell(
                onTap: () async => await launchUrl(Uri.parse(link)),
                child: Text(
                  translate(help),
                  style: TextStyle(
                    decoration: TextDecoration.underline,
                    color: titleColor,
                    fontSize: 12,
                  ),
                ),
              ).marginOnly(top: 6),
            ),
        ],
      ),
    );""",
        "desktop_home_soft_dismissible_banner",
    )

    # -------------------------------------------------------------------------
    # E. Desktop Right Pane: Unified Single-Row Command Bar & Quiet Status Strip
    # -------------------------------------------------------------------------
    desktop_conn = pathlib.Path("flutter/lib/desktop/pages/connection_page.dart")
    replace_exact(
        desktop_conn,
        "import 'dart:async';",
        "import 'dart:async';\nimport 'dart:ui' show FontFeature;",
        "desktop_conn_import_font_feature",
    )
    replace_exact(
        desktop_conn,
        """  double get em => 14.0;
  double? get height => bind.isIncomingOnly() ? null : em * 3;""",
        """  double get em => 12.5;
  double? get height => bind.isIncomingOnly() ? null : 36.0;""",
        "desktop_conn_status_height",
    )
    replace_exact(
        desktop_conn,
        """    setupServerWidget() => Flexible(
          child: Offstage(
            offstage: !(!_svcStopped.value &&
                stateGlobal.svcStatus.value == SvcStatus.ready &&
                _svcIsUsingPublicServer.value),
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.center,
              children: [
                Text(', ', style: TextStyle(fontSize: em)),
                Flexible(
                  child: InkWell(
                    onTap: onUsePublicServerGuide,
                    child: Row(
                      children: [
                        Flexible(
                          child: Text(
                            translate('setup_server_tip'),
                            style: TextStyle(
                                decoration: TextDecoration.underline,
                                fontSize: em),
                          ),
                        ),
                      ],
                    ),
                  ),
                )
              ],
            ),
          ),
        );

    basicWidget() => Row(
          crossAxisAlignment: CrossAxisAlignment.center,
          children: [
            Container(
              height: 8,
              width: 8,
              decoration: BoxDecoration(
                borderRadius: BorderRadius.circular(4),
                color: _svcStopped.value ||
                        stateGlobal.svcStatus.value == SvcStatus.connecting
                    ? kColorWarn
                    : (stateGlobal.svcStatus.value == SvcStatus.ready
                        ? Color.fromARGB(255, 50, 190, 166)
                        : Color.fromARGB(255, 224, 79, 95)),
              ),
            ).marginSymmetric(horizontal: em),
            Container(
              width: isIncomingOnly ? 226 : null,
              child: _buildConnStatusMsg(),
            ),
            // stop
            if (!isIncomingOnly) startServiceWidget(),
            // ready && public
            // No need to show the guide if is custom client.
            if (!isIncomingOnly) setupServerWidget(),
          ],
        );""",
        """    basicWidget() {
      final isReady =
          !_svcStopped.value && stateGlobal.svcStatus.value == SvcStatus.ready;
      final isWarn = _svcStopped.value ||
          stateGlobal.svcStatus.value == SvcStatus.connecting;
      final isDark = Theme.of(context).brightness == Brightness.dark;
      final dotColor = isReady
          ? const Color(0xFF32BEA6)
          : (isWarn ? kColorWarn : const Color(0xFFE04F5F));
      final abnormalBg = isWarn
          ? (isDark ? const Color(0xFF2E2318) : const Color(0xFFFFF4E6))
          : (isDark ? const Color(0xFF331B20) : const Color(0xFFFDEEEF));
      final abnormalFg = isWarn
          ? (isDark ? const Color(0xFFFFB057) : const Color(0xFFB5600A))
          : (isDark ? const Color(0xFFFF7B89) : const Color(0xFFB92B3B));

      return Row(
        crossAxisAlignment: CrossAxisAlignment.center,
        children: [
          const SizedBox(width: 14),
          if (isReady) ...[
            Container(
              height: 6,
              width: 6,
              decoration: BoxDecoration(
                shape: BoxShape.circle,
                color: dotColor,
              ),
            ),
            const SizedBox(width: 8),
            Text(
              translate('Ready'),
              style: TextStyle(
                fontSize: em,
                color: isDark
                    ? const Color(0xFF8B8A9C)
                    : const Color(0xFF777382),
              ),
            ),
          ] else ...[
            Container(
              padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
              decoration: BoxDecoration(
                color: abnormalBg,
                borderRadius: BorderRadius.circular(6),
                border: Border.all(color: abnormalFg.withOpacity(0.35), width: 1),
              ),
              child: Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Container(
                    height: 6,
                    width: 6,
                    decoration: BoxDecoration(
                      shape: BoxShape.circle,
                      color: dotColor,
                    ),
                  ),
                  const SizedBox(width: 6),
                  DefaultTextStyle.merge(
                    style: TextStyle(
                      fontSize: 12,
                      fontWeight: FontWeight.w500,
                      color: abnormalFg,
                    ),
                    child: _buildConnStatusMsg(),
                  ),
                ],
              ),
            ),
          ],
          if (!isIncomingOnly) startServiceWidget(),
        ],
      );
    }""",
        "desktop_conn_quiet_status_strip",
    )

    replace_exact(
        desktop_conn,
        """            Row(
              children: [
                Flexible(child: _buildRemoteIDTextField(context)),
              ],
            ).marginOnly(top: 22),
            SizedBox(height: 12),
            Divider().paddingOnly(right: 12),
            Expanded(child: PeerTabPage()),
          ],
        ).paddingOnly(left: 12.0)),""",
        """            Padding(
              padding: const EdgeInsets.fromLTRB(4, 16, 16, 14),
              child: _buildRemoteIDTextField(context),
            ),
            Expanded(child: PeerTabPage()),
          ],
        ).paddingOnly(left: 12.0)),""",
        "desktop_conn_remove_redundant_divider",
    )

    replace_exact(
        desktop_conn,
        """  Widget _buildRemoteIDTextField(BuildContext context) {
    var w = Container(
      width: 320 + 20 * 2,
      padding: const EdgeInsets.fromLTRB(20, 24, 20, 22),
      decoration: BoxDecoration(
          borderRadius: const BorderRadius.all(Radius.circular(13)),
          border: Border.all(color: Theme.of(context).colorScheme.background)),
      child: Ink(
        child: Column(
          children: [
            getConnectionPageTitle(context, false).marginOnly(bottom: 15),
            Row(
              children: [
                Expanded(
                    child: RawAutocomplete<Peer>(
                  optionsBuilder: (TextEditingValue textEditingValue) {
                    if (textEditingValue.text == '') {
                      _autocompleteOpts = const Iterable<Peer>.empty();
                    } else if (_allPeersLoader.peers.isEmpty &&
                        !_allPeersLoader.isPeersLoaded) {
                      Peer emptyPeer = Peer(
                        id: '',
                        username: '',
                        hostname: '',
                        alias: '',
                        platform: '',
                        tags: [],
                        hash: '',
                        password: '',
                        forceAlwaysRelay: false,
                        rdpPort: '',
                        rdpUsername: '',
                        loginName: '',
                        device_group_name: '',
                        note: '',
                      );
                      _autocompleteOpts = [emptyPeer];
                    } else {
                      String textWithoutSpaces =
                          textEditingValue.text.replaceAll(" ", "");
                      if (int.tryParse(textWithoutSpaces) != null) {
                        textEditingValue = TextEditingValue(
                          text: textWithoutSpaces,
                          selection: textEditingValue.selection,
                        );
                      }
                      String textToFind = textEditingValue.text.toLowerCase();
                      _autocompleteOpts = _allPeersLoader.peers
                          .where((peer) =>
                              peer.id.toLowerCase().contains(textToFind) ||
                              peer.username
                                  .toLowerCase()
                                  .contains(textToFind) ||
                              peer.hostname
                                  .toLowerCase()
                                  .contains(textToFind) ||
                              peer.alias.toLowerCase().contains(textToFind))
                          .toList();
                      _allPeersLoader.queryOnlines(_autocompleteOpts);
                    }
                    return _autocompleteOpts;
                  },
                  focusNode: _idFocusNode,
                  textEditingController: _idEditingController,
                  fieldViewBuilder: (
                    BuildContext context,
                    TextEditingController fieldTextEditingController,
                    FocusNode fieldFocusNode,
                    VoidCallback onFieldSubmitted,
                  ) {
                    updateTextAndPreserveSelection(
                        fieldTextEditingController, _idController.text);
                    return Obx(() => TextField(
                          autocorrect: false,
                          enableSuggestions: false,
                          keyboardType: TextInputType.visiblePassword,
                          focusNode: fieldFocusNode,
                          style: const TextStyle(
                            fontFamily: 'WorkSans',
                            fontSize: 22,
                            height: 1.4,
                          ),
                          maxLines: 1,
                          cursorColor:
                              Theme.of(context).textTheme.titleLarge?.color,
                          decoration: InputDecoration(
                              filled: false,
                              counterText: '',
                              hintText: _idInputFocused.value
                                  ? null
                                  : translate('Enter Remote ID'),
                              contentPadding: const EdgeInsets.symmetric(
                                  horizontal: 15, vertical: 13)),
                          controller: fieldTextEditingController,
                          inputFormatters: [IDTextInputFormatter()],
                          onChanged: (v) {
                            _idController.id = v;
                          },
                          onSubmitted: (_) {
                            onConnect();
                          },
                        ).workaroundFreezeLinuxMint());
                  },
                  onSelected: (option) {
                    setState(() {
                      _idController.id = option.id;
                      FocusScope.of(context).unfocus();
                    });
                  },
                  optionsViewBuilder: (BuildContext context,
                      AutocompleteOnSelected<Peer> onSelected,
                      Iterable<Peer> options) {
                    options = _autocompleteOpts;
                    double maxHeight = options.length * 50;
                    if (options.length == 1) {
                      maxHeight = 52;
                    } else if (options.length == 3) {
                      maxHeight = 146;
                    } else if (options.length == 4) {
                      maxHeight = 193;
                    }
                    maxHeight = maxHeight.clamp(0, 200);

                    return Align(
                      alignment: Alignment.topLeft,
                      child: Container(
                          decoration: BoxDecoration(
                            boxShadow: [
                              BoxShadow(
                                color: Colors.black.withOpacity(0.3),
                                blurRadius: 5,
                                spreadRadius: 1,
                              ),
                            ],
                          ),
                          child: ClipRRect(
                              borderRadius: BorderRadius.circular(5),
                              child: Material(
                                elevation: 4,
                                child: ConstrainedBox(
                                  constraints: BoxConstraints(
                                    maxHeight: maxHeight,
                                    maxWidth: 319,
                                  ),
                                  child: _allPeersLoader.peers.isEmpty &&
                                          !_allPeersLoader.isPeersLoaded
                                      ? Container(
                                          height: 80,
                                          child: Center(
                                            child: CircularProgressIndicator(
                                              strokeWidth: 2,
                                            ),
                                          ))
                                      : Padding(
                                          padding:
                                              const EdgeInsets.only(top: 5),
                                          child: ListView(
                                            children: options
                                                .map((peer) =>
                                                    AutocompletePeerTile(
                                                        onSelect: () =>
                                                            onSelected(peer),
                                                        peer: peer))
                                                .toList(),
                                          ),
                                        ),
                                ),
                              ))),
                    );
                  },
                )),
              ],
            ),
            Padding(
              padding: const EdgeInsets.only(top: 13.0),
              child: Row(mainAxisAlignment: MainAxisAlignment.end, children: [
                SizedBox(
                  height: 28.0,
                  child: ElevatedButton(
                    onPressed: () {
                      onConnect();
                    },
                    child: Text(translate("Connect")),
                  ),
                ),
                const SizedBox(width: 8),
                Container(
                  height: 28.0,
                  width: 28.0,
                  decoration: BoxDecoration(
                    border: Border.all(color: Theme.of(context).dividerColor),
                    borderRadius: BorderRadius.circular(8),
                  ),
                  child: Center(
                    child: StatefulBuilder(
                      builder: (context, setState) {
                        var offset = Offset(0, 0);
                        return Obx(() => InkWell(
                              child: _menuOpen.value
                                  ? Transform.rotate(
                                      angle: pi,
                                      child: Icon(IconFont.more, size: 14),
                                    )
                                  : Icon(IconFont.more, size: 14),
                              onTapDown: (e) {
                                offset = e.globalPosition;
                              },
                              onTap: () async {
                                _menuOpen.value = true;
                                final x = offset.dx;
                                final y = offset.dy;
                                await mod_menu
                                    .showMenu(
                                  context: context,
                                  position: RelativeRect.fromLTRB(x, y, x, y),
                                  items: [
                                    (
                                      'Transfer file',
                                      () => onConnect(isFileTransfer: true)
                                    ),
                                    if (!isViewCameraMenuHidden())
                                      (
                                        'View camera',
                                        () => onConnect(isViewCamera: true)
                                      ),
                                    if (!isTerminalMenuHidden())
                                      (
                                        '${translate('Terminal')} (beta)',
                                        () => onConnect(isTerminal: true)
                                      ),
                                    // `connect` routes this through the
                                    // desktop path only; the peer card gates
                                    // it the same way.
                                    if (isDesktop && !isTcpTunnelingMenuHidden())
                                      (
                                        'TCP tunneling',
                                        () => onConnect(isTcpTunneling: true)
                                      ),
                                  ]
                                      .map<MenuEntryBase<String>>(
                                          (e) => MenuEntryButton<String>(
                                            childBuilder: (TextStyle? style) =>
                                                Text(
                                              translate(e.$1),
                                              style: style,
                                            ),
                                            proc: () => e.$2(),
                                            padding: EdgeInsets.symmetric(
                                                horizontal:
                                                    kDesktopMenuPadding.left),
                                            dismissOnClicked: true,
                                          ))
                                      .followedBy([
                                        MenuEntryDivider<String>(),
                                        _requestApprovalMenu(context),
                                      ])
                                      .map((e) => e.build(
                                          context,
                                          const MenuConfig(
                                              commonColor: CustomPopupMenuTheme
                                                  .commonColor,
                                              height:
                                                  CustomPopupMenuTheme.height,
                                              dividerHeight:
                                                  CustomPopupMenuTheme
                                                      .dividerHeight)))
                                      .expand((i) => i)
                                      .toList(),
                                  elevation: 8,
                                )
                                    .then((_) {
                                  _menuOpen.value = false;
                                });
                              },
                            ));
                      },
                    ),
                  ),
                ),
              ]),
            ),
          ],
        ),
      ),
    );
    return Container(
        constraints: const BoxConstraints(maxWidth: 600), child: w);
  }""",
        """  Widget _buildRemoteIDTextField(BuildContext context) {
    final isDark = Theme.of(context).brightness == Brightness.dark;
    final secondaryBg = isDark ? const Color(0xFF23232E) : Colors.white;
    final secondaryBorder =
        isDark ? const Color(0xFF3A3A4A) : const Color(0xFFD3C9BC);

    final w = Row(
      crossAxisAlignment: CrossAxisAlignment.center,
      children: [
        Expanded(
          child: RawAutocomplete<Peer>(
            optionsBuilder: (TextEditingValue textEditingValue) {
              if (textEditingValue.text == '') {
                _autocompleteOpts = const Iterable<Peer>.empty();
              } else if (_allPeersLoader.peers.isEmpty &&
                  !_allPeersLoader.isPeersLoaded) {
                Peer emptyPeer = Peer(
                  id: '',
                  username: '',
                  hostname: '',
                  alias: '',
                  platform: '',
                  tags: [],
                  hash: '',
                  password: '',
                  forceAlwaysRelay: false,
                  rdpPort: '',
                  rdpUsername: '',
                  loginName: '',
                  device_group_name: '',
                  note: '',
                );
                _autocompleteOpts = [emptyPeer];
              } else {
                String textWithoutSpaces =
                    textEditingValue.text.replaceAll(" ", "");
                if (int.tryParse(textWithoutSpaces) != null) {
                  textEditingValue = TextEditingValue(
                    text: textWithoutSpaces,
                    selection: textEditingValue.selection,
                  );
                }
                String textToFind = textEditingValue.text.toLowerCase();
                _autocompleteOpts = _allPeersLoader.peers
                    .where((peer) =>
                        peer.id.toLowerCase().contains(textToFind) ||
                        peer.username.toLowerCase().contains(textToFind) ||
                        peer.hostname.toLowerCase().contains(textToFind) ||
                        peer.alias.toLowerCase().contains(textToFind))
                    .toList();
                _allPeersLoader.queryOnlines(_autocompleteOpts);
              }
              return _autocompleteOpts;
            },
            focusNode: _idFocusNode,
            textEditingController: _idEditingController,
            fieldViewBuilder: (
              BuildContext context,
              TextEditingController fieldTextEditingController,
              FocusNode fieldFocusNode,
              VoidCallback onFieldSubmitted,
            ) {
              updateTextAndPreserveSelection(
                  fieldTextEditingController, _idController.text);
              return Obx(() => SizedBox(
                    height: 44,
                    child: TextField(
                      autocorrect: false,
                      enableSuggestions: false,
                      keyboardType: TextInputType.visiblePassword,
                      focusNode: fieldFocusNode,
                      style: const TextStyle(
                        fontSize: 17,
                        fontWeight: FontWeight.w500,
                        letterSpacing: 0.6,
                        fontFeatures: [FontFeature.tabularFigures()],
                      ),
                      maxLines: 1,
                      cursorColor: isDark ? MyTheme.accent : MyTheme.accentLight,
                      decoration: InputDecoration(
                        filled: true,
                        counterText: '',
                        prefixIcon: Icon(
                          Icons.desktop_windows_outlined,
                          size: 18,
                          color: Theme.of(context).hintColor,
                        ),
                        hintText: _idInputFocused.value
                            ? null
                            : translate('Enter Remote ID'),
                        contentPadding: const EdgeInsets.symmetric(
                            horizontal: 14, vertical: 11),
                      ),
                      controller: fieldTextEditingController,
                      inputFormatters: [IDTextInputFormatter()],
                      onChanged: (v) {
                        _idController.id = v;
                      },
                      onSubmitted: (_) {
                        onConnect();
                      },
                    ).workaroundFreezeLinuxMint(),
                  ));
            },
            onSelected: (option) {
              setState(() {
                _idController.id = option.id;
                FocusScope.of(context).unfocus();
              });
            },
            optionsViewBuilder: (BuildContext context,
                AutocompleteOnSelected<Peer> onSelected,
                Iterable<Peer> options) {
              options = _autocompleteOpts;
              double maxHeight = options.length * 50;
              if (options.length == 1) {
                maxHeight = 52;
              } else if (options.length == 3) {
                maxHeight = 146;
              } else if (options.length == 4) {
                maxHeight = 193;
              }
              maxHeight = maxHeight.clamp(0, 200);

              return Align(
                alignment: Alignment.topLeft,
                child: Container(
                    margin: const EdgeInsets.only(top: 4),
                    decoration: BoxDecoration(
                      borderRadius: BorderRadius.circular(10),
                      boxShadow: [
                        BoxShadow(
                          color: Colors.black.withOpacity(0.28),
                          blurRadius: 12,
                          offset: const Offset(0, 4),
                        ),
                      ],
                    ),
                    child: ClipRRect(
                        borderRadius: BorderRadius.circular(10),
                        child: Material(
                          color: Theme.of(context).cardColor,
                          elevation: 0,
                          shape: RoundedRectangleBorder(
                            borderRadius: BorderRadius.circular(10),
                            side: BorderSide(
                              color: Theme.of(context).dividerColor,
                              width: 1,
                            ),
                          ),
                          child: ConstrainedBox(
                            constraints: BoxConstraints(
                              maxHeight: maxHeight,
                              maxWidth: 380,
                            ),
                            child: _allPeersLoader.peers.isEmpty &&
                                    !_allPeersLoader.isPeersLoaded
                                ? const SizedBox(
                                    height: 80,
                                    child: Center(
                                      child: CircularProgressIndicator(
                                        strokeWidth: 2,
                                      ),
                                    ))
                                : Padding(
                                    padding: const EdgeInsets.only(top: 4),
                                    child: ListView(
                                      children: options
                                          .map((peer) => AutocompletePeerTile(
                                              onSelect: () => onSelected(peer),
                                              peer: peer))
                                          .toList(),
                                    ),
                                  ),
                          ),
                        ))),
              );
            },
          ),
        ),
        const SizedBox(width: 8),
        Material(
          color: secondaryBg,
          shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(10),
            side: BorderSide(color: secondaryBorder, width: 1),
          ),
          clipBehavior: Clip.antiAlias,
          child: SizedBox(
            height: 44,
            width: 44,
            child: StatefulBuilder(
              builder: (context, setState) {
                var offset = const Offset(0, 0);
                return Obx(() => InkWell(
                      child: Center(
                        child: _menuOpen.value
                            ? Transform.rotate(
                                angle: pi,
                                child: Icon(IconFont.more, size: 15),
                              )
                            : Icon(IconFont.more, size: 15),
                      ),
                      onTapDown: (e) {
                        offset = e.globalPosition;
                      },
                      onTap: () async {
                        _menuOpen.value = true;
                        final x = offset.dx;
                        final y = offset.dy;
                        await mod_menu
                            .showMenu(
                          context: context,
                          position: RelativeRect.fromLTRB(x, y, x, y),
                          items: [
                            (
                              'Transfer file',
                              () => onConnect(isFileTransfer: true)
                            ),
                            if (!isViewCameraMenuHidden())
                              (
                                'View camera',
                                () => onConnect(isViewCamera: true)
                              ),
                            if (!isTerminalMenuHidden())
                              (
                                '${translate('Terminal')} (beta)',
                                () => onConnect(isTerminal: true)
                              ),
                            if (isDesktop && !isTcpTunnelingMenuHidden())
                              (
                                'TCP tunneling',
                                () => onConnect(isTcpTunneling: true)
                              ),
                          ]
                              .map<MenuEntryBase<String>>(
                                  (e) => MenuEntryButton<String>(
                                    childBuilder: (TextStyle? style) => Text(
                                      translate(e.$1),
                                      style: style,
                                    ),
                                    proc: () => e.$2(),
                                    padding: EdgeInsets.symmetric(
                                        horizontal: kDesktopMenuPadding.left),
                                    dismissOnClicked: true,
                                  ))
                              .followedBy([
                                MenuEntryDivider<String>(),
                                _requestApprovalMenu(context),
                              ])
                              .map((e) => e.build(
                                  context,
                                  const MenuConfig(
                                      commonColor:
                                          CustomPopupMenuTheme.commonColor,
                                      height: CustomPopupMenuTheme.height,
                                      dividerHeight:
                                          CustomPopupMenuTheme.dividerHeight)))
                              .expand((i) => i)
                              .toList(),
                          elevation: 8,
                        )
                            .then((_) {
                          _menuOpen.value = false;
                        });
                      },
                    ));
              },
            ),
          ),
        ),
        const SizedBox(width: 8),
        SizedBox(
          height: 44,
          child: ElevatedButton(
            onPressed: () {
              onConnect();
            },
            style: ElevatedButton.styleFrom(
              padding: const EdgeInsets.symmetric(horizontal: 20),
            ),
            child: Text(
              translate("Connect"),
              style: const TextStyle(fontSize: 14, fontWeight: FontWeight.w700),
            ),
          ),
        ),
      ],
    );
    return Align(
      alignment: Alignment.centerLeft,
      child: ConstrainedBox(
        constraints: const BoxConstraints(maxWidth: 640),
        child: w,
      ),
    );
  }""",
        "desktop_conn_unified_command_bar",
    )

    # -------------------------------------------------------------------------
    # F. Desktop Settings: Remove 4px left stripe, clean cards, clean About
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
    # G. Peer tabs, Connection Manager header & Update progress bar colors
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

    replace_exact(
        pathlib.Path("flutter/lib/desktop/widgets/update_progress.dart"),
        """      valueColor: const AlwaysStoppedAnimation<Color>(Colors.blue),""",
        """      valueColor: const AlwaysStoppedAnimation<Color>(MyTheme.accent),""",
        "update_progress_bar_burger_accent",
    )

    # -------------------------------------------------------------------------
    # H. Android Mobile UI: Brand Header, Concave Command Input, Settings Theme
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


def main() -> None:
    server = os.environ.get("RENDEZVOUS_SERVER", "").strip()
    pub_key = os.environ.get("RS_PUB_KEY", "").strip()
    update_base_url = os.environ.get("UPDATE_BASE_URL", "").strip().rstrip("/")
    update_pub_key_bytes = os.environ.get("UPDATE_PUB_KEY_BYTES", "").strip()
    version = os.environ.get("BURGER_VERSION", "1.5.10").strip()
    build_num = os.environ.get("BURGER_BUILD_NUM", "78").strip()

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
    # 6. Flutter UI: Self-hosted auto-update UI on Windows & Android
    # =========================================================================
    desktop_home = pathlib.Path("flutter/lib/desktop/pages/desktop_home_page.dart")
    replace_exact(
        desktop_home,
        """      GestureTapCallback onPressed = () async {
        final Uri url = Uri.parse('https://rustdesk.com/download');
        await launchUrl(url);
      };""",
        f"""      GestureTapCallback onPressed = () async {{
        final ver = bind.mainGetNewVersion();
        final Uri url = Uri.parse(
            '{update_base_url}/releases/download/$ver/BurgerRemote-$ver-windows-x86_64.exe');
        await launchUrl(url);
      }};""",
        "desktop_home_portable_download_url",
    )
    replace_exact(
        desktop_home,
        """          help: isToUpdate ? 'Changelog' : null,
          link: isToUpdate
              ? 'https://github.com/rustdesk/rustdesk/releases/tag/${bind.mainGetNewVersion()}'
              : null);""",
        """          help: null,
          link: null);""",
        "desktop_home_remove_upstream_changelog_link",
    )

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

    # =========================================================================
    # 9. Complete Burger Remote rebranding (UI i18n, Windows shortcuts/ARP/service, EXE & MSI)
    # =========================================================================
    apply_full_burger_rebranding(version, update_base_url)

    # =========================================================================
    # 10. Apply gui-craft Burger Remote GUI overhaul & generate Burger icon suite
    # =========================================================================
    apply_gui_craft_overhaul(version)
    generate_burger_icons()

    print(f"All Burger Remote v{version} customizations applied cleanly.")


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
    replace_exact(
        pathlib.Path("flutter/lib/desktop/pages/desktop_home_page.dart"),
        '          "${translate("new-version-of-{${bind.mainGetAppNameSync()}}-tip")} (${bind.mainGetNewVersion()}).",',
        '          "${translate("new-version-of-{Burger Remote}-tip")} (${bind.mainGetNewVersion()}).",',
        "desktop_home_update_banner_burger_remote",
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
                    let (lock, cvar) = &*WAKE_LOCK;
                    loop {
                        {
                            let mut active = lock.lock().unwrap();
                            while !*active {
                                active = cvar.wait(active).unwrap();
                            }
                        }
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
                            std::thread::sleep(Duration::from_millis(7));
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


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
