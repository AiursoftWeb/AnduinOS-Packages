use serde::Deserialize;

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct YubiKey {
    pub name: String,
    pub serial: String,
    pub firmware: String,
    pub interfaces: String,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum GdmSignInMode {
    #[default]
    LockScreenOnly,
    TwoFactor,
    Passwordless,
}

impl GdmSignInMode {
    pub fn from_metadata(value: Option<&str>) -> Self {
        match value {
            Some("two-factor") => Self::TwoFactor,
            Some("passwordless") => Self::Passwordless,
            _ => Self::LockScreenOnly,
        }
    }

    pub fn as_arg(self) -> &'static str {
        match self {
            Self::LockScreenOnly => "lockscreen-only",
            Self::TwoFactor => "two-factor",
            Self::Passwordless => "passwordless",
        }
    }
}

#[derive(Clone, Debug, Deserialize, PartialEq, Eq)]
pub struct Enrollment {
    pub username: String,
    pub serial: String,
    #[serde(default = "default_purpose")]
    pub purpose: String,
    #[allow(dead_code)]
    pub credential: String,
}

fn default_purpose() -> String {
    "gdm".into()
}

#[derive(Clone, Debug, Default, Deserialize)]
pub struct EnrollmentFile {
    #[serde(default)]
    pub enrollments: Vec<Enrollment>,
    #[serde(default)]
    pub passwordless_sudo_users: Vec<String>,
    #[serde(default)]
    pub gdm_mode: Option<String>,
}

impl EnrollmentFile {
    pub fn passwordless_sudo_for(&self, username: &str) -> bool {
        self.passwordless_sudo_users
            .iter()
            .any(|item| item == username)
    }

    pub fn gdm_sign_in_mode(&self) -> GdmSignInMode {
        GdmSignInMode::from_metadata(self.gdm_mode.as_deref())
    }
}
