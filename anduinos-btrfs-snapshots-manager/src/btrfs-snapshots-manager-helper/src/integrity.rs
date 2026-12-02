//! Automatic Btrfs integrity maintenance policy, scheduling state, and unified
//! per-device `scrub_speed_max` lifecycle management.
//!
//! Native Btrfs (`/var/lib/btrfs/scrub.status.<UUID>` and `btrfs scrub status`)
//! remains the authoritative store for live progress, resume checkpoints, and
//! error counters. This module persists only the thin scheduling metadata and
//! active speed-limit lease needed to enforce:
//! - 30-day first-install grace period and daily due evaluation
//! - Distinction between user cancellation and sleep/battery interruption
//! - Per-device `scrub_speed_max` rate limiting shared identically by `start`
//!   and `resume`, never loosening stricter admin limits and always restoring
//!   on normal exit, cancel, failure, or abrupt worker termination.

use std::collections::BTreeMap;
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::Command;

use anyhow::{Context, Result, bail};
use chrono::{DateTime, Duration, Utc};
use serde::{Deserialize, Serialize};
use snapshots_manager_common::IntegrityPolicy;

pub const INTEGRITY_STATE_SCHEMA_VERSION: u32 = 1;
pub const DEFAULT_SYSFS_BTRFS_ROOT: &str = "/sys/fs/btrfs";
/// Consecutive automatic maintenance failures before surfacing a persistent
/// maintenance alert to the user.
pub const PERSISTENT_FAILURE_THRESHOLD: u32 = 3;
/// Maximum retained historical/active integrity alerts persisted for headless catch-up.
pub const MAX_RETAINED_ALERTS: usize = 8;
const MAX_STATE_BYTES: u64 = 128 * 1024;
const SYSTEMD_AC_POWER: &str = "/usr/bin/systemd-ac-power";

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ScrubRunOrigin {
    Automatic,
    Manual,
}

impl ScrubRunOrigin {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Automatic => "automatic",
            Self::Manual => "manual",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DeferReason {
    OnBattery,
    SpeedLimitUnavailable,
    ReadOnlyFilesystem,
}

impl DeferReason {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::OnBattery => "on_battery",
            Self::SpeedLimitUnavailable => "speed_limit_unavailable",
            Self::ReadOnlyFilesystem => "read_only_filesystem",
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum NativeScrubState {
    Running,
    Interrupted { started_at: Option<String> },
    Finished,
    NeverRun,
    Unavailable,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum AutoScrubDecision {
    SkipDisabled,
    SkipAlreadyRunning,
    SkipNotDue,
    InitializeGracePeriod,
    Defer(DeferReason),
    Resume,
    StartFresh,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct DeviceSpeedLimitEntry {
    pub devid: u64,
    pub original_bytes: u64,
    pub applied_bytes: u64,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum IntegrityAlertKind {
    Repaired,
    Uncorrectable,
    MaintenanceFailed,
}

impl IntegrityAlertKind {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Repaired => "repaired",
            Self::Uncorrectable => "uncorrectable",
            Self::MaintenanceFailed => "maintenance_failed",
        }
    }

    pub const fn severity_rank(self) -> u8 {
        match self {
            Self::Uncorrectable => 3,
            Self::Repaired => 2,
            Self::MaintenanceFailed => 1,
        }
    }
}

/// Persisted user-facing integrity alert so desktop sessions that log in after
/// a background scrub completes still receive one deduplicated notification.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct IntegrityAlert {
    pub event_id: String,
    pub kind: IntegrityAlertKind,
    pub occurred_at: DateTime<Utc>,
    #[serde(default)]
    pub corrected_errors: u64,
    #[serde(default)]
    pub uncorrectable_errors: u64,
    #[serde(default)]
    pub consecutive_failures: u32,
    #[serde(default)]
    pub reason: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct SpeedLimitLease {
    pub fsid: String,
    pub applied_devices: Vec<DeviceSpeedLimitEntry>,
}

#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct FilesystemIntegrityState {
    #[serde(default)]
    pub first_seen_at: Option<DateTime<Utc>>,
    #[serde(default)]
    pub last_completed_at: Option<DateTime<Utc>>,
    #[serde(default)]
    pub last_completed_status: Option<String>,
    #[serde(default)]
    pub last_completed_corrected_errors: u64,
    #[serde(default)]
    pub last_completed_uncorrectable_errors: u64,
    #[serde(default)]
    pub last_completed_bytes_scrubbed: Option<u64>,
    #[serde(default)]
    pub last_user_cancelled_at: Option<DateTime<Utc>>,
    #[serde(default)]
    pub user_cancelled_started_at: Option<String>,
    #[serde(default)]
    pub last_interrupted_at: Option<DateTime<Utc>>,
    #[serde(default)]
    pub last_interrupted_reason: Option<String>,
    #[serde(default)]
    pub last_deferred_at: Option<DateTime<Utc>>,
    #[serde(default)]
    pub last_deferred_reason: Option<String>,
    #[serde(default)]
    pub consecutive_failures: u32,
    #[serde(default)]
    pub last_failure_at: Option<DateTime<Utc>>,
    #[serde(default)]
    pub last_failure_reason: Option<String>,
    #[serde(default)]
    pub pending_alert: Option<IntegrityAlert>,
    #[serde(default)]
    pub retained_alerts: Vec<IntegrityAlert>,
    #[serde(default)]
    pub active_run_origin: Option<ScrubRunOrigin>,
    #[serde(default)]
    pub active_speed_limit_lease: Option<SpeedLimitLease>,
}

impl FilesystemIntegrityState {
    pub fn schedule_anchor(&self) -> Option<DateTime<Utc>> {
        [
            self.last_completed_at,
            self.last_user_cancelled_at,
            self.first_seen_at,
        ]
        .into_iter()
        .flatten()
        .max()
    }

    pub fn is_interrupted_run_user_cancelled(&self, native_started_at: Option<&str>) -> bool {
        let Some(recorded) = self.user_cancelled_started_at.as_deref() else {
            return false;
        };
        match native_started_at {
            Some(actual) => recorded == actual,
            None => false,
        }
    }

    /// Return retained undelivered-candidate alerts ordered by severity (highest
    /// first) and then recency (newest first), keeping backward compatibility
    /// with state files that only populated `pending_alert`.
    pub fn effective_retained_alerts(&self) -> Vec<IntegrityAlert> {
        let mut alerts = if self.retained_alerts.is_empty() {
            self.pending_alert.iter().cloned().collect::<Vec<_>>()
        } else {
            self.retained_alerts.clone()
        };
        alerts.sort_by(|a, b| {
            b.kind
                .severity_rank()
                .cmp(&a.kind.severity_rank())
                .then_with(|| b.occurred_at.cmp(&a.occurred_at))
                .then_with(|| a.event_id.cmp(&b.event_id))
        });
        alerts
    }

    fn migrate_legacy_pending_alert(&mut self) {
        if self.retained_alerts.is_empty()
            && let Some(legacy) = self.pending_alert.take()
        {
            self.retained_alerts.push(legacy);
        }
    }

    fn normalize_retained_alerts(&mut self) {
        // Keep unique event IDs while preserving insertion order.
        let mut deduped: Vec<IntegrityAlert> = Vec::with_capacity(self.retained_alerts.len());
        for alert in self.retained_alerts.drain(..) {
            if !deduped
                .iter()
                .any(|existing| existing.event_id == alert.event_id)
            {
                deduped.push(alert);
            }
        }
        // Enforce bounded retention, always evicting the oldest lowest-severity
        // entry so Repaired or MaintenanceFailed never displaces Uncorrectable.
        while deduped.len() > MAX_RETAINED_ALERTS {
            if let Some((evict_idx, _)) = deduped.iter().enumerate().min_by(|(_, a), (_, b)| {
                a.kind
                    .severity_rank()
                    .cmp(&b.kind.severity_rank())
                    .then_with(|| a.occurred_at.cmp(&b.occurred_at))
            }) {
                deduped.remove(evict_idx);
            } else {
                break;
            }
        }
        self.retained_alerts = deduped;
        self.pending_alert = None;
        self.pending_alert = self.effective_retained_alerts().into_iter().next();
    }

    /// Record a completed scrub and return a new alert if the user should be
    /// notified (repaired or uncorrectable errors).
    ///
    /// Current health metrics (`last_completed_*`) always reflect the latest
    /// finished check, while historical data-corruption alerts (`Uncorrectable`
    /// and `Repaired`) remain retained for headless desktop catch-up so a later
    /// clean check never erases an unseen corruption event. Transient
    /// `MaintenanceFailed` alerts are cleared once a check succeeds.
    pub fn record_completion(
        &mut self,
        fsid: &str,
        completed_at: DateTime<Utc>,
        status: &str,
        corrected_errors: u64,
        uncorrectable_errors: u64,
        bytes_scrubbed: Option<u64>,
    ) -> Option<IntegrityAlert> {
        if self.first_seen_at.is_none() {
            self.first_seen_at = Some(completed_at);
        }
        self.last_completed_at = Some(completed_at);
        self.last_completed_status = Some(status.to_string());
        self.last_completed_corrected_errors = corrected_errors;
        self.last_completed_uncorrectable_errors = uncorrectable_errors;
        self.last_completed_bytes_scrubbed = bytes_scrubbed;
        self.user_cancelled_started_at = None;
        self.last_interrupted_at = None;
        self.last_interrupted_reason = None;
        self.last_deferred_at = None;
        self.last_deferred_reason = None;
        self.consecutive_failures = 0;
        self.last_failure_at = None;
        self.last_failure_reason = None;
        self.active_run_origin = None;

        self.migrate_legacy_pending_alert();
        // A completed check resolves transient maintenance failures, while
        // preserving unseen historical data-corruption alerts for catch-up.
        self.retained_alerts
            .retain(|alert| alert.kind != IntegrityAlertKind::MaintenanceFailed);

        let emitted = if uncorrectable_errors > 0 {
            let alert = IntegrityAlert {
                event_id: format!("{fsid}:uncorrectable:{}", uuid::Uuid::new_v4()),
                kind: IntegrityAlertKind::Uncorrectable,
                occurred_at: completed_at,
                corrected_errors,
                uncorrectable_errors,
                consecutive_failures: 0,
                reason: None,
            };
            self.retained_alerts.push(alert.clone());
            Some(alert)
        } else if corrected_errors > 0 {
            let alert = IntegrityAlert {
                event_id: format!("{fsid}:repaired:{}", uuid::Uuid::new_v4()),
                kind: IntegrityAlertKind::Repaired,
                occurred_at: completed_at,
                corrected_errors,
                uncorrectable_errors: 0,
                consecutive_failures: 0,
                reason: None,
            };
            self.retained_alerts.push(alert.clone());
            Some(alert)
        } else {
            None
        };

        self.normalize_retained_alerts();
        emitted
    }

    pub fn record_user_cancel(&mut self, cancelled_at: DateTime<Utc>, started_at: Option<String>) {
        if self.first_seen_at.is_none() {
            self.first_seen_at = Some(cancelled_at);
        }
        self.last_user_cancelled_at = Some(cancelled_at);
        self.user_cancelled_started_at = started_at;
        self.last_interrupted_at = None;
        self.last_interrupted_reason = None;
        self.active_run_origin = None;
    }

    pub fn record_interruption(&mut self, interrupted_at: DateTime<Utc>, reason: &str) {
        if self.first_seen_at.is_none() {
            self.first_seen_at = Some(interrupted_at);
        }
        self.last_interrupted_at = Some(interrupted_at);
        self.last_interrupted_reason = Some(reason.to_string());
        // Preserve resume eligibility: never mark a system/battery interruption as user-cancelled.
        self.user_cancelled_started_at = None;
        self.active_run_origin = None;
    }

    /// Record a scheduling deferral. Battery deferrals are expected and silent;
    /// persistent non-battery deferrals (e.g. unavailable rate limit or read-only
    /// root mount) count toward maintenance failure detection.
    pub fn record_deferral(
        &mut self,
        fsid: &str,
        deferred_at: DateTime<Utc>,
        reason: DeferReason,
    ) -> Option<IntegrityAlert> {
        self.last_deferred_at = Some(deferred_at);
        self.last_deferred_reason = Some(reason.as_str().to_string());
        match reason {
            DeferReason::OnBattery => None,
            DeferReason::SpeedLimitUnavailable | DeferReason::ReadOnlyFilesystem => {
                self.record_maintenance_failure(fsid, deferred_at, reason.as_str())
            }
        }
    }

    /// Record a failed automatic maintenance attempt. Once consecutive failures
    /// reach `PERSISTENT_FAILURE_THRESHOLD`, surface one deduplicated alert per
    /// failure streak without ever masking an active uncorrectable-error alert.
    pub fn record_maintenance_failure(
        &mut self,
        fsid: &str,
        failed_at: DateTime<Utc>,
        reason: &str,
    ) -> Option<IntegrityAlert> {
        self.consecutive_failures = self.consecutive_failures.saturating_add(1);
        self.last_failure_at = Some(failed_at);
        self.last_failure_reason = Some(reason.to_string());
        self.active_run_origin = None;

        if self.consecutive_failures < PERSISTENT_FAILURE_THRESHOLD {
            return None;
        }

        self.migrate_legacy_pending_alert();

        // Keep the same event_id across a single failure streak so users are not spammed daily.
        if let Some(existing) = self
            .retained_alerts
            .iter_mut()
            .find(|alert| alert.kind == IntegrityAlertKind::MaintenanceFailed)
        {
            existing.occurred_at = failed_at;
            existing.consecutive_failures = self.consecutive_failures;
            existing.reason = Some(reason.to_string());
            self.normalize_retained_alerts();
            return None;
        }

        let alert = IntegrityAlert {
            event_id: format!("{fsid}:maintenance_failed:{}", uuid::Uuid::new_v4()),
            kind: IntegrityAlertKind::MaintenanceFailed,
            occurred_at: failed_at,
            corrected_errors: 0,
            uncorrectable_errors: 0,
            consecutive_failures: self.consecutive_failures,
            reason: Some(reason.to_string()),
        };
        self.retained_alerts.push(alert.clone());
        self.normalize_retained_alerts();

        // Never mask an active uncorrectable-data condition with a lower-severity live alert.
        if self.last_completed_uncorrectable_errors > 0 {
            return None;
        }
        Some(alert)
    }
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct IntegrityStateStore {
    pub schema_version: u32,
    #[serde(default)]
    pub filesystems: BTreeMap<String, FilesystemIntegrityState>,
}

impl Default for IntegrityStateStore {
    fn default() -> Self {
        Self {
            schema_version: INTEGRITY_STATE_SCHEMA_VERSION,
            filesystems: BTreeMap::new(),
        }
    }
}

impl IntegrityStateStore {
    pub fn load(path: &Path) -> Result<Self> {
        let metadata = match fs::symlink_metadata(path) {
            Ok(metadata) => metadata,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                return Ok(Self::default());
            }
            Err(error) => return Err(error.into()),
        };
        if !metadata.file_type().is_file() || metadata.len() > MAX_STATE_BYTES {
            bail!("Integrity state file is not a bounded regular file");
        }
        let bytes = fs::read(path)
            .with_context(|| format!("Could not read integrity state {}", path.display()))?;
        let store: Self = serde_json::from_slice(&bytes)
            .with_context(|| format!("Could not parse integrity state {}", path.display()))?;
        if store.schema_version != INTEGRITY_STATE_SCHEMA_VERSION {
            bail!(
                "Unsupported integrity state schema version {}",
                store.schema_version
            );
        }
        Ok(store)
    }

    pub fn save(&self, path: &Path) -> Result<()> {
        let parent = path
            .parent()
            .ok_or_else(|| anyhow::anyhow!("integrity state path has no parent"))?;
        if !parent.exists() {
            fs::DirBuilder::new()
                .recursive(true)
                .mode(0o755)
                .create(parent)?;
        }
        let parent_meta = fs::symlink_metadata(parent)?;
        if !parent_meta.file_type().is_dir() {
            bail!("integrity state parent is not a real directory");
        }
        if let Ok(meta) = fs::symlink_metadata(path)
            && !meta.file_type().is_file()
        {
            bail!("integrity state target is not a regular file");
        }
        let temporary = parent.join(format!(
            ".integrity-state.{}.{}.tmp",
            std::process::id(),
            uuid::Uuid::new_v4()
        ));
        let mut file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .custom_flags(libc::O_CLOEXEC | libc::O_NOFOLLOW)
            .open(&temporary)?;
        let result = (|| -> Result<()> {
            file.write_all(&serde_json::to_vec_pretty(self)?)?;
            file.sync_all()?;
            fs::set_permissions(&temporary, fs::Permissions::from_mode(0o600))?;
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

    pub fn entry_mut(&mut self, fsid: &str) -> &mut FilesystemIntegrityState {
        self.filesystems.entry(fsid.to_string()).or_default()
    }
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct IntegrityAlertSummary {
    pub event_id: String,
    pub kind: String,
    pub occurred_at: String,
    pub corrected_errors: u64,
    pub uncorrectable_errors: u64,
    pub consecutive_failures: u32,
    pub reason: Option<String>,
}

impl From<&IntegrityAlert> for IntegrityAlertSummary {
    fn from(alert: &IntegrityAlert) -> Self {
        Self {
            event_id: alert.event_id.clone(),
            kind: alert.kind.as_str().to_string(),
            occurred_at: alert.occurred_at.to_rfc3339(),
            corrected_errors: alert.corrected_errors,
            uncorrectable_errors: alert.uncorrectable_errors,
            consecutive_failures: alert.consecutive_failures,
            reason: alert.reason.clone(),
        }
    }
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct IntegrityStatusSummary {
    pub fsid: Option<String>,
    pub enabled: bool,
    pub interval_days: u32,
    pub per_device_speed_limit_mib_per_sec: u32,
    pub defer_on_battery: bool,
    pub first_seen_at: Option<String>,
    pub last_completed_at: Option<String>,
    pub next_due_at: Option<String>,
    pub last_completed_status: Option<String>,
    pub last_completed_corrected_errors: u64,
    pub last_completed_uncorrectable_errors: u64,
    pub last_completed_bytes_scrubbed: Option<u64>,
    pub last_interrupted_at: Option<String>,
    pub last_interrupted_reason: Option<String>,
    pub last_deferred_at: Option<String>,
    pub last_deferred_reason: Option<String>,
    pub last_failure_at: Option<String>,
    pub last_failure_reason: Option<String>,
    pub consecutive_failures: u32,
    pub pending_alert: Option<IntegrityAlertSummary>,
    #[serde(default)]
    pub pending_alerts: Vec<IntegrityAlertSummary>,
    pub active_run_origin: Option<String>,
    pub resume_pending: bool,
    #[serde(default)]
    pub state_error: Option<String>,
}

pub fn build_status_summary(
    fsid: Option<&str>,
    policy: &IntegrityPolicy,
    state: Option<&FilesystemIntegrityState>,
    native: &NativeScrubState,
) -> IntegrityStatusSummary {
    let resume_pending = match native {
        NativeScrubState::Interrupted { started_at } => state
            .map(|s| !s.is_interrupted_run_user_cancelled(started_at.as_deref()))
            .unwrap_or(true),
        _ => false,
    };
    let next_due_at = if policy.is_auto_scrub_enabled {
        state.and_then(|s| {
            s.schedule_anchor().map(|anchor| {
                (anchor + Duration::days(i64::from(policy.scrub_interval_days))).to_rfc3339()
            })
        })
    } else {
        None
    };

    IntegrityStatusSummary {
        fsid: fsid.map(str::to_string),
        enabled: policy.is_auto_scrub_enabled,
        interval_days: policy.scrub_interval_days,
        per_device_speed_limit_mib_per_sec: policy.scrub_speed_limit_mib_per_sec,
        defer_on_battery: policy.defer_on_battery,
        first_seen_at: state.and_then(|s| s.first_seen_at.map(|t| t.to_rfc3339())),
        last_completed_at: state.and_then(|s| s.last_completed_at.map(|t| t.to_rfc3339())),
        next_due_at,
        last_completed_status: state.and_then(|s| s.last_completed_status.clone()),
        last_completed_corrected_errors: state
            .map(|s| s.last_completed_corrected_errors)
            .unwrap_or(0),
        last_completed_uncorrectable_errors: state
            .map(|s| s.last_completed_uncorrectable_errors)
            .unwrap_or(0),
        last_completed_bytes_scrubbed: state.and_then(|s| s.last_completed_bytes_scrubbed),
        last_interrupted_at: state.and_then(|s| s.last_interrupted_at.map(|t| t.to_rfc3339())),
        last_interrupted_reason: state.and_then(|s| s.last_interrupted_reason.clone()),
        last_deferred_at: state.and_then(|s| s.last_deferred_at.map(|t| t.to_rfc3339())),
        last_deferred_reason: state.and_then(|s| s.last_deferred_reason.clone()),
        last_failure_at: state.and_then(|s| s.last_failure_at.map(|t| t.to_rfc3339())),
        last_failure_reason: state.and_then(|s| s.last_failure_reason.clone()),
        consecutive_failures: state.map(|s| s.consecutive_failures).unwrap_or(0),
        pending_alert: state.and_then(|s| {
            s.effective_retained_alerts()
                .first()
                .map(IntegrityAlertSummary::from)
        }),
        pending_alerts: state
            .map(|s| {
                s.effective_retained_alerts()
                    .iter()
                    .map(IntegrityAlertSummary::from)
                    .collect()
            })
            .unwrap_or_default(),
        active_run_origin: state
            .and_then(|s| s.active_run_origin)
            .map(|o| o.as_str().to_string()),
        resume_pending,
        state_error: None,
    }
}

/// Pure scheduling decision function for automatic integrity checks.
pub fn decide_automatic_action(
    now: DateTime<Utc>,
    policy: &IntegrityPolicy,
    state: &FilesystemIntegrityState,
    native: &NativeScrubState,
    is_on_ac_power: bool,
    is_mount_read_only: bool,
) -> AutoScrubDecision {
    if !policy.is_auto_scrub_enabled {
        return AutoScrubDecision::SkipDisabled;
    }
    if matches!(native, NativeScrubState::Running) {
        return AutoScrubDecision::SkipAlreadyRunning;
    }
    if is_mount_read_only {
        return AutoScrubDecision::Defer(DeferReason::ReadOnlyFilesystem);
    }

    if let NativeScrubState::Interrupted { started_at } = native
        && !state.is_interrupted_run_user_cancelled(started_at.as_deref())
    {
        if policy.defer_on_battery && !is_on_ac_power {
            return AutoScrubDecision::Defer(DeferReason::OnBattery);
        }
        return AutoScrubDecision::Resume;
    }

    let Some(anchor) = state.schedule_anchor() else {
        return AutoScrubDecision::InitializeGracePeriod;
    };
    let next_due = anchor + Duration::days(i64::from(policy.scrub_interval_days));
    if now < next_due {
        return AutoScrubDecision::SkipNotDue;
    }
    if policy.defer_on_battery && !is_on_ac_power {
        return AutoScrubDecision::Defer(DeferReason::OnBattery);
    }
    AutoScrubDecision::StartFresh
}

/// Validate a canonical lowercase Btrfs FSID UUID before using it in sysfs paths.
pub fn validate_fsid(fsid: &str) -> Result<String> {
    let parsed = uuid::Uuid::parse_str(fsid.trim())
        .with_context(|| format!("Invalid Btrfs filesystem UUID: {fsid}"))?;
    Ok(parsed.hyphenated().to_string())
}

pub fn parse_fsid_from_filesystem_show(output: &str) -> Option<String> {
    for line in output.lines() {
        let Some((_, rest)) = line.split_once("uuid:") else {
            continue;
        };
        if let Some(token) = rest.split_whitespace().next()
            && let Ok(valid) = validate_fsid(token)
        {
            return Some(valid);
        }
    }
    None
}

pub fn is_on_ac_power() -> bool {
    match Command::new(SYSTEMD_AC_POWER)
        .env_clear()
        .env("PATH", "/usr/sbin:/usr/bin:/sbin:/bin")
        .status()
    {
        Ok(status) => status.success(),
        // Desktop systems without a battery return 0 from systemd-ac-power.
        // If systemd-ac-power itself is unavailable, default conservatively to AC
        // only when no discharging battery is found in sysfs.
        Err(_) => !has_discharging_battery_in_sysfs(Path::new("/sys/class/power_supply")),
    }
}

fn has_discharging_battery_in_sysfs(power_supply_dir: &Path) -> bool {
    let Ok(entries) = fs::read_dir(power_supply_dir) else {
        return false;
    };
    for entry in entries.flatten() {
        let path = entry.path();
        let kind = fs::read_to_string(path.join("type")).unwrap_or_default();
        if kind.trim().eq_ignore_ascii_case("Battery") {
            let status = fs::read_to_string(path.join("status")).unwrap_or_default();
            if status.trim().eq_ignore_ascii_case("Discharging") {
                return true;
            }
        }
    }
    false
}

/// RAII + persistent-lease guard for per-device Btrfs `scrub_speed_max`.
///
/// Both `scrub start` and `scrub resume` share this exact lifecycle:
/// - Never loosens an administrator's stricter existing `scrub_speed_max`
/// - Persists original limits to `integrity-state.json` before modifying sysfs
/// - Rolls back immediately if any device fails to apply
/// - Restores original values on `release()` / `Drop` (only if still equal to
///   what we wrote) and supports crash/SIGKILL recovery via `reconcile_stale_lease`.
#[derive(Debug)]
pub struct SpeedLimitGuard {
    sysfs_btrfs_root: PathBuf,
    state_path: PathBuf,
    lease: Option<SpeedLimitLease>,
}

impl SpeedLimitGuard {
    pub fn noop(sysfs_btrfs_root: impl Into<PathBuf>, state_path: impl Into<PathBuf>) -> Self {
        Self {
            sysfs_btrfs_root: sysfs_btrfs_root.into(),
            state_path: state_path.into(),
            lease: None,
        }
    }

    #[cfg(test)]
    pub fn lease(&self) -> Option<&SpeedLimitLease> {
        self.lease.as_ref()
    }

    pub fn release(&mut self) -> Result<()> {
        let Some(lease) = self.lease.take() else {
            return Ok(());
        };
        restore_lease_values(&self.sysfs_btrfs_root, &lease)?;
        clear_persisted_lease(&self.state_path, &lease.fsid)?;
        Ok(())
    }
}

impl Drop for SpeedLimitGuard {
    fn drop(&mut self) {
        if let Some(lease) = self.lease.take() {
            match restore_lease_values(&self.sysfs_btrfs_root, &lease) {
                Ok(()) => {
                    if let Err(error) = clear_persisted_lease(&self.state_path, &lease.fsid) {
                        log::warn!(
                            "Could not clear scrub speed-limit lease for {}: {error:#}",
                            lease.fsid
                        );
                    }
                }
                Err(error) => {
                    log::warn!(
                        "Could not restore scrub_speed_max for {}; retaining persisted lease for later reconciliation: {error:#}",
                        lease.fsid
                    );
                }
            }
        }
    }
}

fn device_speed_limit_paths(sysfs_btrfs_root: &Path, fsid: &str) -> Result<Vec<(u64, PathBuf)>> {
    let fsid = validate_fsid(fsid)?;
    let devinfo_dir = sysfs_btrfs_root.join(&fsid).join("devinfo");
    let entries = fs::read_dir(&devinfo_dir).with_context(|| {
        format!(
            "Could not enumerate Btrfs devinfo directory {}",
            devinfo_dir.display()
        )
    })?;
    let mut devices = Vec::new();
    for entry in entries {
        let entry = entry?;
        let name = entry.file_name();
        let Some(name_str) = name.to_str() else {
            continue;
        };
        let Ok(devid) = name_str.parse::<u64>() else {
            continue;
        };
        let speed_path = entry.path().join("scrub_speed_max");
        let meta = fs::symlink_metadata(&speed_path).with_context(|| {
            format!(
                "Could not inspect scrub_speed_max control {}",
                speed_path.display()
            )
        })?;
        if !meta.file_type().is_file() {
            bail!(
                "Refusing non-regular scrub_speed_max path {}",
                speed_path.display()
            );
        }
        devices.push((devid, speed_path));
    }
    devices.sort_by_key(|(devid, _)| *devid);
    if devices.is_empty() {
        bail!(
            "No Btrfs scrub_speed_max sysfs controls found under {}",
            devinfo_dir.display()
        );
    }
    Ok(devices)
}

fn read_u64_sysfs(path: &Path) -> Result<u64> {
    let text =
        fs::read_to_string(path).with_context(|| format!("Could not read {}", path.display()))?;
    text.trim().parse::<u64>().with_context(|| {
        format!(
            "Could not parse integer in {}: '{}'",
            path.display(),
            text.trim()
        )
    })
}

fn write_u64_sysfs(path: &Path, value: u64) -> Result<()> {
    let mut file = OpenOptions::new()
        .write(true)
        .truncate(true)
        .custom_flags(libc::O_CLOEXEC | libc::O_NOFOLLOW)
        .open(path)
        .with_context(|| format!("Could not open {} for writing", path.display()))?;
    file.write_all(format!("{value}\n").as_bytes())
        .with_context(|| format!("Could not write {value} to {}", path.display()))?;
    Ok(())
}

/// Apply a per-device `scrub_speed_max` limit for `fsid` and persist a lease
/// for crash recovery. If `target_bytes_per_sec == 0`, leaves all existing
/// device limits untouched.
pub fn acquire_speed_limit(
    sysfs_btrfs_root: &Path,
    state_path: &Path,
    fsid: &str,
    target_bytes_per_sec: u64,
) -> Result<SpeedLimitGuard> {
    let fsid = validate_fsid(fsid)?;
    if target_bytes_per_sec == 0 {
        return Ok(SpeedLimitGuard::noop(sysfs_btrfs_root, state_path));
    }

    // Verify persisted state is readable and no earlier unrestored lease exists
    // before reading or modifying sysfs (even if current sysfs values already
    // equal target_bytes_per_sec due to an unrestored lease).
    let mut store = IntegrityStateStore::load(state_path)?;
    if store
        .filesystems
        .get(&fsid)
        .and_then(|entry| entry.active_speed_limit_lease.as_ref())
        .is_some()
    {
        bail!(
            "Cannot apply scrub speed limit for {fsid}: a previous speed-limit lease has not been restored yet"
        );
    }

    let devices = device_speed_limit_paths(sysfs_btrfs_root, &fsid)?;
    let mut planned = Vec::new();
    for (devid, path) in &devices {
        let current = read_u64_sysfs(path)?;
        // Never loosen an administrator's stricter existing limit.
        if current > 0 && current <= target_bytes_per_sec {
            continue;
        }
        planned.push((
            DeviceSpeedLimitEntry {
                devid: *devid,
                original_bytes: current,
                applied_bytes: target_bytes_per_sec,
            },
            path.clone(),
        ));
    }

    if planned.is_empty() {
        return Ok(SpeedLimitGuard::noop(sysfs_btrfs_root, state_path));
    }

    let lease = SpeedLimitLease {
        fsid: fsid.clone(),
        applied_devices: planned.iter().map(|(entry, _)| entry.clone()).collect(),
    };

    // Persist lease BEFORE modifying sysfs so even SIGKILL mid-apply can be
    // reconciled cleanly on the next status/startup/scheduler cycle.
    store.entry_mut(&fsid).active_speed_limit_lease = Some(lease.clone());
    store.save(state_path)?;

    let mut written: Vec<(DeviceSpeedLimitEntry, PathBuf)> = Vec::new();
    for (entry, path) in planned {
        if let Err(error) = write_u64_sysfs(&path, entry.applied_bytes) {
            rollback_written_limits(state_path, &fsid, written);
            return Err(error);
        }
        written.push((entry, path));
    }

    Ok(SpeedLimitGuard {
        sysfs_btrfs_root: sysfs_btrfs_root.to_path_buf(),
        state_path: state_path.to_path_buf(),
        lease: Some(lease),
    })
}

fn rollback_written_limits(
    state_path: &Path,
    fsid: &str,
    written: Vec<(DeviceSpeedLimitEntry, PathBuf)>,
) {
    let mut all_rolled_back = true;
    for (prev, prev_path) in written.into_iter().rev() {
        if let Err(rollback_error) = write_u64_sysfs(&prev_path, prev.original_bytes) {
            all_rolled_back = false;
            log::warn!(
                "Could not roll back scrub_speed_max at {} to {}: {rollback_error:#}",
                prev_path.display(),
                prev.original_bytes
            );
        }
    }
    if all_rolled_back {
        if let Err(clear_error) = clear_persisted_lease(state_path, fsid) {
            log::warn!(
                "Could not clear rolled-back scrub speed-limit lease for {fsid}: {clear_error:#}"
            );
        }
    } else {
        log::warn!(
            "Retaining persisted scrub speed-limit lease for {fsid} because rollback failed on one or more devices"
        );
    }
}

fn restore_lease_values(sysfs_btrfs_root: &Path, lease: &SpeedLimitLease) -> Result<()> {
    let fsid = validate_fsid(&lease.fsid)?;
    let mut first_error: Option<anyhow::Error> = None;
    for entry in &lease.applied_devices {
        let path = sysfs_btrfs_root
            .join(&fsid)
            .join("devinfo")
            .join(entry.devid.to_string())
            .join("scrub_speed_max");
        if !path.exists() {
            continue;
        }
        match read_u64_sysfs(&path) {
            Ok(current) if current == entry.applied_bytes => {
                if let Err(error) = write_u64_sysfs(&path, entry.original_bytes)
                    && first_error.is_none()
                {
                    first_error = Some(error);
                }
            }
            Ok(_) => {
                // Administrator changed scrub_speed_max independently during the run;
                // do not clobber their newer explicit limit.
            }
            Err(error) => {
                if first_error.is_none() {
                    first_error = Some(error);
                }
            }
        }
    }
    if let Some(error) = first_error {
        return Err(error);
    }
    Ok(())
}

fn clear_persisted_lease(state_path: &Path, fsid: &str) -> Result<()> {
    let mut store = IntegrityStateStore::load(state_path)?;
    if let Some(entry) = store.filesystems.get_mut(fsid)
        && entry.active_speed_limit_lease.is_some()
    {
        entry.active_speed_limit_lease = None;
        store.save(state_path)?;
    }
    Ok(())
}

/// Reconcile any persisted speed-limit lease left behind by an abrupt worker or
/// helper termination (e.g. `SIGKILL`). Never modifies limits while a scrub is
/// still running on that FSID.
pub fn reconcile_stale_lease(
    sysfs_btrfs_root: &Path,
    state_path: &Path,
    fsid: &str,
    is_scrub_running: bool,
) -> Result<bool> {
    if is_scrub_running {
        return Ok(false);
    }
    let fsid = validate_fsid(fsid)?;
    let mut store = IntegrityStateStore::load(state_path)?;
    let Some(lease) = store
        .filesystems
        .get(&fsid)
        .and_then(|entry| entry.active_speed_limit_lease.clone())
    else {
        return Ok(false);
    };
    restore_lease_values(sysfs_btrfs_root, &lease)?;
    if let Some(entry) = store.filesystems.get_mut(&fsid) {
        entry.active_speed_limit_lease = None;
        entry.active_run_origin = None;
    }
    store.save(state_path)?;
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::*;
    use chrono::TimeZone;

    fn sample_time(day: u32) -> DateTime<Utc> {
        Utc.with_ymd_and_hms(2026, 12, day, 12, 0, 0).unwrap()
    }

    fn temp_dir(label: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "anduinos-integrity-test-{label}-{}-{}",
            std::process::id(),
            uuid::Uuid::new_v4()
        ));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn setup_fake_sysfs(root: &Path, fsid: &str, devices: &[(u64, u64)]) {
        for (devid, initial) in devices {
            let dir = root.join(fsid).join("devinfo").join(devid.to_string());
            fs::create_dir_all(&dir).unwrap();
            fs::write(dir.join("scrub_speed_max"), format!("{initial}\n")).unwrap();
        }
    }

    #[test]
    fn first_install_initializes_30_day_grace_period() {
        let policy = IntegrityPolicy::default();
        let state = FilesystemIntegrityState::default();
        let decision = decide_automatic_action(
            sample_time(1),
            &policy,
            &state,
            &NativeScrubState::NeverRun,
            true,
            false,
        );
        assert_eq!(decision, AutoScrubDecision::InitializeGracePeriod);

        let mut initialized = state;
        initialized.first_seen_at = Some(sample_time(1));
        assert_eq!(
            decide_automatic_action(
                sample_time(15),
                &policy,
                &initialized,
                &NativeScrubState::NeverRun,
                true,
                false,
            ),
            AutoScrubDecision::SkipNotDue
        );
        assert_eq!(
            decide_automatic_action(
                sample_time(1) + Duration::days(30),
                &policy,
                &initialized,
                &NativeScrubState::NeverRun,
                true,
                false,
            ),
            AutoScrubDecision::StartFresh
        );
    }

    #[test]
    fn completed_scrub_with_uncorrectable_errors_does_not_loop_daily() {
        let policy = IntegrityPolicy::default();
        let mut state = FilesystemIntegrityState::default();
        let completed = sample_time(1);
        state.record_completion("test-fsid", completed, "errors", 0, 4, Some(1024));
        assert_eq!(state.last_completed_at, Some(completed));
        assert_eq!(state.last_completed_uncorrectable_errors, 4);

        // Next day: must NOT re-run immediately even though errors exist.
        assert_eq!(
            decide_automatic_action(
                completed + Duration::days(1),
                &policy,
                &state,
                &NativeScrubState::Finished,
                true,
                false,
            ),
            AutoScrubDecision::SkipNotDue
        );
        // After 30 days: due again.
        assert_eq!(
            decide_automatic_action(
                completed + Duration::days(30),
                &policy,
                &state,
                &NativeScrubState::Finished,
                true,
                false,
            ),
            AutoScrubDecision::StartFresh
        );
    }

    #[test]
    fn user_cancel_waits_for_next_cycle_while_sleep_or_battery_interrupt_resumes() {
        let policy = IntegrityPolicy::default();
        let native_interrupted = NativeScrubState::Interrupted {
            started_at: Some("Tue Dec  1 12:00:00 2026".into()),
        };

        // 1. User cancelled this exact run -> do NOT resume the next day.
        let mut user_cancelled = FilesystemIntegrityState::default();
        user_cancelled.record_user_cancel(sample_time(1), Some("Tue Dec  1 12:00:00 2026".into()));
        assert_eq!(
            decide_automatic_action(
                sample_time(2),
                &policy,
                &user_cancelled,
                &native_interrupted,
                true,
                false,
            ),
            AutoScrubDecision::SkipNotDue
        );
        // After full 30-day interval -> fresh start.
        assert_eq!(
            decide_automatic_action(
                sample_time(1) + Duration::days(30),
                &policy,
                &user_cancelled,
                &native_interrupted,
                true,
                false,
            ),
            AutoScrubDecision::StartFresh
        );

        // 2. Sleep or battery interruption (not user-cancelled) -> resume on AC, defer on battery.
        let mut interrupted = FilesystemIntegrityState::default();
        interrupted.record_interruption(sample_time(1), "on_battery");
        assert_eq!(
            decide_automatic_action(
                sample_time(2),
                &policy,
                &interrupted,
                &native_interrupted,
                false,
                false,
            ),
            AutoScrubDecision::Defer(DeferReason::OnBattery)
        );
        assert_eq!(
            decide_automatic_action(
                sample_time(2),
                &policy,
                &interrupted,
                &native_interrupted,
                true,
                false,
            ),
            AutoScrubDecision::Resume
        );
    }

    #[test]
    fn respects_disabled_already_running_and_read_only_mount() {
        let mut policy = IntegrityPolicy::default();
        let mut state = FilesystemIntegrityState::default();
        state.first_seen_at = Some(sample_time(1) - Duration::days(45));

        assert_eq!(
            decide_automatic_action(
                sample_time(1),
                &policy,
                &state,
                &NativeScrubState::Running,
                true,
                false,
            ),
            AutoScrubDecision::SkipAlreadyRunning
        );
        assert_eq!(
            decide_automatic_action(
                sample_time(1),
                &policy,
                &state,
                &NativeScrubState::Finished,
                true,
                true,
            ),
            AutoScrubDecision::Defer(DeferReason::ReadOnlyFilesystem)
        );

        policy.is_auto_scrub_enabled = false;
        assert_eq!(
            decide_automatic_action(
                sample_time(1),
                &policy,
                &state,
                &NativeScrubState::Finished,
                true,
                false,
            ),
            AutoScrubDecision::SkipDisabled
        );
    }

    #[test]
    fn speed_limit_never_loosens_stricter_admin_limit_and_restores_on_drop() {
        let dir = temp_dir("speed-limit");
        let sysfs = dir.join("sysfs");
        let state_path = dir.join("integrity-state.json");
        let fsid = "fb243e52-7c79-4261-a9e6-657b745d10c6";
        let cap = 100 * 1024 * 1024;
        let stricter = 40 * 1024 * 1024;
        let looser = 250 * 1024 * 1024;
        // dev 1: unlimited (0) -> set to 100 MiB/s
        // dev 2: stricter admin limit (40 MiB/s) -> MUST remain 40 MiB/s
        // dev 3: looser admin limit (250 MiB/s) -> temporarily lowered to 100 MiB/s, restored to 250 MiB/s
        setup_fake_sysfs(&sysfs, fsid, &[(1, 0), (2, stricter), (3, looser)]);

        {
            let guard = acquire_speed_limit(&sysfs, &state_path, fsid, cap).unwrap();
            let lease = guard.lease().unwrap();
            assert_eq!(lease.applied_devices.len(), 2);
            assert_eq!(
                read_u64_sysfs(&sysfs.join(fsid).join("devinfo/1/scrub_speed_max")).unwrap(),
                cap
            );
            assert_eq!(
                read_u64_sysfs(&sysfs.join(fsid).join("devinfo/2/scrub_speed_max")).unwrap(),
                stricter
            );
            assert_eq!(
                read_u64_sysfs(&sysfs.join(fsid).join("devinfo/3/scrub_speed_max")).unwrap(),
                cap
            );
        }

        // After Drop: dev 1 restored to 0, dev 2 untouched, dev 3 restored to 250 MiB/s.
        assert_eq!(
            read_u64_sysfs(&sysfs.join(fsid).join("devinfo/1/scrub_speed_max")).unwrap(),
            0
        );
        assert_eq!(
            read_u64_sysfs(&sysfs.join(fsid).join("devinfo/2/scrub_speed_max")).unwrap(),
            stricter
        );
        assert_eq!(
            read_u64_sysfs(&sysfs.join(fsid).join("devinfo/3/scrub_speed_max")).unwrap(),
            looser
        );
        let persisted = IntegrityStateStore::load(&state_path).unwrap();
        assert!(
            persisted.filesystems[fsid]
                .active_speed_limit_lease
                .is_none()
        );

        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn stale_lease_after_abrupt_termination_is_reconciled_only_when_idle() {
        let dir = temp_dir("stale-lease");
        let sysfs = dir.join("sysfs");
        let state_path = dir.join("integrity-state.json");
        let fsid = "fb243e52-7c79-4261-a9e6-657b745d10c6";
        let cap = 100 * 1024 * 1024;
        setup_fake_sysfs(&sysfs, fsid, &[(1, 0), (2, 200 * 1024 * 1024)]);

        // Simulate abrupt SIGKILL by forgetting the guard without running Drop.
        let guard = acquire_speed_limit(&sysfs, &state_path, fsid, cap).unwrap();
        std::mem::forget(guard);

        assert_eq!(
            read_u64_sysfs(&sysfs.join(fsid).join("devinfo/1/scrub_speed_max")).unwrap(),
            cap
        );
        // While scrub is still active, reconciliation must leave the limit alone.
        assert!(!reconcile_stale_lease(&sysfs, &state_path, fsid, true).unwrap());
        assert_eq!(
            read_u64_sysfs(&sysfs.join(fsid).join("devinfo/1/scrub_speed_max")).unwrap(),
            cap
        );

        // Once idle, reconciliation restores original values and clears the lease.
        assert!(reconcile_stale_lease(&sysfs, &state_path, fsid, false).unwrap());
        assert_eq!(
            read_u64_sysfs(&sysfs.join(fsid).join("devinfo/1/scrub_speed_max")).unwrap(),
            0
        );
        assert_eq!(
            read_u64_sysfs(&sysfs.join(fsid).join("devinfo/2/scrub_speed_max")).unwrap(),
            200 * 1024 * 1024
        );
        let persisted = IntegrityStateStore::load(&state_path).unwrap();
        assert!(
            persisted.filesystems[fsid]
                .active_speed_limit_lease
                .is_none()
        );

        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn failed_speed_limit_apply_rolls_back_earlier_devices() {
        let dir = temp_dir("speed-rollback");
        let sysfs = dir.join("sysfs");
        let state_path = dir.join("integrity-state.json");
        let fsid = "fb243e52-7c79-4261-a9e6-657b745d10c6";
        setup_fake_sysfs(&sysfs, fsid, &[(1, 0), (2, 0)]);

        // Make dev 2 read-only so writing fails after dev 1 succeeds.
        let dev2_path = sysfs.join(fsid).join("devinfo/2/scrub_speed_max");
        fs::set_permissions(&dev2_path, fs::Permissions::from_mode(0o444)).unwrap();

        let result = acquire_speed_limit(&sysfs, &state_path, fsid, 100 * 1024 * 1024);
        // Only assert write failure when not running as root (root bypasses 0444).
        if nix::unistd::geteuid().as_raw() != 0 {
            assert!(result.is_err());
            assert_eq!(
                read_u64_sysfs(&sysfs.join(fsid).join("devinfo/1/scrub_speed_max")).unwrap(),
                0
            );
            let persisted = IntegrityStateStore::load(&state_path).unwrap();
            assert!(
                persisted.filesystems[fsid]
                    .active_speed_limit_lease
                    .is_none()
            );
        }

        fs::set_permissions(&dev2_path, fs::Permissions::from_mode(0o644)).unwrap();
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn parses_canonical_fsid_from_btrfs_filesystem_show() {
        let output = "\
Label: none  uuid: fb243e52-7c79-4261-a9e6-657b745d10c6
\tTotal devices 1 FS bytes used 12.34GiB
\tdevid    1 size 100.00GiB used 15.00GiB path /dev/nvme0n1p4
";
        assert_eq!(
            parse_fsid_from_filesystem_show(output),
            Some("fb243e52-7c79-4261-a9e6-657b745d10c6".into())
        );
    }

    #[test]
    fn alert_policy_matches_completion_and_silent_rules() {
        let fsid = "fb243e52-7c79-4261-a9e6-657b745d10c6";
        let mut state = FilesystemIntegrityState::default();

        // 1. Clean completion is silent and leaves no pending alert.
        assert!(
            state
                .record_completion(fsid, sample_time(1), "finished-clean", 0, 0, Some(1024))
                .is_none()
        );
        assert!(state.pending_alert.is_none());

        // 2. Battery deferral is silent and does not count as a failure.
        assert!(
            state
                .record_deferral(fsid, sample_time(2), DeferReason::OnBattery)
                .is_none()
        );
        assert_eq!(state.consecutive_failures, 0);
        assert!(state.pending_alert.is_none());

        // 3. Repaired errors produce a deduplicated Repaired alert.
        let repaired = state
            .record_completion(
                fsid,
                sample_time(3),
                "finished-repaired:2",
                2,
                0,
                Some(2048),
            )
            .expect("repaired errors must emit an alert");
        assert_eq!(repaired.kind, IntegrityAlertKind::Repaired);
        assert_eq!(repaired.corrected_errors, 2);
        assert_eq!(repaired.uncorrectable_errors, 0);
        assert_eq!(state.pending_alert.as_ref(), Some(&repaired));

        // 4. Uncorrectable errors produce a distinct Critical alert with a new event_id.
        let uncorrectable = state
            .record_completion(
                fsid,
                sample_time(4),
                "finished-with-errors:3",
                1,
                3,
                Some(2048),
            )
            .expect("uncorrectable errors must emit an alert");
        assert_eq!(uncorrectable.kind, IntegrityAlertKind::Uncorrectable);
        assert_eq!(uncorrectable.uncorrectable_errors, 3);
        assert_ne!(uncorrectable.event_id, repaired.event_id);

        // 5. Subsequent Repaired check must NOT overwrite or displace Uncorrectable.
        let later_repaired = state
            .record_completion(
                fsid,
                sample_time(5),
                "finished-repaired:1",
                1,
                0,
                Some(2048),
            )
            .expect("later repaired alert must emit");
        assert_eq!(later_repaired.kind, IntegrityAlertKind::Repaired);
        assert_eq!(state.last_completed_corrected_errors, 1);
        assert_eq!(state.last_completed_uncorrectable_errors, 0);
        assert_eq!(
            state.pending_alert.as_ref().map(|a| a.kind),
            Some(IntegrityAlertKind::Uncorrectable)
        );
        let retained_ids: Vec<String> = state
            .effective_retained_alerts()
            .into_iter()
            .map(|a| a.event_id)
            .collect();
        assert!(retained_ids.contains(&uncorrectable.event_id));
        assert!(retained_ids.contains(&later_repaired.event_id));

        // 6. Subsequent clean check updates current health metrics to 0 errors,
        // stays silent, and still retains historical data-corruption alerts for
        // headless desktop sessions that have not yet seen them.
        assert!(
            state
                .record_completion(fsid, sample_time(6), "finished-clean", 0, 0, Some(2048))
                .is_none()
        );
        assert_eq!(state.last_completed_corrected_errors, 0);
        assert_eq!(state.last_completed_uncorrectable_errors, 0);
        assert_eq!(
            state.pending_alert.as_ref().map(|a| a.event_id.as_str()),
            Some(uncorrectable.event_id.as_str())
        );
    }

    #[test]
    fn normal_cancel_battery_and_sleep_never_increment_failure_counter() {
        let fsid = "fb243e52-7c79-4261-a9e6-657b745d10c6";
        let mut state = FilesystemIntegrityState::default();

        for day in 1..=5 {
            assert!(
                state
                    .record_deferral(fsid, sample_time(day), DeferReason::OnBattery)
                    .is_none()
            );
            state.record_interruption(sample_time(day + 5), "interrupted");
            state.record_user_cancel(
                sample_time(day + 10),
                Some(format!("Wed Dec {day:02} 01:00:00 2026")),
            );
        }
        assert_eq!(state.consecutive_failures, 0);
        assert!(state.pending_alert.is_none());
        assert!(state.effective_retained_alerts().is_empty());
    }

    #[test]
    fn clean_completion_clears_transient_maintenance_failure_alert() {
        let fsid = "fb243e52-7c79-4261-a9e6-657b745d10c6";
        let mut state = FilesystemIntegrityState::default();

        for day in 1..=3 {
            let _ = state.record_maintenance_failure(fsid, sample_time(day), "scrub_failed");
        }
        assert_eq!(
            state.pending_alert.as_ref().map(|a| a.kind),
            Some(IntegrityAlertKind::MaintenanceFailed)
        );
        assert!(
            state
                .record_completion(fsid, sample_time(4), "finished-clean", 0, 0, Some(1024))
                .is_none()
        );
        assert_eq!(state.consecutive_failures, 0);
        assert!(state.pending_alert.is_none());
        assert!(state.effective_retained_alerts().is_empty());
    }

    #[test]
    fn persistent_maintenance_failures_alert_once_and_never_mask_uncorrectable() {
        let fsid = "fb243e52-7c79-4261-a9e6-657b745d10c6";
        let mut state = FilesystemIntegrityState::default();

        // First two failures stay below threshold.
        assert!(
            state
                .record_deferral(fsid, sample_time(1), DeferReason::SpeedLimitUnavailable)
                .is_none()
        );
        assert!(
            state
                .record_maintenance_failure(fsid, sample_time(2), "scrub_failed")
                .is_none()
        );
        assert_eq!(state.consecutive_failures, 2);
        assert!(state.pending_alert.is_none());

        // Third consecutive failure emits one MaintenanceFailed alert.
        let alert = state
            .record_maintenance_failure(fsid, sample_time(3), "scrub_failed")
            .expect("third consecutive failure must raise a maintenance alert");
        assert_eq!(alert.kind, IntegrityAlertKind::MaintenanceFailed);
        assert_eq!(alert.consecutive_failures, 3);
        let streak_event_id = alert.event_id.clone();

        // Fourth failure in the same streak keeps the same event_id and does not re-emit.
        assert!(
            state
                .record_maintenance_failure(fsid, sample_time(4), "scrub_failed")
                .is_none()
        );
        assert_eq!(state.consecutive_failures, 4);
        assert_eq!(
            state.pending_alert.as_ref().map(|a| a.event_id.as_str()),
            Some(streak_event_id.as_str())
        );

        // Uncorrectable alert is never overwritten by subsequent maintenance failures.
        let critical = state
            .record_completion(fsid, sample_time(5), "finished-with-errors:1", 0, 1, None)
            .expect("uncorrectable alert");
        assert_eq!(state.consecutive_failures, 0);
        for day in 6..=9 {
            assert!(
                state
                    .record_maintenance_failure(fsid, sample_time(day), "scrub_failed")
                    .is_none()
            );
        }
        assert_eq!(
            state.pending_alert.as_ref().map(|a| a.event_id.as_str()),
            Some(critical.event_id.as_str())
        );
        assert_eq!(
            state.pending_alert.as_ref().map(|a| a.kind),
            Some(IntegrityAlertKind::Uncorrectable)
        );
    }

    #[test]
    fn drop_retains_persisted_lease_when_restore_fails_until_reconciled() {
        let dir = temp_dir("drop-retains-lease");
        let sysfs = dir.join("sysfs");
        let state_path = dir.join("state/integrity-state.json");
        let fsid = "fb243e52-7c79-4261-a9e6-657b745d10c6";
        setup_fake_sysfs(&sysfs, fsid, &[(1, 0)]);
        let dev1 = sysfs.join(fsid).join("devinfo/1/scrub_speed_max");

        let guard = acquire_speed_limit(&sysfs, &state_path, fsid, 50 * 1024 * 1024).unwrap();
        assert_eq!(read_u64_sysfs(&dev1).unwrap(), 50 * 1024 * 1024);

        // Simulate sysfs restore failure by making the control read-only before Drop.
        fs::set_permissions(&dev1, fs::Permissions::from_mode(0o444)).unwrap();
        drop(guard);

        // Lease MUST still be persisted because restore failed.
        let after_drop = IntegrityStateStore::load(&state_path).unwrap();
        assert!(
            after_drop
                .filesystems
                .get(fsid)
                .and_then(|e| e.active_speed_limit_lease.as_ref())
                .is_some(),
            "persisted lease must be retained when Drop restore fails"
        );
        // Acquiring a fresh speed limit (both equal and stricter) must refuse to proceed while an unrestored lease exists.
        assert!(acquire_speed_limit(&sysfs, &state_path, fsid, 50 * 1024 * 1024).is_err());
        assert!(acquire_speed_limit(&sysfs, &state_path, fsid, 40 * 1024 * 1024).is_err());

        // Once writable again, reconcile_stale_lease restores the original limit and clears the lease.
        fs::set_permissions(&dev1, fs::Permissions::from_mode(0o644)).unwrap();
        assert!(reconcile_stale_lease(&sysfs, &state_path, fsid, false).unwrap());
        assert_eq!(read_u64_sysfs(&dev1).unwrap(), 0);
        let after_reconcile = IntegrityStateStore::load(&state_path).unwrap();
        assert!(
            after_reconcile
                .filesystems
                .get(fsid)
                .and_then(|e| e.active_speed_limit_lease.as_ref())
                .is_none()
        );
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn acquire_refuses_corrupt_state_without_overwriting_file() {
        let dir = temp_dir("corrupt-state");
        let sysfs = dir.join("sysfs");
        let state_path = dir.join("state/integrity-state.json");
        let fsid = "fb243e52-7c79-4261-a9e6-657b745d10c6";
        setup_fake_sysfs(&sysfs, fsid, &[(1, 0)]);
        fs::create_dir_all(state_path.parent().unwrap()).unwrap();
        let corrupt = "{not-valid-json";
        fs::write(&state_path, corrupt).unwrap();

        let err = acquire_speed_limit(&sysfs, &state_path, fsid, 50 * 1024 * 1024).unwrap_err();
        assert!(
            err.to_string().contains("integrity state"),
            "unexpected error: {err:#}"
        );
        assert_eq!(fs::read_to_string(&state_path).unwrap(), corrupt);
        assert_eq!(
            read_u64_sysfs(&sysfs.join(fsid).join("devinfo/1/scrub_speed_max")).unwrap(),
            0
        );
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn acquire_rollback_clears_lease_only_when_rollback_succeeds() {
        let dir = temp_dir("rollback-lease");
        let sysfs = dir.join("sysfs");
        let state_path = dir.join("state/integrity-state.json");
        let fsid = "fb243e52-7c79-4261-a9e6-657b745d10c6";
        setup_fake_sysfs(&sysfs, fsid, &[(1, 0), (2, 0)]);
        let dev1 = sysfs.join(fsid).join("devinfo/1/scrub_speed_max");
        let dev2 = sysfs.join(fsid).join("devinfo/2/scrub_speed_max");

        // Make dev2 read-only so dev1 writes, dev2 fails, and dev1 rolls back cleanly -> lease cleared.
        fs::set_permissions(&dev2, fs::Permissions::from_mode(0o444)).unwrap();
        assert!(acquire_speed_limit(&sysfs, &state_path, fsid, 50 * 1024 * 1024).is_err());
        assert_eq!(read_u64_sysfs(&dev1).unwrap(), 0);
        let store = IntegrityStateStore::load(&state_path).unwrap();
        assert!(
            store
                .filesystems
                .get(fsid)
                .and_then(|e| e.active_speed_limit_lease.as_ref())
                .is_none(),
            "lease should be cleared when all written devices rolled back cleanly"
        );
        fs::set_permissions(&dev2, fs::Permissions::from_mode(0o644)).unwrap();

        // Now verify the opposite branch: if rollback fails on a written device,
        // the persisted lease MUST be retained until reconciliation succeeds.
        let lease = SpeedLimitLease {
            fsid: fsid.into(),
            applied_devices: vec![
                DeviceSpeedLimitEntry {
                    devid: 1,
                    original_bytes: 0,
                    applied_bytes: 50 * 1024 * 1024,
                },
                DeviceSpeedLimitEntry {
                    devid: 2,
                    original_bytes: 0,
                    applied_bytes: 50 * 1024 * 1024,
                },
            ],
        };
        let mut store = IntegrityStateStore::load(&state_path).unwrap();
        store.entry_mut(fsid).active_speed_limit_lease = Some(lease.clone());
        store.save(&state_path).unwrap();
        write_u64_sysfs(&dev1, 50 * 1024 * 1024).unwrap();
        fs::set_permissions(&dev1, fs::Permissions::from_mode(0o444)).unwrap();

        rollback_written_limits(
            &state_path,
            fsid,
            vec![(lease.applied_devices[0].clone(), dev1.clone())],
        );

        let retained = IntegrityStateStore::load(&state_path).unwrap();
        assert!(
            retained
                .filesystems
                .get(fsid)
                .and_then(|e| e.active_speed_limit_lease.as_ref())
                .is_some(),
            "persisted lease must be retained when rollback fails"
        );

        // Once writable again, reconciliation restores dev1 and clears the lease.
        fs::set_permissions(&dev1, fs::Permissions::from_mode(0o644)).unwrap();
        assert!(reconcile_stale_lease(&sysfs, &state_path, fsid, false).unwrap());
        assert_eq!(read_u64_sysfs(&dev1).unwrap(), 0);
        let cleared = IntegrityStateStore::load(&state_path).unwrap();
        assert!(
            cleared
                .filesystems
                .get(fsid)
                .and_then(|e| e.active_speed_limit_lease.as_ref())
                .is_none()
        );
        let _ = fs::remove_dir_all(&dir);
    }
}
