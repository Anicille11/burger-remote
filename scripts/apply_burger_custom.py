#!/usr/bin/env python3
"""Apply Burger Remote v1.5.6 customizations to RustDesk 1.5.5 before building:
1. Bump version to 1.5.6 (Cargo.toml, Cargo.lock, pubspec.yaml) for clean semver auto-updates.
2. Hardcode self-hosted Rendezvous server and public key in hbb_common.
3. Raise FPS cap to 144 Hz, out-of-the-box default 60 Hz, 30/60/120/144 selectors on Windows & Android,
   preserve last user FPS across all image quality presets and sessions, keep full settings compatibility.
4. Wire RustDesk's native Ed25519+SHA-256 signed auto-updater to self-hosted Aliyun update endpoint
   for both Windows (in-app download + verified self-upgrade) and Android (in-app download + native APK installer).
"""

import os
import pathlib
import sys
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


def main() -> None:
    server = os.environ.get("RENDEZVOUS_SERVER", "").strip()
    pub_key = os.environ.get("RS_PUB_KEY", "").strip()
    update_base_url = os.environ.get("UPDATE_BASE_URL", "").strip().rstrip("/")
    update_pub_key_bytes = os.environ.get("UPDATE_PUB_KEY_BYTES", "").strip()
    version = os.environ.get("BURGER_VERSION", "1.5.6").strip()
    build_num = os.environ.get("BURGER_BUILD_NUM", "74").strip()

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
    # 1. Version bump (1.5.5 -> 1.5.6)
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
    replace_exact(
        pathlib.Path("src/common.rs"),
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
    # 5. Flutter UI: 60Hz default, 144Hz max, 30/60/120/144 selectors everywhere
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
                          style: const TextStyle(fontSize: 15),
                        )),
                    Expanded(
                        flex: 2,
                        child: Text(
                          translate('FPS'),
                          style: const TextStyle(fontSize: 15),
                        ))
                  ],
                ),
                Padding(
                  padding: const EdgeInsets.only(top: 4, bottom: 4),
                  child: Wrap(
                    spacing: 8,
                    runSpacing: 6,
                    children: kPresetFpsOptions
                        .map((preset) => ChoiceChip(
                              label: Text('$preset FPS'),
                              selected: fpsValue.value.round() == preset,
                              onSelected: setFps == null
                                  ? null
                                  : (selected) {
                                      if (!selected) return;
                                      final v = preset.toDouble();
                                      fpsValue.value = v;
                                      setFps(v);
                                    },
                            ))
                        .toList(),
                  ),
                ),
              ],
            )),""",
        "setting_widgets_fps_slider_and_presets",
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

  return Obx(() => Wrap(
        spacing: 8,
        runSpacing: 8,
        crossAxisAlignment: WrapCrossAlignment.center,
        children: [
          ...kPresetFpsOptions.map((preset) => ChoiceChip(
                label: Text('$preset FPS'),
                selected: selectedFps.value == preset,
                onSelected: isFpsFixed
                    ? null
                    : (selected) {
                        if (!selected) return;
                        selectedFps.value = preset;
                        bind.mainSetUserDefaultOption(
                            key: fpsKey, value: preset.toString());
                      },
              )),
          if (!kPresetFpsOptions.contains(selectedFps.value))
            Chip(label: Text('${selectedFps.value} FPS')),
        ],
      ));
}""",
        "setting_widgets_fps_preset_setting",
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
        padding: const EdgeInsets.symmetric(vertical: 8),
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
        """  Future<void> _handleAndroidAutoUpdate(String releasePageUrl) async {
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
    final newVer = bind.mainGetNewVersion();
    final label = newVer.isNotEmpty
        ? '${translate('Download new version')} ($newVer)'
        : translate('Download new version');
    return updateUrl.isEmpty
        ? const SizedBox(height: 0)
        : InkWell(
            onTap: () async {
              await _handleAndroidAutoUpdate(updateUrl);
            },
            child: Container(
                alignment: AlignmentDirectional.center,
                width: double.infinity,
                color: Colors.pinkAccent,
                padding: const EdgeInsets.symmetric(vertical: 12),
                child: Text(label,
                    style: const TextStyle(
                        color: Colors.white, fontWeight: FontWeight.bold))));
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

    print("All Burger Remote v1.5.6 customizations applied cleanly.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
