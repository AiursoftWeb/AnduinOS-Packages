use std::collections::{HashMap, HashSet};
use std::os::unix::fs::MetadataExt;
use std::path::Path;

use crate::dbus_client::{PersonalDirectoryEntry, PersonalSnapshot};
use crate::ui::history::model::{FileCategory, entry_type_badge, format_human_size};

pub const MAX_CROSS_SNAPSHOT_SCAN: usize = 24;

#[derive(Clone, Copy, Debug, Default, Eq, PartialEq)]
pub enum EntryDiskStatus {
    Deleted,
    Changed {
        /// `current_disk_size - snapshot_size` (positive means live file grew since snapshot).
        size_delta: i64,
        disk_size: u64,
        disk_modified_unix_seconds: i64,
    },
    Unchanged,
    #[default]
    Unknown,
}

impl EntryDiskStatus {
    pub fn is_deleted(self) -> bool {
        matches!(self, Self::Deleted)
    }

    pub fn is_changed(self) -> bool {
        matches!(self, Self::Changed { .. })
    }

    pub fn sort_rank(self) -> u8 {
        match self {
            Self::Deleted => 0,
            Self::Changed { .. } => 1,
            Self::Unchanged => 2,
            Self::Unknown => 3,
        }
    }
}

#[derive(Clone, Copy, Debug, Default, Eq, PartialEq)]
pub enum StatusFilter {
    #[default]
    All,
    Deleted,
    Changed,
}

#[derive(Clone, Debug)]
pub struct AnnotatedEntry {
    pub entry: PersonalDirectoryEntry,
    pub status: EntryDiskStatus,
}

#[derive(Clone, Debug)]
pub struct DeletedAcrossSnapshotEntry {
    pub name: String,
    pub kind: String,
    pub size: u64,
    pub modified_unix_seconds: i64,
    pub last_seen_snapshot_id: String,
    pub last_seen_snapshot_title: String,
    pub last_seen_created_at: chrono::DateTime<chrono::Utc>,
    pub snapshot_count: usize,
    pub distinct_version_count: usize,
}

impl DeletedAcrossSnapshotEntry {
    pub fn as_directory_entry(&self) -> PersonalDirectoryEntry {
        PersonalDirectoryEntry {
            name: self.name.clone(),
            kind: self.kind.clone(),
            size: self.size,
            modified_unix_seconds: self.modified_unix_seconds,
        }
    }
}

#[derive(Clone, Debug)]
pub struct LiveFileMeta {
    pub size: u64,
    pub modified_unix_seconds: i64,
    pub is_symlink: bool,
}

/// Inspect a local file on disk without following symlinks.
pub fn read_live_file_meta(path: &Path) -> Option<LiveFileMeta> {
    let meta = std::fs::symlink_metadata(path).ok()?;
    let is_symlink = meta.file_type().is_symlink();
    if meta.is_dir() {
        return None;
    }
    Some(LiveFileMeta {
        size: meta.size(),
        modified_unix_seconds: meta.mtime(),
        is_symlink,
    })
}

/// Classify a historical directory entry against the current local filesystem without following symlinks.
pub fn classify_entry_against_disk(
    local_parent: &Path,
    entry: &PersonalDirectoryEntry,
) -> EntryDiskStatus {
    let candidate = local_parent.join(&entry.name);
    match std::fs::symlink_metadata(&candidate) {
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => EntryDiskStatus::Deleted,
        Err(_) => EntryDiskStatus::Unknown,
        Ok(meta) => {
            if entry.kind == "directory" {
                if meta.is_dir() {
                    EntryDiskStatus::Unchanged
                } else {
                    EntryDiskStatus::Changed {
                        size_delta: 0,
                        disk_size: meta.size(),
                        disk_modified_unix_seconds: meta.mtime(),
                    }
                }
            } else if meta.is_dir() {
                EntryDiskStatus::Changed {
                    size_delta: -(i64::try_from(entry.size).unwrap_or(i64::MAX)),
                    disk_size: 0,
                    disk_modified_unix_seconds: meta.mtime(),
                }
            } else {
                let disk_size = meta.size();
                let disk_mtime = meta.mtime();
                if disk_size == entry.size && disk_mtime == entry.modified_unix_seconds {
                    EntryDiskStatus::Unchanged
                } else {
                    let delta = (disk_size as i128 - entry.size as i128)
                        .clamp(i64::MIN as i128, i64::MAX as i128)
                        as i64;
                    EntryDiskStatus::Changed {
                        size_delta: delta,
                        disk_size,
                        disk_modified_unix_seconds: disk_mtime,
                    }
                }
            }
        }
    }
}

/// Annotate and sort entries: folders first, then Deleted -> Changed -> Unchanged -> Unknown, then Name.
pub fn annotate_and_sort_entries(
    entries: Vec<PersonalDirectoryEntry>,
    local_parent: Option<&Path>,
) -> Vec<AnnotatedEntry> {
    let mut annotated: Vec<AnnotatedEntry> = entries
        .into_iter()
        .map(|entry| {
            let status = local_parent
                .map(|parent| classify_entry_against_disk(parent, &entry))
                .unwrap_or(EntryDiskStatus::Unknown);
            AnnotatedEntry { entry, status }
        })
        .collect();
    sort_annotated_entries(&mut annotated);
    annotated
}

pub fn sort_annotated_entries(entries: &mut [AnnotatedEntry]) {
    entries.sort_by(|left, right| {
        let left_is_dir = left.entry.kind == "directory";
        let right_is_dir = right.entry.kind == "directory";
        right_is_dir
            .cmp(&left_is_dir)
            .then_with(|| left.status.sort_rank().cmp(&right.status.sort_rank()))
            .then_with(|| {
                left.entry
                    .name
                    .to_lowercase()
                    .cmp(&right.entry.name.to_lowercase())
            })
            .then_with(|| left.entry.name.cmp(&right.entry.name))
    });
}

pub fn filter_annotated_entries(
    entries: &[AnnotatedEntry],
    query: &str,
    category: FileCategory,
    status_filter: StatusFilter,
) -> Vec<AnnotatedEntry> {
    let needle = query.trim().to_lowercase();
    entries
        .iter()
        .filter(|item| {
            let status_ok = match status_filter {
                StatusFilter::All => true,
                StatusFilter::Deleted => item.status.is_deleted(),
                StatusFilter::Changed => item.status.is_changed(),
            };
            if !status_ok {
                return false;
            }
            let category_ok = match category {
                FileCategory::All => true,
                target => {
                    item.entry.kind != "directory"
                        && FileCategory::from_name(&item.entry.name) == target
                }
            };
            if !category_ok {
                return false;
            }
            if needle.is_empty() {
                return true;
            }
            item.entry.name.to_lowercase().contains(&needle)
                || entry_type_badge(&item.entry).to_lowercase().contains(&needle)
        })
        .cloned()
        .collect()
}

pub fn filter_deleted_across_entries(
    entries: &[DeletedAcrossSnapshotEntry],
    query: &str,
    category: FileCategory,
) -> Vec<DeletedAcrossSnapshotEntry> {
    let needle = query.trim().to_lowercase();
    entries
        .iter()
        .filter(|item| {
            let dir_entry = item.as_directory_entry();
            let category_ok = match category {
                FileCategory::All => true,
                target => item.kind != "directory" && FileCategory::from_name(&item.name) == target,
            };
            if !category_ok {
                return false;
            }
            if needle.is_empty() {
                return true;
            }
            item.name.to_lowercase().contains(&needle)
                || entry_type_badge(&dir_entry).to_lowercase().contains(&needle)
        })
        .cloned()
        .collect()
}

/// Collect the filenames currently present in `local_dir` (empty set if the folder itself does not exist).
pub fn list_local_names(local_dir: &Path) -> HashSet<String> {
    let Ok(read_dir) = std::fs::read_dir(local_dir) else {
        return HashSet::new();
    };
    read_dir
        .flatten()
        .filter_map(|entry| entry.file_name().into_string().ok())
        .collect()
}

/// Aggregate files/folders that existed in earlier snapshots but are absent from `local_existing_names`.
///
/// Expects `snapshots_newest_first` sorted by `created_at` descending.
pub fn aggregate_deleted_across_snapshots(
    snapshots_newest_first: &[(PersonalSnapshot, Vec<PersonalDirectoryEntry>)],
    local_existing_names: &HashSet<String>,
) -> Vec<DeletedAcrossSnapshotEntry> {
    struct Acc {
        entry: DeletedAcrossSnapshotEntry,
        seen_versions: HashSet<(u64, i64)>,
    }

    let mut by_name: HashMap<String, Acc> = HashMap::new();
    for (snapshot, entries) in snapshots_newest_first {
        for item in entries {
            if local_existing_names.contains(&item.name) {
                continue;
            }
            let version_key = (item.size, item.modified_unix_seconds);
            if let Some(acc) = by_name.get_mut(&item.name) {
                acc.entry.snapshot_count += 1;
                acc.seen_versions.insert(version_key);
                acc.entry.distinct_version_count = acc.seen_versions.len();
            } else {
                let mut seen_versions = HashSet::new();
                seen_versions.insert(version_key);
                by_name.insert(
                    item.name.clone(),
                    Acc {
                        entry: DeletedAcrossSnapshotEntry {
                            name: item.name.clone(),
                            kind: item.kind.clone(),
                            size: item.size,
                            modified_unix_seconds: item.modified_unix_seconds,
                            last_seen_snapshot_id: snapshot.id.clone(),
                            last_seen_snapshot_title: snapshot.title.clone(),
                            last_seen_created_at: snapshot.created_at,
                            snapshot_count: 1,
                            distinct_version_count: 1,
                        },
                        seen_versions,
                    },
                );
            }
        }
    }

    let mut result: Vec<DeletedAcrossSnapshotEntry> =
        by_name.into_values().map(|acc| acc.entry).collect();
    result.sort_by(|left, right| {
        right
            .last_seen_created_at
            .cmp(&left.last_seen_created_at)
            .then_with(|| left.name.to_lowercase().cmp(&right.name.to_lowercase()))
            .then_with(|| left.name.cmp(&right.name))
    });
    result
}

/// Group consecutive identical `(size, modified_unix_seconds)` file versions into one representative
/// change point (newest snapshot in the streak) while recording how many snapshots captured it.
#[derive(Clone, Debug)]
pub struct DeduplicatedItem<T> {
    pub item: T,
    pub captured_in_snapshots: usize,
}

pub fn deduplicate_consecutive<T, K, F>(items: Vec<T>, key_fn: F) -> Vec<DeduplicatedItem<T>>
where
    K: Eq,
    F: Fn(&T) -> Option<K>,
{
    let mut out: Vec<DeduplicatedItem<T>> = Vec::with_capacity(items.len());
    let mut prev_key: Option<K> = None;
    for item in items {
        let key = key_fn(&item);
        if let (Some(current), Some(previous)) = (key.as_ref(), prev_key.as_ref())
            && current == previous
            && let Some(last) = out.last_mut()
        {
            last.captured_in_snapshots += 1;
            continue;
        }
        prev_key = key;
        out.push(DeduplicatedItem {
            item,
            captured_in_snapshots: 1,
        });
    }
    out
}

/// Format a signed byte delta with Unicode LTR Isolate for RTL safety (e.g. `+256.00 KiB`, `-1.60 KiB`).
pub fn format_signed_size_delta(delta: i64) -> String {
    if delta == 0 {
        return "\u{2066}0 B\u{2069}".to_string();
    }
    let sign = if delta > 0 { '+' } else { '-' };
    let abs = delta.unsigned_abs();
    format!("\u{2066}{sign}{}\u{2069}", format_human_size(abs))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn mk_snap(id: &str, hours_ago: i64) -> PersonalSnapshot {
        PersonalSnapshot {
            id: id.into(),
            kind: "automatic".into(),
            state: "ready".into(),
            created_at: chrono::Utc::now() - chrono::Duration::hours(hours_ago),
            title: format!("Snap {id}"),
            reason: "Automatic".into(),
            pinned: false,
        }
    }

    fn mk_file(name: &str, size: u64, mtime: i64) -> PersonalDirectoryEntry {
        PersonalDirectoryEntry {
            name: name.into(),
            kind: "file".into(),
            size,
            modified_unix_seconds: mtime,
        }
    }

    fn mk_dir(name: &str) -> PersonalDirectoryEntry {
        PersonalDirectoryEntry {
            name: name.into(),
            kind: "directory".into(),
            size: 0,
            modified_unix_seconds: 1_700_000_000,
        }
    }

    #[test]
    fn classifies_deleted_changed_and_unchanged_against_real_disk() {
        let root = std::env::temp_dir().join(format!(
            "btrfs-snapshots-compare-test-{}",
            chrono::Utc::now().timestamp_nanos_opt().unwrap()
        ));
        std::fs::create_dir(&root).unwrap();
        std::fs::create_dir(root.join("Folder")).unwrap();
        std::fs::write(root.join("same.txt"), b"hello").unwrap();
        std::fs::write(root.join("edited.txt"), b"hello world!").unwrap();

        let same_meta = std::fs::symlink_metadata(root.join("same.txt")).unwrap();
        let same_entry = mk_file("same.txt", same_meta.size(), same_meta.mtime());
        let edited_entry = mk_file("edited.txt", 5, same_meta.mtime() - 60);
        let deleted_entry = mk_file("gone.pdf", 4096, 1_700_000_000);
        let dir_entry = mk_dir("Folder");
        let gone_dir = mk_dir("GoneFolder");

        assert_eq!(
            classify_entry_against_disk(&root, &same_entry),
            EntryDiskStatus::Unchanged
        );
        assert!(matches!(
            classify_entry_against_disk(&root, &edited_entry),
            EntryDiskStatus::Changed { size_delta: 7, .. }
        ));
        assert_eq!(
            classify_entry_against_disk(&root, &deleted_entry),
            EntryDiskStatus::Deleted
        );
        assert_eq!(
            classify_entry_against_disk(&root, &dir_entry),
            EntryDiskStatus::Unchanged
        );
        assert_eq!(
            classify_entry_against_disk(&root, &gone_dir),
            EntryDiskStatus::Deleted
        );

        let annotated = annotate_and_sort_entries(
            vec![same_entry, deleted_entry, edited_entry, dir_entry],
            Some(&root),
        );
        let names: Vec<&str> = annotated.iter().map(|a| a.entry.name.as_str()).collect();
        assert_eq!(names, vec!["Folder", "gone.pdf", "edited.txt", "same.txt"]);

        let only_deleted = filter_annotated_entries(
            &annotated,
            "",
            FileCategory::All,
            StatusFilter::Deleted,
        );
        assert_eq!(only_deleted.len(), 1);
        assert_eq!(only_deleted[0].entry.name, "gone.pdf");

        let by_category = filter_annotated_entries(
            &annotated,
            "",
            FileCategory::Documents,
            StatusFilter::All,
        );
        assert_eq!(by_category.len(), 3);

        let by_query = filter_annotated_entries(
            &annotated,
            "pdf",
            FileCategory::All,
            StatusFilter::All,
        );
        assert_eq!(by_query.len(), 1);
        assert_eq!(by_query[0].entry.name, "gone.pdf");

        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn aggregates_deleted_files_across_snapshots_newest_first() {
        let s1 = mk_snap("s1", 1);
        let s2 = mk_snap("s2", 5);
        let s3 = mk_snap("s3", 24);

        let snapshots = vec![
            (
                s1,
                vec![
                    mk_file("still-here.md", 100, 10),
                    mk_file("recent-del.md", 200, 20),
                ],
            ),
            (
                s2,
                vec![
                    mk_file("still-here.md", 100, 10),
                    mk_file("recent-del.md", 180, 15),
                    mk_file("older-del.png", 5000, 12),
                ],
            ),
            (
                s3,
                vec![
                    mk_file("recent-del.md", 180, 15),
                    mk_file("older-del.png", 5000, 12),
                ],
            ),
        ];
        let local: HashSet<String> = ["still-here.md".to_string()].into_iter().collect();
        let deleted = aggregate_deleted_across_snapshots(&snapshots, &local);

        assert_eq!(deleted.len(), 2);
        assert_eq!(deleted[0].name, "recent-del.md");
        assert_eq!(deleted[0].last_seen_snapshot_id, "s1");
        assert_eq!(deleted[0].snapshot_count, 3);
        assert_eq!(deleted[0].distinct_version_count, 2);

        assert_eq!(deleted[1].name, "older-del.png");
        assert_eq!(deleted[1].last_seen_snapshot_id, "s2");
        assert_eq!(deleted[1].snapshot_count, 2);
        assert_eq!(deleted[1].distinct_version_count, 1);
    }

    #[test]
    fn deduplicate_consecutive_collapses_runs_but_preserves_reverts() {
        // Chronological newest->oldest: v2, v2, v2, v1, v1, v2 (user reverted and changed back)
        let versions = vec![
            ("s1", (200u64, 20i64)),
            ("s2", (200, 20)),
            ("s3", (200, 20)),
            ("s4", (100, 10)),
            ("s5", (100, 10)),
            ("s6", (200, 20)),
        ];
        let dedup = deduplicate_consecutive(versions, |item| Some(item.1));
        assert_eq!(dedup.len(), 3);
        assert_eq!(dedup[0].item.0, "s1");
        assert_eq!(dedup[0].captured_in_snapshots, 3);
        assert_eq!(dedup[1].item.0, "s4");
        assert_eq!(dedup[1].captured_in_snapshots, 2);
        assert_eq!(dedup[2].item.0, "s6");
        assert_eq!(dedup[2].captured_in_snapshots, 1);
    }

    #[test]
    fn formats_signed_size_delta_with_ltr_isolate() {
        assert_eq!(format_signed_size_delta(0), "\u{2066}0 B\u{2069}");
        assert_eq!(format_signed_size_delta(512), "\u{2066}+512 B\u{2069}");
        assert_eq!(format_signed_size_delta(-2048), "\u{2066}-2.00 KiB\u{2069}");
    }
}
