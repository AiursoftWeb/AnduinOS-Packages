pub const APP_ID: &str = "com.anduinos.yubikeymanager";
pub const VERSION: &str = env!("CARGO_PKG_VERSION");

pub fn app_version() -> String {
    std::process::Command::new("dpkg-query")
        .args(["-W", "-f=${Version}", "anduinos-yubikey-manager"])
        .output()
        .ok()
        .filter(|o| o.status.success())
        .and_then(|o| String::from_utf8(o.stdout).ok())
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| VERSION.to_string())
}
pub const HELPER: &str = "/usr/lib/anduinos-yubikey-manager/helper";
pub const METADATA: &str = "/etc/anduinos-yubikey-manager/enrollments.json";
pub const PASSWORDLESS_SUDO_STATE: &str = "/var/lib/anduinos-passwordless-sudo/users";
pub const GETTEXT_PACKAGE: &str = "anduinos-yubikey-manager";
