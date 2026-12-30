use std::collections::HashMap;
use std::io::{BufRead, Write};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use pcap::{Device, Capture};
use etherparse::{PacketHeaders, TransportHeader, NetHeaders};
use procfs::process::all_processes;
use std::net::IpAddr;
use std::str::FromStr;
use dns_lookup::lookup_addr;
use lazy_static::lazy_static;
use serde::{Deserialize, Serialize};

lazy_static! {
    static ref DNS_CACHE: Mutex<HashMap<String, Option<String>>> = Mutex::new(HashMap::new());
}

include!("../ufw/connection_stat.rs");

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum ControlCommand {
    SetResolveDns(bool),
    Shutdown,
}

fn parse_initial_resolve_dns<I, S>(args: I) -> bool
where
    I: IntoIterator<Item = S>,
    S: AsRef<str>,
{
    let mut enabled = false;
    for arg in args.into_iter().skip(1) {
        match arg.as_ref().trim() {
            "--resolve-dns" | "--resolve-dns=1" | "--resolve-dns=true" => enabled = true,
            "--no-resolve-dns" | "--resolve-dns=0" | "--resolve-dns=false" => enabled = false,
            _ => {}
        }
    }
    enabled
}

fn parse_control_command(line: &str) -> Option<ControlCommand> {
    let trimmed = line.trim();
    if trimmed.is_empty() {
        return None;
    }
    if trimmed.eq_ignore_ascii_case("QUIT") || trimmed.eq_ignore_ascii_case("STOP") {
        return Some(ControlCommand::Shutdown);
    }
    if let Some((key, val)) = trimmed.split_once('=') {
        if key.trim().eq_ignore_ascii_case("RESOLVE_DNS") {
            let v = val.trim();
            if v == "1" || v.eq_ignore_ascii_case("true") || v.eq_ignore_ascii_case("on") {
                return Some(ControlCommand::SetResolveDns(true));
            }
            if v == "0" || v.eq_ignore_ascii_case("false") || v.eq_ignore_ascii_case("off") {
                return Some(ControlCommand::SetResolveDns(false));
            }
        }
    }
    None
}

fn apply_dns_enrichment<F>(
    traffic_map: &mut HashMap<(u16, u16, String, String), ConnectionStat>,
    resolve_dns: &AtomicBool,
    cache_mutex: &Mutex<HashMap<String, Option<String>>>,
    mut schedule_lookup: F,
) where
    F: FnMut(String),
{
    if !resolve_dns.load(Ordering::Relaxed) {
        for stat in traffic_map.values_mut() {
            stat.domain_name = None;
        }
        return;
    }

    for stat in traffic_map.values_mut() {
        let ip = stat.remote_ip.clone();
        let mut cache = cache_mutex.lock().unwrap();
        if !cache.contains_key(&ip) {
            cache.insert(ip.clone(), None);
            schedule_lookup(ip.clone());
        }
        stat.domain_name = cache.get(&ip).and_then(|opt| opt.clone());
    }
}

fn main() {
    let initial_resolve_dns = parse_initial_resolve_dns(std::env::args());
    let resolve_dns = Arc::new(AtomicBool::new(initial_resolve_dns));
    let running = Arc::new(AtomicBool::new(true));

    // Read line-based IPC commands on stdin (RESOLVE_DNS=0/1, QUIT) and exit cleanly on EOF.
    {
        let resolve_flag = Arc::clone(&resolve_dns);
        let running_flag = Arc::clone(&running);
        std::thread::spawn(move || {
            let stdin = std::io::stdin();
            for line in stdin.lock().lines() {
                match line {
                    Ok(text) => match parse_control_command(&text) {
                        Some(ControlCommand::SetResolveDns(enabled)) => {
                            resolve_flag.store(enabled, Ordering::SeqCst);
                        }
                        Some(ControlCommand::Shutdown) => {
                            running_flag.store(false, Ordering::SeqCst);
                            break;
                        }
                        None => {}
                    },
                    Err(_) => break,
                }
            }
            running_flag.store(false, Ordering::SeqCst);
        });
    }

    let dns_pool = threadpool::ThreadPool::new(8);
    let device = match Device::lookup() {
        Ok(Some(d)) => d,
        _ => {
            eprintln!("Failed to find default network device");
            return;
        }
    };
    
    let all_devices = pcap::Device::list().unwrap_or_default();
    let mut local_ips: Vec<String> = all_devices.into_iter()
        .flat_map(|d| d.addresses.into_iter().map(|a| a.addr.to_string()))
        .collect();

    // Supplement with IPv6 temporary addresses from /proc/net/if_inet6.
    // pcap::Device::list() may miss privacy-extension temporary addresses,
    // causing outbound IPv6 traffic to be misclassified as inbound.
    if let Ok(inet6) = std::fs::read_to_string("/proc/net/if_inet6") {
        for line in inet6.lines().skip(1) {
            let addr_hex = line.split_whitespace().next().unwrap_or("");
            if addr_hex.len() == 32 {
                if let Some(ipv6) = parse_ipv6_from_hex(addr_hex) {
                    let ip_str = ipv6.to_string();
                    if !local_ips.contains(&ip_str) {
                        local_ips.push(ip_str);
                    }
                }
            }
        }
    }

    let mut cap = match Capture::from_device(device).unwrap().promisc(false).timeout(100).open() {
        Ok(c) => c,
        Err(e) => {
            eprintln!("Failed to open capture, probably needs root: {}", e);
            return;
        }
    };

    let mut traffic_map: HashMap<(u16, u16, String, String), ConnectionStat> = HashMap::new();
    let mut last_tick = Instant::now();

    while running.load(Ordering::Relaxed) {
        match cap.next_packet() {
            Ok(packet) => {
                let len = packet.header.len as u64;
                if let Ok(headers) = PacketHeaders::from_ethernet_slice(packet.data) {
                    let mut src_ip = String::new();
                    let mut dst_ip = String::new();
                    
                    if let Some(net) = headers.net {
                        match net {
                            NetHeaders::Ipv4(h, _) => {
                                src_ip = format!("{}.{}.{}.{}", h.source[0], h.source[1], h.source[2], h.source[3]);
                                dst_ip = format!("{}.{}.{}.{}", h.destination[0], h.destination[1], h.destination[2], h.destination[3]);
                            },
                            NetHeaders::Ipv6(h, _) => {
                                src_ip = std::net::Ipv6Addr::from(h.source).to_string();
                                dst_ip = std::net::Ipv6Addr::from(h.destination).to_string();
                            }
                        }
                    }
                    
                    if let Some(transport) = headers.transport {
                        let (src_port, dst_port, proto) = match transport {
                            TransportHeader::Tcp(h) => (h.source_port, h.destination_port, "TCP"),
                            TransportHeader::Udp(h) => (h.source_port, h.destination_port, "UDP"),
                            _ => continue,
                        };
                        
                        let is_packet_outbound = local_ips.contains(&src_ip);
                        
                        let (local_port, remote_port, remote_ip) = if is_packet_outbound {
                            (src_port, dst_port, dst_ip.clone())
                        } else {
                            (dst_port, src_port, src_ip.clone())
                        };

                        let key = (local_port, remote_port, remote_ip.clone(), proto.to_string());
                        
                        let stat = traffic_map.entry(key).or_insert_with(|| ConnectionStat {
                            pid: None,
                            process_name: "Unknown".to_string(),
                            remote_ip,
                            domain_name: None,
                            local_port,
                            remote_port,
                            protocol: proto.to_string(),
                            direction: if is_packet_outbound { "Outbound".to_string() } else { "Inbound".to_string() },
                            upload_speed: 0,
                            download_speed: 0,
                            total_bytes: 0,
                            total_uploaded: 0,
                            total_downloaded: 0,
                            inactivity_ticks: 0,
                        });

                        stat.total_bytes += len;
                        if local_port == src_port {
                            stat.upload_speed += len;
                            stat.total_uploaded += len;
                        } else {
                            stat.download_speed += len;
                            stat.total_downloaded += len;
                        }
                    }
                }
            },
            Err(pcap::Error::TimeoutExpired) => {},
            Err(_) => break,
        }

        if last_tick.elapsed() >= Duration::from_secs(1) {
            enrich_with_process_info(&mut traffic_map);

            apply_dns_enrichment(&mut traffic_map, &resolve_dns, &DNS_CACHE, |ip_clone| {
                let resolve_flag = Arc::clone(&resolve_dns);
                dns_pool.execute(move || {
                    if !resolve_flag.load(Ordering::Relaxed) {
                        let mut c = DNS_CACHE.lock().unwrap();
                        if matches!(c.get(&ip_clone), Some(None)) {
                            c.remove(&ip_clone);
                        }
                        return;
                    }
                    if let Ok(addr) = IpAddr::from_str(&ip_clone) {
                        if let Ok(domain) = lookup_addr(&addr) {
                            let mut c = DNS_CACHE.lock().unwrap();
                            c.insert(ip_clone, Some(domain));
                        }
                    }
                });
            });

            let snapshot: Vec<ConnectionStat> = traffic_map.values().cloned().collect();
            let mut stdout = std::io::stdout().lock();
            if writeln!(stdout, "{}", serde_json::to_string(&snapshot).unwrap()).is_err()
                || stdout.flush().is_err()
            {
                break;
            }
            
            traffic_map.retain(|_, stat| {
                if stat.upload_speed == 0 && stat.download_speed == 0 {
                    stat.inactivity_ticks += 1;
                } else {
                    stat.inactivity_ticks = 0;
                }
                stat.inactivity_ticks < 10
            });

            for stat in traffic_map.values_mut() {
                stat.upload_speed = 0;
                stat.download_speed = 0;
            }
            
            last_tick = Instant::now();
        }
    }
}

/// Parse a 32-char hex string from /proc/net/if_inet6 into an Ipv6Addr.
fn parse_ipv6_from_hex(hex: &str) -> Option<std::net::Ipv6Addr> {
    let mut addr = [0u16; 8];
    for (i, chunk) in hex.as_bytes().chunks(4).enumerate() {
        if i >= 8 { break; }
        let s = std::str::from_utf8(chunk).ok()?;
        addr[i] = u16::from_str_radix(s, 16).ok()?;
    }
    Some(std::net::Ipv6Addr::from(addr))
}

fn enrich_with_process_info(traffic_map: &mut HashMap<(u16, u16, String, String), ConnectionStat>) {
    let mut port_to_inode: HashMap<u16, u64> = HashMap::new();
    let mut listening_ports: std::collections::HashSet<u16> = std::collections::HashSet::new();

    // TCP: listening ports are definitive — only servers listen.
    // Used to fix direction for connections captured mid-stream where
    // the first packet may not be the initiator's SYN.
    if let Ok(tcp) = procfs::net::tcp() {
        for entry in tcp {
            port_to_inode.insert(entry.local_address.port(), entry.inode);
            if entry.state == procfs::net::TcpState::Listen {
                listening_ports.insert(entry.local_address.port());
            }
        }
    }
    if let Ok(tcp6) = procfs::net::tcp6() {
        for entry in tcp6 {
            port_to_inode.insert(entry.local_address.port(), entry.inode);
            if entry.state == procfs::net::TcpState::Listen {
                listening_ports.insert(entry.local_address.port());
            }
        }
    }
    // UDP: do NOT override direction. UDP has no reliable listen-state
    // indicator (unspecified remote ≠ server), so we keep the first-packet
    // direction from the capture loop.
    if let Ok(udp) = procfs::net::udp() {
        for entry in udp {
            port_to_inode.insert(entry.local_address.port(), entry.inode);
        }
    }
    if let Ok(udp6) = procfs::net::udp6() {
        for entry in udp6 {
            port_to_inode.insert(entry.local_address.port(), entry.inode);
        }
    }

    if port_to_inode.is_empty() { return; }

    let mut inode_to_process = HashMap::new();
    if let Ok(procs) = all_processes() {
        for proc in procs.flatten() {
            if let Ok(fds) = proc.fd() {
                for fd in fds.flatten() {
                    if let procfs::process::FDTarget::Socket(inode) = fd.target {
                        inode_to_process.insert(inode, proc.pid());
                    }
                }
            }
        }
    }

    // Linux default ephemeral port range: 32768–60999.
    // Well-known service ports live below this range.
    const EPHEMERAL_LOW: u16 = 32768;

    for stat in traffic_map.values_mut() {
        // Fix direction: first-packet direction is unreliable when the
        // auditor starts mid-connection (e.g. during a download).
        //
        // TCP: definitive — only servers listen. A port in TcpState::Listen
        //      means an external client connected to us (Inbound). An
        //      ephemeral port means we initiated (Outbound).
        // UDP: heuristic — port range. Ephemeral → well-known = client
        //      (Outbound). Well-known → ephemeral = server (Inbound).
        //      Fall back to first-packet direction if ambiguous.
        if stat.protocol == "TCP" {
            stat.direction = if listening_ports.contains(&stat.local_port) {
                "Inbound".to_string()
            } else {
                "Outbound".to_string()
            };
        } else if stat.protocol == "UDP" {
            let local_is_ephemeral = stat.local_port >= EPHEMERAL_LOW;
            let remote_is_ephemeral = stat.remote_port >= EPHEMERAL_LOW;
            if local_is_ephemeral && !remote_is_ephemeral {
                // We used an ephemeral port to reach a well-known port → client
                stat.direction = "Outbound".to_string();
            } else if !local_is_ephemeral && remote_is_ephemeral {
                // External client used ephemeral port to reach our well-known port → server
                stat.direction = "Inbound".to_string();
            }
            // else: ambiguous (both ephemeral or both well-known) → keep first-packet
        }

        if stat.pid.is_none() {
            if let Some(inode) = port_to_inode.get(&stat.local_port) {
                if let Some(pid) = inode_to_process.get(inode) {
                    stat.pid = Some(*pid);
                    if let Ok(proc) = procfs::process::Process::new(*pid) {
                        let exe = proc.exe().ok();
                        let comm = proc.stat().ok().map(|s| s.comm);
                        let cmdline = proc.cmdline().ok();
                        stat.process_name = extract_process_name(
                            exe.as_deref(),
                            comm.as_deref(),
                            cmdline.as_deref(),
                        );
                    }
                }
            }
        }
    }
}

/// Extract a short, clean process name for display.
///
/// Chromium/Electron subprocesses often rewrite `/proc/<pid>/cmdline` into a
/// single space-separated string containing flags with paths such as
/// `--gpu-device=/dev/dri/renderD128`. Calling `Path::file_name` directly on
/// `cmdline[0]` would then slice after `/dev/dri/` and return hundreds of
/// characters of flags. Prefer `/proc/<pid>/exe` basename first, then
/// `/proc/<pid>/stat` `comm`, and finally the first whitespace-delimited token
/// of `cmdline[0]`.
fn extract_process_name(
    exe_path: Option<&std::path::Path>,
    comm: Option<&str>,
    cmdline: Option<&[String]>,
) -> String {
    if let Some(name) = exe_path
        .and_then(|p| p.file_name())
        .map(|n| n.to_string_lossy())
    {
        let cleaned = name.strip_suffix(" (deleted)").unwrap_or(&name).trim();
        if !cleaned.is_empty() {
            return cleaned.to_string();
        }
    }

    if let Some(c) = comm.map(str::trim).filter(|c| !c.is_empty()) {
        return c.to_string();
    }

    if let Some(first_tok) = cmdline
        .and_then(|cmd| cmd.first())
        .and_then(|arg| arg.split_whitespace().next())
    {
        if let Some(base) = std::path::Path::new(first_tok)
            .file_name()
            .map(|n| n.to_string_lossy())
            .filter(|n| !n.is_empty())
        {
            return base.to_string();
        }
    }

    "Unknown".to_string()
}

#[cfg(test)]
mod tests {
    use super::{
        apply_dns_enrichment, extract_process_name, parse_control_command,
        parse_initial_resolve_dns, ConnectionStat, ControlCommand,
    };
    use std::collections::HashMap;
    use std::path::Path;
    use std::sync::atomic::AtomicBool;
    use std::sync::Mutex;

    fn sample_stat(ip: &str) -> ConnectionStat {
        ConnectionStat {
            pid: Some(1234),
            process_name: "firefox".to_string(),
            remote_ip: ip.to_string(),
            domain_name: Some("cached.example".to_string()),
            local_port: 54321,
            remote_port: 443,
            protocol: "TCP".to_string(),
            direction: "Outbound".to_string(),
            upload_speed: 100,
            download_speed: 200,
            total_bytes: 300,
            total_uploaded: 100,
            total_downloaded: 200,
            inactivity_ticks: 0,
        }
    }

    #[test]
    fn initial_resolve_dns_defaults_to_disabled_and_parses_flags() {
        assert!(!parse_initial_resolve_dns(["ufwall-auditor"]));
        assert!(!parse_initial_resolve_dns(["ufwall-auditor", "--no-resolve-dns"]));
        assert!(parse_initial_resolve_dns(["ufwall-auditor", "--resolve-dns"]));
        assert!(parse_initial_resolve_dns(["ufwall-auditor", "--resolve-dns=true"]));
        assert!(!parse_initial_resolve_dns([
            "ufwall-auditor",
            "--resolve-dns",
            "--no-resolve-dns",
        ]));
    }

    #[test]
    fn parses_stdin_control_commands() {
        assert_eq!(
            parse_control_command("RESOLVE_DNS=1\n"),
            Some(ControlCommand::SetResolveDns(true))
        );
        assert_eq!(
            parse_control_command("resolve_dns = off"),
            Some(ControlCommand::SetResolveDns(false))
        );
        assert_eq!(
            parse_control_command("QUIT"),
            Some(ControlCommand::Shutdown)
        );
        assert_eq!(parse_control_command("   "), None);
        assert_eq!(parse_control_command("UNKNOWN=1"), None);
    }

    #[test]
    fn dns_enrichment_never_schedules_lookups_when_disabled() {
        let mut map = HashMap::new();
        map.insert(
            (54321, 443, "93.184.216.34".to_string(), "TCP".to_string()),
            sample_stat("93.184.216.34"),
        );
        let flag = AtomicBool::new(false);
        let cache = Mutex::new(HashMap::new());
        let mut scheduled = Vec::new();

        apply_dns_enrichment(&mut map, &flag, &cache, |ip| scheduled.push(ip));

        assert!(scheduled.is_empty(), "No PTR lookup may be scheduled when disabled");
        assert!(cache.lock().unwrap().is_empty());
        assert_eq!(
            map.values().next().unwrap().domain_name,
            None,
            "Cached domain_name must be cleared when disabled"
        );
    }

    #[test]
    fn dns_enrichment_schedules_once_and_populates_when_enabled() {
        let mut map = HashMap::new();
        let key = (54321, 443, "93.184.216.34".to_string(), "TCP".to_string());
        map.insert(key.clone(), sample_stat("93.184.216.34"));
        let flag = AtomicBool::new(true);
        let cache = Mutex::new(HashMap::new());
        let mut scheduled = Vec::new();

        apply_dns_enrichment(&mut map, &flag, &cache, |ip| scheduled.push(ip));
        assert_eq!(scheduled, vec!["93.184.216.34".to_string()]);
        assert_eq!(map.get(&key).unwrap().domain_name, None);

        // Simulate background PTR resolution completing
        cache
            .lock()
            .unwrap()
            .insert("93.184.216.34".to_string(), Some("example.com".to_string()));
        apply_dns_enrichment(&mut map, &flag, &cache, |ip| scheduled.push(ip));
        assert_eq!(scheduled.len(), 1, "Cached IP must not trigger duplicate lookup");
        assert_eq!(
            map.get(&key).unwrap().domain_name.as_deref(),
            Some("example.com")
        );
    }

    #[test]
    fn prefers_exe_basename_over_chromium_flattened_cmdline() {
        let cmdline = vec![
            "/opt/google/chrome/chrome --type=utility --gpu-device=/dev/dri/renderD128 --crashpad-handler-pid=12345".to_string(),
        ];
        let name = extract_process_name(
            Some(Path::new("/opt/google/chrome/chrome")),
            Some("chrome"),
            Some(&cmdline),
        );
        assert_eq!(name, "chrome");
    }

    #[test]
    fn strips_deleted_suffix_from_exe_basename() {
        let name = extract_process_name(
            Some(Path::new("/usr/lib/firefox/firefox (deleted)")),
            Some("firefox"),
            None,
        );
        assert_eq!(name, "firefox");
    }

    #[test]
    fn falls_back_to_comm_when_exe_unavailable() {
        let cmdline = vec![
            "/usr/share/code/code --gpu-device=/dev/dri/renderD128 --pid=9".to_string(),
        ];
        let name = extract_process_name(None, Some("code"), Some(&cmdline));
        assert_eq!(name, "code");
    }

    #[test]
    fn splits_whitespace_in_cmdline_fallback() {
        let cmdline = vec![
            "/opt/electron/app --type=renderer --gpu-device=/dev/dri/renderD128 --lang=en-US".to_string(),
        ];
        let name = extract_process_name(None, None, Some(&cmdline));
        assert_eq!(name, "app");
    }

    #[test]
    fn returns_unknown_when_all_sources_empty() {
        let empty: Vec<String> = vec!["".to_string()];
        assert_eq!(extract_process_name(None, None, None), "Unknown");
        assert_eq!(extract_process_name(None, Some("  "), Some(&empty)), "Unknown");
    }
}
