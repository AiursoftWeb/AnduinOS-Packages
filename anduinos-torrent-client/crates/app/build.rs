// SPDX-License-Identifier: GPL-3.0-or-later

use std::env;
use std::fs;
use std::path::PathBuf;
use std::process::Command;

fn main() {
    let manifest_dir = PathBuf::from(env::var("CARGO_MANIFEST_DIR").unwrap());
    let out_dir = PathBuf::from(env::var("OUT_DIR").unwrap());
    let ui_src = manifest_dir.join("src/ui");
    let ui_out = out_dir.join("ui");
    fs::create_dir_all(&ui_out).expect("create out ui dir");

    let blueprints = [
        "window.blp",
        "torrent-row.blp",
        "inspector-view.blp",
        "add-dialog.blp",
        "preferences-dialog.blp",
    ];

    let mut blp_paths = Vec::new();
    for file in &blueprints {
        let p = ui_src.join(file);
        println!("cargo:rerun-if-changed={}", p.display());
        blp_paths.push(p);
    }

    let status = Command::new("blueprint-compiler")
        .arg("batch-compile")
        .arg(&ui_out)
        .arg(&ui_src)
        .args(&blp_paths)
        .status()
        .expect("Failed to run blueprint-compiler; ensure blueprint-compiler is installed");
    assert!(status.success(), "blueprint-compiler failed");

    let css_src = ui_src.join("style.css");
    println!("cargo:rerun-if-changed={}", css_src.display());
    fs::copy(&css_src, ui_out.join("style.css")).expect("copy style.css");

    // Bundle scalable app icon into GResource so GTK IconTheme finds it even via `cargo run`
    let icon_src = manifest_dir.join("../../data/com.anduinos.TorrentClient.svg");
    println!("cargo:rerun-if-changed={}", icon_src.display());
    let icon_out_dir = ui_out.join("icons/scalable/apps");
    fs::create_dir_all(&icon_out_dir).expect("create icon out dir");
    fs::copy(&icon_src, icon_out_dir.join("com.anduinos.TorrentClient.svg"))
        .expect("copy app icon");

    let gres_xml = ui_src.join("resources.gresource.xml");
    println!("cargo:rerun-if-changed={}", gres_xml.display());
    let gres_out = out_dir.join("resources.gresource");

    let status = Command::new("glib-compile-resources")
        .arg(format!("--sourcedir={}", ui_out.display()))
        .arg(format!("--target={}", gres_out.display()))
        .arg(&gres_xml)
        .status()
        .expect("Failed to run glib-compile-resources");
    assert!(status.success(), "glib-compile-resources failed");

    // Compile local GSettings schema for zero-install debug `cargo run` development only,
    // avoiding embedding build-host absolute paths into shipped release binaries.
    if env::var("PROFILE").as_deref() != Ok("release") {
        let schema_dir = manifest_dir.join("../../data");
        let schema_file = schema_dir.join("com.anduinos.TorrentClient.gschema.xml");
        println!("cargo:rerun-if-changed={}", schema_file.display());
        let schema_out_dir = out_dir.join("schemas");
        fs::create_dir_all(&schema_out_dir).expect("create schema out dir");
        fs::copy(
            &schema_file,
            schema_out_dir.join("com.anduinos.TorrentClient.gschema.xml"),
        )
        .expect("copy gschema xml");

        let status = Command::new("glib-compile-schemas")
            .arg(&schema_out_dir)
            .status()
            .expect("Failed to run glib-compile-schemas");
        assert!(status.success(), "glib-compile-schemas failed");

        println!(
            "cargo:rustc-env=LOCAL_SCHEMA_DIR={}",
            schema_out_dir.display()
        );
    }
}
