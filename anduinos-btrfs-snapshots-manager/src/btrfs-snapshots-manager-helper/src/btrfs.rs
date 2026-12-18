//! Btrfs space measurements, filesystem maintenance, and automatic integrity orchestration.
//!
//! Status queries read only cached snapshot space measurements and live read-only
//! Btrfs status. Repairing scrubs and balances run inside `systemd_worker`
//! (`ProtectSystem=full`) so the main D-Bus helper keeps `ProtectSystem=strict`.
//! Automatic integrity maintenance targets only the AnduinOS-managed root Btrfs
//! filesystem FSID, deduplicated by UUID, with unified per-device `scrub_speed_max`
//! rate limiting shared by both `start` and `resume`.

use anduinos_recovery_engine::{
    model::{DeploymentId, DeploymentRecord},
    operations::SystemCommandRunner,
    personal::{PersonalSnapshotEngine, PersonalSnapshotId, PersonalSnapshotRecord},
    space::parse_qgroup_for_subvolume,
    store::DeploymentStore,
};
use anyhow::{Context, Result, bail};
use chrono::{DateTime, Utc};
use snapshots_manager_common::{
    AutomationConfig, IntegrityPolicy, SnapshotSpace, SnapshotsManagerConfig,
};
use std::collections::HashMap;
use std::fs::{self, OpenOptions};
use std::io::{BufRead, BufReader, Read, Write};
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::{
    Arc, LazyLock, Mutex, OnceLock,
    atomic::{AtomicBool, AtomicU64, Ordering},
};
use std::thread;
use std::time::{Duration, Instant};

use crate::integrity::{
    self, AutoScrubDecision, DEFAULT_SYSFS_BTRFS_ROOT, DeferReason, IntegrityAlert,
    IntegrityStateStore, IntegrityStatusSummary, NativeScrubState, ScrubRunOrigin, SpeedLimitGuard,
};
use crate::systemd_worker;

const BTRFS: &str = "/usr/bin/btrfs";
const MAX_BTRFS_OUTPUT_BYTES: usize = 16 * 1024 * 1024;
const MAX_CACHE_BYTES: u64 = 64 * 1024;
const BATTERY_POLL_INTERVAL: Duration = Duration::from_secs(5);
const MIB_BYTES: u64 = 1024 * 1024;

static MEASUREMENT_LOCK: Mutex<()> = Mutex::new(());
static INTEGRITY_STATE_LOCK: Mutex<()> = Mutex::new(());
static SCRUB_TASK_RUNNING: AtomicBool = AtomicBool::new(false);
static SCRUB_GENERATION: AtomicU64 = AtomicU64::new(0);
static SCRUB_CANCEL_GENERATION: AtomicU64 = AtomicU64::new(0);
static SCRUB_TASK: LazyLock<Mutex<ScrubTaskState>> =
    LazyLock::new(|| Mutex::new(ScrubTaskState::default()));
static BALANCE_TASK_RUNNING: AtomicBool = AtomicBool::new(false);
static BALANCE_GENERATION: AtomicU64 = AtomicU64::new(0);
static BALANCE_CANCEL_GENERATION: AtomicU64 = AtomicU64::new(0);
static BALANCE_TASK: LazyLock<Mutex<ManagedTaskState>> =
    LazyLock::new(|| Mutex::new(ManagedTaskState::default()));
static DEFRAG_TASK_RUNNING: AtomicBool = AtomicBool::new(false);
static DEFRAG_GENERATION: AtomicU64 = AtomicU64::new(0);
static DEFRAG_ITEMS_PROCESSED: AtomicU64 = AtomicU64::new(0);
static DEFRAG_TASK: LazyLock<Mutex<ManagedTaskState>> =
    LazyLock::new(|| Mutex::new(ManagedTaskState::default()));

const ROOT_MOUNT: &str = "/";

#[derive(Debug, serde::Serialize)]
pub struct FilesystemStatus {
    pub schema_version: u32,
    pub available: bool,
    pub source: String,
    pub total_bytes: Option<u64>,
    pub used_bytes: Option<u64>,
    pub data_profile: String,
    pub metadata_profile: String,
    pub compression: String,
    pub discard: String,
    pub quota: String,
    pub scrub: String,
    pub scrub_details: ScrubDetails,
    pub balance: String,
    pub balance_details: BalanceDetails,
    pub defrag: String,
    pub defrag_details: DefragDetails,
    pub integrity: Option<IntegrityStatusSummary>,
}

#[derive(Clone, Debug, Default, serde::Serialize)]
pub struct ScrubDetails {
    pub generation: u64,
    pub elapsed_seconds: Option<u64>,
    pub started_at: Option<String>,
    pub duration: Option<String>,
    pub time_left: Option<String>,
    pub total_bytes: Option<u64>,
    pub bytes_scrubbed: Option<u64>,
    pub rate_bytes_per_second: Option<u64>,
    pub read_errors: u64,
    pub checksum_errors: u64,
    pub verify_errors: u64,
    pub superblock_errors: u64,
    pub uncorrectable_errors: u64,
    pub unverified_errors: u64,
    pub corrected_errors: u64,
    pub error: Option<String>,
}

#[derive(Debug, Default, serde::Serialize)]
pub struct BalanceDetails {
    pub generation: u64,
    pub elapsed_seconds: Option<u64>,
    pub chunks_balanced: Option<u64>,
    pub chunks_total: Option<u64>,
    pub chunks_considered: Option<u64>,
    pub percent_remaining: Option<u64>,
    pub error: Option<String>,
}

#[derive(Debug, Default, serde::Serialize)]
pub struct DefragDetails {
    pub generation: u64,
    pub elapsed_seconds: Option<u64>,
    pub items_processed: u64,
    pub error: Option<String>,
}

#[derive(Clone, Debug, serde::Serialize, serde::Deserialize)]
pub struct ScheduledIntegrityOutcome {
    pub action: String,
    pub fsid: Option<String>,
    pub reason: Option<String>,
    pub started: bool,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
enum TaskPhase {
    #[default]
    Idle,
    Starting,
    Running,
    Cancelling,
    Finished,
    Cancelled,
    Failed,
}

impl TaskPhase {
    const fn as_wire_name(self) -> &'static str {
        match self {
            Self::Idle => "idle",
            Self::Starting => "starting",
            Self::Running => "running",
            Self::Cancelling => "cancelling",
            Self::Finished => "finished",
            Self::Cancelled => "cancelled",
            Self::Failed => "failed",
        }
    }

    const fn is_active(self) -> bool {
        matches!(self, Self::Starting | Self::Running | Self::Cancelling)
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum ScrubMode {
    ManualStart,
    AutoStart,
    AutoResume,
}

impl ScrubMode {
    const fn origin(self) -> ScrubRunOrigin {
        match self {
            Self::ManualStart => ScrubRunOrigin::Manual,
            Self::AutoStart | Self::AutoResume => ScrubRunOrigin::Automatic,
        }
    }
}

static INTEGRITY_ALERT_SENDER: OnceLock<tokio::sync::mpsc::UnboundedSender<IntegrityAlert>> =
    OnceLock::new();

pub fn set_integrity_alert_sender(sender: tokio::sync::mpsc::UnboundedSender<IntegrityAlert>) {
    let _ = INTEGRITY_ALERT_SENDER.set(sender);
}

fn emit_integrity_alert(emit: bool, alert: Option<IntegrityAlert>) {
    if !emit {
        return;
    }
    if let Some(alert) = alert
        && let Some(sender) = INTEGRITY_ALERT_SENDER.get()
    {
        let _ = sender.send(alert);
    }
}

#[derive(Clone)]
struct ScrubEnvironment {
    mount_point: PathBuf,
    sysfs_btrfs_root: PathBuf,
    state_path: PathBuf,
    use_systemd_worker: bool,
    ac_power_probe: Option<Arc<AtomicBool>>,
    battery_poll_interval: Duration,
    emit_alerts: bool,
}

impl ScrubEnvironment {
    fn production() -> Self {
        Self {
            mount_point: PathBuf::from(ROOT_MOUNT),
            sysfs_btrfs_root: PathBuf::from(DEFAULT_SYSFS_BTRFS_ROOT),
            state_path: SnapshotsManagerConfig::new().integrity_state_file,
            use_systemd_worker: true,
            ac_power_probe: None,
            battery_poll_interval: BATTERY_POLL_INTERVAL,
            emit_alerts: true,
        }
    }

    fn is_on_ac_power(&self) -> bool {
        match &self.ac_power_probe {
            Some(flag) => flag.load(Ordering::Acquire),
            None => integrity::is_on_ac_power(),
        }
    }
}

#[derive(Debug, Default)]
struct ManagedTaskState {
    generation: u64,
    phase: TaskPhase,
    started: Option<Instant>,
    elapsed_seconds: Option<u64>,
    first_count: Option<u64>,
    total_count: Option<u64>,
    considered_count: Option<u64>,
    percent_remaining: Option<u64>,
    error: Option<String>,
    pid: Option<u32>,
    cancel_requested: bool,
}

#[derive(Debug, Default)]
struct ScrubTaskState {
    generation: u64,
    phase: TaskPhase,
    origin: Option<ScrubRunOrigin>,
    started: Option<Instant>,
    elapsed_seconds: Option<u64>,
    details: ScrubDetails,
    error: Option<String>,
    cancel_requested: bool,
    battery_interrupted: bool,
}

#[derive(Debug)]
struct ScrubRunResult {
    phase: TaskPhase,
    details: ScrubDetails,
    error: Option<String>,
}

pub fn reconcile_stale_scrub_speed_limits() -> Result<bool> {
    reconcile_stale_scrub_speed_limits_in(&ScrubEnvironment::production())
}

fn reconcile_stale_scrub_speed_limits_in(env: &ScrubEnvironment) -> Result<bool> {
    let Ok(fsid) = btrfs_fsid_for_mount(&env.mount_point) else {
        return Ok(false);
    };
    let _guard = INTEGRITY_STATE_LOCK
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner());
    let is_running =
        SCRUB_TASK_RUNNING.load(Ordering::Acquire) || is_native_scrub_running(&env.mount_point);
    integrity::reconcile_stale_lease(&env.sysfs_btrfs_root, &env.state_path, &fsid, is_running)
}

pub fn filesystem_status() -> Result<FilesystemStatus> {
    let env = ScrubEnvironment::production();
    if let Err(error) = reconcile_stale_scrub_speed_limits_in(&env) {
        log::warn!("Could not reconcile stale Btrfs scrub speed limit lease: {error:#}");
    }

    let root_mount = root_btrfs_mount()?;
    let source = root_mount.source;
    let mount_options = root_mount.options;
    let usage = run_btrfs(&[
        std::ffi::OsStr::new("filesystem"),
        std::ffi::OsStr::new("usage"),
        std::ffi::OsStr::new("--raw"),
        std::ffi::OsStr::new(ROOT_MOUNT),
    ])?;
    let quota = run_btrfs_allow_failure(&["quota", "status", ROOT_MOUNT]);
    let (native_scrub, native_scrub_details, native_scrub_state) =
        query_native_scrub(&env.mount_point);
    let balance = run_btrfs_allow_failure(&["balance", "status", ROOT_MOUNT]);
    let (scrub, scrub_details) = scrub_task_status(&native_scrub, native_scrub_details);
    let native_balance_status = balance_status(&balance.stdout, &balance.stderr, balance.success);
    let native_balance_progress = parse_balance_progress(&balance.stdout);
    let (balance, balance_details) =
        balance_task_status(&native_balance_status, native_balance_progress);
    let (defrag, defrag_details) = defrag_task_status();

    let fsid = btrfs_fsid_for_mount(&env.mount_point).ok();
    let policy = AutomationConfig::load_from_file(&SnapshotsManagerConfig::new().automation_config)
        .map(|cfg| cfg.integrity)
        .unwrap_or_default();
    let store_result = {
        let _guard = INTEGRITY_STATE_LOCK
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        IntegrityStateStore::load(&env.state_path)
    };
    let (store, state_error) = match store_result {
        Ok(store) => (Some(store), None),
        Err(error) => {
            log::warn!(
                "Could not read Btrfs integrity state from {}: {error:#}",
                env.state_path.display()
            );
            (None, Some(format!("{error:#}")))
        }
    };
    let effective_native = if scrub == "running" {
        NativeScrubState::Running
    } else {
        native_scrub_state
    };
    let mut summary = integrity::build_status_summary(
        fsid.as_deref(),
        &policy,
        store
            .as_ref()
            .and_then(|s| fsid.as_deref().and_then(|id| s.filesystems.get(id))),
        &effective_native,
    );
    summary.state_error = state_error;
    {
        let task = SCRUB_TASK.lock().unwrap_or_else(|lock| lock.into_inner());
        if task.phase.is_active()
            && let Some(origin) = task.origin
        {
            summary.active_run_origin = Some(origin.as_str().to_string());
        }
    }
    let integrity = Some(summary);

    Ok(FilesystemStatus {
        schema_version: 4,
        available: true,
        source,
        total_bytes: usage_value(&usage, "Device size:"),
        used_bytes: usage_value(&usage, "Used:"),
        data_profile: block_group_profile(&usage, "Data,").unwrap_or_else(|| "unknown".into()),
        metadata_profile: block_group_profile(&usage, "Metadata,")
            .unwrap_or_else(|| "unknown".into()),
        compression: compression_option(&mount_options),
        discard: mount_options
            .iter()
            .find(|option| option.starts_with("discard"))
            .cloned()
            .unwrap_or_else(|| "off".into()),
        quota: quota_status(&quota.stdout, quota.success),
        scrub,
        scrub_details,
        balance,
        balance_details,
        defrag,
        defrag_details,
        integrity,
    })
}

pub fn set_quota_enabled(enabled: bool) -> Result<String> {
    if enabled {
        run_btrfs_mutating(&["quota", "enable", ROOT_MOUNT])?;
        Ok("Btrfs quota accounting is enabled and its initial scan has started".into())
    } else {
        run_btrfs_mutating(&["quota", "disable", ROOT_MOUNT])?;
        Ok("Btrfs quota accounting is disabled".into())
    }
}

pub fn start_scrub() -> Result<String> {
    start_scrub_in(ScrubEnvironment::production())
}

fn start_scrub_in(env: ScrubEnvironment) -> Result<String> {
    if let Err(error) = reconcile_stale_scrub_speed_limits_in(&env) {
        log::warn!("Could not reconcile stale scrub speed limit before manual start: {error:#}");
    }

    let mount_read_only = btrfs_mount_for_path(&env.mount_point)?.read_only;
    let fsid = btrfs_fsid_for_mount(&env.mount_point)?;

    if SCRUB_TASK_RUNNING
        .compare_exchange(false, true, Ordering::AcqRel, Ordering::Acquire)
        .is_err()
    {
        bail!("An integrity check is already running");
    }

    if is_native_scrub_running(&env.mount_point) {
        SCRUB_TASK_RUNNING.store(false, Ordering::Release);
        bail!("An integrity check is already running");
    }

    let generation = SCRUB_GENERATION
        .fetch_add(1, Ordering::AcqRel)
        .saturating_add(1);
    {
        let mut task = SCRUB_TASK.lock().unwrap_or_else(|lock| lock.into_inner());
        *task = ScrubTaskState {
            generation,
            phase: TaskPhase::Starting,
            origin: Some(ScrubRunOrigin::Manual),
            started: Some(Instant::now()),
            details: ScrubDetails {
                generation,
                ..ScrubDetails::default()
            },
            ..ScrubTaskState::default()
        };
    }

    if let Err(error) = update_integrity_state(&env.state_path, &fsid, |entry| {
        entry.active_run_origin = Some(ScrubRunOrigin::Manual);
    }) {
        log::warn!(
            "Could not update Btrfs integrity state for manual check start on {fsid}: {error:#}"
        );
    }

    let speed_limit_guard = SpeedLimitGuard::noop(&env.sysfs_btrfs_root, &env.state_path);
    if let Err(error) = thread::Builder::new()
        .name("btrfs-scrub".into())
        .spawn(move || {
            run_scrub_task(
                env,
                generation,
                ScrubMode::ManualStart,
                fsid,
                mount_read_only,
                speed_limit_guard,
                false,
            )
        })
    {
        SCRUB_TASK_RUNNING.store(false, Ordering::Release);
        let mut task = SCRUB_TASK.lock().unwrap_or_else(|lock| lock.into_inner());
        task.phase = TaskPhase::Failed;
        task.error = Some(format!("Failed to start the integrity check task: {error}"));
        bail!("Failed to start the integrity check task: {error}");
    }

    Ok("The integrity check has started".into())
}

pub fn run_scheduled_integrity_check() -> Result<ScheduledIntegrityOutcome> {
    let config = AutomationConfig::load_from_file(&SnapshotsManagerConfig::new().automation_config)
        .context("Could not load automation policy")?;
    run_scheduled_integrity_check_in(
        ScrubEnvironment::production(),
        &config.integrity,
        Utc::now(),
    )
}

fn run_scheduled_integrity_check_in(
    env: ScrubEnvironment,
    policy: &IntegrityPolicy,
    now: DateTime<Utc>,
) -> Result<ScheduledIntegrityOutcome> {
    let mount_read_only = btrfs_mount_for_path(&env.mount_point)?.read_only;
    let fsid = btrfs_fsid_for_mount(&env.mount_point)?;

    if !policy.is_auto_scrub_enabled {
        if let Err(error) = reconcile_stale_scrub_speed_limits_in(&env) {
            log::warn!(
                "Could not reconcile stale scrub speed limit before skipped scheduled check: {error:#}"
            );
        }
        return Ok(ScheduledIntegrityOutcome {
            action: "skipped".into(),
            fsid: Some(fsid),
            reason: Some("disabled".into()),
            started: false,
        });
    }

    // Fail closed if persisted state is unreadable or corrupt; never overwrite
    // existing alerts, cancellation records, or an unrestored speed-limit lease.
    {
        let _guard = INTEGRITY_STATE_LOCK
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        let _ = IntegrityStateStore::load(&env.state_path)?;
    }

    if let Err(error) = reconcile_stale_scrub_speed_limits_in(&env) {
        log::warn!(
            "Deferring automatic Btrfs integrity check for {fsid}: could not reconcile previous scrub speed limit lease: {error:#}"
        );
        let alert = update_integrity_state(&env.state_path, &fsid, |entry| {
            entry.record_deferral(&fsid, now, DeferReason::SpeedLimitUnavailable)
        })?;
        emit_integrity_alert(env.emit_alerts, alert);
        return Ok(ScheduledIntegrityOutcome {
            action: "deferred".into(),
            fsid: Some(fsid),
            reason: Some(DeferReason::SpeedLimitUnavailable.as_str().into()),
            started: false,
        });
    }

    let (_, _, mut native_state) = query_native_scrub(&env.mount_point);
    if SCRUB_TASK_RUNNING.load(Ordering::Acquire) {
        native_state = NativeScrubState::Running;
    }

    let fs_state = {
        let _guard = INTEGRITY_STATE_LOCK
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        IntegrityStateStore::load(&env.state_path)?
            .filesystems
            .get(&fsid)
            .cloned()
            .unwrap_or_default()
    };

    let on_ac = env.is_on_ac_power();
    let decision = integrity::decide_automatic_action(
        now,
        policy,
        &fs_state,
        &native_state,
        on_ac,
        mount_read_only,
    );

    match decision {
        AutoScrubDecision::SkipDisabled => Ok(ScheduledIntegrityOutcome {
            action: "skipped".into(),
            fsid: Some(fsid),
            reason: Some("disabled".into()),
            started: false,
        }),
        AutoScrubDecision::SkipAlreadyRunning => Ok(ScheduledIntegrityOutcome {
            action: "skipped".into(),
            fsid: Some(fsid),
            reason: Some("already_running".into()),
            started: false,
        }),
        AutoScrubDecision::SkipNotDue => Ok(ScheduledIntegrityOutcome {
            action: "skipped".into(),
            fsid: Some(fsid),
            reason: Some("not_due".into()),
            started: false,
        }),
        AutoScrubDecision::InitializeGracePeriod => {
            update_integrity_state(&env.state_path, &fsid, |entry| {
                if entry.first_seen_at.is_none() {
                    entry.first_seen_at = Some(now);
                }
            })?;
            log::info!(
                "Initialized {}-day first-install integrity grace period for root Btrfs {fsid}",
                policy.scrub_interval_days
            );
            Ok(ScheduledIntegrityOutcome {
                action: "initialized_grace_period".into(),
                fsid: Some(fsid),
                reason: Some("first_seen_grace_period".into()),
                started: false,
            })
        }
        AutoScrubDecision::Defer(reason) => {
            let alert = update_integrity_state(&env.state_path, &fsid, |entry| {
                entry.record_deferral(&fsid, now, reason)
            })?;
            emit_integrity_alert(env.emit_alerts, alert);
            log::info!(
                "Deferred automatic Btrfs integrity check for {fsid}: {}",
                reason.as_str()
            );
            Ok(ScheduledIntegrityOutcome {
                action: "deferred".into(),
                fsid: Some(fsid),
                reason: Some(reason.as_str().into()),
                started: false,
            })
        }
        AutoScrubDecision::Resume | AutoScrubDecision::StartFresh => {
            let mode = if decision == AutoScrubDecision::Resume {
                ScrubMode::AutoResume
            } else {
                ScrubMode::AutoStart
            };
            if SCRUB_TASK_RUNNING
                .compare_exchange(false, true, Ordering::AcqRel, Ordering::Acquire)
                .is_err()
            {
                return Ok(ScheduledIntegrityOutcome {
                    action: "skipped".into(),
                    fsid: Some(fsid),
                    reason: Some("already_running".into()),
                    started: false,
                });
            }
            if is_native_scrub_running(&env.mount_point) {
                SCRUB_TASK_RUNNING.store(false, Ordering::Release);
                return Ok(ScheduledIntegrityOutcome {
                    action: "skipped".into(),
                    fsid: Some(fsid),
                    reason: Some("already_running".into()),
                    started: false,
                });
            }

            // Unified per-device scrub_speed_max lifecycle shared by both start
            // and resume. If the limit cannot be applied, defer rather than
            // falling back to an unlimited background scan.
            let target_bytes_per_sec =
                u64::from(policy.scrub_speed_limit_mib_per_sec).saturating_mul(MIB_BYTES);
            let speed_limit_guard = {
                let _guard = INTEGRITY_STATE_LOCK
                    .lock()
                    .unwrap_or_else(|poisoned| poisoned.into_inner());
                integrity::acquire_speed_limit(
                    &env.sysfs_btrfs_root,
                    &env.state_path,
                    &fsid,
                    target_bytes_per_sec,
                )
            };
            let speed_limit_guard = match speed_limit_guard {
                Ok(guard) => guard,
                Err(error) => {
                    log::warn!(
                        "Deferring automatic Btrfs integrity check for {fsid}: could not apply scrub_speed_max: {error:#}"
                    );
                    SCRUB_TASK_RUNNING.store(false, Ordering::Release);
                    match update_integrity_state(&env.state_path, &fsid, |entry| {
                        entry.record_deferral(&fsid, now, DeferReason::SpeedLimitUnavailable)
                    }) {
                        Ok(alert) => emit_integrity_alert(env.emit_alerts, alert),
                        Err(state_error) => log::warn!(
                            "Could not persist Btrfs integrity deferral state for {fsid}: {state_error:#}"
                        ),
                    }
                    return Ok(ScheduledIntegrityOutcome {
                        action: "deferred".into(),
                        fsid: Some(fsid),
                        reason: Some(DeferReason::SpeedLimitUnavailable.as_str().into()),
                        started: false,
                    });
                }
            };

            let generation = SCRUB_GENERATION
                .fetch_add(1, Ordering::AcqRel)
                .saturating_add(1);
            {
                let mut task = SCRUB_TASK.lock().unwrap_or_else(|lock| lock.into_inner());
                *task = ScrubTaskState {
                    generation,
                    phase: TaskPhase::Starting,
                    origin: Some(ScrubRunOrigin::Automatic),
                    started: Some(Instant::now()),
                    details: ScrubDetails {
                        generation,
                        ..ScrubDetails::default()
                    },
                    ..ScrubTaskState::default()
                };
            }

            if let Err(error) = update_integrity_state(&env.state_path, &fsid, |entry| {
                if entry.first_seen_at.is_none() {
                    entry.first_seen_at = Some(now);
                }
                entry.active_run_origin = Some(ScrubRunOrigin::Automatic);
            }) {
                log::warn!(
                    "Could not persist active automatic Btrfs integrity state for {fsid}: {error:#}"
                );
            }

            let defer_on_battery = policy.defer_on_battery;
            let fsid_for_thread = fsid.clone();
            if let Err(error) = thread::Builder::new()
                .name("btrfs-auto-scrub".into())
                .spawn(move || {
                    run_scrub_task(
                        env,
                        generation,
                        mode,
                        fsid_for_thread,
                        false,
                        speed_limit_guard,
                        defer_on_battery,
                    )
                })
            {
                SCRUB_TASK_RUNNING.store(false, Ordering::Release);
                let mut task = SCRUB_TASK.lock().unwrap_or_else(|lock| lock.into_inner());
                task.phase = TaskPhase::Failed;
                task.error = Some(format!(
                    "Failed to start the automatic integrity check task: {error}"
                ));
                bail!("Failed to start the automatic integrity check task: {error}");
            }

            let action = if mode == ScrubMode::AutoResume {
                "resumed"
            } else {
                "started"
            };
            Ok(ScheduledIntegrityOutcome {
                action: action.into(),
                fsid: Some(fsid),
                reason: None,
                started: true,
            })
        }
    }
}

fn run_scrub_task(
    env: ScrubEnvironment,
    generation: u64,
    mode: ScrubMode,
    fsid: String,
    mount_read_only: bool,
    mut speed_limit_guard: SpeedLimitGuard,
    defer_on_battery: bool,
) {
    let cancelled_before_start = {
        let mut task = SCRUB_TASK.lock().unwrap_or_else(|lock| lock.into_inner());
        if task.generation != generation {
            drop(speed_limit_guard);
            SCRUB_TASK_RUNNING.store(false, Ordering::Release);
            return;
        }
        if task.cancel_requested {
            task.phase = TaskPhase::Cancelled;
            task.elapsed_seconds = task.started.map(|started| started.elapsed().as_secs());
            true
        } else {
            task.phase = TaskPhase::Running;
            false
        }
    };

    if cancelled_before_start {
        release_speed_limit_guard(&mut speed_limit_guard);
        if let Err(error) = update_integrity_state(&env.state_path, &fsid, |entry| {
            entry.record_user_cancel(Utc::now(), None);
        }) {
            log::warn!("Could not persist pre-start cancellation state for {fsid}: {error:#}");
        }
        SCRUB_TASK_RUNNING.store(false, Ordering::Release);
        return;
    }

    let (_, before_native_details, before_native_state) =
        if mode.origin() == ScrubRunOrigin::Automatic {
            query_native_scrub(&env.mount_point)
        } else {
            (
                String::new(),
                ScrubDetails::default(),
                NativeScrubState::Unavailable,
            )
        };

    let watcher_stop = Arc::new(AtomicBool::new(false));
    let battery_watcher = if mode.origin() == ScrubRunOrigin::Automatic && defer_on_battery {
        let stop = Arc::clone(&watcher_stop);
        let watch_env = env.clone();
        thread::Builder::new()
            .name("btrfs-scrub-power".into())
            .spawn(move || monitor_battery_during_scrub(watch_env, generation, stop))
            .ok()
    } else {
        None
    };

    let result = run_scrub_foreground(&env, generation, mode, mount_read_only);

    watcher_stop.store(true, Ordering::Release);
    if let Some(handle) = battery_watcher {
        let _ = handle.join();
    }

    release_speed_limit_guard(&mut speed_limit_guard);

    let (final_phase, user_cancelled, battery_interrupted, final_details) = {
        let mut task = SCRUB_TASK.lock().unwrap_or_else(|lock| lock.into_inner());
        if task.generation != generation {
            SCRUB_TASK_RUNNING.store(false, Ordering::Release);
            return;
        }
        task.elapsed_seconds = task.started.map(|started| started.elapsed().as_secs());
        task.details = result.details;
        task.details.generation = generation;
        task.details.elapsed_seconds = task.elapsed_seconds;
        let user_cancelled = task.cancel_requested;
        let battery_interrupted = task.battery_interrupted;
        task.phase = if user_cancelled || battery_interrupted {
            TaskPhase::Cancelled
        } else {
            result.phase
        };
        task.details.error.clone_from(&result.error);
        task.error = result.error;
        match task.phase {
            TaskPhase::Finished => log::info!(
                "Btrfs {} integrity check finished ({})",
                mode.origin().as_str(),
                scrub_completed_status(&task.details)
            ),
            TaskPhase::Cancelled if battery_interrupted => log::info!(
                "Automatic Btrfs integrity check paused on battery power and will resume on AC"
            ),
            TaskPhase::Cancelled => {
                log::info!(
                    "Btrfs {} integrity check was cancelled",
                    mode.origin().as_str()
                )
            }
            TaskPhase::Failed => log::error!(
                "Btrfs {} integrity check failed: {}",
                mode.origin().as_str(),
                task.error.as_deref().unwrap_or("unknown error")
            ),
            _ => {}
        }
        (
            task.phase,
            user_cancelled,
            battery_interrupted,
            task.details.clone(),
        )
    };

    let finished_at = Utc::now();
    match final_phase {
        TaskPhase::Finished => {
            let status = scrub_completed_status(&final_details);
            match update_integrity_state(&env.state_path, &fsid, |entry| {
                entry.record_completion(
                    &fsid,
                    finished_at,
                    &status,
                    final_details.corrected_errors,
                    final_details.unrepaired_error_count(),
                    final_details.bytes_scrubbed,
                )
            }) {
                Ok(alert) => emit_integrity_alert(env.emit_alerts, alert),
                Err(error) => log::warn!(
                    "Could not persist Btrfs integrity completion state for {fsid}: {error:#}"
                ),
            }
        }
        TaskPhase::Cancelled if battery_interrupted && !user_cancelled => {
            if let Err(error) = update_integrity_state(&env.state_path, &fsid, |entry| {
                entry.record_interruption(finished_at, "on_battery");
                entry.record_deferral(&fsid, finished_at, DeferReason::OnBattery);
            }) {
                log::warn!("Could not persist battery interruption state for {fsid}: {error:#}");
            }
        }
        TaskPhase::Cancelled if user_cancelled => {
            let started_at = query_native_scrub(&env.mount_point)
                .1
                .started_at
                .or_else(|| final_details.started_at.clone());
            if let Err(error) = update_integrity_state(&env.state_path, &fsid, |entry| {
                entry.record_user_cancel(finished_at, started_at);
            }) {
                log::warn!("Could not persist user cancellation state for {fsid}: {error:#}");
            }
        }
        TaskPhase::Cancelled => {
            if let Err(error) = update_integrity_state(&env.state_path, &fsid, |entry| {
                entry.record_interruption(finished_at, "interrupted");
            }) {
                log::warn!("Could not persist interruption state for {fsid}: {error:#}");
            }
        }
        TaskPhase::Failed if mode.origin() == ScrubRunOrigin::Automatic => {
            let (_, after_native_details, after_native_state) =
                query_native_scrub(&env.mount_point);
            if native_checkpoint_shows_this_run_interrupted(
                &before_native_state,
                &before_native_details,
                &after_native_state,
                &after_native_details,
            ) {
                log::info!(
                    "Automatic Btrfs integrity check was interrupted with a resumable checkpoint; preserving resume state without counting a failure"
                );
                if let Err(error) = update_integrity_state(&env.state_path, &fsid, |entry| {
                    entry.record_interruption(finished_at, "interrupted");
                }) {
                    log::warn!("Could not persist interruption state for {fsid}: {error:#}");
                }
            } else {
                match update_integrity_state(&env.state_path, &fsid, |entry| {
                    entry.record_maintenance_failure(&fsid, finished_at, "scrub_failed")
                }) {
                    Ok(alert) => emit_integrity_alert(env.emit_alerts, alert),
                    Err(error) => log::warn!(
                        "Could not persist maintenance failure state for {fsid}: {error:#}"
                    ),
                }
            }
        }
        TaskPhase::Failed
        | TaskPhase::Idle
        | TaskPhase::Starting
        | TaskPhase::Running
        | TaskPhase::Cancelling => {
            if let Err(error) = update_integrity_state(&env.state_path, &fsid, |entry| {
                entry.active_run_origin = None;
            }) {
                log::warn!(
                    "Could not clear active run origin in Btrfs integrity state for {fsid}: {error:#}"
                );
            }
        }
    }

    SCRUB_TASK_RUNNING.store(false, Ordering::Release);
}

fn monitor_battery_during_scrub(env: ScrubEnvironment, generation: u64, stop: Arc<AtomicBool>) {
    let step = env.battery_poll_interval.min(Duration::from_millis(200));
    let mut elapsed = Duration::ZERO;
    while !stop.load(Ordering::Acquire) {
        thread::sleep(step);
        if stop.load(Ordering::Acquire) {
            break;
        }
        elapsed += step;
        if elapsed < env.battery_poll_interval {
            continue;
        }
        elapsed = Duration::ZERO;
        if env.is_on_ac_power() {
            continue;
        }

        let should_cancel = {
            let mut task = SCRUB_TASK.lock().unwrap_or_else(|lock| lock.into_inner());
            if task.generation == generation
                && task.phase.is_active()
                && !task.cancel_requested
                && !task.battery_interrupted
            {
                task.battery_interrupted = true;
                task.phase = TaskPhase::Cancelling;
                true
            } else {
                false
            }
        };
        if should_cancel {
            log::info!(
                "Power source transitioned to battery during automatic Btrfs scrub; cancelling safely to preserve resume checkpoint"
            );
            let result = cancel_btrfs_scrub(&env);
            if !result.success {
                log::warn!(
                    "Could not cancel automatic Btrfs scrub on battery transition: {}",
                    result.stderr.trim()
                );
            }
            break;
        }
    }
}

fn release_speed_limit_guard(guard: &mut SpeedLimitGuard) {
    let _lock = INTEGRITY_STATE_LOCK
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner());
    if let Err(error) = guard.release() {
        log::warn!("Could not restore scrub_speed_max after integrity check: {error:#}");
    }
}

/// Return `true` only when there is positive evidence that *this* scrub run
/// itself produced or advanced an interrupted native checkpoint. A stale
/// pre-existing `Interrupted` checkpoint left over from an earlier run must
/// never mask a new failure (for example, a transient worker failing to launch).
fn native_checkpoint_shows_this_run_interrupted(
    before_state: &NativeScrubState,
    before_details: &ScrubDetails,
    after_state: &NativeScrubState,
    after_details: &ScrubDetails,
) -> bool {
    let NativeScrubState::Interrupted {
        started_at: after_started,
    } = after_state
    else {
        return false;
    };

    match before_state {
        NativeScrubState::NeverRun | NativeScrubState::Finished | NativeScrubState::Running => true,
        NativeScrubState::Unavailable => false,
        NativeScrubState::Interrupted {
            started_at: before_started,
        } => {
            let started_changed = after_started.is_some() && after_started != before_started;
            let bytes_advanced = match (before_details.bytes_scrubbed, after_details.bytes_scrubbed)
            {
                (Some(before), Some(after)) => after > before,
                (None, Some(after)) => after > 0,
                _ => false,
            };
            let duration_changed = after_details.duration.is_some()
                && after_details.duration != before_details.duration;
            started_changed || bytes_advanced || duration_changed
        }
    }
}

fn update_integrity_state<R>(
    state_path: &Path,
    fsid: &str,
    mutate: impl FnOnce(&mut integrity::FilesystemIntegrityState) -> R,
) -> Result<R> {
    let _lock = INTEGRITY_STATE_LOCK
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner());
    let mut store = IntegrityStateStore::load(state_path)?;
    let result = mutate(store.entry_mut(fsid));
    store.save(state_path)?;
    Ok(result)
}

fn run_btrfs_scrub_command(
    env: &ScrubEnvironment,
    unit_name: &str,
    arguments: &[&str],
) -> CommandResult {
    if env.use_systemd_worker {
        let output = systemd_worker::run_btrfs(unit_name, arguments);
        CommandResult {
            success: output.success,
            exit_code: output.exit_code,
            stdout: output.stdout,
            stderr: output.stderr,
        }
    } else {
        run_btrfs_allow_failure(arguments)
    }
}

fn cancel_btrfs_scrub(env: &ScrubEnvironment) -> CommandResult {
    let cancel_generation = SCRUB_CANCEL_GENERATION
        .fetch_add(1, Ordering::AcqRel)
        .saturating_add(1);
    let mount_str = env.mount_point.to_string_lossy();
    run_btrfs_scrub_command(
        env,
        &format!("anduinos-btrfs-scrub-cancel-{cancel_generation}"),
        &["scrub", "cancel", mount_str.as_ref()],
    )
}

fn run_scrub_foreground(
    env: &ScrubEnvironment,
    generation: u64,
    mode: ScrubMode,
    mount_read_only: bool,
) -> ScrubRunResult {
    // Keep btrfs-progs attached in foreground (`-B`) inside the isolated
    // `systemd_worker` (`ProtectSystem=full`), while the long-lived D-Bus
    // helper retains `ProtectSystem=strict`. On writable mounts, omit `-r` so
    // Btrfs native checksum-verified self-healing repairs Metadata DUP / RAID1
    // automatically when a valid copy exists. On read-only mounts, never
    // remount writable; manual scrub falls back to `-r` read-only verification.
    let mount_str = env.mount_point.to_string_lossy();
    let unit_name = format!("anduinos-btrfs-scrub-{generation}");
    let mut result = match mode {
        ScrubMode::ManualStart if mount_read_only => run_btrfs_scrub_command(
            env,
            &unit_name,
            &["scrub", "start", "-B", "-R", "-r", "-f", mount_str.as_ref()],
        ),
        ScrubMode::ManualStart | ScrubMode::AutoStart => run_btrfs_scrub_command(
            env,
            &unit_name,
            &["scrub", "start", "-B", "-R", "-f", mount_str.as_ref()],
        ),
        ScrubMode::AutoResume => run_btrfs_scrub_command(
            env,
            &unit_name,
            &["scrub", "resume", "-B", "-R", mount_str.as_ref()],
        ),
    };

    // Exit code 2 from `btrfs scrub resume` means there is nothing left to
    // resume (for example a stale or cleared checkpoint). Fall back to a fresh
    // repairing scrub under the exact same active SpeedLimitGuard.
    if mode == ScrubMode::AutoResume && result.exit_code == Some(2) {
        log::info!(
            "No resumable Btrfs scrub checkpoint remained on {}; starting a fresh integrity check",
            env.mount_point.display()
        );
        result = run_btrfs_scrub_command(
            env,
            &format!("anduinos-btrfs-scrub-{generation}-fresh"),
            &["scrub", "start", "-B", "-R", "-f", mount_str.as_ref()],
        );
    }

    scrub_run_result(result)
}

pub fn cancel_scrub() -> Result<String> {
    cancel_scrub_in(&ScrubEnvironment::production())
}

fn cancel_scrub_in(env: &ScrubEnvironment) -> Result<String> {
    let previous_phase = {
        let mut task = SCRUB_TASK.lock().unwrap_or_else(|lock| lock.into_inner());
        if task.phase.is_active() {
            let previous_phase = task.phase;
            task.cancel_requested = true;
            task.phase = TaskPhase::Cancelling;
            Some(previous_phase)
        } else {
            None
        }
    };

    if let Some(previous_phase) = previous_phase {
        let result = cancel_btrfs_scrub(env);
        let combined = format!("{}\n{}", result.stdout, result.stderr).to_ascii_lowercase();
        let benign_race = previous_phase == TaskPhase::Starting
            && (combined.contains("not running") || combined.contains("no scrub"));
        if !result.success && !benign_race {
            let mut task = SCRUB_TASK.lock().unwrap_or_else(|lock| lock.into_inner());
            task.cancel_requested = false;
            task.phase = previous_phase;
            bail!("Btrfs operation failed: {}", result.stderr.trim());
        }
        return Ok("The integrity check was cancelled".into());
    }

    if is_native_scrub_running(&env.mount_point) {
        let result = cancel_btrfs_scrub(env);
        if !result.success {
            bail!("Btrfs operation failed: {}", result.stderr.trim());
        }
        if let Ok(fsid) = btrfs_fsid_for_mount(&env.mount_point) {
            let started_at = query_native_scrub(&env.mount_point).1.started_at;
            if let Err(error) = update_integrity_state(&env.state_path, &fsid, |entry| {
                entry.record_user_cancel(Utc::now(), started_at);
            }) {
                log::warn!("Could not persist cancellation state for {fsid}: {error:#}");
            }
            let _ = reconcile_stale_scrub_speed_limits_in(env);
        }
        return Ok("The integrity check was cancelled".into());
    }

    bail!("The integrity check is not running")
}

pub fn start_filtered_balance() -> Result<String> {
    if BALANCE_TASK_RUNNING
        .compare_exchange(false, true, Ordering::AcqRel, Ordering::Acquire)
        .is_err()
    {
        bail!("A space rebalance is already running");
    }

    let generation = BALANCE_GENERATION
        .fetch_add(1, Ordering::AcqRel)
        .saturating_add(1);
    {
        let mut task = BALANCE_TASK.lock().unwrap_or_else(|lock| lock.into_inner());
        *task = ManagedTaskState {
            generation,
            phase: TaskPhase::Starting,
            started: Some(Instant::now()),
            ..ManagedTaskState::default()
        };
    }

    if let Err(error) = thread::Builder::new()
        .name("btrfs-balance".into())
        .spawn(move || run_balance_task(generation))
    {
        BALANCE_TASK_RUNNING.store(false, Ordering::Release);
        let mut task = BALANCE_TASK.lock().unwrap_or_else(|lock| lock.into_inner());
        task.phase = TaskPhase::Failed;
        task.error = Some(format!("Failed to start the space rebalance task: {error}"));
        bail!("Failed to start the space rebalance task: {error}");
    }

    Ok("The limited space rebalance has started".into())
}

pub fn cancel_balance() -> Result<String> {
    let was_starting = {
        let mut task = BALANCE_TASK.lock().unwrap_or_else(|lock| lock.into_inner());
        let was_starting = task.phase == TaskPhase::Starting;
        task.cancel_requested = true;
        if matches!(task.phase, TaskPhase::Starting | TaskPhase::Running) {
            task.phase = TaskPhase::Cancelling;
        }
        was_starting
    };
    let cancel_generation = BALANCE_CANCEL_GENERATION
        .fetch_add(1, Ordering::AcqRel)
        .saturating_add(1);
    let result = systemd_worker::run_btrfs(
        &format!("anduinos-btrfs-balance-cancel-{cancel_generation}"),
        &["balance", "cancel", ROOT_MOUNT],
    );
    let combined = format!("{}\n{}", result.stdout, result.stderr).to_ascii_lowercase();
    if !result.success
        && !(was_starting
            && (combined.contains("no balance found") || combined.contains("not in progress")))
    {
        bail!("Btrfs operation failed: {}", result.stderr.trim());
    }
    Ok("The space rebalance was cancelled".into())
}

fn run_balance_task(generation: u64) {
    {
        let mut task = BALANCE_TASK.lock().unwrap_or_else(|lock| lock.into_inner());
        if task.generation != generation {
            BALANCE_TASK_RUNNING.store(false, Ordering::Release);
            return;
        }
        if task.cancel_requested {
            task.phase = TaskPhase::Cancelled;
            task.elapsed_seconds = task.started.map(|started| started.elapsed().as_secs());
            BALANCE_TASK_RUNNING.store(false, Ordering::Release);
            return;
        }
        task.phase = TaskPhase::Running;
    }
    // The main helper intentionally runs with ProtectSystem=strict. A Btrfs
    // balance needs a writable view of the root mount even though it only
    // issues fixed ioctls. Run that one fixed command in a short-lived,
    // separately sandboxed systemd unit instead of weakening the broad D-Bus
    // helper's filesystem protection.
    let result = systemd_worker::run_btrfs(
        &format!("anduinos-btrfs-balance-{generation}"),
        &["balance", "start", "-dusage=50", "-musage=50", ROOT_MOUNT],
    );

    let mut task = BALANCE_TASK.lock().unwrap_or_else(|lock| lock.into_inner());
    if task.generation != generation {
        BALANCE_TASK_RUNNING.store(false, Ordering::Release);
        return;
    }
    task.elapsed_seconds = task.started.map(|started| started.elapsed().as_secs());
    let cancelled = task.cancel_requested;
    if let Some(progress) = parse_balance_completion(&result.stdout) {
        task.first_count = progress.chunks_balanced;
        task.total_count = progress.chunks_total;
        task.percent_remaining = Some(0);
    }
    if cancelled {
        task.phase = TaskPhase::Cancelled;
    } else if result.success {
        task.phase = TaskPhase::Finished;
    } else {
        task.phase = TaskPhase::Failed;
        task.error = Some(format_btrfs_error(&result.stderr));
    }
    BALANCE_TASK_RUNNING.store(false, Ordering::Release);
}

pub fn start_defragment_home() -> Result<String> {
    if DEFRAG_TASK_RUNNING
        .compare_exchange(false, true, Ordering::AcqRel, Ordering::Acquire)
        .is_err()
    {
        bail!("Home file defragmentation is already running");
    }

    DEFRAG_ITEMS_PROCESSED.store(0, Ordering::Release);
    let generation = DEFRAG_GENERATION
        .fetch_add(1, Ordering::AcqRel)
        .saturating_add(1);
    {
        let mut task = DEFRAG_TASK.lock().unwrap_or_else(|lock| lock.into_inner());
        *task = ManagedTaskState {
            generation,
            phase: TaskPhase::Starting,
            started: Some(Instant::now()),
            ..ManagedTaskState::default()
        };
    }

    if let Err(error) = thread::Builder::new()
        .name("btrfs-defrag-home".into())
        .spawn(move || run_defrag_task(generation))
    {
        DEFRAG_TASK_RUNNING.store(false, Ordering::Release);
        let mut task = DEFRAG_TASK.lock().unwrap_or_else(|lock| lock.into_inner());
        task.phase = TaskPhase::Failed;
        task.error = Some(format!(
            "Failed to start Home file defragmentation: {error}"
        ));
        bail!("Failed to start Home file defragmentation: {error}");
    }

    Ok("Home file defragmentation has started".into())
}

pub fn cancel_defragment_home() -> Result<String> {
    let pid = {
        let mut task = DEFRAG_TASK.lock().unwrap_or_else(|lock| lock.into_inner());
        if !task.phase.is_active() {
            bail!("Home file defragmentation is not running");
        }
        task.cancel_requested = true;
        task.phase = TaskPhase::Cancelling;
        task.pid
    };

    if let Some(pid) = pid {
        // The PID comes only from the child process spawned by this helper and
        // is never accepted from D-Bus callers.
        let result = unsafe { libc::kill(pid as i32, libc::SIGTERM) };
        if result != 0 {
            bail!(
                "Could not cancel Home file defragmentation: {}",
                std::io::Error::last_os_error()
            );
        }
    }
    Ok("Home file defragmentation is being cancelled".into())
}

fn run_defrag_task(generation: u64) {
    let mut child = match Command::new(BTRFS)
        .args(["-v", "filesystem", "defragment", "-r", "-czstd", "/home"])
        .env_clear()
        .env("PATH", "/usr/sbin:/usr/bin:/sbin:/bin")
        .env("LC_ALL", "C")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
    {
        Ok(child) => child,
        Err(error) => {
            finish_defrag_task(
                generation,
                TaskPhase::Failed,
                Some(format!("Could not start Btrfs defragmentation: {error}")),
            );
            return;
        }
    };

    let cancel_immediately = {
        let mut task = DEFRAG_TASK.lock().unwrap_or_else(|lock| lock.into_inner());
        if task.generation == generation {
            task.phase = if task.cancel_requested {
                TaskPhase::Cancelling
            } else {
                TaskPhase::Running
            };
            task.pid = Some(child.id());
        }
        task.cancel_requested
    };
    if cancel_immediately {
        // Cancellation can arrive while the child is still being spawned.
        // Honor it before beginning the wait so a fast click never gets lost.
        let _ = unsafe { libc::kill(child.id() as i32, libc::SIGTERM) };
    }

    let stdout_reader = child.stdout.take().map(|stdout| {
        thread::spawn(move || {
            for line in BufReader::new(stdout).lines().map_while(Result::ok) {
                if !line.trim().is_empty() {
                    DEFRAG_ITEMS_PROCESSED.fetch_add(1, Ordering::AcqRel);
                }
            }
        })
    });
    let stderr_reader = child.stderr.take().map(|stderr| {
        thread::spawn(move || {
            let mut message = String::new();
            let _ = stderr
                .take(MAX_BTRFS_OUTPUT_BYTES as u64)
                .read_to_string(&mut message);
            message
        })
    });

    let exit_status = child.wait();
    if let Some(reader) = stdout_reader {
        let _ = reader.join();
    }
    let stderr = stderr_reader
        .and_then(|reader| reader.join().ok())
        .unwrap_or_default();
    let cancelled = DEFRAG_TASK
        .lock()
        .unwrap_or_else(|lock| lock.into_inner())
        .cancel_requested;
    match exit_status {
        Ok(_) if cancelled => finish_defrag_task(generation, TaskPhase::Cancelled, None),
        Ok(status) if status.success() => finish_defrag_task(generation, TaskPhase::Finished, None),
        Ok(_) => finish_defrag_task(
            generation,
            TaskPhase::Failed,
            Some(format_btrfs_error(&stderr)),
        ),
        Err(error) => finish_defrag_task(
            generation,
            TaskPhase::Failed,
            Some(format!("Could not wait for Btrfs defragmentation: {error}")),
        ),
    }
}

fn finish_defrag_task(generation: u64, phase: TaskPhase, error: Option<String>) {
    let mut task = DEFRAG_TASK.lock().unwrap_or_else(|lock| lock.into_inner());
    if task.generation == generation {
        task.phase = phase;
        task.elapsed_seconds = task.started.map(|started| started.elapsed().as_secs());
        task.first_count = Some(DEFRAG_ITEMS_PROCESSED.load(Ordering::Acquire));
        task.error = error;
        task.pid = None;
    }
    DEFRAG_TASK_RUNNING.store(false, Ordering::Release);
}

struct CommandResult {
    success: bool,
    exit_code: Option<i32>,
    stdout: String,
    stderr: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
struct BtrfsMountInfo {
    source: String,
    options: Vec<String>,
    /// True only when the Btrfs filesystem superblock itself is read-only
    /// (`SB_RDONLY` in mountinfo's superblock options field after ` - `).
    /// Per-mount VFS `ro` flags added by `ProtectSystem=strict` only restrict
    /// the helper's private mount namespace while `systemd_worker` operates in
    /// a writable root mount namespace.
    read_only: bool,
}

fn root_btrfs_mount() -> Result<BtrfsMountInfo> {
    btrfs_mount_for_path(Path::new(ROOT_MOUNT))
}

fn btrfs_mount_for_path(target: &Path) -> Result<BtrfsMountInfo> {
    let mountinfo = fs::read_to_string("/proc/self/mountinfo")?;
    let target_str = target
        .to_str()
        .ok_or_else(|| anyhow::anyhow!("Mount point path is not valid UTF-8"))?;
    parse_btrfs_mount(&mountinfo, target_str)
}

#[cfg(test)]
fn parse_root_btrfs_mount(mountinfo: &str) -> Result<BtrfsMountInfo> {
    parse_btrfs_mount(mountinfo, ROOT_MOUNT)
}

fn parse_btrfs_mount(mountinfo: &str, target: &str) -> Result<BtrfsMountInfo> {
    let mut matched = None;
    for line in mountinfo.lines() {
        let Some((left, right)) = line.split_once(" - ") else {
            continue;
        };
        let left_fields = left.split_whitespace().collect::<Vec<_>>();
        let right_fields = right.split_whitespace().collect::<Vec<_>>();
        if left_fields.get(4) == Some(&target) && right_fields.first() == Some(&"btrfs") {
            let source = right_fields
                .get(1)
                .copied()
                .unwrap_or("unknown")
                .to_string();
            let super_options = right_fields.get(2).copied().unwrap_or("");
            let read_only = super_options.split(',').any(|option| option == "ro");
            let options = left_fields
                .get(5)
                .into_iter()
                .chain(right_fields.get(2))
                .flat_map(|value| value.split(','))
                .map(str::to_string)
                .collect();
            matched = Some(BtrfsMountInfo {
                source,
                options,
                read_only,
            });
        }
    }
    matched.ok_or_else(|| {
        if target == ROOT_MOUNT {
            anyhow::anyhow!("The system root is not mounted from Btrfs")
        } else {
            anyhow::anyhow!("Mount point {target} is not mounted from Btrfs")
        }
    })
}

fn btrfs_fsid_for_mount(mount_point: &Path) -> Result<String> {
    let output = run_btrfs(&[
        std::ffi::OsStr::new("filesystem"),
        std::ffi::OsStr::new("show"),
        mount_point.as_os_str(),
    ])?;
    integrity::parse_fsid_from_filesystem_show(&output).ok_or_else(|| {
        anyhow::anyhow!(
            "Could not determine Btrfs filesystem UUID for {}",
            mount_point.display()
        )
    })
}

fn query_native_scrub(mount_point: &Path) -> (String, ScrubDetails, NativeScrubState) {
    let mount_str = mount_point.to_string_lossy();
    // The summary provides aggregate byte progress while -R provides the
    // individual error counters needed for a useful diagnostic result.
    let scrub_summary = run_btrfs_allow_failure(&["scrub", "status", "--raw", mount_str.as_ref()]);
    let scrub_raw = run_btrfs_allow_failure(&["scrub", "status", "-R", mount_str.as_ref()]);
    let details = parse_scrub_details(&scrub_summary.stdout, &scrub_raw.stdout);
    let counters_complete = scrub_counters_complete(&scrub_raw.stdout);
    // btrfs scrub status exits with 3 when uncorrectable errors were recorded.
    let summary_ok = scrub_summary.success || scrub_summary.exit_code == Some(3);
    let status = scrub_status(
        &scrub_summary.stdout,
        &scrub_summary.stderr,
        summary_ok,
        counters_complete,
        &details,
    );
    if status == "unavailable" {
        log::warn!(
            "Btrfs scrub status unavailable for {}: summary_exit={:?} raw_exit={:?} counters_complete={} summary_stderr={:?} raw_stderr={:?}",
            mount_point.display(),
            scrub_summary.exit_code,
            scrub_raw.exit_code,
            counters_complete,
            scrub_summary.stderr.trim(),
            scrub_raw.stderr.trim(),
        );
    }
    let native_state = native_scrub_state(&status, &details);
    (status, details, native_state)
}

fn is_native_scrub_running(mount_point: &Path) -> bool {
    let mount_str = mount_point.to_string_lossy();
    let scrub_summary = run_btrfs_allow_failure(&["scrub", "status", "--raw", mount_str.as_ref()]);
    let details = parse_scrub_details(&scrub_summary.stdout, "");
    scrub_status(
        &scrub_summary.stdout,
        &scrub_summary.stderr,
        scrub_summary.success,
        false,
        &details,
    ) == "running"
}

fn native_scrub_state(status: &str, details: &ScrubDetails) -> NativeScrubState {
    if status == "running" {
        NativeScrubState::Running
    } else if status == "cancelled" {
        NativeScrubState::Interrupted {
            started_at: details.started_at.clone(),
        }
    } else if status == "never-run" {
        NativeScrubState::NeverRun
    } else if status.starts_with("finished") {
        NativeScrubState::Finished
    } else {
        NativeScrubState::Unavailable
    }
}

fn usage_value(output: &str, label: &str) -> Option<u64> {
    output.lines().find_map(|line| {
        let value = line.trim().strip_prefix(label)?.trim();
        value.split_whitespace().next()?.parse().ok()
    })
}

fn block_group_profile(output: &str, prefix: &str) -> Option<String> {
    output.lines().find_map(|line| {
        let rest = line.trim().strip_prefix(prefix)?;
        Some(rest.split(':').next()?.trim().to_string())
    })
}

fn mount_option(options: &[String], prefix: &str) -> Option<String> {
    options
        .iter()
        .find_map(|option| option.strip_prefix(prefix).map(str::to_string))
}

fn compression_option(options: &[String]) -> String {
    if let Some(compression) = mount_option(options, "compress-force=") {
        format!("{compression} (forced)")
    } else {
        mount_option(options, "compress=").unwrap_or_else(|| "off".into())
    }
}

fn quota_status(stdout: &str, success: bool) -> String {
    if !success {
        return "unavailable".into();
    }
    if stdout.lines().any(|line| line.trim() == "Enabled: yes") {
        if stdout.to_ascii_lowercase().contains("rescan") {
            "scanning".into()
        } else {
            "enabled".into()
        }
    } else {
        "disabled".into()
    }
}

fn status_metric(normalized_output: &str) -> Option<&str> {
    normalized_output.lines().find_map(|line| {
        let value = line.trim().strip_prefix("status:")?.trim();
        (!value.is_empty()).then_some(value)
    })
}

fn scrub_status(
    stdout: &str,
    stderr: &str,
    success: bool,
    counters_complete: bool,
    details: &ScrubDetails,
) -> String {
    let combined = format!("{stdout}\n{stderr}").to_ascii_lowercase();
    let status_value = status_metric(&combined);
    if status_value == Some("running")
        // btrfs-progs creates the progress pipe before its status file is
        // populated. During those first seconds it prints "no stats
        // available" together with live progress fields. Treat that as
        // running so the UI cannot mistake a newly started scrub for an old
        // completed run.
        || combined.contains("bytes scrubbed:")
        || combined.contains("time left:")
    {
        "running".into()
    } else if matches!(status_value, Some("canceled" | "cancelled" | "aborted")) {
        "cancelled".into()
    } else if combined.contains("no stats available") {
        "never-run".into()
    } else if success && status_value == Some("finished") {
        if !counters_complete {
            return "unavailable".into();
        }
        scrub_completed_status(details)
    } else {
        "unavailable".into()
    }
}

fn scrub_task_status(native_status: &str, native_details: ScrubDetails) -> (String, ScrubDetails) {
    let task = SCRUB_TASK.lock().unwrap_or_else(|lock| lock.into_inner());
    scrub_task_status_from(native_status, native_details, &task)
}

fn scrub_task_status_from(
    native_status: &str,
    mut native_details: ScrubDetails,
    task: &ScrubTaskState,
) -> (String, ScrubDetails) {
    if task.generation == 0 {
        return (native_status.into(), native_details);
    }

    let elapsed_seconds = task
        .elapsed_seconds
        .or_else(|| task.started.map(|started| started.elapsed().as_secs()));
    if task.phase.is_active() {
        native_details.generation = task.generation;
        native_details.elapsed_seconds = elapsed_seconds;
        native_details.error.clone_from(&task.error);
        return ("running".into(), native_details);
    }

    let mut details = task.details.clone();
    details.generation = task.generation;
    details.elapsed_seconds = elapsed_seconds;
    details.error.clone_from(&task.error);
    let status = match task.phase {
        TaskPhase::Finished => scrub_completed_status(&details),
        TaskPhase::Cancelled => "cancelled".into(),
        TaskPhase::Failed => "failed".into(),
        TaskPhase::Idle => native_status.into(),
        TaskPhase::Starting | TaskPhase::Running | TaskPhase::Cancelling => unreachable!(),
    };
    (status, details)
}

fn scrub_completed_status(details: &ScrubDetails) -> String {
    let errors = details.unrepaired_error_count();
    if errors > 0 {
        format!("finished-with-errors:{errors}")
    } else if details.corrected_errors > 0 {
        format!("finished-repaired:{}", details.corrected_errors)
    } else if details.detected_error_count() > 0 {
        format!("finished-with-errors:{}", details.detected_error_count())
    } else {
        "finished-clean".into()
    }
}

fn scrub_run_result(result: CommandResult) -> ScrubRunResult {
    let combined = format!("{}\n{}", result.stdout, result.stderr);
    let normalized = combined.to_ascii_lowercase();
    let mut details = parse_scrub_details(&result.stdout, &result.stdout);
    let status_value = status_metric(&normalized);
    let cancelled = matches!(
        status_value,
        Some("canceled" | "cancelled" | "aborted" | "interrupted")
    ) || normalized.contains("scrub canceled")
        || normalized.contains("scrub cancelled")
        || normalized.contains("scrub aborted")
        || normalized.contains("scrub interrupted");
    if cancelled {
        return ScrubRunResult {
            phase: TaskPhase::Cancelled,
            details,
            error: None,
        };
    }

    let finished = status_value == Some("finished");
    let has_counters = scrub_counters_complete(&result.stdout);
    // `btrfs scrub` exits with status 0 when clean or fully repaired, and
    // status 3 when the full scrub completed and found uncorrectable errors.
    let completed_exit = result.success || result.exit_code == Some(3);
    if completed_exit && finished && has_counters {
        return ScrubRunResult {
            phase: TaskPhase::Finished,
            details,
            error: None,
        };
    }

    let error = if completed_exit {
        "Btrfs exited without a complete terminal scrub result".into()
    } else {
        format_btrfs_error(&result.stderr)
    };
    details.error = Some(error.clone());
    ScrubRunResult {
        phase: TaskPhase::Failed,
        details,
        error: Some(error),
    }
}

fn scrub_counters_complete(output: &str) -> bool {
    [
        "data_bytes_scrubbed:",
        "tree_bytes_scrubbed:",
        "read_errors:",
        "csum_errors:",
        "verify_errors:",
        "super_errors:",
        "uncorrectable_errors:",
        "unverified_errors:",
        "corrected_errors:",
    ]
    .into_iter()
    .all(|label| metric(output, label).is_some())
}

impl ScrubDetails {
    fn detected_error_count(&self) -> u64 {
        self.read_errors
            .saturating_add(self.checksum_errors)
            .saturating_add(self.verify_errors)
            .saturating_add(self.superblock_errors)
    }

    fn unrepaired_error_count(&self) -> u64 {
        self.uncorrectable_errors
            .saturating_add(self.unverified_errors)
    }
}

fn parse_scrub_details(summary: &str, raw: &str) -> ScrubDetails {
    let data_bytes_scrubbed = metric(raw, "data_bytes_scrubbed:");
    let tree_bytes_scrubbed = metric(raw, "tree_bytes_scrubbed:");
    let raw_bytes_scrubbed = match (data_bytes_scrubbed, tree_bytes_scrubbed) {
        (None, None) => None,
        (data, tree) => data.unwrap_or(0).checked_add(tree.unwrap_or(0)),
    };
    ScrubDetails {
        started_at: scrub_timestamp(summary).or_else(|| scrub_timestamp(raw)),
        duration: text_metric(summary, "Duration:"),
        time_left: text_metric(summary, "Time left:"),
        total_bytes: metric(summary, "Total to scrub:").or(raw_bytes_scrubbed),
        bytes_scrubbed: metric(summary, "Bytes scrubbed:").or(raw_bytes_scrubbed),
        rate_bytes_per_second: metric(summary, "Rate:"),
        read_errors: metric(raw, "read_errors:").unwrap_or(0),
        checksum_errors: metric(raw, "csum_errors:").unwrap_or(0),
        verify_errors: metric(raw, "verify_errors:").unwrap_or(0),
        superblock_errors: metric(raw, "super_errors:").unwrap_or(0),
        uncorrectable_errors: metric(raw, "uncorrectable_errors:").unwrap_or(0),
        unverified_errors: metric(raw, "unverified_errors:").unwrap_or(0),
        corrected_errors: metric(raw, "corrected_errors:").unwrap_or(0),
        ..ScrubDetails::default()
    }
}

fn scrub_timestamp(output: &str) -> Option<String> {
    text_metric(output, "Scrub started:").or_else(|| text_metric(output, "Scrub resumed:"))
}

fn text_metric(output: &str, label: &str) -> Option<String> {
    output.lines().find_map(|line| {
        let value = line.trim().strip_prefix(label)?.trim();
        (!value.is_empty()).then(|| value.to_string())
    })
}

fn balance_status(stdout: &str, stderr: &str, success: bool) -> String {
    let combined = format!("{stdout}\n{stderr}").to_ascii_lowercase();
    if combined.contains("is running") {
        "running".into()
    } else if combined.contains("is paused") {
        "paused".into()
    } else if success
        || combined.contains("no balance found")
        || combined.contains("not in progress")
    {
        "idle".into()
    } else {
        "unavailable".into()
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
struct BalanceProgress {
    chunks_balanced: Option<u64>,
    chunks_total: Option<u64>,
    chunks_considered: Option<u64>,
    percent_remaining: Option<u64>,
}

fn parse_balance_progress(output: &str) -> BalanceProgress {
    let Some(line) = output
        .lines()
        .find(|line| line.contains(" chunks balanced"))
    else {
        return BalanceProgress::default();
    };
    let Some((balanced, rest)) = line.trim().split_once(" out of about ") else {
        return BalanceProgress::default();
    };
    let Some((total, suffix)) = rest.split_once(" chunks balanced") else {
        return BalanceProgress::default();
    };
    BalanceProgress {
        chunks_balanced: balanced.trim().parse().ok(),
        chunks_total: total.trim().parse().ok(),
        chunks_considered: suffix
            .split_once('(')
            .and_then(|(_, value)| value.split_once(" considered)"))
            .and_then(|(value, _)| value.trim().parse().ok()),
        percent_remaining: suffix
            .split_once("% left")
            .and_then(|(value, _)| value.split_whitespace().last())
            .and_then(|value| value.parse().ok()),
    }
}

fn parse_balance_completion(output: &str) -> Option<BalanceProgress> {
    let line = output.lines().find(|line| line.contains("relocate "))?;
    let (_, counts) = line.split_once("relocate ")?;
    let (balanced, total) = counts.split_once(" out of ")?;
    let total = total.split_whitespace().next()?;
    Some(BalanceProgress {
        chunks_balanced: balanced.trim().parse().ok(),
        chunks_total: total.trim().parse().ok(),
        percent_remaining: Some(0),
        ..BalanceProgress::default()
    })
}

fn balance_task_status(
    native_status: &str,
    native_progress: BalanceProgress,
) -> (String, BalanceDetails) {
    let task = BALANCE_TASK.lock().unwrap_or_else(|lock| lock.into_inner());
    let elapsed_seconds = task
        .elapsed_seconds
        .or_else(|| task.started.map(|started| started.elapsed().as_secs()));
    let native_running = matches!(native_status, "running" | "paused");
    let managed_active = task.phase.is_active();
    let status = if native_running {
        if task.phase == TaskPhase::Cancelling {
            "cancelling".into()
        } else {
            native_status.into()
        }
    } else if managed_active || task.generation > 0 {
        task.phase.as_wire_name().into()
    } else {
        native_status.into()
    };
    let progress = if native_running {
        native_progress
    } else {
        BalanceProgress {
            chunks_balanced: task.first_count,
            chunks_total: task.total_count,
            chunks_considered: task.considered_count,
            percent_remaining: task.percent_remaining,
        }
    };
    (
        status,
        BalanceDetails {
            generation: task.generation,
            elapsed_seconds,
            chunks_balanced: progress.chunks_balanced,
            chunks_total: progress.chunks_total,
            chunks_considered: progress.chunks_considered,
            percent_remaining: progress.percent_remaining,
            error: task.error.clone(),
        },
    )
}

fn defrag_task_status() -> (String, DefragDetails) {
    let task = DEFRAG_TASK.lock().unwrap_or_else(|lock| lock.into_inner());
    let elapsed_seconds = task
        .elapsed_seconds
        .or_else(|| task.started.map(|started| started.elapsed().as_secs()));
    (
        task.phase.as_wire_name().into(),
        DefragDetails {
            generation: task.generation,
            elapsed_seconds,
            items_processed: if task.phase.is_active() {
                DEFRAG_ITEMS_PROCESSED.load(Ordering::Acquire)
            } else {
                task.first_count.unwrap_or(0)
            },
            error: task.error.clone(),
        },
    )
}

fn format_btrfs_error(stderr: &str) -> String {
    let message = stderr.trim().trim_start_matches("ERROR: ").trim();
    if message.is_empty() {
        "Btrfs did not provide an error message".into()
    } else {
        message.into()
    }
}

fn metric(output: &str, label: &str) -> Option<u64> {
    output.lines().find_map(|line| {
        line.trim()
            .strip_prefix(label)?
            .split_whitespace()
            .next()?
            .trim_end_matches("/s")
            .parse()
            .ok()
    })
}

fn run_btrfs_allow_failure(arguments: &[&str]) -> CommandResult {
    match Command::new(BTRFS)
        .args(arguments)
        .env_clear()
        .env("PATH", "/usr/sbin:/usr/bin:/sbin:/bin")
        .env("LC_ALL", "C")
        .output()
    {
        Ok(output) => CommandResult {
            success: output.status.success(),
            exit_code: output.status.code(),
            stdout: String::from_utf8_lossy(&output.stdout).into_owned(),
            stderr: String::from_utf8_lossy(&output.stderr).into_owned(),
        },
        Err(error) => CommandResult {
            success: false,
            exit_code: None,
            stdout: String::new(),
            stderr: error.to_string(),
        },
    }
}

fn run_btrfs_mutating(arguments: &[&str]) -> Result<()> {
    let result = run_btrfs_allow_failure(arguments);
    if result.success {
        Ok(())
    } else {
        bail!("Btrfs operation failed: {}", result.stderr.trim())
    }
}

#[derive(Debug, serde::Serialize, serde::Deserialize)]
pub struct VerificationResult {
    pub is_valid: bool,
    pub errors: Vec<String>,
    pub warnings: Vec<String>,
}

pub fn get_system_spaces(
    store_root: &Path,
    snapshots: &[DeploymentRecord],
) -> HashMap<String, SnapshotSpace> {
    get_cached_spaces(
        store_root,
        "system",
        snapshots.iter().map(|record| record.id.to_string()),
    )
}

pub fn get_personal_spaces(
    store_root: &Path,
    snapshots: &[PersonalSnapshotRecord],
) -> HashMap<String, SnapshotSpace> {
    get_cached_spaces(
        store_root,
        "home",
        snapshots.iter().map(|record| record.id.to_string()),
    )
}

pub fn measure_snapshot_space(store_root: &Path, scope: &str, id: &str) -> Result<SnapshotSpace> {
    let _measurement = MEASUREMENT_LOCK
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner());
    let snapshot = snapshot_path(store_root, scope, id)?;
    let metadata = fs::symlink_metadata(&snapshot)
        .with_context(|| format!("Failed to inspect {}", snapshot.display()))?;
    if !metadata.file_type().is_dir() {
        bail!("Snapshot path is not a real directory");
    }

    let identity = run_btrfs(&[
        std::ffi::OsStr::new("subvolume"),
        std::ffi::OsStr::new("show"),
        std::ffi::OsStr::new("--raw"),
        snapshot.as_os_str(),
    ])?;
    let subvolume_id =
        parse_subvolume_id(&identity).context("Btrfs did not report the snapshot subvolume ID")?;
    let qgroup_output = run_btrfs(&[
        std::ffi::OsStr::new("qgroup"),
        std::ffi::OsStr::new("show"),
        std::ffi::OsStr::new("--raw"),
        // Restrict output to qgroups that affect this subvolume. In particular, do not use
        // --sync or enumerate every qgroup on a large filesystem for a Properties dialog.
        std::ffi::OsStr::new("-f"),
        snapshot.as_os_str(),
    ]);
    let mut space = match qgroup_output
        .ok()
        .and_then(|output| parse_qgroup_for_subvolume(&output, subvolume_id))
    {
        Some(measured) => {
            let referenced = measured.referenced_bytes;
            let exclusive = measured.exclusive_bytes;
            SnapshotSpace {
                referenced_bytes: referenced,
                exclusive_bytes: exclusive,
                shared_bytes: referenced
                    .zip(exclusive)
                    .and_then(|(referenced, exclusive)| referenced.checked_sub(exclusive)),
                measured_at_unix_seconds: None,
            }
        }
        None => measure_snapshot_space_without_quotas(&snapshot)?,
    };
    space.measured_at_unix_seconds = Some(Utc::now().timestamp());
    write_cache(store_root, scope, id, &space)?;
    Ok(space)
}

fn measure_snapshot_space_without_quotas(snapshot: &Path) -> Result<SnapshotSpace> {
    let output = run_btrfs(&[
        std::ffi::OsStr::new("filesystem"),
        std::ffi::OsStr::new("du"),
        std::ffi::OsStr::new("-s"),
        std::ffi::OsStr::new("--raw"),
        snapshot.as_os_str(),
    ])
    .context("Could not calculate snapshot space without Btrfs quota accounting")?;
    parse_filesystem_du(&output).context("Btrfs did not report snapshot space usage")
}

fn snapshot_path(store_root: &Path, scope: &str, id: &str) -> Result<PathBuf> {
    match scope {
        "system" => {
            let id = id
                .parse::<DeploymentId>()
                .context("Invalid system snapshot identifier")?;
            DeploymentStore::new(store_root)
                .load_record(id)
                .map_err(|error| anyhow::anyhow!(error.message))?;
            Ok(store_root
                .join("deployments")
                .join(id.to_string())
                .join("root"))
        }
        "home" => {
            let id = id
                .parse::<PersonalSnapshotId>()
                .context("Invalid Home snapshot identifier")?;
            let engine = PersonalSnapshotEngine::new("/home", store_root, SystemCommandRunner);
            engine.load(id)?;
            Ok(engine.snapshot_path(id))
        }
        _ => bail!("Invalid snapshot scope"),
    }
}

fn get_cached_spaces(
    store_root: &Path,
    scope: &str,
    ids: impl Iterator<Item = String>,
) -> HashMap<String, SnapshotSpace> {
    let ids = ids.collect::<Vec<_>>();
    prune_stale_cache(store_root, scope, &ids);
    ids.into_iter()
        .filter_map(|id| {
            read_cache(store_root, scope, &id)
                .ok()
                .flatten()
                .map(|space| (id, space))
        })
        .collect()
}

fn prune_stale_cache(store_root: &Path, scope: &str, active_ids: &[String]) {
    let directory = cache_directory(store_root, scope);
    let Ok(entries) = fs::read_dir(directory) else {
        return;
    };
    let active = active_ids
        .iter()
        .map(String::as_str)
        .collect::<std::collections::HashSet<_>>();
    for entry in entries.flatten() {
        let path = entry.path();
        let Some(id) = path.file_stem().and_then(|value| value.to_str()) else {
            continue;
        };
        if path.extension().and_then(|value| value.to_str()) == Some("json")
            && uuid::Uuid::parse_str(id).is_ok()
            && !active.contains(id)
        {
            let _ = fs::remove_file(path);
        }
    }
}

fn cache_directory(store_root: &Path, scope: &str) -> PathBuf {
    store_root.join("space-cache").join(scope)
}

fn cache_path(store_root: &Path, scope: &str, id: &str) -> PathBuf {
    cache_directory(store_root, scope).join(format!("{id}.json"))
}

fn read_cache(store_root: &Path, scope: &str, id: &str) -> Result<Option<SnapshotSpace>> {
    let path = cache_path(store_root, scope, id);
    let metadata = match fs::symlink_metadata(&path) {
        Ok(metadata) => metadata,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(error.into()),
    };
    if !metadata.file_type().is_file() || metadata.len() > MAX_CACHE_BYTES {
        bail!("Snapshot space cache is not a bounded regular file");
    }
    let contents = fs::read(&path)?;
    Ok(Some(serde_json::from_slice(&contents)?))
}

fn write_cache(store_root: &Path, scope: &str, id: &str, space: &SnapshotSpace) -> Result<()> {
    let directory = cache_directory(store_root, scope);
    fs::DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(&directory)?;
    let temporary = directory.join(format!(".{id}.{}.tmp", uuid::Uuid::new_v4()));
    let target = cache_path(store_root, scope, id);
    let result = (|| -> Result<()> {
        let mut file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .custom_flags(libc::O_CLOEXEC | libc::O_NOFOLLOW)
            .open(&temporary)?;
        file.write_all(&serde_json::to_vec_pretty(space)?)?;
        file.sync_all()?;
        fs::rename(&temporary, &target)?;
        Ok(())
    })();
    if result.is_err() {
        let _ = fs::remove_file(&temporary);
    }
    result
}

fn parse_subvolume_id(output: &str) -> Option<u64> {
    output.lines().find_map(|line| {
        line.trim()
            .strip_prefix("Subvolume ID:")
            .and_then(|value| value.trim().parse().ok())
    })
}

fn parse_filesystem_du(output: &str) -> Option<SnapshotSpace> {
    output.lines().find_map(|line| {
        let mut fields = line.split_whitespace();
        let referenced_bytes = fields.next()?.parse::<u64>().ok()?;
        let exclusive_bytes = fields.next().and_then(|value| value.parse::<u64>().ok());
        let shared_bytes = fields.next().and_then(|value| value.parse::<u64>().ok());
        Some(SnapshotSpace {
            referenced_bytes: Some(referenced_bytes),
            exclusive_bytes,
            shared_bytes,
            measured_at_unix_seconds: None,
        })
    })
}

fn run_btrfs(arguments: &[&std::ffi::OsStr]) -> Result<String> {
    let output = Command::new(BTRFS)
        .args(arguments)
        .env_clear()
        .env("PATH", "/usr/sbin:/usr/bin:/sbin:/bin")
        .env("LC_ALL", "C")
        .output()
        .context("Failed to execute btrfs")?;
    if !output.status.success() {
        let error = String::from_utf8_lossy(&output.stderr);
        bail!("btrfs accounting failed: {}", error.trim());
    }
    if output.stdout.len() > MAX_BTRFS_OUTPUT_BYTES {
        bail!("btrfs accounting returned excessive output");
    }
    String::from_utf8(output.stdout).context("btrfs accounting returned non-UTF-8 output")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn managed_task_phases_keep_the_existing_wire_protocol() {
        let phases = [
            (TaskPhase::Idle, "idle", false),
            (TaskPhase::Starting, "starting", true),
            (TaskPhase::Running, "running", true),
            (TaskPhase::Cancelling, "cancelling", true),
            (TaskPhase::Finished, "finished", false),
            (TaskPhase::Cancelled, "cancelled", false),
            (TaskPhase::Failed, "failed", false),
        ];
        for (phase, wire_name, active) in phases {
            assert_eq!(phase.as_wire_name(), wire_name);
            assert_eq!(phase.is_active(), active);
        }
    }

    #[test]
    fn parses_raw_subvolume_identity() {
        assert_eq!(
            parse_subvolume_id("Name: root\nSubvolume ID: 1234\nUUID: test\n"),
            Some(1234)
        );
    }

    #[test]
    fn parses_root_btrfs_source_and_behavior_options() {
        let mountinfo = concat!(
            "27 22 0:24 / / rw,relatime - ext4 /dev/sda1 rw\n",
            "35 22 0:31 /@ / rw,relatime,ssd,discard=async,space_cache=v2,subvolid=256,subvol=/@ ",
            "- btrfs /dev/nvme0n1p3 rw,compress=zstd:3\n",
        );
        let mount = parse_root_btrfs_mount(mountinfo).unwrap();
        assert_eq!(mount.source, "/dev/nvme0n1p3");
        assert_eq!(
            mount_option(&mount.options, "compress="),
            Some("zstd:3".into())
        );
        assert_eq!(compression_option(&mount.options), "zstd:3");
        assert!(mount.options.contains(&"discard=async".to_string()));
        assert!(!mount.read_only);

        // Under helper.service ProtectSystem=strict, `/` has per-mount VFS `ro`
        // while the underlying Btrfs superblock remains `rw`; this must NOT be
        // treated as a read-only filesystem.
        let sandboxed_mountinfo = "582 257 0:35 /@root / ro,nosuid,noatime shared:451 master:1 - btrfs /dev/nvme0n1p4 rw,compress=zstd:1,ssd,discard=async,space_cache=v2,subvolid=400,subvol=/@root\n";
        let sandboxed = parse_root_btrfs_mount(sandboxed_mountinfo).unwrap();
        assert_eq!(sandboxed.source, "/dev/nvme0n1p4");
        assert!(!sandboxed.read_only);

        let ro_mountinfo =
            concat!("35 22 0:31 /@ / ro,relatime - btrfs /dev/nvme0n1p3 ro,compress=zstd:3\n",);
        let ro_mount = parse_root_btrfs_mount(ro_mountinfo).unwrap();
        assert!(ro_mount.read_only);

        assert_eq!(
            compression_option(&["compress-force=zstd:5".into()]),
            "zstd:5 (forced)"
        );
    }

    #[test]
    fn parses_raw_usage_and_profiles() {
        let usage = concat!(
            "Overall:\n",
            "    Device size: 987698823168\n",
            "    Used: 188516794368\n",
            "Data,single: Size:190060691456, Used:185263587328\n",
            "Metadata,DUP: Size:3221225472, Used:1626554368\n",
        );
        assert_eq!(usage_value(usage, "Device size:"), Some(987_698_823_168));
        assert_eq!(usage_value(usage, "Used:"), Some(188_516_794_368));
        assert_eq!(block_group_profile(usage, "Data,"), Some("single".into()));
        assert_eq!(block_group_profile(usage, "Metadata,"), Some("DUP".into()));
    }

    #[test]
    fn renders_native_quota_scrub_and_balance_states() {
        assert_eq!(
            quota_status("Quotas on /:\n  Enabled: no\n", true),
            "disabled"
        );
        assert_eq!(
            quota_status("Quotas on /:\n  Enabled: yes\n", true),
            "enabled"
        );
        assert_eq!(quota_status("", false), "unavailable");

        let clean_details = ScrubDetails::default();
        assert_eq!(
            scrub_status("Status: finished\n", "", true, true, &clean_details),
            "finished-clean"
        );
        let broken_details = ScrubDetails {
            uncorrectable_errors: 2,
            ..ScrubDetails::default()
        };
        assert_eq!(
            scrub_status("Status: finished\n", "", true, true, &broken_details),
            "finished-with-errors:2"
        );
        // Real btrfs-progs output (with exit code 3 mapped to summary_ok=true for uncorrectable errors)
        let real_summary = concat!(
            "UUID:             0b0d239e-2aa3-4c37-9fef-2a55d45f7487\n",
            "Scrub started:    Sun Sep 20 13:26:54 2026\n",
            "Status:           finished\n",
            "Duration:         0:02:05\n",
            "Total to scrub:   384471957504\n",
            "Rate:             2973956210/s\n",
            "Error summary:    no errors found\n",
        );
        let real_raw = concat!(
            "UUID:             0b0d239e-2aa3-4c37-9fef-2a55d45f7487\n",
            "Scrub started:    Sun Sep 20 13:26:54 2026\n",
            "Status:           finished\n",
            "Duration:         0:02:05\n",
            "\tdata_extents_scrubbed: 7116655\n",
            "\ttree_extents_scrubbed: 393314\n",
            "\tdata_bytes_scrubbed: 365300469760\n",
            "\ttree_bytes_scrubbed: 6444056576\n",
            "\tread_errors: 0\n",
            "\tcsum_errors: 0\n",
            "\tverify_errors: 0\n",
            "\tno_csum: 104889\n",
            "\tcsum_discards: 0\n",
            "\tsuper_errors: 0\n",
            "\tmalloc_errors: 0\n",
            "\tuncorrectable_errors: 0\n",
            "\tunverified_errors: 0\n",
            "\tcorrected_errors: 0\n",
            "\tlast_physical: 475599732736\n",
        );
        let real_details = parse_scrub_details(real_summary, real_raw);
        assert!(scrub_counters_complete(real_raw));
        assert_eq!(
            scrub_status(real_summary, "", true, true, &real_details),
            "finished-clean"
        );
        assert_eq!(
            scrub_status("", "status: running", false, false, &clean_details),
            "running"
        );
        assert_eq!(
            scrub_status("no stats available", "", true, false, &clean_details),
            "never-run"
        );
        assert_eq!(
            scrub_status("Status: aborted\n", "", true, false, &clean_details),
            "cancelled"
        );
        assert_eq!(
            scrub_status(
                "Status:           aborted\n",
                "",
                true,
                false,
                &clean_details
            ),
            "cancelled"
        );

        assert_eq!(
            balance_status("Balance on '/' is running", "", true),
            "running"
        );
        assert_eq!(balance_status("", "No balance found on '/'", false), "idle");
        assert_eq!(
            balance_status("", "Operation not permitted", false),
            "unavailable"
        );
    }

    #[test]
    fn parses_live_scrub_progress_and_error_counters() {
        let summary = concat!(
            "Scrub started:    Mon Aug 10 03:55:45 2026\n",
            "Status:           running\n",
            "Duration:         0:00:10\n",
            "Time left:        0:00:26\n",
            "Total to scrub:   98885677056\n",
            "Bytes scrubbed:   26921783296  (27.23%)\n",
            "Rate:             2692178329/s\n",
        );
        let raw = concat!(
            "read_errors: 3\n",
            "csum_errors: 2\n",
            "verify_errors: 1\n",
            "super_errors: 4\n",
            "uncorrectable_errors: 1\n",
            "unverified_errors: 2\n",
            "corrected_errors: 7\n",
        );
        let details = parse_scrub_details(summary, raw);
        assert_eq!(details.total_bytes, Some(98_885_677_056));
        assert_eq!(details.bytes_scrubbed, Some(26_921_783_296));
        assert_eq!(details.rate_bytes_per_second, Some(2_692_178_329));
        assert_eq!(details.time_left.as_deref(), Some("0:00:26"));
        assert_eq!(details.checksum_errors, 2);
        assert_eq!(details.corrected_errors, 7);
        assert_eq!(details.unrepaired_error_count(), 3);
        assert_eq!(scrub_status(summary, "", true, true, &details), "running");
    }

    #[test]
    fn foreground_scrub_result_is_authoritative_without_a_status_file() {
        let output = concat!(
            "Starting scrub on devid 1\n",
            "scrub done for a7c04a1f-7190-4762-a58d-6b902536861e\n",
            "Scrub started:    Mon Aug 31 15:02:55 2026\n",
            "Status:           finished\n",
            "Duration:         0:00:45\n",
            "\tdata_extents_scrubbed: 512\n",
            "\ttree_extents_scrubbed: 24\n",
            "\tdata_bytes_scrubbed: 183000000000\n",
            "\ttree_bytes_scrubbed: 385608192\n",
            "\tread_errors: 0\n",
            "\tcsum_errors: 0\n",
            "\tverify_errors: 0\n",
            "\tsuper_errors: 0\n",
            "\tuncorrectable_errors: 0\n",
            "\tunverified_errors: 0\n",
            "\tcorrected_errors: 0\n",
        );
        let result = scrub_run_result(CommandResult {
            success: true,
            exit_code: Some(0),
            stdout: output.into(),
            stderr: "cannot create scrub data file, status recording disabled\n".into(),
        });
        assert_eq!(result.phase, TaskPhase::Finished);
        assert_eq!(result.details.total_bytes, Some(183_385_608_192));
        assert_eq!(result.details.bytes_scrubbed, Some(183_385_608_192));
        assert_eq!(result.details.duration.as_deref(), Some("0:00:45"));
        assert_eq!(scrub_completed_status(&result.details), "finished-clean");
        assert!(result.error.is_none());
    }

    #[test]
    fn exit_code_3_with_uncorrectable_errors_is_classified_as_finished_with_errors() {
        let output = concat!(
            "Starting scrub on devid 1\n",
            "scrub done for a7c04a1f-7190-4762-a58d-6b902536861e\n",
            "Scrub started:    Tue Dec  1 18:00:00 2026\n",
            "Status:           finished\n",
            "Duration:         0:00:12\n",
            "\tdata_extents_scrubbed: 120\n",
            "\ttree_extents_scrubbed: 12\n",
            "\tdata_bytes_scrubbed: 16777216\n",
            "\ttree_bytes_scrubbed: 196608\n",
            "\tread_errors: 0\n",
            "\tcsum_errors: 1\n",
            "\tverify_errors: 0\n",
            "\tsuper_errors: 0\n",
            "\tuncorrectable_errors: 1\n",
            "\tunverified_errors: 0\n",
            "\tcorrected_errors: 0\n",
        );
        let result = scrub_run_result(CommandResult {
            success: false,
            exit_code: Some(3),
            stdout: output.into(),
            stderr: "WARNING: errors detected during scrubbing, corrected\n".into(),
        });
        assert_eq!(result.phase, TaskPhase::Finished);
        assert_eq!(result.details.uncorrectable_errors, 1);
        assert_eq!(
            scrub_completed_status(&result.details),
            "finished-with-errors:1"
        );
        assert!(result.error.is_none());
    }

    #[test]
    fn repaired_metadata_scrub_reports_finished_repaired() {
        let output = concat!(
            "Starting scrub on devid 1\n",
            "scrub done for a7c04a1f-7190-4762-a58d-6b902536861e\n",
            "Scrub started:    Tue Dec  1 18:05:00 2026\n",
            "Status:           finished\n",
            "Duration:         0:00:04\n",
            "\tdata_extents_scrubbed: 100\n",
            "\ttree_extents_scrubbed: 20\n",
            "\tdata_bytes_scrubbed: 8388608\n",
            "\ttree_bytes_scrubbed: 327680\n",
            "\tread_errors: 0\n",
            "\tcsum_errors: 0\n",
            "\tverify_errors: 1\n",
            "\tsuper_errors: 0\n",
            "\tuncorrectable_errors: 0\n",
            "\tunverified_errors: 0\n",
            "\tcorrected_errors: 1\n",
        );
        let result = scrub_run_result(CommandResult {
            success: true,
            exit_code: Some(0),
            stdout: output.into(),
            stderr: String::new(),
        });
        assert_eq!(result.phase, TaskPhase::Finished);
        assert_eq!(result.details.corrected_errors, 1);
        assert_eq!(result.details.uncorrectable_errors, 0);
        assert_eq!(
            scrub_completed_status(&result.details),
            "finished-repaired:1"
        );
    }

    #[test]
    fn successful_exit_without_terminal_counters_is_not_reported_as_clean() {
        let result = scrub_run_result(CommandResult {
            success: true,
            exit_code: Some(0),
            stdout: "Starting scrub on devid 1\n".into(),
            stderr: String::new(),
        });
        assert_eq!(result.phase, TaskPhase::Failed);
        assert_eq!(result.details.total_bytes, None);
        assert!(
            result
                .error
                .as_deref()
                .is_some_and(|error| error.contains("complete terminal scrub result"))
        );
    }

    #[test]
    fn persisted_finished_status_requires_every_health_counter() {
        let details = ScrubDetails::default();
        assert_eq!(
            scrub_status("Status: finished\n", "", true, false, &details),
            "unavailable"
        );
        assert!(!scrub_counters_complete(
            "data_bytes_scrubbed: 1\ntree_bytes_scrubbed: 2\nread_errors: 0\n"
        ));
    }

    #[test]
    fn managed_scrub_state_survives_missing_and_stale_native_status() {
        let native = parse_scrub_details(
            "no stats available\nTotal to scrub: 183385608192\nBytes scrubbed: 0\n",
            "",
        );
        let running = ScrubTaskState {
            generation: 7,
            phase: TaskPhase::Running,
            started: Some(Instant::now()),
            ..ScrubTaskState::default()
        };
        let (status, details) = scrub_task_status_from("running", native, &running);
        assert_eq!(status, "running");
        assert_eq!(details.generation, 7);
        assert_eq!(details.bytes_scrubbed, Some(0));

        let final_details = ScrubDetails {
            generation: 7,
            total_bytes: Some(183_385_608_192),
            bytes_scrubbed: Some(183_385_608_192),
            ..ScrubDetails::default()
        };
        let finished = ScrubTaskState {
            generation: 7,
            phase: TaskPhase::Finished,
            elapsed_seconds: Some(45),
            details: final_details,
            ..ScrubTaskState::default()
        };
        let (status, details) = scrub_task_status_from(
            "never-run",
            parse_scrub_details("no stats available\n", ""),
            &finished,
        );
        assert_eq!(status, "finished-clean");
        assert_eq!(details.generation, 7);
        assert_eq!(details.elapsed_seconds, Some(45));
        assert_eq!(details.bytes_scrubbed, Some(183_385_608_192));
    }

    #[test]
    fn parses_live_and_completed_balance_progress() {
        let live = parse_balance_progress(
            "Balance on '/' is running\n3 out of about 20 chunks balanced (7 considered), 85% left\n",
        );
        assert_eq!(live.chunks_balanced, Some(3));
        assert_eq!(live.chunks_total, Some(20));
        assert_eq!(live.chunks_considered, Some(7));
        assert_eq!(live.percent_remaining, Some(85));

        let completed = parse_balance_completion("Done, had to relocate 4 out of 128 chunks\n")
            .expect("completion line should parse");
        assert_eq!(completed.chunks_balanced, Some(4));
        assert_eq!(completed.chunks_total, Some(128));
        assert_eq!(completed.percent_remaining, Some(0));
    }

    #[test]
    fn treats_initial_progress_pipe_as_running_before_status_file_exists() {
        let summary = concat!(
            "no stats available\n",
            "Time left:        0:00:00\n",
            "Total to scrub:   96748163072\n",
            "Bytes scrubbed:   0  (0.00%)\n",
        );
        let details = parse_scrub_details(summary, "");
        assert_eq!(scrub_status(summary, "", true, false, &details), "running");
    }

    #[test]
    fn parses_quota_free_filesystem_du_fields_independently() {
        let complete = parse_filesystem_du(
            "     Total   Exclusive  Set shared  Filename\n33762402304 0 21135024128 /snapshot\n",
        )
        .unwrap();
        assert_eq!(complete.referenced_bytes, Some(33_762_402_304));
        assert_eq!(complete.exclusive_bytes, Some(0));
        assert_eq!(complete.shared_bytes, Some(21_135_024_128));

        let partial = parse_filesystem_du("100 unavailable unavailable /snapshot\n").unwrap();
        assert_eq!(partial.referenced_bytes, Some(100));
        assert_eq!(partial.exclusive_bytes, None);
        assert_eq!(partial.shared_bytes, None);
    }

    #[test]
    fn cache_reads_active_measurements_and_prunes_deleted_snapshots() {
        let root = std::env::temp_dir().join(format!(
            "snapshots-manager-space-cache-{}-{}",
            std::process::id(),
            uuid::Uuid::new_v4()
        ));
        let active = uuid::Uuid::new_v4().to_string();
        let deleted = uuid::Uuid::new_v4().to_string();
        let space = SnapshotSpace {
            referenced_bytes: Some(100),
            exclusive_bytes: Some(10),
            shared_bytes: Some(90),
            measured_at_unix_seconds: Some(1),
        };
        write_cache(&root, "system", &active, &space).unwrap();
        write_cache(&root, "system", &deleted, &space).unwrap();

        let cached = get_cached_spaces(&root, "system", [active.clone()].into_iter());
        assert_eq!(cached.get(&active), Some(&space));
        assert!(!cache_path(&root, "system", &deleted).exists());

        fs::remove_dir_all(root).unwrap();
    }

    fn wait_for_scrub_idle(timeout: Duration) {
        let deadline = Instant::now() + timeout;
        while SCRUB_TASK_RUNNING.load(Ordering::Acquire) {
            assert!(
                Instant::now() < deadline,
                "Timed out waiting for scrub task to reach idle"
            );
            thread::sleep(Duration::from_millis(50));
        }
    }

    #[test]
    #[ignore = "Requires passwordless root + disposable loopback Btrfs mount via ANDUINOS_BTRFS_INTEGRITY_LOOPBACK_MOUNT"]
    fn real_btrfs_loopback_integrity_lifecycle() {
        let mount = PathBuf::from(
            std::env::var("ANDUINOS_BTRFS_INTEGRITY_LOOPBACK_MOUNT")
                .expect("ANDUINOS_BTRFS_INTEGRITY_LOOPBACK_MOUNT must be set"),
        );
        assert_ne!(mount, Path::new("/"), "Never run loopback tests against /");
        let state_dir = std::env::temp_dir().join(format!(
            "anduinos-integrity-loopback-{}-{}",
            std::process::id(),
            uuid::Uuid::new_v4()
        ));
        fs::create_dir_all(&state_dir).unwrap();
        let state_path = state_dir.join("integrity-state.json");
        let ac_flag = Arc::new(AtomicBool::new(true));
        let use_worker = std::env::var("ANDUINOS_BTRFS_INTEGRITY_USE_WORKER")
            .map(|v| v == "1")
            .unwrap_or(false);
        let env = ScrubEnvironment {
            mount_point: mount.clone(),
            sysfs_btrfs_root: PathBuf::from(DEFAULT_SYSFS_BTRFS_ROOT),
            state_path: state_path.clone(),
            use_systemd_worker: use_worker,
            ac_power_probe: Some(Arc::clone(&ac_flag)),
            battery_poll_interval: Duration::from_millis(50),
            emit_alerts: false,
        };
        let fsid = btrfs_fsid_for_mount(&mount).unwrap();
        let speed_file = PathBuf::from(DEFAULT_SYSFS_BTRFS_ROOT)
            .join(&fsid)
            .join("devinfo/1/scrub_speed_max");

        let policy = IntegrityPolicy {
            is_auto_scrub_enabled: true,
            scrub_interval_days: 30,
            scrub_speed_limit_mib_per_sec: 10, // slow enough to test overlap & battery interruption
            defer_on_battery: true,
        };

        // 1. First install initializes 30-day grace period.
        let t0 = Utc::now() - chrono::Duration::days(35);
        let init = run_scheduled_integrity_check_in(env.clone(), &policy, t0).unwrap();
        assert_eq!(init.action, "initialized_grace_period");
        assert!(!init.started);

        // 2. Day 35: due -> starts automatic scrub with speed limit & rejects manual overlap.
        let t1 = Utc::now();
        let started = run_scheduled_integrity_check_in(env.clone(), &policy, t1).unwrap();
        assert_eq!(started.action, "started");
        assert!(started.started);
        let overlap = start_scrub_in(env.clone());
        assert!(
            overlap.is_err(),
            "Manual scrub must be rejected while automatic scrub is active"
        );

        // 3. Flip to battery mid-scrub -> safely interrupts and restores speed limit.
        thread::sleep(Duration::from_millis(150));
        ac_flag.store(false, Ordering::Release);
        wait_for_scrub_idle(Duration::from_secs(30));
        assert_eq!(
            fs::read_to_string(&speed_file).unwrap().trim(),
            "0",
            "scrub_speed_max must be restored after battery interruption"
        );
        let store = IntegrityStateStore::load(&state_path).unwrap();
        let entry = store.filesystems.get(&fsid).unwrap();
        assert_eq!(entry.last_interrupted_reason.as_deref(), Some("on_battery"));
        assert!(entry.user_cancelled_started_at.is_none());
        assert!(entry.active_speed_limit_lease.is_none());

        // 4. Still on battery -> defers rather than resuming.
        let deferred = run_scheduled_integrity_check_in(env.clone(), &policy, Utc::now()).unwrap();
        assert_eq!(deferred.action, "deferred");
        assert_eq!(deferred.reason.as_deref(), Some("on_battery"));

        // 5. Back on AC with stricter admin limit (5 MiB/s) -> resumes without loosening admin limit.
        let admin_limit = 5 * MIB_BYTES;
        fs::write(&speed_file, format!("{admin_limit}\n")).unwrap();
        ac_flag.store(true, Ordering::Release);
        let resumed = run_scheduled_integrity_check_in(env.clone(), &policy, Utc::now()).unwrap();
        assert_eq!(resumed.action, "resumed");
        assert!(resumed.started);
        assert_eq!(
            fs::read_to_string(&speed_file)
                .unwrap()
                .trim()
                .parse::<u64>()
                .unwrap(),
            admin_limit,
            "Admin stricter scrub_speed_max must not be loosened"
        );
        wait_for_scrub_idle(Duration::from_secs(120));
        assert_eq!(
            fs::read_to_string(&speed_file)
                .unwrap()
                .trim()
                .parse::<u64>()
                .unwrap(),
            admin_limit,
            "Admin stricter scrub_speed_max must remain intact after completion"
        );
        fs::write(&speed_file, "0\n").unwrap();

        let store = IntegrityStateStore::load(&state_path).unwrap();
        let entry = store.filesystems.get(&fsid).unwrap();
        assert!(entry.last_completed_at.is_some());
        assert!(entry.active_speed_limit_lease.is_none());

        // 6. Next day -> not due (even if errors were recorded).
        let next_day = run_scheduled_integrity_check_in(
            env.clone(),
            &policy,
            Utc::now() + chrono::Duration::days(1),
        )
        .unwrap();
        assert_eq!(next_day.action, "skipped");
        assert_eq!(next_day.reason.as_deref(), Some("not_due"));

        let _ = fs::remove_dir_all(&state_dir);
    }

    #[test]
    #[ignore = "Requires passwordless root + disposable loopback Btrfs mount via ANDUINOS_BTRFS_INTEGRITY_LOOPBACK_MOUNT"]
    fn real_btrfs_loopback_auto_scrub_once() {
        let mount = PathBuf::from(
            std::env::var("ANDUINOS_BTRFS_INTEGRITY_LOOPBACK_MOUNT")
                .expect("ANDUINOS_BTRFS_INTEGRITY_LOOPBACK_MOUNT must be set"),
        );
        assert_ne!(mount, Path::new("/"), "Never run loopback tests against /");
        let state_path = PathBuf::from(
            std::env::var("ANDUINOS_BTRFS_INTEGRITY_STATE_FILE")
                .expect("ANDUINOS_BTRFS_INTEGRITY_STATE_FILE must be set"),
        );
        let use_worker = std::env::var("ANDUINOS_BTRFS_INTEGRITY_USE_WORKER")
            .map(|v| v == "1")
            .unwrap_or(true);
        let limit_mib = std::env::var("ANDUINOS_BTRFS_INTEGRITY_LIMIT_MIB")
            .ok()
            .and_then(|v| v.parse::<u32>().ok())
            .unwrap_or(100);
        let expect_mode =
            std::env::var("ANDUINOS_BTRFS_INTEGRITY_EXPECT").unwrap_or_else(|_| "clean".into());

        let env = ScrubEnvironment {
            mount_point: mount.clone(),
            sysfs_btrfs_root: PathBuf::from(DEFAULT_SYSFS_BTRFS_ROOT),
            state_path: state_path.clone(),
            use_systemd_worker: use_worker,
            ac_power_probe: Some(Arc::new(AtomicBool::new(true))),
            battery_poll_interval: Duration::from_millis(50),
            emit_alerts: false,
        };
        let fsid = btrfs_fsid_for_mount(&mount).unwrap();
        let policy = IntegrityPolicy {
            is_auto_scrub_enabled: true,
            scrub_interval_days: 30,
            scrub_speed_limit_mib_per_sec: limit_mib,
            defer_on_battery: true,
        };

        // Pre-seed grace period expired so this invocation triggers immediately.
        update_integrity_state(&state_path, &fsid, |entry| {
            entry.first_seen_at = Some(Utc::now() - chrono::Duration::days(35));
            entry.last_completed_at = None;
            entry.last_user_cancelled_at = None;
            entry.user_cancelled_started_at = None;
        })
        .unwrap();

        let outcome = run_scheduled_integrity_check_in(env.clone(), &policy, Utc::now()).unwrap();
        match expect_mode.as_str() {
            "defer-ro" => {
                assert_eq!(outcome.action, "deferred");
                assert_eq!(outcome.reason.as_deref(), Some("read_only_filesystem"));
                assert!(!outcome.started);
                // Manual scrub on RO mount must still succeed read-only without remounting rw.
                start_scrub_in(env.clone()).unwrap();
                wait_for_scrub_idle(Duration::from_secs(60));
                let mount_info = btrfs_mount_for_path(&mount).unwrap();
                assert!(mount_info.read_only, "RO mount must never be remounted rw");
                return;
            }
            _ => {
                assert!(outcome.started, "Expected scrub to start, got: {outcome:?}");
            }
        }

        wait_for_scrub_idle(Duration::from_secs(120));
        let store = IntegrityStateStore::load(&state_path).unwrap();
        let entry = store.filesystems.get(&fsid).expect("fsid state recorded");
        assert!(
            entry.last_completed_at.is_some(),
            "Completed scrub must always record last_completed_at: {entry:?}"
        );
        assert!(
            entry.active_speed_limit_lease.is_none(),
            "Speed limit lease must be cleared after completion"
        );

        match expect_mode.as_str() {
            "repaired" => {
                assert!(
                    entry.last_completed_corrected_errors > 0,
                    "Expected Metadata DUP corruption to be repaired, got: {entry:?}"
                );
                assert_eq!(
                    entry.last_completed_uncorrectable_errors, 0,
                    "Expected zero uncorrectable errors after DUP repair, got: {entry:?}"
                );
                assert!(
                    entry
                        .last_completed_status
                        .as_deref()
                        .is_some_and(|s| s.starts_with("finished-repaired:")),
                    "Unexpected status: {:?}",
                    entry.last_completed_status
                );
            }
            "uncorrectable" => {
                assert!(
                    entry.last_completed_uncorrectable_errors > 0,
                    "Expected SINGLE data corruption to be reported uncorrectable, got: {entry:?}"
                );
                assert!(
                    entry
                        .last_completed_status
                        .as_deref()
                        .is_some_and(|s| s.starts_with("finished-with-errors:")),
                    "Unexpected status: {:?}",
                    entry.last_completed_status
                );
                // Next day must NOT re-trigger daily loop despite uncorrectable errors.
                let next_day = run_scheduled_integrity_check_in(
                    env.clone(),
                    &policy,
                    Utc::now() + chrono::Duration::days(1),
                )
                .unwrap();
                assert_eq!(next_day.action, "skipped");
                assert_eq!(next_day.reason.as_deref(), Some("not_due"));
            }
            "clean" => {
                assert_eq!(
                    entry.last_completed_status.as_deref(),
                    Some("finished-clean")
                );
                assert_eq!(entry.last_completed_uncorrectable_errors, 0);
            }
            other => panic!("Unknown ANDUINOS_BTRFS_INTEGRITY_EXPECT={other}"),
        }
    }

    #[test]
    #[ignore = "Requires passwordless root + disposable loopback Btrfs mount via ANDUINOS_BTRFS_INTEGRITY_LOOPBACK_MOUNT"]
    fn real_btrfs_loopback_worker_sigkill_and_user_cancel() {
        let mount = PathBuf::from(
            std::env::var("ANDUINOS_BTRFS_INTEGRITY_LOOPBACK_MOUNT")
                .expect("ANDUINOS_BTRFS_INTEGRITY_LOOPBACK_MOUNT must be set"),
        );
        assert_ne!(mount, Path::new("/"), "Never run loopback tests against /");
        let state_dir = std::env::temp_dir().join(format!(
            "anduinos-integrity-kill-{}-{}",
            std::process::id(),
            uuid::Uuid::new_v4()
        ));
        fs::create_dir_all(&state_dir).unwrap();
        let state_path = state_dir.join("integrity-state.json");
        let env = ScrubEnvironment {
            mount_point: mount.clone(),
            sysfs_btrfs_root: PathBuf::from(DEFAULT_SYSFS_BTRFS_ROOT),
            state_path: state_path.clone(),
            use_systemd_worker: true,
            ac_power_probe: Some(Arc::new(AtomicBool::new(true))),
            battery_poll_interval: Duration::from_secs(5),
            emit_alerts: false,
        };
        let fsid = btrfs_fsid_for_mount(&mount).unwrap();
        let speed_file = PathBuf::from(DEFAULT_SYSFS_BTRFS_ROOT)
            .join(&fsid)
            .join("devinfo/1/scrub_speed_max");
        let policy = IntegrityPolicy {
            is_auto_scrub_enabled: true,
            scrub_interval_days: 30,
            scrub_speed_limit_mib_per_sec: 5,
            defer_on_battery: true,
        };

        // Case A: User cancel during active automatic scrub -> waits full cycle, restores speed limit.
        update_integrity_state(&state_path, &fsid, |entry| {
            entry.first_seen_at = Some(Utc::now() - chrono::Duration::days(35));
        })
        .unwrap();
        let started = run_scheduled_integrity_check_in(env.clone(), &policy, Utc::now()).unwrap();
        assert_eq!(started.action, "started");
        thread::sleep(Duration::from_millis(200));
        cancel_scrub_in(&env).unwrap();
        wait_for_scrub_idle(Duration::from_secs(30));
        assert_eq!(fs::read_to_string(&speed_file).unwrap().trim(), "0");
        let next_day = run_scheduled_integrity_check_in(
            env.clone(),
            &policy,
            Utc::now() + chrono::Duration::days(1),
        )
        .unwrap();
        assert_eq!(next_day.action, "skipped");
        assert_eq!(next_day.reason.as_deref(), Some("not_due"));

        // Case B: Abrupt worker SIGKILL via systemd-run transient unit -> speed limit restored!
        update_integrity_state(&state_path, &fsid, |entry| {
            entry.first_seen_at = Some(Utc::now() - chrono::Duration::days(35));
            entry.last_user_cancelled_at = None;
            entry.user_cancelled_started_at = None;
        })
        .unwrap();
        let started = run_scheduled_integrity_check_in(env.clone(), &policy, Utc::now()).unwrap();
        assert!(
            started.started,
            "Expected scrub to start or resume: {started:?}"
        );
        let generation = SCRUB_GENERATION.load(Ordering::Acquire);
        let unit = format!("anduinos-btrfs-scrub-{generation}.service");
        thread::sleep(Duration::from_millis(200));
        let _ = Command::new("/usr/bin/systemctl")
            .args(["kill", "--signal=SIGKILL", &unit])
            .status();
        wait_for_scrub_idle(Duration::from_secs(30));
        assert_eq!(
            fs::read_to_string(&speed_file).unwrap().trim(),
            "0",
            "scrub_speed_max must be restored after abrupt worker SIGKILL"
        );
        let store = IntegrityStateStore::load(&state_path).unwrap();
        assert!(
            store
                .filesystems
                .get(&fsid)
                .unwrap()
                .active_speed_limit_lease
                .is_none()
        );

        // Case C: Abrupt helper crash (persisted lease + stuck sysfs while idle) -> reconcile restores.
        let stuck_limit = 10 * MIB_BYTES;
        fs::write(&speed_file, format!("{stuck_limit}\n")).unwrap();
        update_integrity_state(&state_path, &fsid, |entry| {
            entry.active_speed_limit_lease = Some(integrity::SpeedLimitLease {
                fsid: fsid.clone(),
                applied_devices: vec![integrity::DeviceSpeedLimitEntry {
                    devid: 1,
                    original_bytes: 0,
                    applied_bytes: stuck_limit,
                }],
            });
        })
        .unwrap();
        assert!(reconcile_stale_scrub_speed_limits_in(&env).unwrap());
        assert_eq!(
            fs::read_to_string(&speed_file).unwrap().trim(),
            "0",
            "reconcile_stale_scrub_speed_limits_in must restore stuck sysfs after helper SIGKILL"
        );

        let _ = fs::remove_dir_all(&state_dir);
    }
    #[test]
    fn scrub_run_result_treats_aborted_and_interrupted_as_cancelled_not_failed() {
        for status_word in ["aborted", "interrupted", "canceled", "cancelled"] {
            let result = scrub_run_result(CommandResult {
                success: false,
                exit_code: Some(1),
                stdout: format!("Status: {status_word}\n"),
                stderr: String::new(),
            });
            assert_eq!(result.phase, TaskPhase::Cancelled);
            assert!(result.error.is_none());
        }
        let result = scrub_run_result(CommandResult {
            success: false,
            exit_code: Some(2),
            stdout: String::new(),
            stderr: "WARNING: scrub interrupted on /".into(),
        });
        assert_eq!(result.phase, TaskPhase::Cancelled);
        assert!(result.error.is_none());
    }

    #[test]
    fn update_integrity_state_preserves_corrupt_file_without_overwriting() {
        let dir = std::env::temp_dir().join(format!(
            "anduinos-btrfs-corrupt-state-{}-{}",
            std::process::id(),
            uuid::Uuid::new_v4()
        ));
        fs::create_dir_all(&dir).unwrap();
        let state_path = dir.join("integrity-state.json");
        let corrupt = "{corrupt-json-content";
        fs::write(&state_path, corrupt).unwrap();

        let err =
            update_integrity_state(&state_path, "fb243e52-7c79-4261-a9e6-657b745d10c6", |e| {
                e.consecutive_failures += 1;
            })
            .unwrap_err();
        assert!(
            err.to_string().contains("integrity state"),
            "unexpected error: {err:#}"
        );
        assert_eq!(
            fs::read_to_string(&state_path).unwrap(),
            corrupt,
            "corrupt state file must never be silently overwritten"
        );
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn stale_interrupted_checkpoint_does_not_mask_new_maintenance_failure() {
        let stale_state = NativeScrubState::Interrupted {
            started_at: Some("Tue Dec  1 03:00:00 2026".into()),
        };
        let stale_details = ScrubDetails {
            started_at: Some("Tue Dec  1 03:00:00 2026".into()),
            duration: Some("0:01:00".into()),
            bytes_scrubbed: Some(1024 * 1024),
            ..ScrubDetails::default()
        };

        // Unchanged pre-existing checkpoint -> worker failed before advancing scrub -> NOT a normal interruption.
        assert!(!native_checkpoint_shows_this_run_interrupted(
            &stale_state,
            &stale_details,
            &stale_state,
            &stale_details,
        ));

        // Unknown pre-run state cannot prove this run created the checkpoint.
        assert!(!native_checkpoint_shows_this_run_interrupted(
            &NativeScrubState::Unavailable,
            &ScrubDetails::default(),
            &stale_state,
            &stale_details,
        ));

        // Fresh run that became interrupted -> positive evidence this run was interrupted.
        assert!(native_checkpoint_shows_this_run_interrupted(
            &NativeScrubState::Finished,
            &ScrubDetails::default(),
            &stale_state,
            &stale_details,
        ));

        // Resumed run that actually scrubbed more bytes before interrupting -> normal interruption.
        let advanced_details = ScrubDetails {
            bytes_scrubbed: Some(2 * 1024 * 1024),
            ..stale_details.clone()
        };
        assert!(native_checkpoint_shows_this_run_interrupted(
            &stale_state,
            &stale_details,
            &stale_state,
            &advanced_details,
        ));

        // Resumed run with new started_at timestamp -> normal interruption.
        let newer_state = NativeScrubState::Interrupted {
            started_at: Some("Wed Dec  2 03:00:00 2026".into()),
        };
        assert!(native_checkpoint_shows_this_run_interrupted(
            &stale_state,
            &stale_details,
            &newer_state,
            &stale_details,
        ));
    }

    #[test]
    fn parse_scrub_details_recognizes_resumed_timestamp_and_suppresses_cancelled_resume() {
        let summary = concat!(
            "UUID:             fb243e52-7c79-4261-a9e6-657b745d10c6\n",
            "Scrub resumed:    Wed Dec  2 12:52:16 2026\n",
            "Status:           aborted\n",
            "Duration:         0:00:24\n",
            "Total to scrub:   2737773223936\n",
            "Rate:             124486942/s\n",
            "Error summary:    no errors found\n",
        );
        let raw = concat!(
            "UUID:             fb243e52-7c79-4261-a9e6-657b745d10c6\n",
            "Scrub resumed:    Wed Dec  2 12:52:16 2026\n",
            "Status:           aborted\n",
            "Duration:         0:00:24\n",
            "\tdata_extents_scrubbed: 2058\n",
            "\ttree_extents_scrubbed: 175438\n",
            "\tdata_bytes_scrubbed: 113225728\n",
            "\ttree_bytes_scrubbed: 2874376192\n",
            "\tread_errors: 0\n",
            "\tcsum_errors: 0\n",
            "\tverify_errors: 0\n",
            "\tno_csum: 0\n",
            "\tcsum_discards: 0\n",
            "\tsuper_errors: 0\n",
            "\tmalloc_errors: 0\n",
            "\tuncorrectable_errors: 0\n",
            "\tunverified_errors: 0\n",
            "\tcorrected_errors: 0\n",
            "\tlast_physical: 2293432320\n",
        );

        let details = parse_scrub_details(summary, raw);
        assert_eq!(
            details.started_at.as_deref(),
            Some("Wed Dec  2 12:52:16 2026")
        );
        let status = scrub_status(summary, "", true, scrub_counters_complete(raw), &details);
        assert_eq!(status, "cancelled");
        let native = native_scrub_state(&status, &details);
        assert_eq!(
            native,
            NativeScrubState::Interrupted {
                started_at: Some("Wed Dec  2 12:52:16 2026".into()),
            }
        );

        let now = Utc::now();
        let mut entry = integrity::FilesystemIntegrityState::default();
        entry.record_user_cancel(now, details.started_at.clone());
        let policy = IntegrityPolicy::default();

        assert_eq!(
            integrity::decide_automatic_action(now, &policy, &entry, &native, true, false),
            integrity::AutoScrubDecision::SkipNotDue
        );
        let summary_view = integrity::build_status_summary(
            Some("fb243e52-7c79-4261-a9e6-657b745d10c6"),
            &policy,
            Some(&entry),
            &native,
        );
        assert!(!summary_view.resume_pending);

        // Fallback to raw when summary lacks the timestamp line.
        let raw_only_details = parse_scrub_details("Status: aborted\n", raw);
        assert_eq!(
            raw_only_details.started_at.as_deref(),
            Some("Wed Dec  2 12:52:16 2026")
        );
    }
}
