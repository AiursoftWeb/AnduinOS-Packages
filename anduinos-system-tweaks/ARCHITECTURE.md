# `anduinos-system-tweaks` — Architecture & Policy Notes

## Scope

`anduinos-system-tweaks` ships desktop-only runtime kernel, I/O, systemd, and
`tmpfiles.d` tuning drop-ins. It `Conflicts`/`Replaces`
`anduinos-system-tweaks-server` so headless/server workloads stay isolated from
interactive desktop defaults.

Sysctl precedence is strictly layered by filename:

```text
95-*.conf / 99-*.conf             ← local administrator overrides
90-anduinos-swapcontrol.conf      ← Virtual Memory Control GUI override
70-anduinos-swap.conf             ← anduinos-swap-config (vm.swappiness=100, page-cluster=0)
60-anduinos-tweaks.conf           ← this package (desktop baseline)
10-* .. 55-*.conf                 ← Ubuntu / GNOME / systemd upstream defaults
```

All non-sysctl drop-ins live under `/usr/lib/` (`udev/rules.d`,
`modules-load.d`, `tmpfiles.d`, `systemd/user.conf.d`,
`systemd/journald.conf.d`, and low-priority maintenance service drop-ins) so
administrators can override or mask any individual rule cleanly under `/etc/`.

## Deliberate Non-Goal: MGLRU `min_ttl_ms` Stays at `0`

Ubuntu 26.04/26.10 kernels enable Multi-Gen LRU (`/sys/kernel/mm/lru_gen/enabled = 0x0007`)
while keeping `/sys/kernel/mm/lru_gen/min_ttl_ms` at `0` (disabled). Do **not**
add a `tmpfiles.d` drop-in setting `min_ttl_ms = 1000` (or `500`) to mimic
ChromeOS or other desktop distributions.

### Kernel Mechanics (`mm/vmscan.c`)

In mainline `lru_gen_age_node()`, `kswapd` checks every sizable `mem_cgroup` not
currently below `memory.min`. If every unprotected `mem_cgroup` has its oldest
evictable generation younger than `min_ttl_ms`, `kswapd0` immediately calls the
**global single-PID kernel OOM killer** (`out_of_memory()`), bypassing
`systemd-oomd` and preempting remaining disk-swap capacity. As
`Documentation/admin-guide/mm/multigen_lru.rst` notes, `min_ttl_ms` is intended
primarily for desktop/laptop users who **do not** run `oomd`.

### Controlled KVM Benchmark Evidence (2026-12-25)

Tested on a 4 vCPU / 4 GiB RAM (`3.8 GiB` usable) KVM guest running AnduinOS
2.1.1 (`Linux 7.3.0-23-generic`, `1.9 GiB` LZ4 Zram + `5 GiB` disk swap, GNOME
50, `anduinos-uresourced` locking `session.slice` `MemoryMin=250 MiB`,
`systemd-oomd` monitoring `app.slice`/`background.slice`, and a `session.slice`
probe pinging `org.gnome.Shell` over D-Bus every 100 ms; idle baseline `0.70 ms`):

| Workload | `min_ttl_ms = 0` (default) | `min_ttl_ms = 500` | `min_ttl_ms = 1000` |
| --- | --- | --- | --- |
| **4-core runaway thrash** (`4 × 1.5 GiB` incompressible) | Survived (`94s`); GNOME P95 `1.96 ms`, max `1029 ms` (no lockup) | Kernel OOM at `4.10s`; max `370 ms` | Kernel OOM at `3.15s`; max `756 ms` |
| **Multi-process leak vs. innocent IDE** (equal GNOME `oom_score_adj=200`: `1 × 1.4 GiB` calm IDE vs. `10 × 460 MiB` leaking browser) | **Innocent IDE survived**; GNOME P95 `2.67 ms`, max `26.9 ms` | **Killed innocent IDE first (`3.01s`)** before touching browser | **Killed innocent IDE in `1.60s`** while all 10 leaking browser workers kept running |
| **SwapControl Stress Test at `150%` RAM** (`5.8 GiB`, default `2.0 GB/s`, `3s` hold) | **Completed smoothly (`11.0s`)** using Zram + `2.85 GiB` disk swap; GNOME max `9.38 ms` | **Premature kernel OOM at `2.98s`** with `~4 GiB` disk swap still free (PSI full `1.98%`) | **Premature kernel OOM at `2.89s`** with `~4.1 GiB` disk swap still free (PSI full `4.10%`) |

Key regressions observed when `min_ttl_ms > 0`:

1. **Wrong-victim kills in multi-process workloads:** Because `out_of_memory()`
   scores individual PIDs (`oom_badness()`) rather than cgroup totals, a single
   innocent IDE/VM (`1.4 GiB`) is terminated ahead of a multi-process browser
   leaking `4.6 GiB` across 10 workers.
2. **GNOME `oom_score_adj=200` collateral damage:** GNOME desktop apps launched
   in `.scope` units carry `oom_score_adj=200`, while terminal/background jobs
   run at `0`. Under `min_ttl_ms=1000`, `kswapd0` killed an idle desktop GUI
   process (`52 KiB` anon-rss, `oom_score_adj=200`) ahead of background
   allocators.
3. **Premature OOM ignoring available disk swap:** Fast legitimate allocations
   (`~2 GB/s`, including AnduinOS's own `anduinos-swapcontrol-gtk` Stress Test
   above 100% RAM) fill physical RAM faster than `min_ttl_ms` allows pages to
   age and are killed immediately despite gigabytes of free disk swap and
   `<5%` memory PSI.

### Policy

Keep `/sys/kernel/mm/lru_gen/min_ttl_ms` at `0` (matching Ubuntu and Fedora
Workstation). Desktop responsiveness under memory pressure is owned by the
existing `anduinos-uresourced` (`session.slice` `MemoryMin`) + Zram +
`systemd-oomd` stack. Re-evaluate only if mainline MGLRU introduces
cgroup-scoped OOM selection rather than global single-PID `out_of_memory()`.

## Deliberate Non-Goal: `kernel.nmi_watchdog` Stays at `1`

Do **not** add `kernel.nmi_watchdog = 0` to `60-anduinos-tweaks.conf` to chase
PowerTOP "Good" flags or mimic desktop tuning scripts.

- **Does not wake idle CPUs from deep C-states:** In mainline
  `kernel/watchdog_perf.c`, the x86 hard-lockup detector counts **unhalted CPU
  cycles** via PMU—the counter pauses when cores enter C1–C10 idle states. On a
  20-thread workstation (`ms`, 4+ days uptime), `/proc/interrupts` recorded
  only **1 NMI in 5 seconds across all 20 CPUs** (averaging 1 NMI every 4–20
  minutes per core vs. 20,000+ regular timer interrupts). Modern Intel/AMD idle
  power savings are negligible (~0–0.1 W).
- **Preserves hard-lockup diagnostics with zero reboot risk:** Ubuntu ships
  `kernel.hardlockup_panic = 0`, so the NMI watchdog logs stack traces if a
  GPU/Wi-Fi driver or spinlock freezes a core with interrupts disabled, without
  forcing a reboot. Disabling it leaves only `soft_watchdog`, turning hard
  lockups into silent hangs with empty journals.
- **Cross-architecture hygiene:** `anduinos-system-tweaks` is `Architecture:
  all`; `/proc/sys/kernel/nmi_watchdog` does not exist on ARM64 or PMU-less
  guests (and KVM guests already default to `0` in mainline Linux).

Keep the upstream default `1` (matching Ubuntu, Fedora, Pop!_OS, and Zorin OS).
Developers who need every hardware PMU counter for `perf` can override locally
in `/etc/sysctl.d/95-custom-watchdog.conf` with `-kernel.nmi_watchdog = 0`.

## AppArmor Unprivileged User Namespaces (`kernel.apparmor_restrict_unprivileged_userns`)

`60-anduinos-tweaks.conf` sets `kernel.apparmor_restrict_unprivileged_userns = 0`
on desktop installations so Electron applications, AppImages, and unprivileged
sandboxed browsers run without failing on AppArmor user-namespace restrictions.

Server installations using `anduinos-system-tweaks-server` explicitly keep
`kernel.apparmor_restrict_unprivileged_userns = 1` to retain Ubuntu's stricter
unprivileged user-namespace restriction.
