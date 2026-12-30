//! UFW statistics: kernel log parsing, listening ports, rule counters.

use std::io::ErrorKind;
use std::process::Command;

use crate::i18n::i18n;

use super::types::UfwError;

/// A single blocked/allowed event from the kernel log.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BlockedEvent {
    pub timestamp: String,
    pub src_ip: String,
    pub dst_ip: String,
    pub dst_port: String,
    pub protocol: String,
    pub action: String, // BLOCK, ALLOW
}

/// Summary of recent blocked firewall events for overview KPI reporting.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BlockedEventsSummary {
    Count(usize),
    PermissionDenied,
    Unavailable,
}

/// Structured failure when reading firewall logs so the UI never silently shows 0.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum FirewallLogError {
    PermissionDenied(String),
    Unavailable(String),
}

impl FirewallLogError {
    pub fn to_summary(&self) -> BlockedEventsSummary {
        match self {
            FirewallLogError::PermissionDenied(_) => BlockedEventsSummary::PermissionDenied,
            FirewallLogError::Unavailable(_) => BlockedEventsSummary::Unavailable,
        }
    }
}

/// A listening port with associated process.
#[derive(Debug, Clone)]
pub struct ListeningPort {
    pub protocol: String,
    pub local_address: String,
    pub port: u16,
    pub process: String,
}

/// Build the journalctl argument list that filters directly for UFW BLOCK/ALLOW kernel entries.
pub fn build_journalctl_args(limit: usize) -> Vec<String> {
    vec![
        "--no-pager".to_string(),
        "-k".to_string(),
        "-g".to_string(),
        r"\[UFW (BLOCK|ALLOW)\]".to_string(),
        "-n".to_string(),
        limit.to_string(),
        "-o".to_string(),
        "short-iso".to_string(),
    ]
}

fn stderr_indicates_permission_denied(stderr: &str) -> bool {
    let lower = stderr.to_ascii_lowercase();
    lower.contains("insufficient permissions")
        || lower.contains("permission denied")
        || lower.contains("not seeing messages from other users")
}

/// Parse UFW events from raw text (e.g., `/var/log/ufw.log`), filtering UFW lines before taking `limit`.
pub fn parse_ufw_log_tail(content: &str, limit: usize) -> Vec<BlockedEvent> {
    let mut events: Vec<BlockedEvent> = content
        .lines()
        .rev()
        .filter_map(parse_kernel_log_line)
        .take(limit)
        .collect();
    events.reverse();
    events
}

fn is_journal_no_match(exit_code: Option<i32>, stdout: &str, stderr: &str) -> bool {
    if exit_code != Some(1) || !stderr.trim().is_empty() {
        return false;
    }
    stdout
        .lines()
        .map(str::trim)
        .filter(|line| !line.is_empty())
        .all(|line| line.starts_with("-- "))
}

fn evaluate_log_sources(
    journal_result: Result<(Option<i32>, String, String), String>,
    ufw_log_result: Result<String, (ErrorKind, String)>,
    limit: usize,
) -> Result<Vec<BlockedEvent>, FirewallLogError> {
    let mut journal_permission_denied = false;
    let mut journal_error: Option<String> = None;
    let mut journal_readable = false;

    match journal_result {
        Ok((exit_code, stdout, stderr)) => {
            if stderr_indicates_permission_denied(&stderr) {
                journal_permission_denied = true;
            } else if exit_code == Some(0) {
                let events: Vec<BlockedEvent> = stdout
                    .lines()
                    .filter_map(parse_kernel_log_line)
                    .collect();
                if !events.is_empty() {
                    return Ok(events);
                }
                journal_readable = true;
            } else if is_journal_no_match(exit_code, &stdout, &stderr) {
                // systemd `journalctl -g` exits 1 (like grep) when the journal is readable
                // but 0 entries match the pattern, printing only `-- No entries --` and no stderr.
                journal_readable = true;
            } else {
                let detail = stderr.trim();
                journal_error = Some(if detail.is_empty() {
                    i18n("Failed to read system journal")
                } else {
                    detail.to_string()
                });
            }
        }
        Err(err) => {
            journal_error = Some(err);
        }
    }

    // Try /var/log/ufw.log as fallback (or secondary source when journal had no entries)
    match ufw_log_result {
        Ok(content) => Ok(parse_ufw_log_tail(&content, limit)),
        Err((kind, err_msg)) => {
            if journal_readable {
                // Journal was readable with no permission warnings; simply no UFW events yet.
                return Ok(Vec::new());
            }
            if journal_permission_denied || kind == ErrorKind::PermissionDenied {
                Err(FirewallLogError::PermissionDenied(i18n(
                    "No permission to read system firewall logs",
                )))
            } else {
                Err(FirewallLogError::Unavailable(
                    journal_error.unwrap_or(err_msg),
                ))
            }
        }
    }
}

/// Read recent firewall events (BLOCK and ALLOW) from the kernel journal or `/var/log/ufw.log`.
pub fn read_blocked_events(limit: usize) -> Result<Vec<BlockedEvent>, FirewallLogError> {
    let args = build_journalctl_args(limit);
    let journal_result = Command::new("journalctl")
        .env("LC_ALL", "C")
        .env("LANGUAGE", "C")
        .args(&args)
        .output()
        .map(|output| {
            (
                output.status.code(),
                String::from_utf8_lossy(&output.stdout).into_owned(),
                String::from_utf8_lossy(&output.stderr).into_owned(),
            )
        })
        .map_err(|e| format!("{}: {e}", i18n("Failed to run journalctl")));

    // Only read /var/log/ufw.log if journalctl did not already return UFW entries.
    let need_file_fallback = match &journal_result {
        Ok((Some(0), stdout, stderr)) => {
            stderr_indicates_permission_denied(stderr)
                || !stdout.lines().any(|l| parse_kernel_log_line(l).is_some())
        }
        _ => true,
    };

    let ufw_log_result = if need_file_fallback {
        std::fs::read_to_string("/var/log/ufw.log").map_err(|e| (e.kind(), e.to_string()))
    } else {
        Err((ErrorKind::NotFound, String::new()))
    };

    evaluate_log_sources(journal_result, ufw_log_result, limit)
}

/// Parse a kernel log line containing [UFW BLOCK] or [UFW ALLOW].
fn parse_kernel_log_line(line: &str) -> Option<BlockedEvent> {
    if !line.contains("[UFW ") {
        return None;
    }

    // Extract timestamp: supports both `short-iso` (single token starting with digit)
    // and traditional syslog format ("Dec 30 07:05:12 ...").
    let mut parts = line.split_whitespace();
    let first = parts.next().unwrap_or("");
    let timestamp = if first.as_bytes().first().is_some_and(|b| b.is_ascii_digit()) {
        first.to_string()
    } else {
        match (parts.next(), parts.next()) {
            (Some(day), Some(time)) if time.contains(':') => format!("{first} {day} {time}"),
            _ => first.to_string(),
        }
    };

    // Extract action: [UFW BLOCK] or [UFW ALLOW]
    let action = if line.contains("[UFW BLOCK]") {
        "BLOCK".to_string()
    } else if line.contains("[UFW ALLOW]") {
        "ALLOW".to_string()
    } else {
        return None;
    };

    let src_ip = extract_field(line, "SRC=");
    let dst_ip = extract_field(line, "DST=");
    let dst_port = extract_field(line, "DPT=");
    let protocol = extract_field(line, "PROTO=");

    Some(BlockedEvent {
        timestamp,
        src_ip,
        dst_ip,
        dst_port,
        protocol,
        action,
    })
}

/// Extract a field value from a UFW log line (e.g. "SRC=192.168.1.1" → "192.168.1.1").
fn extract_field(line: &str, key: &str) -> String {
    let start = match line.find(key) {
        Some(pos) => pos + key.len(),
        None => return String::new(),
    };
    let rest = &line[start..];
    rest.split_whitespace()
        .next()
        .unwrap_or("")
        .to_string()
}

/// Get the top N blocked connections from a list of events.
pub fn top_blocked_connections(events: &[BlockedEvent], limit: usize) -> Vec<(String, u64)> {
    let mut counts: std::collections::HashMap<String, u64> = std::collections::HashMap::new();
    for event in events {
        if event.action == "BLOCK" && !event.src_ip.is_empty() {
            let conn = format!(
                "{} → {}:{} ({})",
                event.src_ip, event.dst_ip, event.dst_port, event.protocol
            );
            *counts.entry(conn).or_default() += 1;
        }
    }
    let mut sorted: Vec<_> = counts.into_iter().collect();
    sorted.sort_by(|a, b| b.1.cmp(&a.1));
    sorted.truncate(limit);
    sorted
}

/// Get the top N targeted destination ports from a list of events.
pub fn top_blocked_ports(events: &[BlockedEvent], limit: usize) -> Vec<(String, u64)> {
    let mut counts: std::collections::HashMap<String, u64> = std::collections::HashMap::new();
    for event in events {
        if event.action == "BLOCK" && !event.dst_port.is_empty() {
            *counts
                .entry(format!("{}/{}", event.dst_port, event.protocol))
                .or_default() += 1;
        }
    }
    let mut sorted: Vec<_> = counts.into_iter().collect();
    sorted.sort_by(|a, b| b.1.cmp(&a.1));
    sorted.truncate(limit);
    sorted
}

/// Read live listening ports via `ss -tulnp`.
pub fn read_listening_ports() -> Result<Vec<ListeningPort>, UfwError> {
    let output = Command::new("ss")
        .env("LC_ALL", "C")
        .env("LANGUAGE", "C")
        .args(["-tulnp"])
        .output()
        .map_err(|e| UfwError {
            message: format!("{}: {e}", i18n("Failed to run ss")),
        })?;

    let text = String::from_utf8_lossy(&output.stdout);
    let mut ports = Vec::new();

    for line in text.lines().skip(1) {
        // ss -tulnp output columns: Netid State Recv-Q Send-Q LocalAddress:Port PeerAddress:Port Process
        let fields: Vec<&str> = line.split_whitespace().collect();
        if fields.len() < 6 {
            continue;
        }

        let protocol = fields[0].to_string();
        let local = fields[4];

        // Parse LocalAddress:Port (IPv6 uses [addr]:port format)
        let (addr, port_str) = if local.starts_with('[') {
            // IPv6
            if let Some(pos) = local.rfind("]:") {
                (&local[1..pos], &local[pos + 2..])
            } else {
                continue;
            }
        } else if let Some(pos) = local.rfind(':') {
            (&local[..pos], &local[pos + 1..])
        } else {
            continue;
        };

        let port: u16 = port_str.parse().unwrap_or(0);
        if port == 0 {
            continue;
        }

        let process = if fields.len() >= 7 {
            // Last field is process info like users:(("sshd",pid=1234,fd=3))
            let proc_str = fields[6..].join(" ");
            extract_process_name(&proc_str)
        } else {
            String::new()
        };

        ports.push(ListeningPort {
            protocol,
            local_address: addr.to_string(),
            port,
            process,
        });
    }

    Ok(ports)
}

/// Extract process name from ss -tulnp "Process" column output.
fn extract_process_name(proc_str: &str) -> String {
    // Format: users:(("sshd",pid=1234,fd=3))
    if let Some(start) = proc_str.find("((\"") {
        let rest = &proc_str[start + 3..];
        if let Some(end) = rest.find('\"') {
            return rest[..end].to_string();
        }
    }
    // Simpler format: "sshd"
    proc_str.trim_matches(&['(', ')', '"'][..]).to_string()
}

#[cfg(test)]
mod tests {
    use super::{
        build_journalctl_args, evaluate_log_sources, parse_kernel_log_line, parse_ufw_log_tail,
        top_blocked_connections, top_blocked_ports, FirewallLogError,
    };
    use std::io::ErrorKind;

    #[test]
    fn journalctl_args_filter_ufw_entries_without_quiet_flag() {
        let args = build_journalctl_args(50);
        assert!(args.contains(&"-g".to_string()));
        assert!(args.contains(&r"\[UFW (BLOCK|ALLOW)\]".to_string()));
        assert!(args.contains(&"--no-pager".to_string()));
        assert!(!args.contains(&"-q".to_string()), "-q suppresses permission hints");
    }

    #[test]
    fn ufw_log_tail_filters_kernel_noise_before_applying_limit() {
        let mut lines = vec![
            "Dec 30 07:01:00 host kernel: [UFW BLOCK] IN=wlan0 SRC=198.51.100.5 DST=192.168.1.10 PROTO=TCP DPT=22".to_string(),
            "Dec 30 07:01:01 host kernel: [UFW ALLOW] IN=wlan0 SRC=198.51.100.6 DST=192.168.1.10 PROTO=TCP DPT=443".to_string(),
        ];
        // Append 80 lines of Wi-Fi / USB noise after the UFW lines
        for i in 0..80 {
            lines.push(format!("Dec 30 07:02:{:02} host kernel: iwlwifi 0000:02:00.0: beacon missed {}", i % 60, i));
        }
        let log_text = lines.join("\n");

        let events = parse_ufw_log_tail(&log_text, 50);
        assert_eq!(events.len(), 2);
        assert_eq!(events[0].action, "BLOCK");
        assert_eq!(events[0].timestamp, "Dec 30 07:01:00");
        assert_eq!(events[1].action, "ALLOW");
        assert_eq!(top_blocked_connections(&events, 5).len(), 1);
        assert_eq!(top_blocked_ports(&events, 5), vec![("22/TCP".to_string(), 1)]);
    }

    #[test]
    fn permission_warning_on_journal_and_unreadable_file_returns_permission_denied() {
        let res = evaluate_log_sources(
            Ok((
                Some(0),
                "-- No entries --\n".to_string(),
                "Hint: You are currently not seeing messages from other users and the system.\n"
                    .to_string(),
            )),
            Err((ErrorKind::PermissionDenied, "Permission denied".to_string())),
            50,
        );
        assert!(matches!(res, Err(FirewallLogError::PermissionDenied(_))));
    }

    #[test]
    fn failed_journal_and_missing_file_returns_unavailable_not_zero() {
        let res = evaluate_log_sources(
            Ok((Some(1), "-- No entries --\n".to_string(), "No journal files were found.\n".to_string())),
            Err((ErrorKind::NotFound, "No such file".to_string())),
            50,
        );
        assert!(matches!(res, Err(FirewallLogError::Unavailable(_))));

        let res_err2 = evaluate_log_sources(
            Ok((Some(2), String::new(), String::new())),
            Err((ErrorKind::NotFound, "No such file".to_string())),
            50,
        );
        assert!(matches!(res_err2, Err(FirewallLogError::Unavailable(_))));
    }

    #[test]
    fn readable_journal_with_zero_grep_matches_exiting_1_returns_empty_ok() {
        // systemd `journalctl -g` exits 1 with `-- No entries --` and empty stderr on 0 matches.
        let res = evaluate_log_sources(
            Ok((Some(1), "-- No entries --\n".to_string(), String::new())),
            Err((ErrorKind::NotFound, "No such file".to_string())),
            50,
        );
        assert_eq!(res, Ok(Vec::new()));

        let res_boot_marker = evaluate_log_sources(
            Ok((
                Some(1),
                "-- Boot 1234567890abcdef --\n-- No entries --\n".to_string(),
                String::new(),
            )),
            Err((ErrorKind::NotFound, "No such file".to_string())),
            50,
        );
        assert_eq!(res_boot_marker, Ok(Vec::new()));

        let res_exit0 = evaluate_log_sources(
            Ok((Some(0), "-- No entries --\n".to_string(), String::new())),
            Err((ErrorKind::NotFound, "No such file".to_string())),
            50,
        );
        assert_eq!(res_exit0, Ok(Vec::new()));
    }

    #[test]
    fn parses_iso_and_syslog_timestamps_and_ignores_audit_lines() {
        let iso = parse_kernel_log_line(
            "2026-12-30T07:05:12+0000 host kernel: [UFW BLOCK] IN=eth0 SRC=203.0.113.9 DST=10.0.0.2 PROTO=UDP DPT=53",
        )
        .unwrap();
        assert_eq!(iso.timestamp, "2026-12-30T07:05:12+0000");
        assert_eq!(iso.action, "BLOCK");
        assert_eq!(iso.dst_port, "53");

        let audit = parse_kernel_log_line(
            "2026-12-30T07:05:13+0000 host kernel: [UFW AUDIT] IN=eth0 SRC=203.0.113.9 DST=10.0.0.2 PROTO=UDP DPT=53",
        );
        assert!(audit.is_none());
    }
}
