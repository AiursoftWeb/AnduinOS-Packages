pub const APP_ID: &str = "com.anduinos.swapcontrol";
pub const VERSION: &str = env!("CARGO_PKG_VERSION");
pub const GETTEXT_PACKAGE: &str = "swapcontrol-gtk";

pub fn app_version() -> String {
    std::process::Command::new("dpkg-query")
        .args(["-W", "-f=${Version}", "anduinos-swapcontrol-gtk"])
        .output()
        .ok()
        .filter(|o| o.status.success())
        .and_then(|o| String::from_utf8(o.stdout).ok())
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| VERSION.to_string())
}
// sysctl configuration
pub const SYSCTL_CONF: &str = "/etc/sysctl.d/90-anduinos-swapcontrol.conf";

// Swap file
pub const SWAPFILE_PATH: &str = "/swapfile";

// zswap sysfs parameters
pub const ZSWAP_ENABLED: &str = "/sys/module/zswap/parameters/enabled";
pub const ZSWAP_COMPRESSOR: &str = "/sys/module/zswap/parameters/compressor";
pub const ZSWAP_MAX_POOL_PERCENT: &str = "/sys/module/zswap/parameters/max_pool_percent";
pub const ZSWAP_ACCEPT_THRESHOLD: &str = "/sys/module/zswap/parameters/accept_threshold_percent";
pub const ZSWAP_SHRINKER: &str = "/sys/module/zswap/parameters/shrinker_enabled";

// zram sysfs base
pub const ZRAM_SYSFS_DIR: &str = "/sys/block";

// zram config file (written by GUI, read by vendor service)
pub const ZRAM_CONFIG: &str = "/etc/default/anduinos-zram";
// vendor zram service (provided by anduinos-swap-config package)
pub const VENDOR_ZRAM_SERVICE: &str = "/usr/lib/systemd/system/anduinos-zram.service";

// zswap config file (written by GUI, read by vendor service)
pub const ZSWAP_CONFIG: &str = "/etc/default/anduinos-zswap";
// vendor zswap service (provided by anduinos-swap-config package)
pub const VENDOR_ZSWAP_SERVICE: &str = "/usr/lib/systemd/system/anduinos-zswap.service";

// Desktop memory protection helper (provided by optional anduinos-uresourced package)
pub const URESOURCED_HELPER: &str = "/usr/lib/anduinos-uresourced/helper";

// Proc / sys files
pub const PROC_SWAPS: &str = "/proc/swaps";
pub const PROC_MEMINFO: &str = "/proc/meminfo";
pub const PROC_CMDLINE: &str = "/proc/cmdline";

// Power / hibernation
pub const SYS_POWER_STATE: &str = "/sys/power/state";
pub const SYS_POWER_DISK: &str = "/sys/power/disk";
