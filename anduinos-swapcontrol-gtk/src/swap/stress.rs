//! Memory stress-test backend.
//!
//! Allocates chunks filled with deterministic realistic-entropy pages on a
//! background thread to simulate memory pressure. Every 4 KiB page receives
//! mixed pseudo-random and low-entropy data (~2:1 compressibility) so physical
//! RAM and ZRAM/swap are exercised without zero-page or KSM deduplication.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

/// Progress event sent from the allocation thread to the UI.
#[allow(dead_code)]
pub enum StressEvent {
    Progress {
        allocated_bytes: u64,
        target_bytes: u64,
        elapsed: Duration,
    },
    Result(StressTestResult),
}

/// Final outcome of a stress-test run.
pub struct StressTestResult {
    pub target_bytes: u64,
    pub peak_allocated_bytes: u64,
    pub duration: Duration,
    pub cancelled: bool,
    pub error: Option<String>,
}

/// Chunk size for each allocation step — small enough that UI updates
/// are smooth, large enough that overhead is negligible.
const CHUNK_SIZE: usize = 16 * 1024 * 1024; // 16 MiB
const PAGE_SIZE: usize = 4096;

#[inline]
fn splitmix64(state: &mut u64) -> u64 {
    *state = state.wrapping_add(0x9E37_79B9_7F4A_7C15);
    let mut z = *state;
    z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
    z ^ (z >> 31)
}

/// Fill each 4 KiB page with 2 KiB of deterministic pseudo-random data and
/// 2 KiB of zeros so every page is distinct (~2:1 realistic compressibility),
/// defeating zero-page dedup, KSM same-page merging, and ZRAM 100:1 collapse.
pub(crate) fn fill_realistic_chunk(chunk: &mut [u8], chunk_index: u64) {
    let mut state = chunk_index
        .wrapping_mul(0xD1B5_4A32_D192_ED03)
        .wrapping_add(0x9E37_79B9_7F4A_7C15);
    for page in chunk.chunks_mut(PAGE_SIZE) {
        let random_len = page.len().min(PAGE_SIZE / 2);
        let (high_entropy, low_entropy) = page.split_at_mut(random_len);
        for word in high_entropy.chunks_exact_mut(8) {
            word.copy_from_slice(&splitmix64(&mut state).to_le_bytes());
        }
        let rem = high_entropy.len() % 8;
        if rem > 0 {
            let tail = splitmix64(&mut state).to_le_bytes();
            let start = high_entropy.len() - rem;
            high_entropy[start..].copy_from_slice(&tail[..rem]);
        }
        low_entropy.fill(0);
    }
}

/// Run a memory stress test on the **calling thread**.
///
/// # Arguments
/// * `target_bytes`   – total bytes to allocate.
/// * `max_hold_seconds` – how long to hold the peak allocation before freeing.
/// * `growth_rate`    – desired allocation speed in **bytes per second**
///                      (e.g. `2_000_000_000` for 2 GiB/s).
/// * `cancel`         – shared flag; when `true` the test aborts cleanly.
/// * `sender`         – channel for progress and final‑result events.
pub fn run_stress_test(
    target_bytes: u64,
    max_hold_seconds: f64,
    growth_rate: u64,
    cancel: Arc<AtomicBool>,
    sender: async_channel::Sender<StressEvent>,
) {
    // ── Guards ──────────────────────────────────────────────────────
    if target_bytes == 0 {
        let _ = sender.send_blocking(StressEvent::Result(StressTestResult {
            target_bytes: 0,
            peak_allocated_bytes: 0,
            duration: Duration::ZERO,
            cancelled: false,
            error: Some("Target size is zero".into()),
        }));
        return;
    }

    if growth_rate == 0 {
        let _ = sender.send_blocking(StressEvent::Result(StressTestResult {
            target_bytes,
            peak_allocated_bytes: 0,
            duration: Duration::ZERO,
            cancelled: false,
            error: Some("Growth rate is zero".into()),
        }));
        return;
    }

    // ── Timing ──────────────────────────────────────────────────────
    let delay_per_chunk = Duration::from_secs_f64(CHUNK_SIZE as f64 / growth_rate as f64);
    let start = Instant::now();

    // ── Phase 1: Allocation ─────────────────────────────────────────
    let mut chunks: Vec<Vec<u8>> = Vec::new();
    let mut total: u64 = 0;

    while total < target_bytes {
        // Honour cancellation
        if cancel.load(Ordering::Relaxed) {
            drop(chunks);
            let _ = sender.send_blocking(StressEvent::Result(StressTestResult {
                target_bytes,
                peak_allocated_bytes: total,
                duration: start.elapsed(),
                cancelled: true,
                error: None,
            }));
            return;
        }

        let size = (CHUNK_SIZE as u64).min(target_bytes - total) as usize;

        // Fill every 4 KiB page with deterministic ~2:1 realistic-entropy data
        // so physical RAM and ZRAM/swap are genuinely pressured without
        // zero-page dedup, KSM same-page merging, or ZRAM collapse.
        let mut chunk: Vec<u8> = vec![0u8; size];
        fill_realistic_chunk(&mut chunk, chunks.len() as u64);
        total += size as u64;
        chunks.push(chunk);

        // Report progress (fire-and-forget; dropping is fine when the
        // channel is full — the UI will catch up on the next event).
        let _ = sender.try_send(StressEvent::Progress {
            allocated_bytes: total,
            target_bytes,
            elapsed: start.elapsed(),
        });

        // Pace the allocation
        if total < target_bytes {
            std::thread::sleep(delay_per_chunk);
        }
    }

    let peak = total;

    // ── Phase 2: Hold ───────────────────────────────────────────────
    let hold_deadline = Instant::now() + Duration::from_secs_f64(max_hold_seconds);
    while Instant::now() < hold_deadline {
        if cancel.load(Ordering::Relaxed) {
            drop(chunks);
            let _ = sender.send_blocking(StressEvent::Result(StressTestResult {
                target_bytes,
                peak_allocated_bytes: peak,
                duration: start.elapsed(),
                cancelled: true,
                error: None,
            }));
            return;
        }
        std::thread::sleep(Duration::from_millis(100));
    }

    // ── Phase 3: Release ────────────────────────────────────────────
    // Brief pause so the UI has a moment to show 100 % before memory
    // visibly drops.
    std::thread::sleep(Duration::from_millis(300));
    drop(chunks);

    let _ = sender.send_blocking(StressEvent::Result(StressTestResult {
        target_bytes,
        peak_allocated_bytes: peak,
        duration: start.elapsed(),
        cancelled: false,
        error: None,
    }));
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fill_realistic_chunk_produces_distinct_half_entropy_pages() {
        let mut c0 = vec![0u8; PAGE_SIZE * 4];
        let mut c1 = vec![0u8; PAGE_SIZE * 4];
        fill_realistic_chunk(&mut c0, 0);
        fill_realistic_chunk(&mut c1, 1);

        // Adjacent pages and chunks must be non-zero and distinct
        let p0 = &c0[0..PAGE_SIZE];
        let p1 = &c0[PAGE_SIZE..PAGE_SIZE * 2];
        let p_other = &c1[0..PAGE_SIZE];
        assert_ne!(p0, p1);
        assert_ne!(p0, p_other);

        // First half is high-entropy non-zero; second half is zero (~2:1 compressibility)
        assert!(p0[..PAGE_SIZE / 2].iter().any(|&b| b != 0));
        assert!(p0[PAGE_SIZE / 2..].iter().all(|&b| b == 0));

        // Verify distinct byte values in high-entropy half (well above degenerate 1-byte pattern)
        let mut seen = [false; 256];
        for &b in &p0[..PAGE_SIZE / 2] {
            seen[b as usize] = true;
        }
        let unique_bytes = seen.iter().filter(|&&v| v).count();
        assert!(unique_bytes > 240, "expected high entropy, got {unique_bytes} unique bytes");
    }
}
