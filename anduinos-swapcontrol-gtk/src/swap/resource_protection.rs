use std::io::{BufRead, BufReader};
use std::path::Path;
use std::process::{Command, Stdio};

use serde::{Deserialize, Serialize};

use crate::config;
use crate::i18n::{i18n, i18n_fmt};

const SWAPCONTROL_HELPER: &str = "/usr/lib/anduinos-swapcontrol/helper";

pub const PRIORITY_VALUES: [u32; 3] = [100, 300, 500];
pub const CUSTOM_PRIORITY_INDEX: u32 = 3;
pub const MEMORY_MIN_MIB: u32 = 32;
pub const MEMORY_MAX_MIB: u32 = 4096;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ResourceValues {
    pub enabled: bool,
    pub memory: String,
    pub cpu_weight: u32,
    pub io_weight: u32,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct ResourceSources {
    #[serde(default)]
    pub system: String,
    #[serde(default)]
    pub applications: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ResourceStatus {
    pub values: ResourceValues,
    pub personal: ResourceValues,
    #[serde(default)]
    pub personal_errors: Vec<String>,
    #[serde(default)]
    pub sources: ResourceSources,
    pub overridden: bool,
    pub system_active: bool,
    pub user_active: bool,
    pub can_reset: bool,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize)]
pub struct ResourcePatch {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub enabled: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub memory_mib: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub priority: Option<u32>,
}

impl ResourcePatch {
    pub fn is_empty(&self) -> bool {
        self.enabled.is_none() && self.memory_mib.is_none() && self.priority.is_none()
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ApplyAction {
    Reset,
    Set(ResourcePatch),
    Reconcile,
}

impl ApplyAction {
    pub fn helper_args(&self) -> Result<Vec<String>, String> {
        match self {
            ApplyAction::Reset => Ok(vec!["reset".to_string()]),
            ApplyAction::Set(patch) => {
                let json = serde_json::to_string(patch)
                    .map_err(|e| format!("Failed to serialize resource settings: {e}"))?;
                Ok(vec!["set".to_string(), json])
            }
            ApplyAction::Reconcile => Ok(vec!["apply".to_string()]),
        }
    }
}

/// Check whether the optional `anduinos-uresourced` backend helper is installed.
pub fn is_available() -> bool {
    is_available_at(Path::new(config::URESOURCED_HELPER))
}

pub fn is_available_at(path: &Path) -> bool {
    path.is_file()
}

/// Pure check on `/etc/os-release` content: `anduinos-uresourced` is shipped on
/// AnduinOS 2.0+ (`resolute`, `stonking`, ...) and is not packaged for AnduinOS 1.x (`noble`).
pub fn supports_uresourced_for_os_release(content: &str) -> bool {
    let mut ubuntu_codename: Option<String> = None;
    let mut version_codename: Option<String> = None;
    for raw_line in content.lines() {
        let line = raw_line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        if let Some((key, val)) = line.split_once('=') {
            let unquoted = val.trim().trim_matches('"').trim_matches('\'').to_string();
            match key.trim() {
                "UBUNTU_CODENAME" => ubuntu_codename = Some(unquoted),
                "VERSION_CODENAME" => version_codename = Some(unquoted),
                _ => {}
            }
        }
    }
    let codename = ubuntu_codename.or(version_codename);
    !matches!(codename.as_deref(), Some("noble"))
}

/// Whether the Memory Protection tab should be shown in the sidebar.
/// Always shown on AnduinOS 2.0+ (offering one-click install if `anduinos-uresourced`
/// is missing), while staying hidden on AnduinOS 1.x (`noble`) where `anduinos-uresourced`
/// is not packaged unless the helper is already installed.
pub fn should_show_tab() -> bool {
    if is_available() {
        return true;
    }
    match std::fs::read_to_string("/etc/os-release") {
        Ok(content) => supports_uresourced_for_os_release(&content),
        Err(_) => true,
    }
}

/// Parse a systemd/uresourced memory specification (`250M`, `1G`, `10%`, `262144K`, raw bytes)
/// into MiB, matching `/usr/lib/anduinos-uresourced/helper`.
pub fn parse_memory_to_mib(raw: &str, total_ram_bytes: u64) -> Option<f64> {
    if raw.is_empty() {
        return None;
    }
    let last = raw.as_bytes()[raw.len() - 1];
    let (digits, suffix) = if last.is_ascii_digit() {
        (raw, "")
    } else {
        (&raw[..raw.len() - 1], &raw[raw.len() - 1..])
    };
    if digits.is_empty() || !digits.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    let amount: f64 = digits.parse().ok()?;
    let mib = match suffix {
        "%" => amount * (total_ram_bytes as f64 / 1024.0 / 1024.0) / 100.0,
        "" => amount / 1_048_576.0,
        "K" => amount / 1024.0,
        "M" => amount,
        "G" => amount * 1024.0,
        "T" => amount * 1_048_576.0,
        _ => return None,
    };
    Some(mib)
}

/// Whether the parsed MiB value falls outside the SpinButton's supported 32–4096 MiB range.
pub fn is_custom_memory_mib(mib: f64) -> bool {
    !(MEMORY_MIN_MIB as f64..=MEMORY_MAX_MIB as f64).contains(&mib)
}

/// Clamp a MiB value into the SpinButton's supported 32–4096 MiB range.
pub fn clamp_memory_mib(mib: f64) -> u32 {
    mib.round()
        .clamp(MEMORY_MIN_MIB as f64, MEMORY_MAX_MIB as f64) as u32
}

/// Map `(cpu_weight, io_weight)` to the priority ComboRow index (0..=2 presets, 3 = custom).
pub fn priority_index(cpu_weight: u32, io_weight: u32) -> u32 {
    if cpu_weight == io_weight {
        if let Some(idx) = PRIORITY_VALUES.iter().position(|&v| v == cpu_weight) {
            return idx as u32;
        }
    }
    CUSTOM_PRIORITY_INDEX
}

/// True when running system/user `uresourced` service states disagree with the saved `enabled` flag.
pub fn services_unhealthy(status: &ResourceStatus) -> bool {
    if status.values.enabled {
        !(status.system_active && status.user_active)
    } else {
        status.system_active || status.user_active
    }
}

/// Compute the minimal patch containing only fields modified from the saved configuration.
/// Custom administrator values outside GUI bounds/presets stay untouched unless explicitly edited.
pub fn compute_patch(
    saved: &ResourceValues,
    saved_memory: Option<u32>,
    current_enabled: bool,
    current_memory: u32,
    selected_priority: u32,
) -> ResourcePatch {
    let mut patch = ResourcePatch::default();
    if current_enabled != saved.enabled {
        patch.enabled = Some(current_enabled);
    }
    if Some(current_memory) != saved_memory {
        patch.memory_mib = Some(current_memory);
    }
    if let Some(&weight) = PRIORITY_VALUES.get(selected_priority as usize) {
        if (weight, weight) != (saved.cpu_weight, saved.io_weight) {
            patch.priority = Some(weight);
        }
    }
    patch
}

/// Determine the helper action to run when the user clicks Apply.
pub fn decide_apply_action(
    status: &ResourceStatus,
    reset_pending: bool,
    patch: ResourcePatch,
) -> Option<ApplyAction> {
    if reset_pending {
        Some(ApplyAction::Reset)
    } else if !patch.is_empty() {
        Some(ApplyAction::Set(patch))
    } else if services_unhealthy(status) {
        Some(ApplyAction::Reconcile)
    } else {
        None
    }
}

/// Format a structured JSON diagnostic block matching the backend's status schema.
pub fn format_diagnostics(status: &ResourceStatus) -> String {
    let summary = serde_json::json!({
        "effective": status.values,
        "personal": status.personal,
        "sources": status.sources,
        "personal_override": status.overridden,
        "personal_errors": status.personal_errors,
    });
    serde_json::to_string_pretty(&summary).unwrap_or_default()
}

/// Read the current effective and personal resource protection status without authentication.
pub fn read_status() -> Result<ResourceStatus, String> {
    read_status_with(Path::new(config::URESOURCED_HELPER))
}

pub fn read_status_with(helper_path: &Path) -> Result<ResourceStatus, String> {
    let output = Command::new(helper_path)
        .arg("status")
        .output()
        .map_err(|e| e.to_string())?;

    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr).trim().to_string();
        let stdout = String::from_utf8_lossy(&output.stdout).trim().to_string();
        let detail = if !stderr.is_empty() { stderr } else { stdout };
        return Err(if detail.is_empty() {
            format!("Helper exited with status {}", output.status)
        } else {
            detail
        });
    }

    let stdout = String::from_utf8_lossy(&output.stdout);
    serde_json::from_str::<ResourceStatus>(&stdout)
        .map_err(|e| format!("Invalid status output from helper: {e}"))
}

/// Execute a privileged mutation via `/usr/bin/pkexec /usr/lib/anduinos-uresourced/helper ...`.
pub fn apply_action(action: &ApplyAction) -> Result<String, String> {
    let args = action.helper_args()?;
    let output = Command::new("/usr/bin/pkexec")
        .arg(config::URESOURCED_HELPER)
        .args(&args)
        .output()
        .map_err(|e| i18n_fmt(&i18n("Failed to execute pkexec: {0}"), &[&e.to_string()]))?;

    let stdout = String::from_utf8_lossy(&output.stdout).trim().to_string();
    let stderr = String::from_utf8_lossy(&output.stderr).trim().to_string();

    if output.status.success() {
        let combined = match (stdout.is_empty(), stderr.is_empty()) {
            (false, false) => format!("{stdout}\n{stderr}"),
            (false, true) => stdout,
            (true, false) => stderr,
            (true, true) => String::new(),
        };
        Ok(combined)
    } else if output.status.code() == Some(126) {
        Err(i18n("Authentication cancelled"))
    } else {
        let detail = match (stderr.is_empty(), stdout.is_empty()) {
            (false, false) => format!("{stdout}\n{stderr}"),
            (false, true) => stderr,
            (true, false) => stdout,
            (true, true) => format!("Helper exited with status {}", output.status),
        };
        Err(detail)
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum InstallOutcome {
    Succeeded,
    Cancelled,
    Failed(String),
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum InstallEvent {
    Output(String),
    Finished(InstallOutcome),
}

/// Stream installation of `anduinos-uresourced` via the single swapcontrol polkit helper.
pub fn start_install_memory_protection() -> async_channel::Receiver<InstallEvent> {
    start_streaming_command(
        "/usr/bin/pkexec",
        &[SWAPCONTROL_HELPER, "install-memory-protection"],
        is_available,
    )
}

pub fn start_streaming_command(
    program: &str,
    args: &[&str],
    verify: fn() -> bool,
) -> async_channel::Receiver<InstallEvent> {
    let (tx, rx) = async_channel::unbounded();
    let program = program.to_string();
    let args: Vec<String> = args.iter().map(|s| (*s).to_string()).collect();

    std::thread::spawn(move || {
        let mut child = match Command::new(&program)
            .args(&args)
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
        {
            Ok(child) => child,
            Err(err) => {
                let msg = i18n_fmt(&i18n("Failed to execute pkexec: {0}"), &[&err.to_string()]);
                let _ = tx.send_blocking(InstallEvent::Finished(InstallOutcome::Failed(msg)));
                return;
            }
        };

        let stdout = child.stdout.take();
        let stderr = child.stderr.take();

        let tx_out = tx.clone();
        let out_handle = std::thread::spawn(move || {
            if let Some(pipe) = stdout {
                forward_pipe(pipe, &tx_out);
            }
        });

        let tx_err = tx.clone();
        let err_handle = std::thread::spawn(move || {
            if let Some(pipe) = stderr {
                forward_pipe(pipe, &tx_err);
            }
        });

        let status = child.wait();
        let _ = out_handle.join();
        let _ = err_handle.join();

        let outcome = match status {
            Ok(exit) if exit.success() => {
                if verify() {
                    InstallOutcome::Succeeded
                } else {
                    InstallOutcome::Failed(i18n(
                        "The recommended component could not be installed.",
                    ))
                }
            }
            Ok(exit) if exit.code() == Some(126) => InstallOutcome::Cancelled,
            Ok(exit) => InstallOutcome::Failed(i18n_fmt(
                &i18n("Installer exited with status {0}"),
                &[&exit.to_string()],
            )),
            Err(err) => InstallOutcome::Failed(i18n_fmt(
                &i18n("Failed to wait on pkexec: {0}"),
                &[&err.to_string()],
            )),
        };

        let _ = tx.send_blocking(InstallEvent::Finished(outcome));
    });

    rx
}

fn forward_pipe<R: std::io::Read>(pipe: R, tx: &async_channel::Sender<InstallEvent>) {
    let mut reader = BufReader::new(pipe);
    let mut buf = Vec::new();
    loop {
        buf.clear();
        match reader.read_until(b'\n', &mut buf) {
            Ok(0) => break,
            Ok(_) => {
                let text = String::from_utf8_lossy(&buf).into_owned();
                if tx.send_blocking(InstallEvent::Output(text)).is_err() {
                    break;
                }
            }
            Err(_) => break,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample_status() -> ResourceStatus {
        ResourceStatus {
            values: ResourceValues {
                enabled: true,
                memory: "250M".to_string(),
                cpu_weight: 300,
                io_weight: 300,
            },
            personal: ResourceValues {
                enabled: true,
                memory: "250M".to_string(),
                cpu_weight: 300,
                io_weight: 300,
            },
            personal_errors: vec![],
            sources: ResourceSources {
                system: "/etc/uresourced.conf".to_string(),
                applications: "/etc/uresourced.conf".to_string(),
            },
            overridden: false,
            system_active: true,
            user_active: true,
            can_reset: false,
        }
    }

    #[test]
    fn parses_all_systemd_memory_suffixes() {
        let ram_16g = 16 * 1024 * 1024 * 1024u64;
        assert_eq!(parse_memory_to_mib("250M", ram_16g), Some(250.0));
        assert_eq!(parse_memory_to_mib("1G", ram_16g), Some(1024.0));
        assert_eq!(parse_memory_to_mib("262144K", ram_16g), Some(256.0));
        assert_eq!(parse_memory_to_mib("262144000", ram_16g), Some(250.0));
        assert_eq!(parse_memory_to_mib("10%", ram_16g), Some(1638.4));
        assert_eq!(parse_memory_to_mib("1T", ram_16g), Some(1_048_576.0));
        assert_eq!(parse_memory_to_mib("invalid", ram_16g), None);
        assert_eq!(parse_memory_to_mib("", ram_16g), None);
    }

    #[test]
    fn detects_and_clamps_custom_memory_bounds() {
        assert!(!is_custom_memory_mib(32.0));
        assert!(!is_custom_memory_mib(250.0));
        assert!(!is_custom_memory_mib(4096.0));
        assert!(is_custom_memory_mib(1.0));
        assert!(is_custom_memory_mib(8192.0));
        assert_eq!(clamp_memory_mib(1.0), 32);
        assert_eq!(clamp_memory_mib(8192.0), 4096);
        assert_eq!(clamp_memory_mib(384.0), 384);
    }

    #[test]
    fn maps_priority_presets_and_custom_weights() {
        assert_eq!(priority_index(100, 100), 0);
        assert_eq!(priority_index(300, 300), 1);
        assert_eq!(priority_index(500, 500), 2);
        assert_eq!(priority_index(711, 912), CUSTOM_PRIORITY_INDEX);
        assert_eq!(priority_index(300, 100), CUSTOM_PRIORITY_INDEX);
    }

    #[test]
    fn switch_does_not_rewrite_custom_memory_or_priority() {
        let saved = ResourceValues {
            enabled: true,
            memory: "8192M".to_string(),
            cpu_weight: 711,
            io_weight: 912,
        };
        let patch = compute_patch(&saved, Some(4096), false, 4096, CUSTOM_PRIORITY_INDEX);
        assert_eq!(
            patch,
            ResourcePatch {
                enabled: Some(false),
                memory_mib: None,
                priority: None,
            }
        );
        let args = ApplyAction::Set(patch).helper_args().unwrap();
        assert_eq!(args, vec!["set", r#"{"enabled":false}"#]);
    }

    #[test]
    fn editing_custom_memory_sends_clamped_value() {
        let saved = ResourceValues {
            enabled: true,
            memory: "8192M".to_string(),
            cpu_weight: 300,
            io_weight: 300,
        };
        // Clicking the custom memory button clears saved_memory to None
        let patch = compute_patch(&saved, None, true, 4096, 1);
        assert_eq!(
            patch,
            ResourcePatch {
                enabled: None,
                memory_mib: Some(4096),
                priority: None,
            }
        );
    }

    #[test]
    fn combined_tunings_reach_single_set_payload() {
        let saved = sample_status().values;
        let patch = compute_patch(&saved, Some(250), true, 384, 2);
        assert_eq!(
            patch,
            ResourcePatch {
                enabled: None,
                memory_mib: Some(384),
                priority: Some(500),
            }
        );
        let args = ApplyAction::Set(patch).helper_args().unwrap();
        assert_eq!(args[0], "set");
        let parsed: serde_json::Value = serde_json::from_str(&args[1]).unwrap();
        assert_eq!(parsed, serde_json::json!({"memory_mib": 384, "priority": 500}));
    }

    #[test]
    fn reset_and_unhealthy_service_reconciliation_actions() {
        let mut status = sample_status();
        assert_eq!(
            decide_apply_action(&status, false, ResourcePatch::default()),
            None
        );
        assert_eq!(
            decide_apply_action(&status, true, ResourcePatch::default()),
            Some(ApplyAction::Reset)
        );
        // Saved disabled while services still run -> unhealthy -> Reconcile
        status.values.enabled = false;
        assert!(services_unhealthy(&status));
        assert_eq!(
            decide_apply_action(&status, false, ResourcePatch::default()),
            Some(ApplyAction::Reconcile)
        );
        assert_eq!(
            ApplyAction::Reconcile.helper_args().unwrap(),
            vec!["apply"]
        );
        assert_eq!(ApplyAction::Reset.helper_args().unwrap(), vec!["reset"]);
    }

    #[test]
    fn availability_check_reflects_file_presence() {
        let missing = Path::new("/nonexistent/anduinos-uresourced/helper-test-missing");
        assert!(!is_available_at(missing));
        assert!(is_available_at(Path::new("/bin/sh")));
    }

    #[test]
    fn deserializes_helper_status_json_with_personal_errors() {
        let raw = r#"{
            "values": {"enabled": true, "memory": "250M", "cpu_weight": 300, "io_weight": 300},
            "personal": {"enabled": true, "memory": "250M", "cpu_weight": 100, "io_weight": 300},
            "personal_errors": ["Invalid ActiveCPUWeight"],
            "sources": {"system": "/etc/uresourced.conf", "applications": "/home/u/.config/uresourced.conf"},
            "overridden": true,
            "system_active": true,
            "user_active": false,
            "can_reset": true
        }"#;
        let status: ResourceStatus = serde_json::from_str(raw).unwrap();
        assert_eq!(status.personal_errors, vec!["Invalid ActiveCPUWeight"]);
        assert!(status.overridden);
        assert!(services_unhealthy(&status));
        let diag = format_diagnostics(&status);
        assert!(diag.contains("Invalid ActiveCPUWeight"));
        assert!(diag.contains("\"personal_override\": true"));
    }

    fn collect_events(rx: async_channel::Receiver<InstallEvent>) -> (String, InstallOutcome) {
        let mut output = String::new();
        let mut outcome = None;
        while let Ok(ev) = rx.recv_blocking() {
            match ev {
                InstallEvent::Output(chunk) => output.push_str(&chunk),
                InstallEvent::Finished(res) => {
                    outcome = Some(res);
                    break;
                }
            }
        }
        (output, outcome.expect("expected Finished event"))
    }

    #[test]
    fn streaming_command_forwards_stdout_and_stderr_and_succeeds() {
        let rx = start_streaming_command(
            "/bin/sh",
            &["-c", "printf 'out line\\n'; printf 'err line\\n' >&2"],
            || true,
        );
        let (out, outcome) = collect_events(rx);
        assert!(out.contains("out line"));
        assert!(out.contains("err line"));
        assert_eq!(outcome, InstallOutcome::Succeeded);
    }

    #[test]
    fn streaming_command_maps_polkit_126_to_cancelled() {
        let rx = start_streaming_command("/bin/sh", &["-c", "exit 126"], || true);
        let (_out, outcome) = collect_events(rx);
        assert_eq!(outcome, InstallOutcome::Cancelled);
    }

    #[test]
    fn streaming_command_fails_when_post_verify_missing() {
        let rx = start_streaming_command("/bin/sh", &["-c", "echo done"], || false);
        let (out, outcome) = collect_events(rx);
        assert!(out.contains("done"));
        assert!(matches!(outcome, InstallOutcome::Failed(_)));
    }

    #[test]
    fn streaming_command_fails_on_nonzero_exit() {
        let rx = start_streaming_command("/bin/sh", &["-c", "echo boom >&2; exit 100"], || true);
        let (out, outcome) = collect_events(rx);
        assert!(out.contains("boom"));
        assert!(matches!(outcome, InstallOutcome::Failed(_)));
    }

    #[test]
    fn os_release_support_hides_missing_tab_only_on_noble() {
        assert!(!supports_uresourced_for_os_release(
            "NAME=\"AnduinOS\"\nVERSION_CODENAME=noble\nUBUNTU_CODENAME=noble\n"
        ));
        assert!(!supports_uresourced_for_os_release(
            "UBUNTU_CODENAME=\"noble\"\n"
        ));
        assert!(supports_uresourced_for_os_release(
            "NAME=\"AnduinOS\"\nVERSION_CODENAME=resolute\nUBUNTU_CODENAME=resolute\n"
        ));
        assert!(supports_uresourced_for_os_release(
            "VERSION_CODENAME=stonking\nUBUNTU_CODENAME=stonking\n"
        ));
        assert!(supports_uresourced_for_os_release(""));
    }
}
