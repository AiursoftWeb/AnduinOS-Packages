use std::fs::{self, OpenOptions};
use std::io::Write;
use std::os::unix::fs::{OpenOptionsExt, PermissionsExt};
use std::path::Path;

use serde::{Deserialize, Serialize};

use crate::RetentionPolicy;

pub const AUTOMATION_SCHEMA_VERSION: u32 = 1;
pub const DEFAULT_MINIMUM_FREE_SPACE_GIB: u32 = 40;
pub const MAXIMUM_MINIMUM_FREE_SPACE_GIB: u32 = 16_384;
pub const DEFAULT_SCRUB_INTERVAL_DAYS: u32 = 30;
pub const MIN_SCRUB_INTERVAL_DAYS: u32 = 1;
pub const MAX_SCRUB_INTERVAL_DAYS: u32 = 365;
pub const DEFAULT_SCRUB_SPEED_LIMIT_MIB_PER_SEC: u32 = 100;
pub const MAX_SCRUB_SPEED_LIMIT_MIB_PER_SEC: u32 = 10_000;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct NotificationPolicy {
    #[serde(default)]
    pub notify_before_scheduled: bool,
    #[serde(default = "default_true")]
    pub notify_after_success: bool,
    #[serde(default)]
    pub notify_after_cleanup: bool,
}

impl Default for NotificationPolicy {
    fn default() -> Self {
        Self {
            notify_before_scheduled: false,
            notify_after_success: true,
            notify_after_cleanup: false,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct IntegrityPolicy {
    #[serde(default = "default_true")]
    pub is_auto_scrub_enabled: bool,
    #[serde(default = "default_scrub_interval_days")]
    pub scrub_interval_days: u32,
    /// Per-device read throughput limit in MiB/s written to Btrfs `scrub_speed_max`
    /// (`0` = unlimited). Multi-device filesystems apply this cap per backing device.
    #[serde(default = "default_scrub_speed_limit_mib_per_sec")]
    pub scrub_speed_limit_mib_per_sec: u32,
    #[serde(default = "default_true")]
    pub defer_on_battery: bool,
}

impl Default for IntegrityPolicy {
    fn default() -> Self {
        Self {
            is_auto_scrub_enabled: true,
            scrub_interval_days: DEFAULT_SCRUB_INTERVAL_DAYS,
            scrub_speed_limit_mib_per_sec: DEFAULT_SCRUB_SPEED_LIMIT_MIB_PER_SEC,
            defer_on_battery: true,
        }
    }
}

impl IntegrityPolicy {
    pub fn validate(&self) -> anyhow::Result<()> {
        if !(MIN_SCRUB_INTERVAL_DAYS..=MAX_SCRUB_INTERVAL_DAYS).contains(&self.scrub_interval_days)
        {
            anyhow::bail!(
                "automatic integrity check interval must be between {MIN_SCRUB_INTERVAL_DAYS} and {MAX_SCRUB_INTERVAL_DAYS} days"
            );
        }
        if self.scrub_speed_limit_mib_per_sec > MAX_SCRUB_SPEED_LIMIT_MIB_PER_SEC {
            anyhow::bail!(
                "per-device integrity check speed limit must be between 0 and {MAX_SCRUB_SPEED_LIMIT_MIB_PER_SEC} MiB/s"
            );
        }
        Ok(())
    }

    pub const fn speed_limit_bytes_per_sec(&self) -> u64 {
        (self.scrub_speed_limit_mib_per_sec as u64) * 1024 * 1024
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AutomationConfig {
    pub schema_version: u32,
    #[serde(default = "default_minimum_free_space_gib")]
    pub minimum_free_space_gib: u32,
    pub system: RetentionPolicy,
    pub home: RetentionPolicy,
    #[serde(default)]
    pub notifications: NotificationPolicy,
    #[serde(default)]
    pub integrity: IntegrityPolicy,
}

impl Default for AutomationConfig {
    fn default() -> Self {
        Self {
            schema_version: AUTOMATION_SCHEMA_VERSION,
            minimum_free_space_gib: DEFAULT_MINIMUM_FREE_SPACE_GIB,
            system: RetentionPolicy::system_default(),
            home: RetentionPolicy::home_default(),
            notifications: NotificationPolicy::default(),
            integrity: IntegrityPolicy::default(),
        }
    }
}

impl AutomationConfig {
    pub fn validate(&self) -> anyhow::Result<()> {
        if self.schema_version != AUTOMATION_SCHEMA_VERSION {
            anyhow::bail!("unsupported automation configuration version");
        }
        if self.minimum_free_space_gib > MAXIMUM_MINIMUM_FREE_SPACE_GIB {
            anyhow::bail!(
                "minimum free space must be between 0 and {MAXIMUM_MINIMUM_FREE_SPACE_GIB} GiB"
            );
        }
        self.system.validate()?;
        self.home.validate()?;
        self.integrity.validate()?;
        Ok(())
    }

    pub fn load_from_file(path: &Path) -> anyhow::Result<Self> {
        let config: Self = toml::from_str(&fs::read_to_string(path)?)?;
        config.validate()?;
        Ok(config)
    }

    pub fn save_to_file(&self, path: &Path) -> anyhow::Result<()> {
        self.validate()?;
        let parent = path
            .parent()
            .ok_or_else(|| anyhow::anyhow!("automation path has no parent"))?;
        let metadata = fs::symlink_metadata(parent)?;
        if !metadata.file_type().is_dir() {
            anyhow::bail!("automation parent is not a real directory");
        }
        if let Ok(metadata) = fs::symlink_metadata(path)
            && !metadata.file_type().is_file()
        {
            anyhow::bail!("automation target is not a regular file");
        }
        let temporary = parent.join(format!(
            ".automation.{}.{}.tmp",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)?
                .as_nanos()
        ));
        let mut file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o644)
            .custom_flags(libc::O_CLOEXEC | libc::O_NOFOLLOW)
            .open(&temporary)?;
        let result = (|| -> anyhow::Result<()> {
            file.write_all(toml::to_string_pretty(self)?.as_bytes())?;
            file.sync_all()?;
            fs::set_permissions(&temporary, fs::Permissions::from_mode(0o644))?;
            fs::rename(&temporary, path)?;
            OpenOptions::new()
                .read(true)
                .custom_flags(libc::O_CLOEXEC | libc::O_DIRECTORY | libc::O_NOFOLLOW)
                .open(parent)?
                .sync_all()?;
            Ok(())
        })();
        if result.is_err() {
            let _ = fs::remove_file(&temporary);
        }
        result
    }
}

const fn default_true() -> bool {
    true
}

const fn default_minimum_free_space_gib() -> u32 {
    DEFAULT_MINIMUM_FREE_SPACE_GIB
}

const fn default_scrub_interval_days() -> u32 {
    DEFAULT_SCRUB_INTERVAL_DAYS
}

const fn default_scrub_speed_limit_mib_per_sec() -> u32 {
    DEFAULT_SCRUB_SPEED_LIMIT_MIB_PER_SEC
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn default_configuration_passes_validation() {
        let config = AutomationConfig::default();
        assert!(config.validate().is_ok());
    }

    #[test]
    fn config_round_trips_through_toml() {
        let expected = AutomationConfig::default();
        let encoded = toml::to_string(&expected).unwrap();
        let decoded: AutomationConfig = toml::from_str(&encoded).unwrap();
        assert_eq!(decoded, expected);
    }

    #[test]
    fn older_notification_config_defaults_cleanup_notifications_off() {
        let encoded = toml::to_string(&AutomationConfig::default())
            .unwrap()
            .replace("notify_after_cleanup = false\n", "");
        let decoded: AutomationConfig = toml::from_str(&encoded).unwrap();
        assert!(!decoded.notifications.notify_after_cleanup);
    }

    #[test]
    fn older_config_defaults_minimum_free_space_to_forty_gib() {
        let encoded = toml::to_string(&AutomationConfig::default())
            .unwrap()
            .replace("minimum_free_space_gib = 40\n", "");
        let decoded: AutomationConfig = toml::from_str(&encoded).unwrap();
        assert_eq!(
            decoded.minimum_free_space_gib,
            DEFAULT_MINIMUM_FREE_SPACE_GIB
        );
        assert!(decoded.validate().is_ok());
    }

    #[test]
    fn older_config_without_integrity_section_uses_safe_defaults() {
        let legacy_toml = "\
schema_version = 1
minimum_free_space_gib = 40

[system]
is_auto_snapshot_enabled = true
snapshot_interval_hours = 24
is_auto_cleanup_enabled = true
keep_all_hours = 24
keep_daily_days = 7
keep_weekly_days = 30
keep_monthly_days = 365
keep_yearly = true

[home]
is_auto_snapshot_enabled = true
snapshot_interval_hours = 2
is_auto_cleanup_enabled = true
keep_all_hours = 24
keep_daily_days = 7
keep_weekly_days = 30
keep_monthly_days = 365
keep_yearly = true

[notifications]
notify_before_scheduled = false
notify_after_success = true
notify_after_cleanup = false
";
        let decoded: AutomationConfig = toml::from_str(legacy_toml).unwrap();
        assert_eq!(decoded.integrity, IntegrityPolicy::default());
        assert!(decoded.integrity.is_auto_scrub_enabled);
        assert_eq!(decoded.integrity.scrub_interval_days, 30);
        assert_eq!(decoded.integrity.scrub_speed_limit_mib_per_sec, 100);
        assert!(decoded.integrity.defer_on_battery);
        assert!(decoded.validate().is_ok());
    }

    #[test]
    fn integrity_policy_bounds_are_enforced() {
        let mut config = AutomationConfig::default();
        config.integrity.scrub_interval_days = 0;
        assert!(config.validate().is_err());
        config.integrity.scrub_interval_days = MAX_SCRUB_INTERVAL_DAYS + 1;
        assert!(config.validate().is_err());
        config.integrity.scrub_interval_days = MAX_SCRUB_INTERVAL_DAYS;
        assert!(config.validate().is_ok());

        config.integrity.scrub_speed_limit_mib_per_sec = 0;
        assert!(config.validate().is_ok());
        assert_eq!(config.integrity.speed_limit_bytes_per_sec(), 0);
        config.integrity.scrub_speed_limit_mib_per_sec = MAX_SCRUB_SPEED_LIMIT_MIB_PER_SEC + 1;
        assert!(config.validate().is_err());
        config.integrity.scrub_speed_limit_mib_per_sec = 100;
        assert_eq!(
            config.integrity.speed_limit_bytes_per_sec(),
            100 * 1024 * 1024
        );
        assert!(config.validate().is_ok());
    }

    #[test]
    fn minimum_free_space_allows_disabled_and_is_bounded() {
        let mut config = AutomationConfig::default();
        config.minimum_free_space_gib = 0;
        assert!(config.validate().is_ok());
        config.minimum_free_space_gib = MAXIMUM_MINIMUM_FREE_SPACE_GIB + 1;
        assert!(config.validate().is_err());
        config.minimum_free_space_gib = MAXIMUM_MINIMUM_FREE_SPACE_GIB;
        assert!(config.validate().is_ok());
    }
}
