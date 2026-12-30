//! UFW backend: reads firewall state from config files (no root needed),
//! executes modifications via pkexec (root needed).
//!
//! Architecture (Solution B):
//!   - /etc/ufw/ufw.conf      → ENABLED status (world-readable)
//!   - /etc/default/ufw        → DEFAULT policies (world-readable)
//!   - /etc/ufw/user.rules     → IPv4 rules (made readable via Apkg postinst)
//!   - /etc/ufw/user6.rules    → IPv6 rules (made readable via Apkg postinst)
//!   - /etc/ufw/applications.d → App profiles (world-readable)
//!   - pkexec ufw ...          → All write operations

use std::collections::HashMap;
use std::fs;
use std::net;
use std::path::Path;
use std::process::Command;

use crate::i18n::i18n;

use super::types::*;

const UFW_APPS_DIR: &str = "/etc/ufw/applications.d";
const NETWORK_SERVICE_HELPER: &str =
    "/usr/libexec/ufwall-gtk/network-service-helper";

// ─── Reading state (no root needed) ──────────────────────────────────────────

/// Read UFW status through the same fixed inspection used by the dashboard.
pub fn read_status() -> Result<UfwStatus, UfwError> {
    read_status_from_report(&super::health::inspect())
}

pub fn read_status_from_report(report: &super::health::Health) -> Result<UfwStatus, UfwError> {
    let text = report.ufw_status.as_deref().ok_or_else(|| UfwError {
        message: report.ufw_status_error.clone()
            .unwrap_or_else(|| i18n("Authentication cancelled")),
    })?;
    parse_ufw_status_numbered(text)
}

/// Read Avahi availability and activation state without elevated privileges.
pub fn read_mdns_state() -> Result<MdnsState, UfwError> {
    let load_state = systemctl_value(&[
        "show",
        "avahi-daemon.service",
        "--property=LoadState",
        "--value",
    ])?;
    let service_state =
        systemctl_value(&["is-enabled", "avahi-daemon.service"])?;
    let socket_state =
        systemctl_value(&["is-enabled", "avahi-daemon.socket"])?;
    let active_state =
        systemctl_value(&["is-active", "avahi-daemon.service"])?;
    Ok(mdns_state_from_unit_states(
        &load_state,
        &service_state,
        &socket_state,
        &active_state,
    ))
}

fn mdns_state_from_unit_states(
    load_state: &str,
    service_state: &str,
    socket_state: &str,
    active_state: &str,
) -> MdnsState {
    // A masked unit is still installed. systemd reports LoadState=masked and
    // points FragmentPath at /etc/systemd/system/... -> /dev/null; treating
    // only "loaded" as available would disable the very switch needed to
    // unmask it.
    let load_state = load_state.trim();
    let available = !load_state.is_empty() && load_state != "not-found";
    let service_state = service_state.trim();
    let socket_state = socket_state.trim();
    let masked = service_state == "masked" || socket_state == "masked";
    let starts_automatically = [service_state, socket_state]
        .iter()
        .any(|state| matches!(*state, "enabled" | "static" | "indirect"));
    let active = active_state.trim() == "active";
    MdnsState {
        available,
        enabled: available && !masked && (starts_automatically || active),
        active,
    }
}

/// Parse the output of `ufw status numbered`.
/// Uses UFW's own numbering so rule numbers match `ufw delete <N>`.
fn parse_ufw_status_numbered(output: &str) -> Result<UfwStatus, UfwError> {
    let mut active = false;
    let mut default_incoming = Policy::Deny;
    let mut default_outgoing = Policy::Allow;
    let mut logging = String::from("off");
    let mut rules = Vec::new();
    let mut in_rules = false;

    for line in output.lines() {
        let line = line.trim();
        if line.is_empty() {
            continue;
        }

        if line.starts_with("Status:") {
            let val = line.split_whitespace().nth(1).unwrap_or("").to_lowercase();
            active = val == "active";
        } else if line.starts_with("Logging:") {
            // "Logging: on (low)" → extract "low" from parens, or use "on"/"off"
            let rest = line.strip_prefix("Logging:").unwrap_or("off").trim();
            if let Some(paren) = rest.find('(') {
                let inner = &rest[paren + 1..];
                if let Some(end) = inner.find(')') {
                    logging = inner[..end].to_string();
                }
            } else {
                logging = rest.to_string();
            }
        } else if let Some(rest) = line.strip_prefix("Default:") {
            // Real `ufw status verbose` emits comma-separated clauses on one line:
            //   "Default: deny (incoming), allow (outgoing), disabled (routed)"
            // Also accept single-clause format:
            //   "Default: deny incoming"
            for clause in rest.split(',') {
                let mut parts = clause.split_whitespace();
                let Some(policy_raw) = parts.next() else {
                    continue;
                };
                let Some(dir_raw) = parts.next() else {
                    continue;
                };
                let dir_clean = dir_raw
                    .trim_matches(|c| c == '(' || c == ')')
                    .to_lowercase();
                if let Some(p) = Policy::from_str(policy_raw) {
                    if dir_clean == "incoming" {
                        default_incoming = p;
                    } else if dir_clean == "outgoing" {
                        default_outgoing = p;
                    }
                }
            }
        } else if line.contains("--") && line.contains("----") {
            // Separator line: "     --                         ------      ----"
            in_rules = true;
            continue;
        } else if !in_rules {
            continue;
        } else {
            // Rule line format (with UFW's own numbering):
            //   [ 1] 22                     ALLOW IN    Anywhere
            //   [ 5] 1.2.3.4                DENY OUT    Anywhere                   (out)
            //   [ 8] Anywhere               DENY IN     5.6.7.8                    (out)
            //
            // Strip trailing comment and UFW direction hint "(in)/(out)", keeping comment text.
            let (clean_line, comment) = match line.find(" # ") {
                Some(pos) => {
                    let c = line[pos + 3..].trim();
                    (
                        &line[..pos],
                        if c.is_empty() { None } else { Some(c.to_string()) },
                    )
                }
                None => (line, None),
            };
            // Extract UFW rule number from "[ N]" prefix
            let (ufw_number, rule_line) = match clean_line.strip_prefix('[') {
                Some(rest) => match rest.find(']') {
                    Some(end) => {
                        let num = rest[..end].trim().parse::<u32>().unwrap_or(0);
                        (num, rest[end + 1..].trim())
                    }
                    None => (0, clean_line),
                },
                None => (0, clean_line),
            };
            if ufw_number == 0 { continue; }

            let (first_col, rest) = split_at_action(rule_line);
            if let Some((action_str, remainder)) = rest.split_once(' ') {
                let (direction_str, from_str) = remainder.split_once(' ').unwrap_or((remainder, "Anywhere"));
                let is_v6 = rule_line.contains("(v6)");

                let action = Action::from_str(action_str).unwrap_or(Action::Allow);
                let direction = Direction::from_str(direction_str).unwrap_or(Direction::In);

                // Strip trailing display suffixes and optional `on <iface>` binding
                let (first_col_clean, iface_to) = extract_interface(&strip_ufw_suffixes(&first_col));
                let (from_clean, iface_from) = extract_interface(&strip_ufw_suffixes(from_str.trim()));
                let interface = iface_to.or(iface_from);

                // Detect address-based rules (vs port-based):
                let to_is_ip = is_ip_or_cidr(&first_col_clean);
                let from_is_ip = is_ip_or_cidr(&from_clean);
                let is_address_rule = to_is_ip
                    || (from_is_ip && (first_col_clean == "Anywhere" || first_col_clean.is_empty()));

                rules.push(UfwRule {
                    number: ufw_number,
                    port: if is_address_rule { String::new() } else {
                        first_col_clean.to_string()
                    },
                    action,
                    direction,
                    from: from_clean.to_string(),
                    to: if to_is_ip { first_col_clean.to_string() } else {
                        "Anywhere".to_string()
                    },
                    v6: is_v6,
                    interface,
                    comment,
                });
            }
        }
    }

    Ok(UfwStatus {
        active,
        default_incoming,
        default_outgoing,
        rules,
        logging,
    })
}

/// Clean UFW display suffixes: "(v6)", "(out)", "(in)" and trailing whitespace.
fn strip_ufw_suffixes(s: &str) -> String {
    let mut s = s.to_string();
    for suffix in &[" (v6)", " (out)", " (in)"] {
        if let Some(pos) = s.rfind(suffix) {
            s.truncate(pos);
        }
    }
    s.trim().to_string()
}

/// Extract optional trailing ` on <iface>` binding from a UFW rule column.
fn extract_interface(s: &str) -> (String, Option<String>) {
    if let Some((left, right)) = s.rsplit_once(" on ") {
        let iface = right.trim();
        if !iface.is_empty() && !iface.contains(' ') {
            return (left.trim().to_string(), Some(iface.to_string()));
        }
    }
    (s.trim().to_string(), None)
}

/// Check if a string looks like an IP address or CIDR notation.
/// e.g. "1.2.3.4", "2001:db8::1", "192.168.1.0/24"
fn is_ip_or_cidr(s: &str) -> bool {
    // Try IPv4
    if let Some(addr_part) = s.split('/').next() {
        if addr_part.parse::<net::Ipv4Addr>().is_ok() {
            return true;
        }
    }
    // Try IPv6
    if s.parse::<net::Ipv6Addr>().is_ok() {
        return true;
    }
    // Also match IPv4-ish patterns that might fail parse (old format)
    s.contains('.') && !s.chars().any(|c| c.is_alphabetic())
}

/// Split a rule line at the action keyword to handle ports with spaces.
/// e.g. "Nginx Full                ALLOW IN    Anywhere"
///   -> ("Nginx Full", "ALLOW IN    Anywhere")
fn split_at_action(line: &str) -> (String, String) {
    for keyword in &[" ALLOW ", " DENY ", " REJECT ", " LIMIT "] {
        if let Some(idx) = line.find(keyword) {
            let port = line[..idx].trim().to_string();
            let rest = line[idx..].trim().to_string();
            return (port, rest);
        }
    }
    // Fallback: split by whitespace
    let (port, rest) = line.split_once(' ').unwrap_or((line, ""));
    (port.to_string(), rest.to_string())
}

/// Check if UFW is enabled by reading /etc/ufw/ufw.conf.
// ─── Reading app profiles (no root needed) ───────────────────────────────────

/// Read all application profiles from system and bundled directories.
pub fn read_profiles() -> Result<Vec<AppProfile>, UfwError> {
    let mut profiles = Vec::new();

    // Read from system profiles (/etc/ufw/applications.d/)
    read_profiles_from_dir(UFW_APPS_DIR, &mut profiles);

    // Read from bundled profiles (/usr/share/ufwall-gtk/app_profiles/)
    read_profiles_from_dir(crate::config::APP_PROFILES_DIR, &mut profiles);

    // Deduplicate by name: system-installed profiles take priority (already added first)
    profiles.sort_by(|a, b| a.name.cmp(&b.name));
    profiles.dedup_by(|a, b| a.name.eq_ignore_ascii_case(&b.name));

    Ok(profiles)
}

/// Read profiles from a directory into the given vector.
fn read_profiles_from_dir(dir_path: &str, profiles: &mut Vec<AppProfile>) {
    let dir = Path::new(dir_path);
    if !dir.exists() {
        return;
    }
    if let Ok(entries) = fs::read_dir(dir) {
        for entry in entries.flatten() {
            let path = entry.path();
            if path.is_file() {
                if let Ok(content) = fs::read_to_string(&path) {
                    let mut file_profiles = parse_app_profiles(&content);
                    profiles.append(&mut file_profiles);
                }
            }
        }
    }
}

/// Parse an INI-style application profile file.
///
/// Format:
/// ```ini
/// [AppName]
/// title=Human Readable Title
/// description=What this app does
/// ports=80,443/tcp
/// ```
fn parse_app_profiles(content: &str) -> Vec<AppProfile> {
    let mut profiles = Vec::new();
    let mut current_section: Option<String> = None;
    let mut fields: HashMap<String, String> = HashMap::new();

    for line in content.lines() {
        let line = line.trim();

        // Skip comments and empty lines
        if line.is_empty() || line.starts_with('#') {
            continue;
        }

        // Section header: [AppName]
        if line.starts_with('[') && line.ends_with(']') {
            // Save previous section
            if let Some(name) = current_section.take() {
                profiles.push(AppProfile {
                    name,
                    title: fields.remove("title").unwrap_or_default(),
                    description: fields.remove("description").unwrap_or_default(),
                    ports: fields.remove("ports").unwrap_or_default(),
                });
                fields.clear();
            }
            current_section = Some(line[1..line.len() - 1].to_string());
            continue;
        }

        // Key=value
        if let Some((key, value)) = line.split_once('=') {
            fields.insert(key.trim().to_lowercase(), value.trim().to_string());
        }
    }

    // Save last section
    if let Some(name) = current_section.take() {
        profiles.push(AppProfile {
            name,
            title: fields.remove("title").unwrap_or_default(),
            description: fields.remove("description").unwrap_or_default(),
            ports: fields.remove("ports").unwrap_or_default(),
        });
    }

    profiles
}

// ─── Writing operations (require pkexec) ─────────────────────────────────────

/// Enable or disable the firewall via `pkexec ufw enable/disable`.
pub fn set_enabled(enabled: bool) -> Result<String, UfwError> {
    let arg = if enabled { "enable" } else { "disable" };
    run_pkexec_ufw(&["--force", arg])
}

/// Enable or fully block Avahi through a fixed, polkit-authorized helper.
pub fn set_mdns_enabled(enabled: bool) -> Result<String, UfwError> {
    let value = if enabled { "true" } else { "false" };
    let output = Command::new("pkexec")
        .env("LC_ALL", "C")
        .env("LANGUAGE", "C")
        .args([NETWORK_SERVICE_HELPER, "set-mdns-enabled", value])
        .output()
        .map_err(|error| UfwError {
            message: format!(
                "{}: {error}",
                i18n("Failed to execute network service helper")
            ),
        })?;
    if output.status.success() {
        Ok(String::from_utf8_lossy(&output.stdout).to_string())
    } else if output.status.code() == Some(126) {
        Err(UfwError {
            message: i18n("Authentication cancelled"),
        })
    } else {
        let stderr = String::from_utf8_lossy(&output.stderr);
        let stdout = String::from_utf8_lossy(&output.stdout);
        Err(UfwError {
            message: format!(
                "{}: {}",
                i18n("Network service command failed"),
                if stderr.trim().is_empty() {
                    stdout.trim()
                } else {
                    stderr.trim()
                }
            ),
        })
    }
}

/// Delete all custom rules without disabling the firewall.
pub fn delete_all_rules() -> Result<(), UfwError> {
    let status = read_status()?;
    let mut numbers: Vec<u32> = status.rules.iter().map(|r| r.number).collect();
    numbers.sort_by(|a, b| b.cmp(a)); // Sort descending

    for num in numbers {
        run_pkexec_ufw(&["--force", "delete", &num.to_string()])?;
    }
    Ok(())
}

/// Set the UFW logging level.
pub fn set_logging(level: &str) -> Result<String, UfwError> {
    run_pkexec_ufw(&["logging", level])
}

/// Build the UFW CLI arguments for `ufw default <policy> <direction>`.
fn build_default_policy_args(direction: Direction, policy: Policy) -> [&'static str; 3] {
    ["default", policy.as_ufw_arg(), direction.as_ufw_default_arg()]
}

/// Set the default policy for a direction.
pub fn set_default_policy(direction: Direction, policy: Policy) -> Result<String, UfwError> {
    let args = build_default_policy_args(direction, policy);
    run_pkexec_ufw(&args)
}

/// Add a new firewall rule.
pub fn add_rule(params: &RuleParams) -> Result<String, UfwError> {
    let mut args: Vec<String> = Vec::new();

    // Insert position: "insert N" must come first
    if let Some(pos) = params.insert_position {
        args.push("insert".to_string());
        args.push(pos.to_string());
    }

    // Action
    args.push(params.action.as_ufw_arg().to_string());

    // Direction (optional) — used for on-interface binding and rule direction
    let has_dir = params.direction.is_some();
    if let Some(dir) = &params.direction {
        args.push(dir.as_ufw_arg().to_string());
    }

    // From clause
    if let Some(from) = &params.from {
        if !from.is_empty() {
            args.push("from".to_string());
            args.push(from.clone());
        }
    }

    // To clause
    if let Some(to) = &params.to {
        if !to.is_empty() {
            args.push("to".to_string());
            args.push(to.clone());
        }
    }

    // Port with optional protocol
    if !params.port.is_empty() {
        if params.from.is_some() || params.to.is_some() {
            args.push("port".to_string());
            args.push(params.port.clone());
        } else {
            let port_str = match &params.protocol {
                Some(Protocol::Tcp) => format!("{}/tcp", params.port),
                Some(Protocol::Udp) => format!("{}/udp", params.port),
                _ => params.port.clone(),
            };
            args.push(port_str);
        }
    }

    // Protocol (when using from/to syntax)
    if (params.from.is_some() || params.to.is_some()) && params.protocol.is_some() {
        if let Some(proto) = params.protocol.as_ref().and_then(|p| p.as_ufw_arg()) {
            args.push("proto".to_string());
            args.push(proto.to_string());
        }
    }

    // Interface binding: direction on <iface>
    if let Some(iface) = &params.interface {
        if !iface.is_empty() {
            if has_dir {
                // Direction already specified; add "on <iface>" after it
                args.push("on".to_string());
                args.push(iface.clone());
            } else {
                // No explicit direction — UFW defaults apply
                args.push("on".to_string());
                args.push(iface.clone());
            }
        }
    }

    // Comment
    if let Some(comment) = &params.comment {
        if !comment.is_empty() {
            args.push("comment".to_string());
            args.push(comment.clone());
        }
    }

    let args_refs: Vec<&str> = args.iter().map(|s| s.as_str()).collect();
    run_pkexec_ufw(&args_refs)
}

/// Delete a rule by its number.
pub fn delete_rule(number: u32) -> Result<String, UfwError> {
    run_pkexec_ufw(&["--force", "delete", &number.to_string()])
}

/// Compute which rule number to delete after inserting a replacement rule.
/// Returns `None` when UFW updated/skipped the rule in-place without inserting a new entry.
fn plan_replace_delete_number(
    old_number: u32,
    insert_position: Option<u32>,
    add_output: &str,
) -> Option<u32> {
    let low = add_output.to_lowercase();
    if low.contains("skipping adding existing rule") || low.contains("rule updated") {
        return None;
    }
    match insert_position {
        Some(pos) if pos <= old_number => Some(old_number + 1),
        _ => Some(old_number),
    }
}

/// Safely replace an existing rule by inserting the new rule BEFORE deleting the old one.
/// Prevents out-of-bounds `ufw insert N` errors when editing the last or only rule, and
/// preserves the existing rule intact if adding the new rule fails.
pub fn replace_rule(old_number: u32, params: &RuleParams) -> Result<String, UfwError> {
    let mut insert_params = params.clone();
    if insert_params.insert_position.is_none() {
        insert_params.insert_position = Some(old_number);
    }
    let add_out = add_rule(&insert_params)?;
    if let Some(del_num) =
        plan_replace_delete_number(old_number, insert_params.insert_position, &add_out)
    {
        delete_rule(del_num)?;
    }
    Ok(add_out)
}

/// Delete a host block rule added from Live Traffic (used by Toast Undo).
pub fn delete_block_rule(direction: Direction, ip: &str) -> Result<String, UfwError> {
    match direction {
        Direction::In => run_pkexec_ufw(&["--force", "delete", "deny", "in", "from", ip]),
        Direction::Out => run_pkexec_ufw(&["--force", "delete", "deny", "out", "to", ip]),
    }
}

/// Allow an application profile by its ports.
/// Expands comma-separated port groups (e.g. `139,445/tcp`) consistently with
/// `parse_profile_ports` and calls `pkexec ufw allow` per port spec.
pub fn allow_app(ports: &str) -> Result<String, UfwError> {
    let port_list = parse_profile_ports(ports);
    if port_list.is_empty() {
        return Err(UfwError {
            message: i18n("No ports defined for this profile"),
        });
    }
    let mut last_result = Ok(String::new());
    for port_spec in &port_list {
        last_result = run_pkexec_ufw(&["allow", port_spec]);
        if last_result.is_err() {
            return last_result;
        }
    }
    last_result
}

/// Delete an application profile allow rule(s), supporting both named UFW
/// profile rules (e.g. `ufw allow OpenSSH`) and explicit port-based rules.
pub fn delete_app_profile(name: &str, ports: &str, rules: &[UfwRule]) -> Result<String, UfwError> {
    let specs = plan_profile_delete_specs(name, ports, rules);
    if specs.is_empty() {
        return Err(UfwError {
            message: i18n("No ports defined for this profile"),
        });
    }
    let mut last_result = Ok(String::new());
    for spec in &specs {
        last_result = run_pkexec_ufw(&["--force", "delete", "allow", spec]);
        if last_result.is_err() {
            return last_result;
        }
    }
    last_result
}

/// Determine which `ufw --force delete allow <spec>` targets to remove when
/// disabling an application profile.
fn plan_profile_delete_specs(name: &str, ports: &str, rules: &[UfwRule]) -> Vec<String> {
    let mut specs: Vec<String> = Vec::new();
    let has_named_rule = !name.is_empty()
        && rules
            .iter()
            .any(|r| r.action == Action::Allow && r.port.eq_ignore_ascii_case(name));
    if has_named_rule {
        specs.push(name.to_string());
    }

    let profile_ports = parse_profile_ports(ports);
    for port_spec in &profile_ports {
        for r in rules {
            if r.action == Action::Allow && ports_match(&r.port, port_spec) {
                let target = if r.port.contains(',') {
                    r.port.clone()
                } else {
                    port_spec.clone()
                };
                if !specs.iter().any(|s| s.eq_ignore_ascii_case(&target)) {
                    specs.push(target);
                }
            }
        }
    }

    if specs.is_empty() {
        specs.extend(profile_ports);
        if specs.is_empty() && !name.is_empty() {
            specs.push(name.to_string());
        }
    }
    specs
}

/// Check if an app profile is currently allowed by checking the rules.
/// Matches either an explicit named UFW profile rule (e.g. `ufw allow OpenSSH`)
/// or port-based rules matching the profile's port specs.
pub fn is_app_allowed(rules: &[UfwRule], profile: &AppProfile) -> bool {
    let profile_ports = parse_profile_ports(&profile.ports);
    rules.iter().any(|r| {
        if r.action != Action::Allow {
            return false;
        }
        if !profile.name.is_empty() && r.port.eq_ignore_ascii_case(&profile.name) {
            return true;
        }
        profile_ports.iter().any(|pp| ports_match(&r.port, pp))
    })
}

/// Expand profile ports string (e.g. `139,445/tcp|137,138/udp`) into individual
/// canonical port specs (`["139/tcp", "445/tcp", "137/udp", "138/udp"]`).
fn parse_profile_ports(ports: &str) -> Vec<String> {
    let mut out = Vec::new();
    for group in ports.split('|') {
        let group = group.trim();
        if group.is_empty() {
            continue;
        }
        let (port_part, proto_opt) = match group.rsplit_once('/') {
            Some((left, right)) => {
                let proto = right.trim();
                (left.trim(), if proto.is_empty() { None } else { Some(proto) })
            }
            None => (group, None),
        };
        for item in port_part.split(',') {
            let item = item.trim();
            if item.is_empty() {
                continue;
            }
            if let Some(proto) = proto_opt {
                if item.contains('/') {
                    out.push(item.to_string());
                } else {
                    out.push(format!("{item}/{proto}"));
                }
            } else {
                out.push(item.to_string());
            }
        }
    }
    out
}

/// Compare a single rule port token with a single profile port spec.
fn single_port_matches(rule_port: &str, profile_port: &str) -> bool {
    let rp = rule_port.to_lowercase();
    let pp = profile_port.to_lowercase();
    if rp == pp {
        return true;
    }
    // If profile port has no protocol suffix, match on port number only
    if !pp.contains('/') {
        let rule_port_num = rp.split('/').next().unwrap_or(&rp);
        return rule_port_num == pp;
    }
    // If rule port has no protocol suffix but profile port does
    if !rp.contains('/') {
        let profile_port_num = pp.split('/').next().unwrap_or(&pp);
        return rp == profile_port_num;
    }
    false
}

/// Compare a rule port (e.g. "22/tcp" or comma-grouped "139,445/tcp") with a
/// profile port spec (e.g. "139/tcp" or "22").
fn ports_match(rule_port: &str, profile_port: &str) -> bool {
    if rule_port.contains(',') {
        return parse_profile_ports(rule_port)
            .iter()
            .any(|rp| single_port_matches(rp, profile_port));
    }
    single_port_matches(rule_port, profile_port)
}

// ─── Internal helpers ────────────────────────────────────────────────────────

fn systemctl_value(arguments: &[&str]) -> Result<String, UfwError> {
    let output = Command::new("systemctl")
        .env("LC_ALL", "C")
        .env("LANGUAGE", "C")
        .args(arguments)
        .output()
        .map_err(|error| UfwError {
            message: format!("{}: {error}", i18n("Failed to inspect system service")),
        })?;
    // is-active/is-enabled intentionally return non-zero for valid inactive,
    // disabled, and masked states, so their stdout remains authoritative.
    Ok(String::from_utf8_lossy(&output.stdout).trim().to_string())
}


/// Run `pkexec ufw <args>` and return stdout.
fn run_pkexec_ufw(args: &[&str]) -> Result<String, UfwError> {
    let mut cmd_args = vec!["/usr/sbin/ufw"];
    cmd_args.extend_from_slice(args);

    let output = Command::new("pkexec")
        .env("LC_ALL", "C")
        .env("LANGUAGE", "C")
        .args(&cmd_args)
        .output()
        .map_err(|e| UfwError {
            message: format!("{}: {e}", i18n("Failed to execute pkexec")),
        })?;

    if output.status.success() {
        Ok(String::from_utf8_lossy(&output.stdout).to_string())
    } else {
        let stderr = String::from_utf8_lossy(&output.stderr);
        let stdout = String::from_utf8_lossy(&output.stdout);
        // pkexec returns 126 when user dismisses the dialog
        if output.status.code() == Some(126) {
            Err(UfwError {
                message: i18n("Authentication cancelled"),
            })
        } else {
            Err(UfwError {
                message: format!(
                    "{}: {}",
                    i18n("UFW command failed"),
                    if stderr.is_empty() {
                        stdout.to_string()
                    } else {
                        stderr.to_string()
                    }
                ),
            })
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shared_inspection_status_is_parsed_without_another_command() {
        let report: super::super::health::Health = serde_json::from_str(
            r#"{"ufw_available":true,"managers":[],"errors":[],"ufw_status":"Status: active\n","ufw_status_error":null}"#
        ).unwrap();
        assert!(read_status_from_report(&report).unwrap().active);
        let cancelled: super::super::health::Health = serde_json::from_str(
            r#"{"ufw_available":true,"managers":[],"errors":["rules","ufw-status"]}"#
        ).unwrap();
        assert!(read_status_from_report(&cancelled).is_err());
    }

    #[test]
    fn test_mdns_state_distinguishes_enabled_masked_and_missing() {
        assert_eq!(
            mdns_state_from_unit_states(
                "loaded", "enabled", "enabled", "active"
            ),
            MdnsState {
                available: true,
                enabled: true,
                active: true,
            }
        );
        assert_eq!(
            mdns_state_from_unit_states(
                "masked", "masked", "masked", "inactive"
            ),
            MdnsState {
                available: true,
                enabled: false,
                active: false,
            }
        );
        assert_eq!(
            mdns_state_from_unit_states(
                "not-found", "not-found", "not-found", "inactive"
            ),
            MdnsState {
                available: false,
                enabled: false,
                active: false,
            }
        );
    }

    #[test]
    fn test_parse_app_profiles() {
        let content = r#"
[CUPS]
title=Common UNIX Printing System server
description=CUPS is a printing system with support for IPP
ports=631

[OpenSSH]
title=Secure Shell
description=OpenSSH server
ports=22/tcp
"#;
        let profiles = parse_app_profiles(content);
        assert_eq!(profiles.len(), 2);
        assert_eq!(profiles[0].name, "CUPS");
        assert_eq!(profiles[0].ports, "631");
        assert_eq!(profiles[1].name, "OpenSSH");
        assert_eq!(profiles[1].ports, "22/tcp");
    }

    #[test]
    fn test_policy_from_str() {
        assert_eq!(Policy::from_str("ALLOW"), Some(Policy::Allow));
        assert_eq!(Policy::from_str("DROP"), Some(Policy::Deny));
        assert_eq!(Policy::from_str("REJECT"), Some(Policy::Reject));
        assert_eq!(Policy::from_str("invalid"), None);
    }
    #[test]
    fn test_parse_ufw_status_numbered() {
        let output = r"Status: active
Logging: on (low)
Default: deny (incoming), allow (outgoing), deny (routed)
New profiles: skip

     To                         Action      From
     --                         ------      ----
[ 1] 22                         ALLOW IN    Anywhere
[ 2] 80/tcp                     ALLOW IN    Anywhere
[ 3] Nginx Full                 ALLOW IN    Anywhere
[ 4] 53/udp                     ALLOW IN    Anywhere
[ 5] 53/tcp                     ALLOW IN    Anywhere
[ 6] 22 (v6)                    ALLOW IN    Anywhere (v6)
[ 7] 53/udp (v6)                ALLOW IN    Anywhere (v6)
[ 8] 1.2.3.4                    DENY OUT    Anywhere                   # Audit Block: wechat
";
        let result = parse_ufw_status_numbered(output).unwrap();
        assert!(result.active);
        assert_eq!(result.logging, "low");
        assert_eq!(result.rules.len(), 8);
        // Rule numbers match UFW's actual numbering
        assert_eq!(result.rules[0].number, 1);
        assert_eq!(result.rules[7].number, 8);
        // Port-based rules unchanged
        assert_eq!(result.rules[0].port, "22");
        assert_eq!(result.rules[1].port, "80/tcp");
        assert_eq!(result.rules[2].port, "Nginx Full");
        assert_eq!(result.rules[3].port, "53/udp");
        assert_eq!(result.rules[5].v6, true);
        // Address-based outbound rule: IP goes to `to`, port is empty, comment stripped
        let addr_rule = &result.rules[7];
        assert_eq!(addr_rule.port, "");
        assert_eq!(addr_rule.to, "1.2.3.4");
        assert_eq!(addr_rule.from, "Anywhere");
        assert_eq!(addr_rule.direction, Direction::Out);
        assert_eq!(addr_rule.action, Action::Deny);
    }

    #[test]
    fn test_parse_address_rule_inbound() {
        // ufw deny in from 5.6.7.8
        let output = r"Status: active
Logging: on (low)
Default: deny (incoming), allow (outgoing), deny (routed)
New profiles: skip

     To                         Action      From
     --                         ------      ----
[ 1] Anywhere                   DENY IN     5.6.7.8                    (out)
";
        let result = parse_ufw_status_numbered(output).unwrap();
        assert_eq!(result.rules.len(), 1);
        let rule = &result.rules[0];
        assert_eq!(rule.number, 1);
        assert_eq!(rule.port, "");
        assert_eq!(rule.to, "Anywhere");
        assert_eq!(rule.from, "5.6.7.8");
        assert_eq!(rule.direction, Direction::In);
        assert_eq!(rule.action, Action::Deny);
    }

    #[test]
    fn test_parse_address_rule_comment_stripped() {
        // Comment after " # " must not leak into from/to
        let output = r"Status: active
Logging: on (low)
Default: deny (incoming), allow (outgoing), deny (routed)
New profiles: skip

     To                         Action      From
     --                         ------      ----
[ 5] 1.2.3.4                    DENY OUT    Anywhere                   (out) # Audit Block: wechat
";
        let result = parse_ufw_status_numbered(output).unwrap();
        assert_eq!(result.rules.len(), 1);
        let rule = &result.rules[0];
        assert_eq!(rule.number, 5); // uses UFW's number, not 1
        assert_eq!(rule.port, "");
        assert_eq!(rule.to, "1.2.3.4");
        // Comment and (out) must not leak:
        assert_eq!(rule.from, "Anywhere");
        assert!(!rule.from.contains('#'));
        assert!(!rule.from.contains("wechat"));
        assert!(!rule.from.contains("(out)"));
    }

    #[test]
    fn test_is_ip_or_cidr() {
        // IPv4
        assert!(is_ip_or_cidr("1.2.3.4"));
        assert!(is_ip_or_cidr("192.168.1.1"));
        // CIDR
        assert!(is_ip_or_cidr("192.168.1.0/24"));
        // IPv6
        assert!(is_ip_or_cidr("2001:db8::1"));
        assert!(is_ip_or_cidr("::1"));
        // Not IPs
        assert!(!is_ip_or_cidr("22"));
        assert!(!is_ip_or_cidr("80/tcp"));
        assert!(!is_ip_or_cidr("Nginx Full"));
        assert!(!is_ip_or_cidr("Anywhere"));
        assert!(!is_ip_or_cidr(""));
    }

    #[test]
    fn test_ufw_rule_title_subtitle_address() {
        // Outbound deny to IP
        let rule = UfwRule {
            number: 1, port: "".into(), action: Action::Deny,
            direction: Direction::Out, from: "Anywhere".into(),
            to: "1.2.3.4".into(), v6: false, interface: None, comment: None,
        };
        assert_eq!(rule.title(), "1.2.3.4");
        assert_eq!(rule.subtitle(), "DENY OUT to 1.2.3.4");

        // Inbound deny from IP
        let rule = UfwRule {
            number: 2, port: "".into(), action: Action::Deny,
            direction: Direction::In, from: "5.6.7.8".into(),
            to: "Anywhere".into(), v6: false, interface: None, comment: None,
        };
        assert_eq!(rule.title(), "5.6.7.8");
        assert_eq!(rule.subtitle(), "DENY IN from 5.6.7.8");

        // Port-based rule (unchanged behavior)
        let rule = UfwRule {
            number: 3, port: "22".into(), action: Action::Allow,
            direction: Direction::In, from: "Anywhere".into(),
            to: "Anywhere".into(), v6: false, interface: None, comment: None,
        };
        assert_eq!(rule.title(), "22");
        assert_eq!(rule.subtitle(), "ALLOW IN");

        // Port-based with from restriction
        let rule = UfwRule {
            number: 4, port: "22".into(), action: Action::Allow,
            direction: Direction::In, from: "192.168.1.0/24".into(),
            to: "Anywhere".into(), v6: false, interface: None, comment: None,
        };
        assert_eq!(rule.title(), "22");
        assert_eq!(rule.subtitle(), "ALLOW IN from 192.168.1.0/24");

        // v6 rule
        let rule = UfwRule {
            number: 5, port: "".into(), action: Action::Deny,
            direction: Direction::Out, from: "Anywhere".into(),
            to: "::1".into(), v6: true, interface: None, comment: None,
        };
        assert_eq!(rule.title(), "::1 (v6)");
    }

    #[test]
    fn test_parse_ufw_status_mixed_rules() {
        let output = r"Status: active
Logging: on (low)
Default: deny (incoming), allow (outgoing), deny (routed)
New profiles: skip

     To                         Action      From
     --                         ------      ----
[ 1] 22                         ALLOW IN    Anywhere
[ 3] 1.2.3.4                    DENY OUT    Anywhere                   (out) # Audit Block: app
[ 5] Anywhere                   DENY IN     5.6.7.8                    (out)
[ 7] 80/tcp                     ALLOW IN    192.168.1.0/24
";
        let result = parse_ufw_status_numbered(output).unwrap();
        assert_eq!(result.rules.len(), 4);

        // Rule 0: port-based allow SSH, UFW number 1
        assert_eq!(result.rules[0].number, 1);
        assert_eq!(result.rules[0].port, "22");
        assert_eq!(result.rules[0].to, "Anywhere");
        assert_eq!(result.rules[0].from, "Anywhere");

        // Rule 1: outbound deny to IP, UFW number 3
        assert_eq!(result.rules[1].number, 3);
        assert_eq!(result.rules[1].port, "");
        assert_eq!(result.rules[1].to, "1.2.3.4");
        assert_eq!(result.rules[1].from, "Anywhere");
        assert_eq!(result.rules[1].action, Action::Deny);
        assert_eq!(result.rules[1].direction, Direction::Out);

        // Rule 2: inbound deny from IP, UFW number 5
        assert_eq!(result.rules[2].number, 5);
        assert_eq!(result.rules[2].port, "");
        assert_eq!(result.rules[2].to, "Anywhere");
        assert_eq!(result.rules[2].from, "5.6.7.8");
        assert_eq!(result.rules[2].direction, Direction::In);

        // Rule 3: port-based with source restriction, UFW number 7
        assert_eq!(result.rules[3].number, 7);
        assert_eq!(result.rules[3].port, "80/tcp");
        assert_eq!(result.rules[3].from, "192.168.1.0/24");
    }

    /// Regression: v4/v6 interleaved numbering must match UFW's [N].
    /// `ufw status verbose` groups v4 before v6, but `ufw status numbered`
    /// uses UFW's internal numbering which interleaves them.
    /// Deleting rule N via GUI must delete the same rule that `ufw delete N` would.
    #[test]
    fn test_ufw_numbered_ordering_matches_delete() {
        // Simulate real-world scenario: v6 ALLOW rules, v4 DENY OUT rules,
        // v6 DENY OUT rules — interleaved in UFW's actual numbering.
        let output = r"Status: active

     To                         Action      From
     --                         ------      ----
[ 1] 3390 (v6)                  ALLOW IN    Anywhere (v6)
[ 2] 3389/tcp (v6)              ALLOW IN    Anywhere (v6)
[ 3] 35.190.46.17               DENY OUT    Anywhere                   (out) # Audit Block: claude
[ 4] 151.101.129.91             DENY OUT    Anywhere                   (out) # Audit Block: gnome-software
[ 5] 2a04:4e42:200::347         DENY OUT    Anywhere (v6)              (out) # Audit Block: gnome-software
";
        let result = parse_ufw_status_numbered(output).unwrap();
        assert_eq!(result.rules.len(), 5);

        // Rule index 0 = UFW number [1] = 3390 (v6) ALLOW IN
        assert_eq!(result.rules[0].number, 1);
        assert_eq!(result.rules[0].port, "3390");
        assert_eq!(result.rules[0].v6, true);

        // Rule index 1 = UFW number [2] = 3389/tcp (v6) ALLOW IN
        assert_eq!(result.rules[1].number, 2);
        assert_eq!(result.rules[1].port, "3389/tcp");
        assert_eq!(result.rules[1].v6, true);

        // Rule index 2 = UFW number [3] = 35.190.46.17 DENY OUT (v4)
        // This is the critical case: in `status verbose` ordering this
        // would be position 1, but UFW's actual number is 3.
        assert_eq!(result.rules[2].number, 3);
        assert_eq!(result.rules[2].port, "");
        assert_eq!(result.rules[2].to, "35.190.46.17");
        assert_eq!(result.rules[2].action, Action::Deny);
        assert_eq!(result.rules[2].direction, Direction::Out);
        assert!(!result.rules[2].v6);
        // These fields must be clean from the numbered format artifacts:
        assert_eq!(result.rules[2].from, "Anywhere");
        assert!(!result.rules[2].from.contains("(out)"));
        assert!(!result.rules[2].from.contains('#'));

        // Rule index 3 = UFW number [4]
        assert_eq!(result.rules[3].number, 4);
        assert_eq!(result.rules[3].to, "151.101.129.91");

        // Rule index 4 = UFW number [5] = v6 DENY OUT
        assert_eq!(result.rules[4].number, 5);
        assert_eq!(result.rules[4].to, "2a04:4e42:200::347");
        assert!(result.rules[4].v6);

        // Verify we can find rules by their UFW number for deletion:
        let to_delete_num = 3u32;
        let rule = result.rules.iter().find(|r| r.number == to_delete_num).unwrap();
        assert_eq!(rule.to, "35.190.46.17");
        assert_eq!(rule.action, Action::Deny);
    }

    #[test]
    fn test_bundled_app_profiles_exclude_unauthenticated_docker_api() {
        let dir = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("data/app_profiles");
        let entries: Vec<_> = std::fs::read_dir(&dir)
            .expect("data/app_profiles must be readable")
            .map(|e| e.expect("valid dir entry").path())
            .filter(|p| p.is_file())
            .collect();
        assert!(!entries.is_empty(), "expected bundled application profiles");

        for path in entries {
            let fname = path.file_name().and_then(|n| n.to_str()).unwrap_or("");
            assert_ne!(
                fname.to_ascii_lowercase(),
                "docker",
                "unauthenticated Docker API profile must not be bundled"
            );
            let content = std::fs::read_to_string(&path).expect("profile readable");
            let parsed = parse_app_profiles(&content);
            assert!(
                !parsed.is_empty(),
                "bundled profile {} failed to parse",
                fname
            );
            for p in parsed {
                assert!(
                    !p.ports.contains("2375"),
                    "bundled profile {} must not open unauthenticated Docker port 2375",
                    p.name
                );
            }
        }
    }

    #[test]
    fn test_bundled_warpinator_profile_and_mdns_isolation() {
        let profiles = parse_app_profiles(include_str!("../../data/app_profiles/warpinator"));
        assert_eq!(profiles.len(), 1);
        let profile = &profiles[0];
        assert_eq!(profile.name, "Warpinator");
        assert_eq!(profile.title, "Warpinator");
        assert_eq!(profile.description, "Local network file transfer");
        assert_eq!(profile.ports, "42000/tcp|42001/tcp");

        let mdns_only = vec![UfwRule {
            number: 1,
            port: "5353/udp".into(),
            action: Action::Allow,
            direction: Direction::In,
            from: "Anywhere".into(),
            to: "Anywhere".into(),
            v6: false,
            interface: None,
            comment: None,
        }];
        assert!(!is_app_allowed(&mdns_only, profile));

        let warpinator_rules = vec![UfwRule {
            number: 1,
            port: "42000/tcp".into(),
            action: Action::Allow,
            direction: Direction::In,
            from: "Anywhere".into(),
            to: "Anywhere".into(),
            v6: false,
            interface: None,
            comment: None,
        }];
        assert!(is_app_allowed(&warpinator_rules, profile));
    }

    #[test]
    fn test_parse_ufw_default_policies_verbose_format() {
        let output = "\
Status: active
Logging: on (medium)
Default: allow (incoming), reject (outgoing), disabled (routed)

     To                         Action      From
     --                         ------      ----
[ 1] 22/tcp                     ALLOW IN    Anywhere
";
        let status = parse_ufw_status_numbered(output).unwrap();
        assert!(status.active);
        assert_eq!(status.logging, "medium");
        assert_eq!(status.default_incoming, Policy::Allow);
        assert_eq!(status.default_outgoing, Policy::Reject);
        assert_eq!(status.rules.len(), 1);
    }

    #[test]
    fn test_is_app_allowed_matches_named_profile_and_delete_plan() {
        let output = "\
Status: active

     To                         Action      From
     --                         ------      ----
[ 1] OpenSSH                    ALLOW IN    Anywhere
[ 2] OpenSSH (v6)               ALLOW IN    Anywhere (v6)
";
        let status = parse_ufw_status_numbered(output).unwrap();
        let openssh = AppProfile {
            name: "OpenSSH".into(),
            title: "Secure shell server, an rshd replacement".into(),
            description: "OpenSSH is a free implementation of the Secure Shell protocol.".into(),
            ports: "22/tcp".into(),
        };
        let http = AppProfile {
            name: "Nginx HTTP".into(),
            title: "Web Server (Nginx, HTTP)".into(),
            description: "Small, but very powerful and efficient web server".into(),
            ports: "80/tcp".into(),
        };

        assert!(is_app_allowed(&status.rules, &openssh));
        assert!(!is_app_allowed(&status.rules, &http));

        // Named rule only -> delete by profile name only (no redundant 22/tcp delete)
        assert_eq!(
            plan_profile_delete_specs(&openssh.name, &openssh.ports, &status.rules),
            vec!["OpenSSH".to_string()]
        );

        // Explicit port rule -> delete by port spec
        let port_rules = vec![UfwRule {
            number: 1,
            port: "22/tcp".into(),
            action: Action::Allow,
            direction: Direction::In,
            from: "Anywhere".into(),
            to: "Anywhere".into(),
            v6: false,
            interface: None,
            comment: None,
        }];
        assert!(is_app_allowed(&port_rules, &openssh));
        assert_eq!(
            plan_profile_delete_specs(&openssh.name, &openssh.ports, &port_rules),
            vec!["22/tcp".to_string()]
        );

        // DENY named rule must not count as allowed
        let deny_rules = vec![UfwRule {
            number: 1,
            port: "OpenSSH".into(),
            action: Action::Deny,
            direction: Direction::In,
            from: "Anywhere".into(),
            to: "Anywhere".into(),
            v6: false,
            interface: None,
            comment: None,
        }];
        assert!(!is_app_allowed(&deny_rules, &openssh));
    }

    #[test]
    fn test_samba_profile_comma_ports_expand_match_and_delete() {
        // Bundled samba profile uses canonical pipe-separated ports
        let bundled = parse_app_profiles(include_str!("../../data/app_profiles/samba"));
        assert_eq!(bundled.len(), 1);
        assert_eq!(
            parse_profile_ports(&bundled[0].ports),
            vec!["139/tcp", "445/tcp", "137/udp", "138/udp"]
        );

        // System /etc/ufw/applications.d/samba comma-grouped syntax expands identically
        assert_eq!(
            parse_profile_ports("139,445/tcp|137,138/udp"),
            vec!["139/tcp", "445/tcp", "137/udp", "138/udp"]
        );

        // Individual rules added by allow_app() match both bundled and system comma profiles
        let split_rules = vec![UfwRule {
            number: 1,
            port: "445/tcp".into(),
            action: Action::Allow,
            direction: Direction::In,
            from: "Anywhere".into(),
            to: "Anywhere".into(),
            v6: false,
            interface: None,
            comment: None,
        }];
        let sys_samba = AppProfile {
            name: "Samba".into(),
            title: "Samba".into(),
            description: "File sharing".into(),
            ports: "137,138/udp|139,445/tcp".into(),
        };
        assert!(is_app_allowed(&split_rules, &bundled[0]));
        assert!(is_app_allowed(&split_rules, &sys_samba));

        // Legacy comma-grouped rule already on disk also matches and deletes by exact rule port
        let legacy_rules = vec![UfwRule {
            number: 1,
            port: "139,445/tcp".into(),
            action: Action::Allow,
            direction: Direction::In,
            from: "Anywhere".into(),
            to: "Anywhere".into(),
            v6: false,
            interface: None,
            comment: None,
        }];
        assert!(is_app_allowed(&legacy_rules, &bundled[0]));
        assert_eq!(
            plan_profile_delete_specs(&bundled[0].name, &bundled[0].ports, &legacy_rules),
            vec!["139,445/tcp".to_string()]
        );
    }

    #[test]
    fn test_plan_replace_delete_number_and_parse_interface_comment() {
        // Inserting before or at old_number shifts old rule to old_number + 1
        assert_eq!(plan_replace_delete_number(1, Some(1), "Rule inserted\n"), Some(2));
        assert_eq!(plan_replace_delete_number(5, Some(5), "Rule inserted\n"), Some(6));
        assert_eq!(plan_replace_delete_number(5, Some(2), "Rule inserted\n"), Some(6));
        // Appending or inserting after old_number leaves old rule at old_number
        assert_eq!(plan_replace_delete_number(2, Some(4), "Rule inserted\n"), Some(2));
        assert_eq!(plan_replace_delete_number(2, None, "Rule added\n"), Some(2));
        // In-place update or duplicate skip must NOT delete any rule
        assert_eq!(plan_replace_delete_number(1, Some(1), "Skipping adding existing rule\n"), None);
        assert_eq!(plan_replace_delete_number(1, Some(1), "Rule updated\n"), None);

        // Parsing preserves interface binding and trailing comment
        let out = "\
Status: active

     To                         Action      From
     --                         ------      ----
[ 1] 22/tcp on eth0             ALLOW IN    192.168.1.0/24             # Admin SSH
";
        let st = parse_ufw_status_numbered(out).unwrap();
        assert_eq!(st.rules.len(), 1);
        assert_eq!(st.rules[0].port, "22/tcp");
        assert_eq!(st.rules[0].interface.as_deref(), Some("eth0"));
        assert_eq!(st.rules[0].comment.as_deref(), Some("Admin SSH"));
    }

    #[test]
    fn test_build_default_policy_args_uses_incoming_and_outgoing() {
        assert_eq!(
            build_default_policy_args(Direction::In, Policy::Allow),
            ["default", "allow", "incoming"]
        );
        assert_eq!(
            build_default_policy_args(Direction::In, Policy::Deny),
            ["default", "deny", "incoming"]
        );
        assert_eq!(
            build_default_policy_args(Direction::In, Policy::Reject),
            ["default", "reject", "incoming"]
        );
        assert_eq!(
            build_default_policy_args(Direction::Out, Policy::Allow),
            ["default", "allow", "outgoing"]
        );
        assert_eq!(
            build_default_policy_args(Direction::Out, Policy::Deny),
            ["default", "deny", "outgoing"]
        );
        assert_eq!(
            build_default_policy_args(Direction::Out, Policy::Reject),
            ["default", "reject", "outgoing"]
        );
    }
}
