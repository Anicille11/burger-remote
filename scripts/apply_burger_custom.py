#!/usr/bin/env python3
"""Apply Burger Remote customizations to RustDesk 1.5.5 before building."""

import os
import pathlib
import sys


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
    if not server or not pub_key:
        raise RuntimeError("RENDEZVOUS_SERVER and RS_PUB_KEY env vars must be set")
    if '"' in server or "\\" in server or '"' in pub_key or "\\" in pub_key:
        raise RuntimeError("Invalid characters in RENDEZVOUS_SERVER or RS_PUB_KEY")

    # 1. Hardcode self-hosted Rendezvous server and public key in hbb_common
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

    # 2. Disable upstream RustDesk auto-update nag so users don't overwrite the custom build
    common_rs = pathlib.Path("src/common.rs")
    replace_exact(
        common_rs,
        "pub async fn do_check_software_update() -> hbb_common::ResultType<()> {",
        'pub async fn do_check_software_update() -> hbb_common::ResultType<()> {\n    if std::env::var_os("BURGER_ENABLE_UPSTREAM_UPDATE_CHECK").is_none() {\n        return Ok(());\n    }',
        "disable_upstream_update_check",
    )

    # 3. Android branding & isolated applicationId (can coexist with official RustDesk)
    gradle = pathlib.Path("flutter/android/app/build.gradle")
    replace_exact(
        gradle,
        'applicationId "com.carriez.flutter_hbb"',
        'applicationId "com.burger.remote"',
        "android_applicationId",
    )

    manifest = pathlib.Path("flutter/android/app/src/main/AndroidManifest.xml")
    replace_exact(
        manifest,
        'android:label="RustDesk"',
        'android:label="Burger Remote"',
        "android_app_label",
    )
    replace_exact(
        manifest,
        'android:label="RustDesk Input"',
        'android:label="Burger Remote Input"',
        "android_input_label",
    )

    print("All Burger Remote customizations applied cleanly.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        sys.exit(1)
