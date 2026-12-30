use std::io::Read;
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::sync::atomic::{AtomicU64, Ordering};

use crate::ui::history::model::{is_likely_text, is_previewable_image};

pub const MAX_IMAGE_PREVIEW_BYTES: u64 = 32 * 1024 * 1024;
pub const MAX_TEXT_PREVIEW_BYTES: usize = 64 * 1024;
pub const MAX_TEXT_PREVIEW_LINES: usize = 140;

#[derive(Debug, Clone, Eq, PartialEq)]
pub enum PreviewContent {
    Image { bytes: Vec<u8> },
    Text { text: String, truncated: bool },
    TooLarge { limit_bytes: u64 },
    Unsupported,
}

/// Read bounded preview bytes from an already-authorized read-only file handle.
pub fn load_preview_from_reader(
    name: &str,
    reported_size: u64,
    reader: &mut impl Read,
) -> anyhow::Result<PreviewContent> {
    if is_previewable_image(name) {
        if reported_size > MAX_IMAGE_PREVIEW_BYTES {
            return Ok(PreviewContent::TooLarge {
                limit_bytes: MAX_IMAGE_PREVIEW_BYTES,
            });
        }
        let cap = (MAX_IMAGE_PREVIEW_BYTES + 1) as usize;
        let mut bytes = Vec::with_capacity((reported_size as usize).min(2 * 1024 * 1024));
        reader.take(cap as u64).read_to_end(&mut bytes)?;
        if bytes.len() as u64 > MAX_IMAGE_PREVIEW_BYTES {
            return Ok(PreviewContent::TooLarge {
                limit_bytes: MAX_IMAGE_PREVIEW_BYTES,
            });
        }
        return Ok(PreviewContent::Image { bytes });
    }

    // Attempt safe text preview for known text files or small UTF-8 files without extension.
    let probe_limit = (MAX_TEXT_PREVIEW_BYTES + 1) as u64;
    let mut raw = Vec::with_capacity(MAX_TEXT_PREVIEW_BYTES.min(8192));
    reader.take(probe_limit).read_to_end(&mut raw)?;
    let byte_truncated = raw.len() > MAX_TEXT_PREVIEW_BYTES;
    if byte_truncated {
        raw.truncate(MAX_TEXT_PREVIEW_BYTES);
    }

    if raw.is_empty() {
        return if is_likely_text(name) {
            Ok(PreviewContent::Text {
                text: String::new(),
                truncated: false,
            })
        } else {
            Ok(PreviewContent::Unsupported)
        };
    }

    if looks_binary(&raw) {
        return Ok(PreviewContent::Unsupported);
    }

    let valid_text = decode_utf8_prefix(&raw, byte_truncated);
    let Some(decoded) = valid_text else {
        return Ok(PreviewContent::Unsupported);
    };

    let mut lines = Vec::new();
    let mut line_truncated = false;
    for (idx, line) in decoded.lines().enumerate() {
        if idx >= MAX_TEXT_PREVIEW_LINES {
            line_truncated = true;
            break;
        }
        lines.push(line);
    }
    Ok(PreviewContent::Text {
        text: lines.join("\n"),
        truncated: byte_truncated || line_truncated,
    })
}

/// Safely read a local regular image file for side-by-side visual comparison
/// without following symlinks or blocking on special files.
pub fn load_local_image_bytes(path: &Path) -> Option<Vec<u8>> {
    let file = std::fs::OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_CLOEXEC | libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)
        .ok()?;
    let meta = file.metadata().ok()?;
    if !meta.is_file() || meta.len() > MAX_IMAGE_PREVIEW_BYTES {
        return None;
    }
    let cap = (MAX_IMAGE_PREVIEW_BYTES + 1) as usize;
    let mut bytes = Vec::with_capacity((meta.len() as usize).min(2 * 1024 * 1024));
    file.take(cap as u64).read_to_end(&mut bytes).ok()?;
    if bytes.len() as u64 > MAX_IMAGE_PREVIEW_BYTES {
        return None;
    }
    Some(bytes)
}

pub(crate) fn looks_binary(bytes: &[u8]) -> bool {
    let sample = &bytes[..bytes.len().min(8192)];
    if sample.contains(&0) {
        return true;
    }
    let suspicious = sample
        .iter()
        .filter(|&&b| b < 0x09 || (b > 0x0D && b < 0x20 && b != 0x1B))
        .count();
    suspicious * 20 > sample.len()
}

fn decode_utf8_prefix(bytes: &[u8], allow_incomplete_tail: bool) -> Option<String> {
    match std::str::from_utf8(bytes) {
        Ok(text) => Some(text.to_string()),
        Err(error) => {
            if allow_incomplete_tail && error.error_len().is_none() {
                let valid = &bytes[..error.valid_up_to()];
                std::str::from_utf8(valid).ok().map(ToOwned::to_owned)
            } else {
                None
            }
        }
    }
}

/// Manages private read-only temporary copies exported for "Open Temporary Copy"
/// and deletes them automatically when the Time Machine window closes.
#[derive(Default)]
pub struct TempPreviewGuard {
    root: Mutex<Option<PathBuf>>,
}

impl TempPreviewGuard {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn write_readonly_copy(
        &self,
        name: &str,
        source: &mut impl Read,
    ) -> anyhow::Result<PathBuf> {
        let dir = self.ensure_dir()?;
        let safe_leaf = sanitize_preview_leaf(name);
        static COUNTER: AtomicU64 = AtomicU64::new(0);
        let seq = COUNTER.fetch_add(1, Ordering::Relaxed);
        let subdir = dir.join(format!("item-{seq}"));
        std::fs::DirBuilder::new().mode(0o700).create(&subdir)?;
        let target = subdir.join(safe_leaf);
        let mut output = std::fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .custom_flags(libc::O_CLOEXEC | libc::O_NOFOLLOW)
            .open(&target)?;
        std::io::copy(source, &mut output)?;
        output.sync_all()?;
        drop(output);
        let mut perms = std::fs::metadata(&target)?.permissions();
        perms.set_mode(0o400);
        std::fs::set_permissions(&target, perms)?;
        Ok(target)
    }

    pub fn cleanup(&self) {
        if let Ok(mut guard) = self.root.lock()
            && let Some(dir) = guard.take()
        {
            make_tree_writable_for_cleanup(&dir);
            let _ = std::fs::remove_dir_all(&dir);
        }
    }

    fn ensure_dir(&self) -> anyhow::Result<PathBuf> {
        let mut guard = self
            .root
            .lock()
            .map_err(|_| anyhow::anyhow!("Temporary preview state lock poisoned"))?;
        if let Some(existing) = guard.as_ref()
            && existing.is_dir()
        {
            return Ok(existing.clone());
        }
        static DIR_SEQ: AtomicU64 = AtomicU64::new(0);
        for _ in 0..128 {
            let seq = DIR_SEQ.fetch_add(1, Ordering::Relaxed);
            let candidate = std::env::temp_dir().join(format!(
                "anduinos-btrfs-preview-{}-{seq}",
                std::process::id()
            ));
            match std::fs::DirBuilder::new().mode(0o700).create(&candidate) {
                Ok(()) => {
                    *guard = Some(candidate.clone());
                    return Ok(candidate);
                }
                Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => continue,
                Err(error) => return Err(error.into()),
            }
        }
        anyhow::bail!("Could not allocate temporary preview directory")
    }
}

impl Drop for TempPreviewGuard {
    fn drop(&mut self) {
        self.cleanup();
    }
}

fn sanitize_preview_leaf(name: &str) -> String {
    let base = Path::new(name)
        .file_name()
        .and_then(|v| v.to_str())
        .unwrap_or("preview-file");
    let cleaned: String = base
        .chars()
        .filter(|&c| c != '/' && c != '\0' && !c.is_control())
        .collect();
    if cleaned.is_empty() || cleaned == "." || cleaned == ".." {
        "preview-file".to_string()
    } else {
        cleaned
    }
}

fn make_tree_writable_for_cleanup(path: &Path) {
    if let Ok(entries) = std::fs::read_dir(path) {
        for entry in entries.flatten() {
            let child = entry.path();
            if child.is_dir() {
                make_tree_writable_for_cleanup(&child);
            } else if let Ok(meta) = std::fs::metadata(&child) {
                let mut perms = meta.permissions();
                perms.set_mode(0o600);
                let _ = std::fs::set_permissions(&child, perms);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_images_larger_than_preview_limit() {
        let mut cursor = std::io::Cursor::new(b"not-used");
        let result =
            load_preview_from_reader("huge.png", MAX_IMAGE_PREVIEW_BYTES + 1, &mut cursor).unwrap();
        assert_eq!(
            result,
            PreviewContent::TooLarge {
                limit_bytes: MAX_IMAGE_PREVIEW_BYTES
            }
        );
    }

    #[test]
    fn detects_utf8_text_and_rejects_binary_nul_bytes() {
        let mut text = std::io::Cursor::new(b"# Heading\nLine 2\n");
        let res = load_preview_from_reader("notes.md", 17, &mut text).unwrap();
        assert_eq!(
            res,
            PreviewContent::Text {
                text: "# Heading\nLine 2".to_string(),
                truncated: false
            }
        );

        let mut binary = std::io::Cursor::new(b"\x7fELF\x00\x01\x02\x03");
        let res_bin = load_preview_from_reader("program.bin", 8, &mut binary).unwrap();
        assert_eq!(res_bin, PreviewContent::Unsupported);
    }

    #[test]
    fn truncates_long_utf8_text_without_breaking_multibyte_chars() {
        let mut buf = "中".repeat(MAX_TEXT_PREVIEW_BYTES / 3 + 10).into_bytes();
        // Force a cut right inside a 3-byte UTF-8 character at MAX_TEXT_PREVIEW_BYTES.
        buf.insert(0, b'a');
        let mut cursor = std::io::Cursor::new(&buf);
        let res = load_preview_from_reader("notes.txt", buf.len() as u64, &mut cursor).unwrap();
        match res {
            PreviewContent::Text { text, truncated } => {
                assert!(truncated);
                assert!(text.starts_with("a中"));
            }
            other => panic!("expected truncated text, got {other:?}"),
        }
    }

    #[test]
    fn temp_preview_guard_writes_readonly_copy_and_cleans_up_on_drop() {
        let path = {
            let guard = TempPreviewGuard::new();
            let p = guard
                .write_readonly_copy("photo.png", &mut &b"hello"[..])
                .unwrap();
            assert!(p.is_file());
            let mode = std::fs::metadata(&p).unwrap().permissions().mode() & 0o777;
            assert_eq!(mode, 0o400);
            p
        };
        assert!(!path.exists());
    }

    #[test]
    fn streaming_oversized_image_with_small_reported_size_respects_memory_cap() {
        // Even if metadata reports a tiny size, reader.take(MAX_IMAGE_PREVIEW_BYTES + 1)
        // must stop reading and return TooLarge instead of buffering unbounded RAM.
        let mut infinite_png = std::io::repeat(0x41u8);
        let result = load_preview_from_reader("lying.png", 128, &mut infinite_png).unwrap();
        assert_eq!(
            result,
            PreviewContent::TooLarge {
                limit_bytes: MAX_IMAGE_PREVIEW_BYTES
            }
        );
    }

    #[test]
    fn streaming_massive_text_file_caps_bytes_and_lines() {
        let massive = "log entry line for stress test\n".repeat(10_000);
        let mut cursor = std::io::Cursor::new(massive.as_bytes());
        let result =
            load_preview_from_reader("huge.log", massive.len() as u64, &mut cursor).unwrap();
        match result {
            PreviewContent::Text { text, truncated } => {
                assert!(truncated);
                assert_eq!(text.lines().count(), MAX_TEXT_PREVIEW_LINES);
                assert!(text.len() <= MAX_TEXT_PREVIEW_BYTES);
            }
            other => panic!("expected capped text preview, got {other:?}"),
        }
    }
}
