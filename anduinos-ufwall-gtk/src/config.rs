pub const APP_ID: &str = "com.anduinos.ufwall";
pub const VERSION: &str = env!("CARGO_PKG_VERSION");
pub const GETTEXT_PACKAGE: &str = "ufwall-gtk";

pub fn app_version() -> String {
    std::process::Command::new("dpkg-query")
        .args(["-W", "-f=${Version}", "anduinos-ufwall-gtk"])
        .output()
        .ok()
        .filter(|o| o.status.success())
        .and_then(|o| String::from_utf8(o.stdout).ok())
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| VERSION.to_string())
}

pub const APP_PROFILES_DIR: &str = "/usr/share/ufwall-gtk/app_profiles";
