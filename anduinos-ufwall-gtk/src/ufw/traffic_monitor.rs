use serde::{Deserialize, Serialize};
use std::io::{BufRead, BufReader, Write};
use std::process::{ChildStdin, Command, Stdio};
use std::sync::{Arc, Mutex};

use crate::i18n::i18n;

include!("connection_stat.rs");

struct MonitorControl {
    resolve_dns: bool,
    stopped: bool,
    stdin: Option<ChildStdin>,
}

#[derive(Clone)]
pub struct TrafficMonitorHandle {
    control: Arc<Mutex<MonitorControl>>,
}

impl TrafficMonitorHandle {
    pub fn set_resolve_dns(&self, enabled: bool) {
        let mut guard = self.control.lock().unwrap();
        guard.resolve_dns = enabled;
        if let Some(stdin) = guard.stdin.as_mut() {
            let cmd = if enabled {
                "RESOLVE_DNS=1\n"
            } else {
                "RESOLVE_DNS=0\n"
            };
            let _ = stdin.write_all(cmd.as_bytes());
            let _ = stdin.flush();
        }
    }

    pub fn stop(&self) {
        let mut guard = self.control.lock().unwrap();
        guard.stopped = true;
        if let Some(mut stdin) = guard.stdin.take() {
            let _ = stdin.write_all(b"QUIT\n");
            let _ = stdin.flush();
        }
    }
}

pub struct TrafficMonitor {}

impl TrafficMonitor {
    pub fn start_monitoring(
        sender: async_channel::Sender<Result<Vec<ConnectionStat>, String>>,
        initial_resolve_dns: bool,
    ) -> TrafficMonitorHandle {
        let control = Arc::new(Mutex::new(MonitorControl {
            resolve_dns: initial_resolve_dns,
            stopped: false,
            stdin: None,
        }));
        let control_for_thread = Arc::clone(&control);

        std::thread::spawn(move || {
            // Find ufwall-auditor path
            let mut auditor_path = std::env::current_exe()
                .unwrap_or_default()
                .parent()
                .unwrap_or(std::path::Path::new(""))
                .join("ufwall-auditor");

            if !auditor_path.exists() {
                auditor_path = std::path::PathBuf::from("/usr/libexec/ufwall-gtk/ufwall-auditor");
            }
            if !auditor_path.exists() {
                auditor_path = std::path::PathBuf::from("ufwall-auditor"); // fallback to PATH
            }

            let spawn_resolve_dns = {
                let guard = control_for_thread.lock().unwrap();
                if guard.stopped {
                    return;
                }
                guard.resolve_dns
            };

            let dns_arg = if spawn_resolve_dns {
                "--resolve-dns"
            } else {
                "--no-resolve-dns"
            };

            let mut child = match Command::new(&auditor_path)
                .arg(dns_arg)
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .stderr(Stdio::inherit())
                .spawn()
            {
                Ok(c) => c,
                Err(e) => {
                    let _ = sender.send_blocking(Err(format!(
                        "{}: {}. {}",
                        i18n("Failed to start ufwall-auditor"),
                        e,
                        i18n("Is it installed?")
                    )));
                    return;
                }
            };

            let child_stdin = child.stdin.take();
            {
                let mut guard = control_for_thread.lock().unwrap();
                if guard.stopped {
                    drop(child_stdin);
                    let _ = child.kill();
                    let _ = child.wait();
                    return;
                }
                guard.stdin = child_stdin;
                if guard.resolve_dns != spawn_resolve_dns {
                    let cmd = if guard.resolve_dns {
                        "RESOLVE_DNS=1\n"
                    } else {
                        "RESOLVE_DNS=0\n"
                    };
                    if let Some(stdin) = guard.stdin.as_mut() {
                        let _ = stdin.write_all(cmd.as_bytes());
                        let _ = stdin.flush();
                    }
                }
            }

            if let Some(stdout) = child.stdout.take() {
                let reader = BufReader::new(stdout);
                for line in reader.lines() {
                    if control_for_thread.lock().unwrap().stopped {
                        break;
                    }
                    match line {
                        Ok(l) => {
                            if let Ok(stats) = serde_json::from_str::<Vec<ConnectionStat>>(&l) {
                                if sender.send_blocking(Ok(stats)).is_err() {
                                    break;
                                }
                            }
                        }
                        Err(_) => break,
                    }
                }
            }

            {
                let mut guard = control_for_thread.lock().unwrap();
                guard.stdin.take();
            }
            let _ = child.kill();
            let _ = child.wait();
        });

        TrafficMonitorHandle { control }
    }
}
