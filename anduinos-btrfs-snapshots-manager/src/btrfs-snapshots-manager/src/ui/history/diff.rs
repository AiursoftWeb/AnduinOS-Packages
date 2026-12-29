use std::io::Read;
use std::os::unix::fs::OpenOptionsExt;
use std::path::Path;

use gtk::prelude::*;

use crate::ui::history::preview::looks_binary;

pub const MAX_DIFF_BYTES: usize = 128 * 1024;
pub const MAX_DIFF_LINES: usize = 2_000;
const CONTEXT_LINES: usize = 3;
const MAX_MYERS_EDITS: usize = 1_024;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum DiffLineKind {
    Context,
    Removed,
    Added,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct DiffLine {
    pub kind: DiffLineKind,
    pub old_line: Option<usize>,
    pub new_line: Option<usize>,
    pub text: String,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct DiffHunk {
    pub old_start: usize,
    pub old_count: usize,
    pub new_start: usize,
    pub new_count: usize,
    pub lines: Vec<DiffLine>,
}

impl DiffHunk {
    pub fn header(&self) -> String {
        format!(
            "@@ -{},{} +{},{} @@",
            self.old_start, self.old_count, self.new_start, self.new_count
        )
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct TextDiff {
    pub added_lines: usize,
    pub removed_lines: usize,
    pub hunks: Vec<DiffHunk>,
}

impl TextDiff {
    pub fn is_identical(&self) -> bool {
        self.added_lines == 0 && self.removed_lines == 0
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub enum DiffOutcome {
    Diff(TextDiff),
    Binary,
    TooLarge { limit_bytes: usize, limit_lines: usize },
}

pub fn read_bounded_for_diff(reader: &mut impl Read) -> anyhow::Result<Option<Vec<u8>>> {
    let mut buf = Vec::with_capacity(8192);
    reader.take((MAX_DIFF_BYTES + 1) as u64).read_to_end(&mut buf)?;
    if buf.len() > MAX_DIFF_BYTES {
        return Ok(None);
    }
    Ok(Some(buf))
}

/// Safely read a local regular file on disk for diffing without following symlinks or blocking on FIFOs.
pub fn read_local_file_for_diff(path: &Path) -> anyhow::Result<Option<Vec<u8>>> {
    let mut file = std::fs::OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_CLOEXEC | libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)?;
    let meta = file.metadata()?;
    if !meta.is_file() {
        anyhow::bail!("Not a regular file");
    }
    if meta.len() as usize > MAX_DIFF_BYTES {
        return Ok(None);
    }
    read_bounded_for_diff(&mut file)
}

/// Compute a line-level unified diff from `snapshot_bytes` (old) to `current_bytes` (new).
pub fn compute_bytes_diff(snapshot_bytes: &[u8], current_bytes: &[u8]) -> DiffOutcome {
    if snapshot_bytes.len() > MAX_DIFF_BYTES || current_bytes.len() > MAX_DIFF_BYTES {
        return DiffOutcome::TooLarge {
            limit_bytes: MAX_DIFF_BYTES,
            limit_lines: MAX_DIFF_LINES,
        };
    }
    if looks_binary(snapshot_bytes) || looks_binary(current_bytes) {
        return DiffOutcome::Binary;
    }
    let (Ok(old_text), Ok(new_text)) = (
        std::str::from_utf8(snapshot_bytes),
        std::str::from_utf8(current_bytes),
    ) else {
        return DiffOutcome::Binary;
    };
    compute_text_diff(old_text, new_text)
}

/// Compute a line-level unified diff from `old_text` (snapshot) to `new_text` (current).
pub fn compute_text_diff(old_text: &str, new_text: &str) -> DiffOutcome {
    let old_lines: Vec<&str> = old_text.lines().collect();
    let new_lines: Vec<&str> = new_text.lines().collect();
    if old_lines.len() > MAX_DIFF_LINES || new_lines.len() > MAX_DIFF_LINES {
        return DiffOutcome::TooLarge {
            limit_bytes: MAX_DIFF_BYTES,
            limit_lines: MAX_DIFF_LINES,
        };
    }
    if old_lines == new_lines {
        return DiffOutcome::Diff(TextDiff {
            added_lines: 0,
            removed_lines: 0,
            hunks: Vec::new(),
        });
    }

    let ops = diff_lines_ops(&old_lines, &new_lines);
    let mut added = 0usize;
    let mut removed = 0usize;
    for op in &ops {
        match op.kind {
            DiffLineKind::Added => added += 1,
            DiffLineKind::Removed => removed += 1,
            DiffLineKind::Context => {}
        }
    }
    let hunks = build_hunks(&ops, CONTEXT_LINES);
    DiffOutcome::Diff(TextDiff {
        added_lines: added,
        removed_lines: removed,
        hunks,
    })
}

fn diff_lines_ops(old_lines: &[&str], new_lines: &[&str]) -> Vec<DiffLine> {
    let mut prefix = 0usize;
    let min_len = old_lines.len().min(new_lines.len());
    while prefix < min_len && old_lines[prefix] == new_lines[prefix] {
        prefix += 1;
    }

    let mut suffix = 0usize;
    while suffix + prefix < min_len
        && old_lines[old_lines.len() - 1 - suffix] == new_lines[new_lines.len() - 1 - suffix]
    {
        suffix += 1;
    }

    let mid_old = &old_lines[prefix..old_lines.len() - suffix];
    let mid_new = &new_lines[prefix..new_lines.len() - suffix];

    let mut result = Vec::with_capacity(old_lines.len().max(new_lines.len()) + 16);
    for (idx, line) in old_lines[..prefix].iter().enumerate() {
        result.push(DiffLine {
            kind: DiffLineKind::Context,
            old_line: Some(idx + 1),
            new_line: Some(idx + 1),
            text: (*line).to_string(),
        });
    }

    let mid_ops = myers_diff_core(mid_old, mid_new, prefix + 1, prefix + 1);
    result.extend(mid_ops);

    let tail_old_start = old_lines.len() - suffix;
    let tail_new_start = new_lines.len() - suffix;
    for offset in 0..suffix {
        result.push(DiffLine {
            kind: DiffLineKind::Context,
            old_line: Some(tail_old_start + offset + 1),
            new_line: Some(tail_new_start + offset + 1),
            text: old_lines[tail_old_start + offset].to_string(),
        });
    }
    result
}

fn myers_diff_core(
    a: &[&str],
    b: &[&str],
    old_base: usize,
    new_base: usize,
) -> Vec<DiffLine> {
    let n = a.len();
    let m = b.len();
    if n == 0 {
        return b
            .iter()
            .enumerate()
            .map(|(i, line)| DiffLine {
                kind: DiffLineKind::Added,
                old_line: None,
                new_line: Some(new_base + i),
                text: (*line).to_string(),
            })
            .collect();
    }
    if m == 0 {
        return a
            .iter()
            .enumerate()
            .map(|(i, line)| DiffLine {
                kind: DiffLineKind::Removed,
                old_line: Some(old_base + i),
                new_line: None,
                text: (*line).to_string(),
            })
            .collect();
    }

    let max_d = (n + m).min(MAX_MYERS_EDITS);
    let offset = max_d as isize;
    let width = 2 * max_d + 1;
    let mut v = vec![0isize; width];
    let mut trace: Vec<Vec<isize>> = Vec::new();
    let mut found = false;

    'outer: for d in 0..=max_d {
        trace.push(v.clone());
        let d_i = d as isize;
        let mut k = -d_i;
        while k <= d_i {
            let idx = (k + offset) as usize;
            let mut x = if k == -d_i
                || (k != d_i && v[(k - 1 + offset) as usize] < v[(k + 1 + offset) as usize])
            {
                v[(k + 1 + offset) as usize]
            } else {
                v[(k - 1 + offset) as usize] + 1
            };
            let mut y = x - k;
            while (x as usize) < n && (y as usize) < m && a[x as usize] == b[y as usize] {
                x += 1;
                y += 1;
            }
            v[idx] = x;
            if (x as usize) >= n && (y as usize) >= m {
                found = true;
                break 'outer;
            }
            k += 2;
        }
    }

    if !found {
        // Fallback when edit distance exceeds MAX_MYERS_EDITS: fast deterministic replacement block.
        let mut fallback = Vec::with_capacity(n + m);
        for (i, line) in a.iter().enumerate() {
            fallback.push(DiffLine {
                kind: DiffLineKind::Removed,
                old_line: Some(old_base + i),
                new_line: None,
                text: (*line).to_string(),
            });
        }
        for (i, line) in b.iter().enumerate() {
            fallback.push(DiffLine {
                kind: DiffLineKind::Added,
                old_line: None,
                new_line: Some(new_base + i),
                text: (*line).to_string(),
            });
        }
        return fallback;
    }

    // Backtrack from (n, m) to (0, 0).
    let mut reversed = Vec::with_capacity(n + m);
    let mut x = n as isize;
    let mut y = m as isize;
    for (d, prev_v) in trace.iter().enumerate().rev() {
        let d_i = d as isize;
        let k = x - y;
        let prev_k = if k == -d_i
            || (k != d_i && prev_v[(k - 1 + offset) as usize] < prev_v[(k + 1 + offset) as usize])
        {
            k + 1
        } else {
            k - 1
        };
        let prev_x = prev_v[(prev_k + offset) as usize];
        let prev_y = prev_x - prev_k;

        while x > prev_x && y > prev_y {
            x -= 1;
            y -= 1;
            reversed.push(DiffLine {
                kind: DiffLineKind::Context,
                old_line: Some(old_base + x as usize),
                new_line: Some(new_base + y as usize),
                text: a[x as usize].to_string(),
            });
        }
        if d > 0 {
            if x == prev_x {
                y -= 1;
                reversed.push(DiffLine {
                    kind: DiffLineKind::Added,
                    old_line: None,
                    new_line: Some(new_base + y as usize),
                    text: b[y as usize].to_string(),
                });
            } else {
                x -= 1;
                reversed.push(DiffLine {
                    kind: DiffLineKind::Removed,
                    old_line: Some(old_base + x as usize),
                    new_line: None,
                    text: a[x as usize].to_string(),
                });
            }
        }
    }
    reversed.reverse();
    reversed
}

fn build_hunks(ops: &[DiffLine], context: usize) -> Vec<DiffHunk> {
    let change_indices: Vec<usize> = ops
        .iter()
        .enumerate()
        .filter_map(|(idx, line)| (line.kind != DiffLineKind::Context).then_some(idx))
        .collect();
    if change_indices.is_empty() {
        return Vec::new();
    }

    let mut ranges: Vec<(usize, usize)> = Vec::new();
    for idx in change_indices {
        let start = idx.saturating_sub(context);
        let end = (idx + context + 1).min(ops.len());
        if let Some(last) = ranges.last_mut()
            && start <= last.1
        {
            last.1 = last.1.max(end);
        } else {
            ranges.push((start, end));
        }
    }

    ranges
        .into_iter()
        .map(|(start, end)| {
            let slice = &ops[start..end];
            let old_count = slice
                .iter()
                .filter(|l| l.kind != DiffLineKind::Added)
                .count();
            let new_count = slice
                .iter()
                .filter(|l| l.kind != DiffLineKind::Removed)
                .count();
            let old_start = slice
                .iter()
                .find_map(|l| l.old_line)
                .unwrap_or_else(|| if old_count == 0 { 0 } else { 1 });
            let new_start = slice
                .iter()
                .find_map(|l| l.new_line)
                .unwrap_or_else(|| if new_count == 0 { 0 } else { 1 });
            DiffHunk {
                old_start,
                old_count,
                new_start,
                new_count,
                lines: slice.to_vec(),
            }
        })
        .collect()
}

/// Populate a GTK `TextBuffer` with a color-coded unified diff that adapts to Dark/Light mode.
pub fn render_diff_to_buffer(buffer: &gtk::TextBuffer, diff: &TextDiff, is_dark: bool) {
    buffer.set_text("");
    let tag_table = buffer.tag_table();

    let ensure_tag = |name: &str, fg: Option<&str>, bg: Option<&str>| {
        if let Some(existing) = tag_table.lookup(name) {
            existing.set_property("foreground", fg);
            existing.set_property("paragraph-background", bg);
            existing
        } else {
            let tag = gtk::TextTag::new(Some(name));
            if let Some(color) = fg {
                tag.set_property("foreground", color);
            }
            if let Some(color) = bg {
                tag.set_property("paragraph-background", color);
            }
            tag_table.add(&tag);
            tag
        }
    };

    let (hunk_fg, hunk_bg, del_fg, del_bg, add_fg, add_bg, ctx_fg) = if is_dark {
        (
            "#7dd3fc",
            "rgba(56, 189, 248, 0.10)",
            "#fecaca",
            "rgba(239, 68, 68, 0.18)",
            "#bbf7d0",
            "rgba(16, 185, 129, 0.18)",
            "#cbd5e1",
        )
    } else {
        (
            "#0369a1",
            "rgba(14, 165, 233, 0.10)",
            "#991b1b",
            "rgba(239, 68, 68, 0.14)",
            "#065f46",
            "rgba(16, 185, 129, 0.14)",
            "#475569",
        )
    };

    let hunk_tag = ensure_tag("diff-hunk", Some(hunk_fg), Some(hunk_bg));
    let del_tag = ensure_tag("diff-del", Some(del_fg), Some(del_bg));
    let add_tag = ensure_tag("diff-add", Some(add_fg), Some(add_bg));
    let ctx_tag = ensure_tag("diff-ctx", Some(ctx_fg), None);

    let mut iter = buffer.end_iter();
    for (hunk_idx, hunk) in diff.hunks.iter().enumerate() {
        if hunk_idx > 0 {
            buffer.insert(&mut iter, "\n");
        }
        let header_line = format!("{}\n", hunk.header());
        let start_offset = iter.offset();
        buffer.insert(&mut iter, &header_line);
        let start = buffer.iter_at_offset(start_offset);
        buffer.apply_tag(&hunk_tag, &start, &iter);

        for line in &hunk.lines {
            let line_no = match line.kind {
                DiffLineKind::Removed => line
                    .old_line
                    .map(|n| format!("{n:>4}"))
                    .unwrap_or_else(|| "    ".into()),
                DiffLineKind::Added | DiffLineKind::Context => line
                    .new_line
                    .or(line.old_line)
                    .map(|n| format!("{n:>4}"))
                    .unwrap_or_else(|| "    ".into()),
            };
            let (prefix, tag) = match line.kind {
                DiffLineKind::Context => (' ', &ctx_tag),
                DiffLineKind::Removed => ('-', &del_tag),
                DiffLineKind::Added => ('+', &add_tag),
            };
            let formatted = format!("{line_no} {prefix} {}\n", line.text);
            let start_offset = iter.offset();
            buffer.insert(&mut iter, &formatted);
            let start = buffer.iter_at_offset(start_offset);
            buffer.apply_tag(tag, &start, &iter);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn identical_text_produces_empty_diff() {
        let text = "line 1\nline 2\nline 3\n";
        let outcome = compute_text_diff(text, text);
        match outcome {
            DiffOutcome::Diff(diff) => {
                assert!(diff.is_identical());
                assert!(diff.hunks.is_empty());
            }
            other => panic!("expected identical diff, got {other:?}"),
        }
    }

    #[test]
    fn single_change_produces_expected_counts_and_context() {
        let old = "a\nb\nc\nd\ne\nf\ng\nh\ni\nj\n";
        let new = "a\nb\nc\nd\nE_MOD\nE_NEW\nf\ng\nh\ni\nj\n";
        let DiffOutcome::Diff(diff) = compute_text_diff(old, new) else {
            panic!("expected Diff");
        };
        assert_eq!(diff.removed_lines, 1);
        assert_eq!(diff.added_lines, 2);
        assert_eq!(diff.hunks.len(), 1);
        let hunk = &diff.hunks[0];
        assert_eq!(hunk.old_start, 2);
        assert_eq!(hunk.old_count, 7);
        assert_eq!(hunk.new_start, 2);
        assert_eq!(hunk.new_count, 8);
        assert!(
            hunk.lines
                .iter()
                .any(|l| l.kind == DiffLineKind::Removed && l.text == "e")
        );
        assert!(
            hunk.lines
                .iter()
                .any(|l| l.kind == DiffLineKind::Added && l.text == "E_MOD")
        );
        assert!(
            hunk.lines
                .iter()
                .any(|l| l.kind == DiffLineKind::Added && l.text == "E_NEW")
        );
    }

    #[test]
    fn far_apart_edits_produce_multiple_hunks() {
        let mut old_lines: Vec<String> = (1..=30).map(|i| format!("line-{i}")).collect();
        let mut new_lines = old_lines.clone();
        old_lines[1] = "old-2".into();
        new_lines[1] = "new-2".into();
        old_lines[25] = "old-26".into();
        new_lines[25] = "new-26".into();

        let DiffOutcome::Diff(diff) =
            compute_text_diff(&old_lines.join("\n"), &new_lines.join("\n"))
        else {
            panic!("expected Diff");
        };
        assert_eq!(diff.removed_lines, 2);
        assert_eq!(diff.added_lines, 2);
        assert_eq!(diff.hunks.len(), 2);
    }

    #[test]
    fn handles_empty_to_non_empty_and_utf8_cjk() {
        let DiffOutcome::Diff(diff) = compute_text_diff("", "第一行\n第二行\n") else {
            panic!("expected Diff");
        };
        assert_eq!(diff.removed_lines, 0);
        assert_eq!(diff.added_lines, 2);
        assert_eq!(diff.hunks.len(), 1);
        assert_eq!(diff.hunks[0].lines[0].text, "第一行");
    }

    #[test]
    fn rejects_binary_and_oversized_inputs_safely() {
        assert_eq!(
            compute_bytes_diff(b"\x7fELF\x00\x01", b"text"),
            DiffOutcome::Binary
        );
        let big = vec![b'a'; MAX_DIFF_BYTES + 1];
        assert!(matches!(
            compute_bytes_diff(&big, b"small"),
            DiffOutcome::TooLarge { .. }
        ));
        let many_lines = "x\n".repeat(MAX_DIFF_LINES + 5);
        assert!(matches!(
            compute_text_diff(&many_lines, "x\n"),
            DiffOutcome::TooLarge { .. }
        ));
    }

    #[test]
    fn crlf_and_lf_same_content_produces_zero_diff() {
        let old = "alpha\r\nbeta\r\n";
        let new = "alpha\nbeta\n";
        let DiffOutcome::Diff(diff) = compute_text_diff(old, new) else {
            panic!("expected Diff");
        };
        assert!(diff.is_identical());
    }
}
