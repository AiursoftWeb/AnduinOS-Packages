//! Unprivileged desktop-session listener for automatic recovery and integrity notifications.
//!
//! The privileged helper emits privacy-preserving events on the system bus and
//! persists the latest unresolved integrity alert for headless runs. This
//! process owns no recovery capability: it translates those events, deduplicates
//! integrity alerts per desktop user, and calls the session notification service.

use std::collections::{HashMap, VecDeque};
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use anyhow::{Context, Result};
use futures_util::StreamExt;
use gettextrs::{TextDomain, gettext};
use serde::{Deserialize, Serialize};
use snapshots_manager_common::{DBUS_INTERFACE_NAME, DBUS_OBJECT_PATH, DBUS_SERVICE_NAME};
use zbus::zvariant::{OwnedValue, Str};
use zbus::{Connection, MatchRule, MessageStream, Proxy};

const DOMAIN: &str = "anduinos-btrfs-snapshots-manager";
const NOTIFIER_BUS_NAME: &str = "org.anduinos.BtrfsSnapshotsManager.Notifier";
const NOTIFICATIONS_SERVICE: &str = "org.freedesktop.Notifications";
const NOTIFICATIONS_PATH: &str = "/org/freedesktop/Notifications";
const NOTIFICATIONS_INTERFACE: &str = "org.freedesktop.Notifications";
const APPLICATION_NAME: &str = "Disk Snapshots Manager";
const APPLICATION_ICON: &str = "org.anduinos.BtrfsSnapshotsManager";
const SEEN_EVENTS_SCHEMA_VERSION: u32 = 1;
const MAX_SEEN_EVENT_IDS: usize = 32;
const MAX_SEEN_FILE_BYTES: u64 = 16 * 1024;
const DBUS_DAEMON_SERVICE: &str = "org.freedesktop.DBus";
const DBUS_DAEMON_INTERFACE: &str = "org.freedesktop.DBus";
const CATCH_UP_BACKOFF_SECS: &[u64] = &[5, 15, 45, 120];

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum RecoveryScope {
    System,
    Personal,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
#[repr(u8)]
enum NotificationUrgency {
    Low = 0,
    Normal = 1,
    Critical = 2,
}

#[derive(Debug, Eq, PartialEq)]
struct RenderedNotification {
    title: String,
    body: String,
    urgency: NotificationUrgency,
}

impl RenderedNotification {
    fn new(title: String, body: String, urgency: NotificationUrgency) -> Self {
        Self {
            title,
            body,
            urgency,
        }
    }
}

impl RecoveryScope {
    fn parse(value: &str) -> Option<Self> {
        match value {
            "system" => Some(Self::System),
            "personal" => Some(Self::Personal),
            _ => None,
        }
    }
}

#[derive(Clone, Debug, Eq, PartialEq, Deserialize)]
struct IntegrityAlertEvent {
    event_id: String,
    kind: String,
    #[serde(default)]
    corrected_errors: u64,
    #[serde(default)]
    uncorrectable_errors: u64,
    #[serde(default)]
    consecutive_failures: u32,
    #[serde(default)]
    reason: Option<String>,
}

#[derive(Debug, Default, Deserialize)]
struct BtrfsStatusWire {
    #[serde(default)]
    integrity: IntegrityStatusWire,
}

#[derive(Debug, Default, Deserialize)]
struct IntegrityStatusWire {
    #[serde(default)]
    pending_alert: Option<IntegrityAlertEvent>,
    #[serde(default)]
    pending_alerts: Vec<IntegrityAlertEvent>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
struct SeenIntegrityEvents {
    schema_version: u32,
    #[serde(default)]
    seen_event_ids: VecDeque<String>,
}

impl Default for SeenIntegrityEvents {
    fn default() -> Self {
        Self {
            schema_version: SEEN_EVENTS_SCHEMA_VERSION,
            seen_event_ids: VecDeque::new(),
        }
    }
}

impl SeenIntegrityEvents {
    fn load(path: &Path) -> Self {
        let metadata = match fs::symlink_metadata(path) {
            Ok(metadata) => metadata,
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Self::default(),
            Err(error) => {
                log::warn!(
                    "Could not inspect seen integrity events at {}: {error}",
                    path.display()
                );
                return Self::default();
            }
        };
        if !metadata.file_type().is_file() || metadata.len() > MAX_SEEN_FILE_BYTES {
            log::warn!(
                "Ignoring unexpected seen integrity events file at {}",
                path.display()
            );
            return Self::default();
        }
        match fs::read(path)
            .ok()
            .and_then(|bytes| serde_json::from_slice::<Self>(&bytes).ok())
            .filter(|state| state.schema_version == SEEN_EVENTS_SCHEMA_VERSION)
        {
            Some(mut state) => {
                while state.seen_event_ids.len() > MAX_SEEN_EVENT_IDS {
                    state.seen_event_ids.pop_front();
                }
                state
            }
            None => {
                log::warn!(
                    "Resetting unreadable seen integrity events file at {}",
                    path.display()
                );
                Self::default()
            }
        }
    }

    fn contains(&self, event_id: &str) -> bool {
        self.seen_event_ids.iter().any(|seen| seen == event_id)
    }

    fn mark_seen(&mut self, event_id: &str) {
        if event_id.is_empty() || self.contains(event_id) {
            return;
        }
        while self.seen_event_ids.len() >= MAX_SEEN_EVENT_IDS {
            self.seen_event_ids.pop_front();
        }
        self.seen_event_ids.push_back(event_id.to_string());
    }

    fn save(&self, path: &Path) -> Result<()> {
        let parent = path
            .parent()
            .ok_or_else(|| anyhow::anyhow!("seen integrity events path has no parent"))?;
        if !parent.exists() {
            fs::DirBuilder::new()
                .recursive(true)
                .mode(0o700)
                .create(parent)?;
        }
        let parent_meta = fs::symlink_metadata(parent)?;
        if !parent_meta.file_type().is_dir() {
            anyhow::bail!("seen integrity events parent is not a directory");
        }
        if let Ok(meta) = fs::symlink_metadata(path)
            && !meta.file_type().is_file()
        {
            anyhow::bail!("seen integrity events target is not a regular file");
        }
        let temp = parent.join(format!(".seen-integrity-events.{}.tmp", std::process::id()));
        let _ = fs::remove_file(&temp);
        let mut file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .custom_flags(libc::O_CLOEXEC | libc::O_NOFOLLOW)
            .open(&temp)?;
        let result = (|| -> Result<()> {
            file.write_all(&serde_json::to_vec_pretty(self)?)?;
            file.sync_all()?;
            fs::set_permissions(&temp, fs::Permissions::from_mode(0o600))?;
            fs::rename(&temp, path)?;
            Ok(())
        })();
        if result.is_err() {
            let _ = fs::remove_file(&temp);
        }
        result
    }
}

fn default_seen_events_path() -> Option<PathBuf> {
    if let Some(state_home) = std::env::var_os("XDG_STATE_HOME").filter(|value| !value.is_empty()) {
        return Some(
            PathBuf::from(state_home)
                .join("anduinos-btrfs-snapshots-manager")
                .join("seen-integrity-events.json"),
        );
    }
    std::env::var_os("HOME")
        .filter(|value| !value.is_empty())
        .map(|home| {
            PathBuf::from(home)
                .join(".local")
                .join("state")
                .join("anduinos-btrfs-snapshots-manager")
                .join("seen-integrity-events.json")
        })
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<()> {
    env_logger::Builder::from_env(env_logger::Env::default().default_filter_or("info")).init();
    if let Err(error) = TextDomain::new(DOMAIN).codeset("UTF-8").init() {
        log::warn!("Could not initialize the {DOMAIN} translation domain: {error}");
    }

    // Owning a session name makes accidental duplicate autostart instances
    // fail closed instead of displaying every notification twice.
    let session = zbus::connection::Builder::session()?
        .name(NOTIFIER_BUS_NAME)?
        .build()
        .await
        .context("Could not connect the Disk Snapshots Manager notifier to the desktop session")?;
    let notifications = Proxy::new(
        &session,
        NOTIFICATIONS_SERVICE,
        NOTIFICATIONS_PATH,
        NOTIFICATIONS_INTERFACE,
    )
    .await
    .context("Could not create the desktop notification proxy")?;

    let system = zbus::Connection::system()
        .await
        .context("Could not connect the Disk Snapshots Manager notifier to the system bus")?;
    // Subscribe to helper signals and service-owner lifecycle events BEFORE
    // querying persisted alerts so no event can be missed in the startup window
    // and late-starting or restarted helper / notification services trigger
    // immediate catch-up without adding any extra daemon or thread.
    let helper_signal_rule = MatchRule::builder()
        .msg_type(zbus::message::Type::Signal)
        .sender(DBUS_SERVICE_NAME)?
        .interface(DBUS_INTERFACE_NAME)?
        .build();
    let mut messages = MessageStream::for_match_rule(helper_signal_rule, &system, Some(64)).await?;

    let helper_owner_rule = MatchRule::builder()
        .msg_type(zbus::message::Type::Signal)
        .sender(DBUS_DAEMON_SERVICE)?
        .interface(DBUS_DAEMON_INTERFACE)?
        .member("NameOwnerChanged")?
        .arg(0, DBUS_SERVICE_NAME)?
        .build();
    let mut helper_owner_changes =
        MessageStream::for_match_rule(helper_owner_rule, &system, Some(16)).await?;

    let notif_owner_rule = MatchRule::builder()
        .msg_type(zbus::message::Type::Signal)
        .sender(DBUS_DAEMON_SERVICE)?
        .interface(DBUS_DAEMON_INTERFACE)?
        .member("NameOwnerChanged")?
        .arg(0, NOTIFICATIONS_SERVICE)?
        .build();
    let mut notif_owner_changes =
        MessageStream::for_match_rule(notif_owner_rule, &session, Some(16)).await?;

    let mut last_cleanup_notification = None::<Instant>;
    let seen_path = default_seen_events_path();
    let mut seen_integrity_events = seen_path
        .as_deref()
        .map(SeenIntegrityEvents::load)
        .unwrap_or_default();

    let mut backoff_index: usize = 0;
    let mut retry_catch_up = match catch_up_pending_integrity_alerts(
        &system,
        &notifications,
        &mut seen_integrity_events,
        seen_path.as_deref(),
    )
    .await
    {
        Ok(()) => None,
        Err(error) => {
            let delay = next_catch_up_delay(&mut backoff_index);
            log::warn!(
                "Could not check pending integrity alerts on startup (retrying in {}s): {error:#}",
                delay.as_secs()
            );
            Some(Box::pin(tokio::time::sleep(delay)))
        }
    };

    log::info!("Disk Snapshots Manager desktop notification listener started");

    loop {
        let next_message = tokio::select! {
            _ = async {
                if let Some(delay) = retry_catch_up.as_mut() {
                    delay.await;
                }
            }, if retry_catch_up.is_some() => {
                retry_catch_up = None;
                match catch_up_pending_integrity_alerts(
                    &system,
                    &notifications,
                    &mut seen_integrity_events,
                    seen_path.as_deref(),
                )
                .await
                {
                    Ok(()) => {
                        backoff_index = 0;
                    }
                    Err(error) => {
                        if let Some(delay) = next_retry_delay_if_available(&mut backoff_index) {
                            log::warn!(
                                "Retry check for pending integrity alerts failed (retrying in {}s): {error:#}",
                                delay.as_secs()
                            );
                            retry_catch_up = Some(Box::pin(tokio::time::sleep(delay)));
                        } else {
                            log::warn!(
                                "Retry check for pending integrity alerts failed (will catch up when helper or notification service reconnects): {error:#}"
                            );
                        }
                    }
                }
                continue;
            }
            owner_msg = helper_owner_changes.next() => {
                if let Some(Ok(msg)) = owner_msg
                    && name_owner_became_active(&msg)
                {
                    backoff_index = 0;
                    retry_catch_up = None;
                    if let Err(error) = catch_up_pending_integrity_alerts(
                        &system,
                        &notifications,
                        &mut seen_integrity_events,
                        seen_path.as_deref(),
                    )
                    .await
                    {
                        let delay = next_catch_up_delay(&mut backoff_index);
                        log::warn!(
                            "Catch-up after helper start/restart failed (retrying in {}s): {error:#}",
                            delay.as_secs()
                        );
                        retry_catch_up = Some(Box::pin(tokio::time::sleep(delay)));
                    }
                }
                continue;
            }
            owner_msg = notif_owner_changes.next() => {
                if let Some(Ok(msg)) = owner_msg
                    && name_owner_became_active(&msg)
                {
                    backoff_index = 0;
                    retry_catch_up = None;
                    if let Err(error) = catch_up_pending_integrity_alerts(
                        &system,
                        &notifications,
                        &mut seen_integrity_events,
                        seen_path.as_deref(),
                    )
                    .await
                    {
                        let delay = next_catch_up_delay(&mut backoff_index);
                        log::warn!(
                            "Catch-up after desktop notification service start failed (retrying in {}s): {error:#}",
                            delay.as_secs()
                        );
                        retry_catch_up = Some(Box::pin(tokio::time::sleep(delay)));
                    }
                }
                continue;
            }
            message = messages.next() => message,
        };

        let Some(message) = next_message else {
            break;
        };
        let message = match message {
            Ok(message) => message,
            Err(error) => {
                log::warn!(
                    "Could not receive a Disk Snapshots Manager notification event: {error}"
                );
                continue;
            }
        };
        let header = message.header();
        let Some(member) = header.member().map(|value| value.as_str()) else {
            continue;
        };
        if member == "IntegrityCheckAlert" {
            let Ok((
                event_id,
                kind,
                corrected_errors,
                uncorrectable_errors,
                consecutive_failures,
                reason,
            )) = message
                .body()
                .deserialize::<(String, String, u64, u64, u32, String)>()
            else {
                log::warn!("Ignored a malformed integrity alert event");
                continue;
            };
            let event = IntegrityAlertEvent {
                event_id,
                kind,
                corrected_errors,
                uncorrectable_errors,
                consecutive_failures,
                reason: (!reason.is_empty()).then_some(reason),
            };
            if let Err(error) = deliver_integrity_alert(
                &notifications,
                &mut seen_integrity_events,
                seen_path.as_deref(),
                &event,
            )
            .await
            {
                if retry_catch_up.is_none() {
                    backoff_index = 0;
                    let delay = next_catch_up_delay(&mut backoff_index);
                    log::warn!(
                        "Could not display a Disk Snapshots Manager integrity notification (retrying via catch-up in {}s): {error:#}",
                        delay.as_secs()
                    );
                    retry_catch_up = Some(Box::pin(tokio::time::sleep(delay)));
                } else {
                    log::warn!(
                        "Could not display a Disk Snapshots Manager integrity notification: {error:#}"
                    );
                }
            }
            continue;
        }
        let rendered = match member {
            "AutomaticSnapshotStarting" => {
                let Ok((scope,)) = message.body().deserialize::<(String,)>() else {
                    continue;
                };
                RecoveryScope::parse(&scope).map(starting_notification)
            }
            "SnapshotCreationSucceeded" => {
                let Ok((scope, automatic)) = message.body().deserialize::<(String, bool)>() else {
                    log::warn!("Ignored a malformed snapshot creation event");
                    continue;
                };
                RecoveryScope::parse(&scope).map(|scope| creation_notification(scope, automatic))
            }
            "AutomaticSnapshotFailed" => {
                let Ok((scope,)) = message.body().deserialize::<(String,)>() else {
                    continue;
                };
                RecoveryScope::parse(&scope).map(failure_notification)
            }
            "AutomaticSnapshotPaused" => {
                let Ok((scope,)) = message.body().deserialize::<(String,)>() else {
                    continue;
                };
                RecoveryScope::parse(&scope).map(paused_notification)
            }
            "AutomaticCleanupSucceeded" => {
                let Ok((system_deleted, personal_deleted)) =
                    message.body().deserialize::<(u64, u64)>()
                else {
                    continue;
                };
                if !allow_cleanup_notification(&mut last_cleanup_notification, Instant::now()) {
                    None
                } else {
                    cleanup_notification(system_deleted, personal_deleted)
                }
            }
            _ => None,
        };
        let Some(notification) = rendered else {
            continue;
        };
        if let Err(error) = send_notification(&notifications, &notification).await {
            log::warn!("Could not display a Disk Snapshots Manager desktop notification: {error}");
        }
    }
    anyhow::bail!("The system D-Bus notification stream ended unexpectedly")
}

fn next_catch_up_delay(backoff_index: &mut usize) -> Duration {
    let idx = (*backoff_index).min(CATCH_UP_BACKOFF_SECS.len() - 1);
    *backoff_index = backoff_index.saturating_add(1);
    Duration::from_secs(CATCH_UP_BACKOFF_SECS[idx])
}

fn next_retry_delay_if_available(backoff_index: &mut usize) -> Option<Duration> {
    if *backoff_index >= CATCH_UP_BACKOFF_SECS.len() {
        return None;
    }
    Some(next_catch_up_delay(backoff_index))
}

fn name_owner_became_active(message: &zbus::Message) -> bool {
    message
        .body()
        .deserialize::<(String, String, String)>()
        .is_ok_and(|(_name, _old_owner, new_owner)| !new_owner.is_empty())
}

async fn catch_up_pending_integrity_alerts(
    system: &Connection,
    notifications: &Proxy<'_>,
    seen: &mut SeenIntegrityEvents,
    seen_path: Option<&Path>,
) -> Result<()> {
    let helper = Proxy::new(
        system,
        DBUS_SERVICE_NAME,
        DBUS_OBJECT_PATH,
        DBUS_INTERFACE_NAME,
    )
    .await
    .context("Could not create helper proxy for integrity alert catch-up")?;
    let call = helper.call::<_, _, String>("GetBtrfsFilesystemStatus", &());
    let json = tokio::time::timeout(Duration::from_secs(5), call)
        .await
        .context("Timed out querying pending integrity alerts")??;
    let events = parse_pending_integrity_alerts(&json)?;
    let mut first_error = None;
    for event in events {
        if let Err(error) = deliver_integrity_alert(notifications, seen, seen_path, &event).await
            && first_error.is_none()
        {
            first_error = Some(error);
        }
    }
    if let Some(error) = first_error {
        return Err(error);
    }
    Ok(())
}

fn parse_pending_integrity_alerts(status_json: &str) -> Result<Vec<IntegrityAlertEvent>> {
    let status: BtrfsStatusWire =
        serde_json::from_str(status_json).context("Could not parse Btrfs status JSON")?;
    let mut alerts = Vec::new();
    for alert in status.integrity.pending_alerts {
        if !alerts
            .iter()
            .any(|existing: &IntegrityAlertEvent| existing.event_id == alert.event_id)
        {
            alerts.push(alert);
        }
    }
    if let Some(alert) = status.integrity.pending_alert
        && !alerts
            .iter()
            .any(|existing: &IntegrityAlertEvent| existing.event_id == alert.event_id)
    {
        alerts.push(alert);
    }
    Ok(alerts)
}

async fn deliver_integrity_alert(
    notifications: &Proxy<'_>,
    seen: &mut SeenIntegrityEvents,
    seen_path: Option<&Path>,
    event: &IntegrityAlertEvent,
) -> Result<bool> {
    if event.event_id.is_empty() || seen.contains(&event.event_id) {
        return Ok(false);
    }
    let Some(notification) = integrity_notification(event) else {
        return Ok(false);
    };
    send_notification(notifications, &notification).await?;
    seen.mark_seen(&event.event_id);
    if let Some(path) = seen_path
        && let Err(error) = seen.save(path)
    {
        log::warn!(
            "Could not persist seen integrity event IDs to {}: {error:#}",
            path.display()
        );
    }
    Ok(true)
}

fn integrity_notification(event: &IntegrityAlertEvent) -> Option<RenderedNotification> {
    match event.kind.as_str() {
        "repaired" if event.corrected_errors > 0 => Some(RenderedNotification::new(
            tr("File System Errors Repaired"),
            trf(
                "An integrity check detected and repaired {0} damaged copy(ies). Keep backups current and check Disk Health.",
                &[&event.corrected_errors.to_string()],
            ),
            NotificationUrgency::Normal,
        )),
        "uncorrectable" if event.uncorrectable_errors > 0 => Some(RenderedNotification::new(
            tr("File System Integrity Errors Found"),
            trf(
                "An integrity check found {0} uncorrectable error(s) on the system drive. Back up important files and check your storage device.",
                &[&event.uncorrectable_errors.to_string()],
            ),
            NotificationUrgency::Critical,
        )),
        "maintenance_failed" => {
            let body = match event.reason.as_deref() {
                Some("speed_limit_unavailable") => tr(
                    "Automatic file system integrity checks could not apply the speed limit and were repeatedly deferred. Open Disk Health to review details.",
                ),
                Some("read_only_filesystem") => tr(
                    "Automatic file system integrity checks could not run because the root file system is mounted read-only. Open Disk Health to review details.",
                ),
                _ => tr(
                    "Automatic file system integrity checks have repeatedly failed to complete. Open Disk Health to review details.",
                ),
            };
            Some(RenderedNotification::new(
                tr("Automatic Integrity Check Needs Attention"),
                body,
                NotificationUrgency::Normal,
            ))
        }
        _ => None,
    }
}

fn starting_notification(scope: RecoveryScope) -> RenderedNotification {
    let body = match scope {
        RecoveryScope::System => tr("A scheduled system snapshot will start in 10 seconds."),
        RecoveryScope::Personal => tr("A scheduled Home snapshot will start in 10 seconds."),
    };
    RenderedNotification::new(
        tr("Automatic Snapshot Starting"),
        body,
        NotificationUrgency::Normal,
    )
}

fn failure_notification(scope: RecoveryScope) -> RenderedNotification {
    let body = match scope {
        RecoveryScope::System => tr(
            "The scheduled system snapshot could not be created. Check Disk Snapshots Manager for details.",
        ),
        RecoveryScope::Personal => tr(
            "The scheduled Home snapshot could not be created. Check Disk Snapshots Manager for details.",
        ),
    };
    RenderedNotification::new(
        tr("Automatic Snapshot Failed"),
        body,
        NotificationUrgency::Critical,
    )
}

fn paused_notification(scope: RecoveryScope) -> RenderedNotification {
    let body = match scope {
        RecoveryScope::System => tr(
            "Low disk space paused scheduled system snapshots. They will resume automatically when space is available.",
        ),
        RecoveryScope::Personal => tr(
            "Low disk space paused scheduled Home snapshots. They will resume automatically when space is available.",
        ),
    };
    RenderedNotification::new(
        tr("Automatic snapshots paused"),
        body,
        NotificationUrgency::Normal,
    )
}

fn creation_notification(scope: RecoveryScope, automatic: bool) -> RenderedNotification {
    let (title, body) = match (scope, automatic) {
        (RecoveryScope::System, true) => (
            tr("Automatic System Snapshot Created"),
            tr("The scheduled system snapshot was created successfully."),
        ),
        (RecoveryScope::Personal, true) => (
            tr("Home Snapshot Created"),
            tr("The scheduled Home snapshot was created successfully."),
        ),
        (RecoveryScope::System, false) => (
            tr("System Snapshot Created"),
            tr("The system snapshot was created successfully."),
        ),
        (RecoveryScope::Personal, false) => (
            tr("Home Snapshot Created"),
            tr("The Home snapshot was created successfully."),
        ),
    };
    RenderedNotification::new(title, body, NotificationUrgency::Normal)
}

fn cleanup_notification(
    system_deleted: u64,
    personal_deleted: u64,
) -> Option<RenderedNotification> {
    let body = match (system_deleted, personal_deleted) {
        (0, 0) => return None,
        (system, 0) => format!("{} {}", system, tr("old system snapshot(s) were removed.")),
        (0, personal) => format!("{} {}", personal, tr("old Home snapshot(s) were removed.")),
        (system, personal) => format!(
            "{} {} {} {}",
            system,
            tr("old system snapshot(s) and"),
            personal,
            tr("old Home snapshot(s) were removed.")
        ),
    };
    Some(RenderedNotification::new(
        tr("Automatic Cleanup Complete"),
        body,
        NotificationUrgency::Low,
    ))
}

fn allow_cleanup_notification(last: &mut Option<Instant>, now: Instant) -> bool {
    if last
        .is_some_and(|previous| now.saturating_duration_since(previous) < Duration::from_secs(60))
    {
        return false;
    }
    *last = Some(now);
    true
}

async fn send_notification(proxy: &Proxy<'_>, notification: &RenderedNotification) -> Result<()> {
    let actions = Vec::<String>::new();
    let mut hints = HashMap::<String, OwnedValue>::new();
    hints.insert(
        "desktop-entry".into(),
        Str::from("org.anduinos.BtrfsSnapshotsManager").into(),
    );
    hints.insert("urgency".into(), (notification.urgency as u8).into());
    let expire_timeout = if notification.urgency == NotificationUrgency::Critical {
        0i32
    } else {
        8_000i32
    };
    let payload = (
        APPLICATION_NAME,
        0u32,
        APPLICATION_ICON,
        notification.title.as_str(),
        notification.body.as_str(),
        actions,
        hints,
        expire_timeout,
    );
    let call = proxy.call::<_, _, u32>("Notify", &payload);
    tokio::time::timeout(Duration::from_secs(5), call)
        .await
        .context("Desktop notification service timed out")??;
    Ok(())
}

fn tr(message: &str) -> String {
    gettext(message)
}

fn trf(template: &str, values: &[&str]) -> String {
    let mut translated = tr(template);
    for (index, value) in values.iter().enumerate() {
        translated = translated.replace(&format!("{{{index}}}"), value);
    }
    translated
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn notification_scope_is_closed_and_typed() {
        assert_eq!(RecoveryScope::parse("system"), Some(RecoveryScope::System));
        assert_eq!(
            RecoveryScope::parse("personal"),
            Some(RecoveryScope::Personal)
        );
        assert_eq!(RecoveryScope::parse("other"), None);
    }

    #[test]
    fn cleanup_notifications_are_limited_to_one_per_minute() {
        let start = Instant::now();
        let mut last = None;
        assert!(allow_cleanup_notification(&mut last, start));
        assert!(!allow_cleanup_notification(
            &mut last,
            start + Duration::from_secs(59)
        ));
        assert!(allow_cleanup_notification(
            &mut last,
            start + Duration::from_secs(60)
        ));
    }

    #[test]
    fn urgency_matches_the_user_visible_event() {
        assert_eq!(
            starting_notification(RecoveryScope::System).urgency,
            NotificationUrgency::Normal
        );
        assert_eq!(
            creation_notification(RecoveryScope::Personal, true).urgency,
            NotificationUrgency::Normal
        );
        assert_eq!(
            failure_notification(RecoveryScope::System).urgency,
            NotificationUrgency::Critical
        );
        assert_eq!(
            paused_notification(RecoveryScope::Personal).urgency,
            NotificationUrgency::Normal
        );
        assert_eq!(
            cleanup_notification(1, 0)
                .expect("one deletion produces a notification")
                .urgency,
            NotificationUrgency::Low
        );
    }

    #[test]
    fn creation_notifications_describe_snapshots_without_save_metaphors() {
        let system = creation_notification(RecoveryScope::System, false);
        assert_eq!(system.title, "System Snapshot Created");
        assert_eq!(system.body, "The system snapshot was created successfully.");

        let personal = creation_notification(RecoveryScope::Personal, false);
        assert_eq!(personal.title, "Home Snapshot Created");
        assert_eq!(personal.body, "The Home snapshot was created successfully.");
    }

    #[test]
    fn low_space_notification_explains_that_creation_resumes_automatically() {
        let system = paused_notification(RecoveryScope::System);
        assert_eq!(system.title, "Automatic snapshots paused");
        assert!(system.body.contains("scheduled system snapshots"));
        assert!(system.body.contains("resume automatically"));

        let personal = paused_notification(RecoveryScope::Personal);
        assert!(personal.body.contains("scheduled Home snapshots"));
        assert!(personal.body.contains("resume automatically"));
    }

    #[test]
    fn integrity_notifications_match_urgency_and_fail_closed() {
        let repaired = integrity_notification(&IntegrityAlertEvent {
            event_id: "fsid:repaired:1".into(),
            kind: "repaired".into(),
            corrected_errors: 4,
            uncorrectable_errors: 0,
            consecutive_failures: 0,
            reason: None,
        })
        .expect("repaired alert renders");
        assert_eq!(repaired.urgency, NotificationUrgency::Normal);
        assert!(repaired.body.contains('4'));
        assert!(repaired.body.contains("backups"));

        let uncorrectable = integrity_notification(&IntegrityAlertEvent {
            event_id: "fsid:uncorrectable:1".into(),
            kind: "uncorrectable".into(),
            corrected_errors: 0,
            uncorrectable_errors: 2,
            consecutive_failures: 0,
            reason: None,
        })
        .expect("uncorrectable alert renders");
        assert_eq!(uncorrectable.urgency, NotificationUrgency::Critical);
        assert!(uncorrectable.body.contains('2'));
        assert!(uncorrectable.body.contains("Back up"));

        let maintenance = integrity_notification(&IntegrityAlertEvent {
            event_id: "fsid:maintenance_failed:1".into(),
            kind: "maintenance_failed".into(),
            corrected_errors: 0,
            uncorrectable_errors: 0,
            consecutive_failures: 3,
            reason: Some("speed_limit_unavailable".into()),
        })
        .expect("maintenance failure alert renders");
        assert_eq!(maintenance.urgency, NotificationUrgency::Normal);
        assert!(maintenance.body.contains("speed limit"));

        assert!(
            integrity_notification(&IntegrityAlertEvent {
                event_id: "fsid:unknown:1".into(),
                kind: "unknown".into(),
                corrected_errors: 1,
                uncorrectable_errors: 1,
                consecutive_failures: 0,
                reason: None,
            })
            .is_none()
        );
        assert!(
            integrity_notification(&IntegrityAlertEvent {
                event_id: "fsid:repaired:0".into(),
                kind: "repaired".into(),
                corrected_errors: 0,
                uncorrectable_errors: 0,
                consecutive_failures: 0,
                reason: None,
            })
            .is_none()
        );
    }

    #[test]
    fn seen_integrity_events_deduplicate_across_restarts_and_stay_bounded() {
        let dir = std::env::temp_dir().join(format!(
            "anduinos-notifier-seen-test-{}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&dir);
        let path = dir.join("seen-integrity-events.json");

        let mut seen = SeenIntegrityEvents::load(&path);
        assert!(!seen.contains("ev-1"));
        seen.mark_seen("ev-1");
        seen.mark_seen("ev-1");
        seen.save(&path).unwrap();

        let reloaded = SeenIntegrityEvents::load(&path);
        assert!(reloaded.contains("ev-1"));
        assert!(!reloaded.contains("ev-2"));
        assert_eq!(reloaded.seen_event_ids.len(), 1);

        let mut capped = reloaded;
        for index in 0..(MAX_SEEN_EVENT_IDS + 10) {
            capped.mark_seen(&format!("ev-batch-{index}"));
        }
        assert_eq!(capped.seen_event_ids.len(), MAX_SEEN_EVENT_IDS);
        assert!(!capped.contains("ev-1"));
        assert!(capped.contains(&format!("ev-batch-{}", MAX_SEEN_EVENT_IDS + 9)));

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn parses_pending_integrity_alerts_for_headless_session_catch_up() {
        let clean_json = r#"{"available":true,"integrity":{"enabled":true,"pending_alert":null}}"#;
        assert!(
            parse_pending_integrity_alerts(clean_json)
                .unwrap()
                .is_empty()
        );

        let alert_json = r#"{
            "available": true,
            "integrity": {
                "enabled": true,
                "pending_alert": {
                    "event_id": "fb243e52:uncorrectable:abc",
                    "kind": "uncorrectable",
                    "occurred_at": "2026-12-01T12:00:00Z",
                    "corrected_errors": 0,
                    "uncorrectable_errors": 1,
                    "consecutive_failures": 0,
                    "reason": null
                }
            }
        }"#;
        let parsed = parse_pending_integrity_alerts(alert_json).unwrap();
        assert_eq!(parsed.len(), 1);
        assert_eq!(parsed[0].event_id, "fb243e52:uncorrectable:abc");
        assert_eq!(parsed[0].kind, "uncorrectable");
        assert_eq!(parsed[0].uncorrectable_errors, 1);

        let multi_json = r#"{
            "available": true,
            "integrity": {
                "pending_alert": {
                    "event_id": "fb243e52:uncorrectable:abc",
                    "kind": "uncorrectable",
                    "occurred_at": "2026-12-01T12:00:00Z",
                    "corrected_errors": 0,
                    "uncorrectable_errors": 1,
                    "consecutive_failures": 0,
                    "reason": null
                },
                "pending_alerts": [
                    {
                        "event_id": "fb243e52:uncorrectable:abc",
                        "kind": "uncorrectable",
                        "occurred_at": "2026-12-01T12:00:00Z",
                        "corrected_errors": 0,
                        "uncorrectable_errors": 1,
                        "consecutive_failures": 0,
                        "reason": null
                    },
                    {
                        "event_id": "fb243e52:repaired:def",
                        "kind": "repaired",
                        "occurred_at": "2026-12-10T12:00:00Z",
                        "corrected_errors": 2,
                        "uncorrectable_errors": 0,
                        "consecutive_failures": 0,
                        "reason": null
                    }
                ]
            }
        }"#;
        let multi = parse_pending_integrity_alerts(multi_json).unwrap();
        assert_eq!(multi.len(), 2);
        assert_eq!(multi[0].event_id, "fb243e52:uncorrectable:abc");
        assert_eq!(multi[1].event_id, "fb243e52:repaired:def");

        let mut idx = 0;
        assert_eq!(
            next_retry_delay_if_available(&mut idx),
            Some(Duration::from_secs(5))
        );
        assert_eq!(
            next_retry_delay_if_available(&mut idx),
            Some(Duration::from_secs(15))
        );
        assert_eq!(
            next_retry_delay_if_available(&mut idx),
            Some(Duration::from_secs(45))
        );
        assert_eq!(
            next_retry_delay_if_available(&mut idx),
            Some(Duration::from_secs(120))
        );
        assert_eq!(next_retry_delay_if_available(&mut idx), None);
    }
}
