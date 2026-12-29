use std::path::{Path, PathBuf};

use snapshots_manager_common::format_bytes;

use crate::dbus_client::PersonalDirectoryEntry;
use crate::i18n::tr;

#[derive(Clone, Copy, Debug, Default, Eq, PartialEq)]
pub enum FileCategory {
    #[default]
    All,
    Images,
    Documents,
    Code,
    Archives,
    Media,
    Other,
}

impl FileCategory {
    pub const FILTER_CHOICES: [Self; 6] = [
        Self::All,
        Self::Images,
        Self::Documents,
        Self::Code,
        Self::Archives,
        Self::Media,
    ];

    pub fn from_index(index: u32) -> Self {
        Self::FILTER_CHOICES
            .get(index as usize)
            .copied()
            .unwrap_or(Self::All)
    }

    pub fn label(self) -> String {
        match self {
            Self::All => tr("All files"),
            Self::Images => tr("Images"),
            Self::Documents => tr("Documents"),
            Self::Code => tr("Code & Config"),
            Self::Archives => tr("Archives"),
            Self::Media => tr("Audio & Video"),
            Self::Other => tr("Other"),
        }
    }

    pub fn from_name(name: &str) -> Self {
        let Some(ext) = extension_lower(name) else {
            if is_known_extensionless_text(name) {
                return Self::Code;
            }
            return Self::Other;
        };
        match ext.as_str() {
            "png" | "jpg" | "jpeg" | "webp" | "gif" | "bmp" | "ico" | "svg" | "tif" | "tiff"
            | "avif" | "heic" | "heif" | "raw" | "dng" | "cr2" | "nef" => Self::Images,
            "pdf" | "doc" | "docx" | "odt" | "ods" | "odp" | "xls" | "xlsx" | "ppt" | "pptx"
            | "rtf" | "epub" | "txt" | "md" | "markdown" | "rst" | "csv" | "tsv" | "org" => {
                Self::Documents
            }
            "rs" | "py" | "js" | "jsx" | "ts" | "tsx" | "c" | "cc" | "cpp" | "cxx" | "h"
            | "hpp" | "go" | "java" | "kt" | "cs" | "swift" | "rb" | "php" | "lua" | "sh"
            | "bash" | "zsh" | "fish" | "ps1" | "json" | "toml" | "yaml" | "yml" | "xml"
            | "html" | "htm" | "css" | "scss" | "sql" | "conf" | "cfg" | "ini" | "env"
            | "service" | "timer" | "socket" | "mount" | "rules" | "desktop" | "policy"
            | "slint" | "blp" | "ui" | "po" | "pot" | "nix" | "cmake" | "mk" | "diff"
            | "patch" | "log" => Self::Code,
            "zip" | "tar" | "gz" | "tgz" | "bz2" | "xz" | "zst" | "7z" | "rar" | "deb" | "rpm"
            | "iso" | "img" | "cab" | "jar" | "apk" | "flatpak" => Self::Archives,
            "mp3" | "wav" | "flac" | "ogg" | "opus" | "m4a" | "aac" | "wma" | "mid" | "midi"
            | "mp4" | "mkv" | "webm" | "mov" | "avi" | "m4v" | "wmv" | "flv" => Self::Media,
            _ => Self::Other,
        }
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct BreadcrumbSegment {
    pub label: String,
    pub relative_path: String,
}

pub fn extension_lower(name: &str) -> Option<String> {
    let ext = Path::new(name).extension()?.to_str()?;
    if ext.is_empty() {
        return None;
    }
    Some(ext.to_ascii_lowercase())
}

fn is_known_extensionless_text(name: &str) -> bool {
    let lower = name.to_ascii_lowercase();
    matches!(
        lower.as_str(),
        "readme"
            | "license"
            | "copying"
            | "changelog"
            | "makefile"
            | "dockerfile"
            | "containerfile"
            | "fstab"
            | "hosts"
            | "hostname"
            | "crypttab"
            | "passwd"
            | "group"
            | "profile"
            | ".bashrc"
            | ".zshrc"
            | ".profile"
            | ".gitconfig"
            | ".gitignore"
            | ".editorconfig"
    )
}

pub fn is_previewable_image(name: &str) -> bool {
    matches!(
        extension_lower(name).as_deref(),
        Some("png" | "jpg" | "jpeg" | "webp" | "gif" | "bmp" | "ico" | "svg" | "tif" | "tiff")
    )
}

pub fn is_likely_text(name: &str) -> bool {
    if is_known_extensionless_text(name) {
        return true;
    }
    matches!(
        extension_lower(name).as_deref(),
        Some(
            "txt"
                | "md"
                | "markdown"
                | "rst"
                | "csv"
                | "tsv"
                | "org"
                | "log"
                | "rs"
                | "py"
                | "js"
                | "jsx"
                | "ts"
                | "tsx"
                | "c"
                | "cc"
                | "cpp"
                | "cxx"
                | "h"
                | "hpp"
                | "go"
                | "java"
                | "kt"
                | "cs"
                | "swift"
                | "rb"
                | "php"
                | "lua"
                | "sh"
                | "bash"
                | "zsh"
                | "fish"
                | "json"
                | "toml"
                | "yaml"
                | "yml"
                | "xml"
                | "html"
                | "htm"
                | "css"
                | "scss"
                | "sql"
                | "conf"
                | "cfg"
                | "ini"
                | "env"
                | "service"
                | "timer"
                | "socket"
                | "mount"
                | "rules"
                | "desktop"
                | "policy"
                | "slint"
                | "blp"
                | "ui"
                | "po"
                | "pot"
                | "nix"
                | "cmake"
                | "mk"
                | "diff"
                | "patch"
        )
    )
}

pub fn entry_icon_name(entry: &PersonalDirectoryEntry) -> &'static str {
    if entry.kind == "directory" {
        return "folder-symbolic";
    }
    match FileCategory::from_name(&entry.name) {
        FileCategory::Images => "image-x-generic-symbolic",
        FileCategory::Documents => "x-office-document-symbolic",
        FileCategory::Code => "text-x-generic-symbolic",
        FileCategory::Archives => "package-x-generic-symbolic",
        FileCategory::Media => {
            if matches!(
                extension_lower(&entry.name).as_deref(),
                Some("mp4" | "mkv" | "webm" | "mov" | "avi" | "m4v" | "wmv" | "flv")
            ) {
                "video-x-generic-symbolic"
            } else {
                "audio-x-generic-symbolic"
            }
        }
        FileCategory::All | FileCategory::Other => "text-x-generic-symbolic",
    }
}

pub fn entry_tint_css_class(entry: &PersonalDirectoryEntry) -> &'static str {
    if entry.kind == "directory" {
        return "bsm-fi-folder";
    }
    match FileCategory::from_name(&entry.name) {
        FileCategory::Images => "bsm-fi-image",
        FileCategory::Documents => "bsm-fi-doc",
        FileCategory::Code => "bsm-fi-code",
        FileCategory::Archives => "bsm-fi-archive",
        FileCategory::Media => "bsm-fi-media",
        FileCategory::All | FileCategory::Other => "bsm-fi-file",
    }
}

pub fn entry_type_badge(entry: &PersonalDirectoryEntry) -> String {
    if entry.kind == "directory" {
        return tr("Folder");
    }
    if let Some(ext) = extension_lower(&entry.name)
        && ext.len() <= 8
    {
        return ext.to_ascii_uppercase();
    }
    tr("File")
}

/// Shortens long filenames in the middle while preserving the start and file extension.
pub fn shorten_middle(name: &str, max_chars: usize) -> String {
    let chars: Vec<char> = name.chars().collect();
    if chars.len() <= max_chars || max_chars < 8 {
        return name.to_string();
    }
    let keep_end = (max_chars / 2).clamp(6, 16);
    let keep_start = max_chars.saturating_sub(keep_end + 1);
    let start: String = chars[..keep_start].iter().collect();
    let end: String = chars[chars.len() - keep_end..].iter().collect();
    format!("{}…{}", start.trim_end(), end.trim_start())
}

pub fn format_human_size(bytes: u64) -> String {
    if bytes < 1024 {
        format!("{bytes} B")
    } else {
        format_bytes(bytes)
    }
}

pub fn format_exact_bytes(bytes: u64) -> String {
    let digits = bytes.to_string();
    let mut out = String::with_capacity(digits.len() + digits.len() / 3);
    for (idx, ch) in digits.chars().rev().enumerate() {
        if idx > 0 && idx % 3 == 0 {
            out.push(',');
        }
        out.push(ch);
    }
    out.chars().rev().collect()
}

pub fn format_size_with_exact(bytes: u64) -> String {
    if bytes < 1024 {
        format!("{} B", format_exact_bytes(bytes))
    } else {
        format!(
            "{} ({} B)",
            format_bytes(bytes),
            format_exact_bytes(bytes)
        )
    }
}

pub fn format_timestamp(unix_seconds: i64) -> String {
    chrono::DateTime::from_timestamp(unix_seconds, 0)
        .map(|time| {
            time.with_timezone(&chrono::Local)
                .format("%Y-%m-%d %H:%M")
                .to_string()
        })
        .unwrap_or_else(|| tr("Unknown date"))
}

pub fn sort_entries(entries: &mut [PersonalDirectoryEntry]) {
    entries.sort_by(|left, right| {
        let left_is_dir = left.kind == "directory";
        let right_is_dir = right.kind == "directory";
        right_is_dir
            .cmp(&left_is_dir)
            .then_with(|| left.name.to_lowercase().cmp(&right.name.to_lowercase()))
            .then_with(|| left.name.cmp(&right.name))
    });
}

pub fn filter_entries(
    entries: &[PersonalDirectoryEntry],
    query: &str,
    category: FileCategory,
) -> Vec<PersonalDirectoryEntry> {
    let needle = query.trim().to_lowercase();
    entries
        .iter()
        .filter(|entry| {
            let category_ok = match category {
                FileCategory::All => true,
                target => {
                    entry.kind != "directory" && FileCategory::from_name(&entry.name) == target
                }
            };
            if !category_ok {
                return false;
            }
            if needle.is_empty() {
                return true;
            }
            entry.name.to_lowercase().contains(&needle)
                || entry_type_badge(entry).to_lowercase().contains(&needle)
        })
        .cloned()
        .collect()
}

pub fn breadcrumb_segments(is_home: bool, relative_path: &str) -> Vec<BreadcrumbSegment> {
    let root_label = if is_home {
        tr("Home")
    } else {
        "/".to_string()
    };
    let mut segments = vec![BreadcrumbSegment {
        label: root_label,
        relative_path: String::new(),
    }];
    let mut acc = String::new();
    for part in relative_path.split('/').filter(|part| !part.is_empty()) {
        if !acc.is_empty() {
            acc.push('/');
        }
        acc.push_str(part);
        segments.push(BreadcrumbSegment {
            label: part.to_string(),
            relative_path: acc.clone(),
        });
    }
    segments
}

pub fn split_file_target(relative_path: &str) -> (&str, &str) {
    relative_path
        .rsplit_once('/')
        .map_or(("", relative_path), |(parent, name)| (parent, name))
}

pub fn join_relative(parent: &str, name: &str) -> String {
    if parent.is_empty() {
        name.to_string()
    } else {
        format!("{parent}/{name}")
    }
}

pub fn display_relative_path(relative_path: &str) -> String {
    if relative_path.is_empty() {
        "~/".to_string()
    } else {
        format!("~/{relative_path}")
    }
}

pub fn history_query_failed(error: &anyhow::Error) -> bool {
    let message = error.to_string();
    message.contains("Authorization failed")
        || message.contains("Failed to browse historical Personal Files")
}

/// Choose a non-overwriting file path inside `parent`.
///
/// If the original filename no longer exists (the file was deleted), restores it
/// under its exact original name. If a file already exists there, appends a
/// human-readable restored suffix while preserving the file extension.
pub fn unique_file_destination(parent: &Path, original_name: &str, tag: &str) -> PathBuf {
    let direct = parent.join(original_name);
    if !direct.exists() {
        return direct;
    }
    let (stem, ext) = split_filename_stem_ext(original_name);
    let base = if tag.is_empty() {
        format!("{stem} (Restored){ext}")
    } else {
        format!("{stem} (Restored {tag}){ext}")
    };
    let first = parent.join(&base);
    if !first.exists() {
        return first;
    }
    for suffix in 2..=10_000 {
        let candidate_name = if tag.is_empty() {
            format!("{stem} (Restored {suffix}){ext}")
        } else {
            format!("{stem} (Restored {tag} #{suffix}){ext}")
        };
        let candidate = parent.join(candidate_name);
        if !candidate.exists() {
            return candidate;
        }
    }
    parent.join(format!(
        "{stem} (Restored {}){ext}",
        chrono::Local::now().timestamp()
    ))
}

fn split_filename_stem_ext(name: &str) -> (&str, &str) {
    // Keep dotfiles without another dot (e.g. ".bashrc") as stem-only.
    if let Some((stem, ext)) = name.rsplit_once('.')
        && !stem.is_empty()
        && !ext.is_empty()
        && ext.len() <= 16
    {
        return (stem, &name[stem.len()..]);
    }
    (name, "")
}

pub fn unique_dir_destination(parent: &Path, leaf: &str) -> PathBuf {
    let first = parent.join(leaf);
    if !first.exists() {
        return first;
    }
    for suffix in 1..=10_000 {
        let candidate = parent.join(format!("{leaf} (Recovered {suffix})"));
        if !candidate.exists() {
            return candidate;
        }
    }
    parent.join(format!(
        "Recovered Personal Files {}",
        chrono::Local::now().timestamp()
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn file(name: &str) -> PersonalDirectoryEntry {
        PersonalDirectoryEntry {
            name: name.to_string(),
            kind: "file".to_string(),
            size: 1200,
            modified_unix_seconds: 1_700_000_000,
        }
    }

    fn dir(name: &str) -> PersonalDirectoryEntry {
        PersonalDirectoryEntry {
            name: name.to_string(),
            kind: "directory".to_string(),
            size: 0,
            modified_unix_seconds: 1_700_000_000,
        }
    }

    #[test]
    fn relative_join_never_adds_a_leading_separator() {
        assert_eq!(join_relative("", "Documents"), "Documents");
        assert_eq!(
            join_relative("Documents", "report.odt"),
            "Documents/report.odt"
        );
    }

    #[test]
    fn focused_file_history_splits_root_and_nested_files() {
        assert_eq!(split_file_target("notes.txt"), ("", "notes.txt"));
        assert_eq!(
            split_file_target("Documents/Reports/report.odt"),
            ("Documents/Reports", "report.odt")
        );
    }

    #[test]
    fn focused_history_does_not_hide_authorization_or_transport_failures() {
        assert!(history_query_failed(&anyhow::anyhow!(
            "Authorization failed: dismissed"
        )));
        assert!(history_query_failed(&anyhow::anyhow!(
            "Failed to browse historical Personal Files"
        )));
        assert!(!history_query_failed(&anyhow::anyhow!(
            "Could not open personal path: not found"
        )));
    }

    #[test]
    fn shorten_middle_preserves_extension_and_handles_utf8() {
        let long = "IMG_20261224_Kyoto_Temple_Sunset_HDR_0198.jpg";
        let short = shorten_middle(long, 28);
        assert!(short.ends_with("_0198.jpg"), "got: {short}");
        assert!(short.starts_with("IMG_2026"), "got: {short}");
        assert!(short.contains('…'));

        let cjk = "二零二六年第四季度研发架构评审最终定稿文档版本二.pdf";
        let short_cjk = shorten_middle(cjk, 18);
        assert!(short_cjk.ends_with(".pdf"), "got: {short_cjk}");
        assert!(short_cjk.contains('…'));
    }

    #[test]
    fn categories_and_icons_classify_common_formats() {
        assert_eq!(FileCategory::from_name("photo.PNG"), FileCategory::Images);
        assert_eq!(FileCategory::from_name("report.pdf"), FileCategory::Documents);
        assert_eq!(FileCategory::from_name("fstab"), FileCategory::Code);
        assert_eq!(FileCategory::from_name("archive.tar.zst"), FileCategory::Archives);
        assert_eq!(FileCategory::from_name("clip.mkv"), FileCategory::Media);
        assert_eq!(entry_icon_name(&dir("Docs")), "folder-symbolic");
        assert_eq!(entry_icon_name(&file("pic.webp")), "image-x-generic-symbolic");
        assert_eq!(entry_icon_name(&file("clip.mkv")), "video-x-generic-symbolic");
        assert_eq!(entry_icon_name(&file("song.flac")), "audio-x-generic-symbolic");
    }

    #[test]
    fn sort_and_filter_keep_directories_first_and_apply_category() {
        let mut entries = vec![
            file("zeta.png"),
            dir("beta"),
            file("alpha.md"),
            dir("Alpha"),
        ];
        sort_entries(&mut entries);
        let names: Vec<&str> = entries.iter().map(|e| e.name.as_str()).collect();
        assert_eq!(names, vec!["Alpha", "beta", "alpha.md", "zeta.png"]);

        let images = filter_entries(&entries, "", FileCategory::Images);
        assert_eq!(images.len(), 1);
        assert_eq!(images[0].name, "zeta.png");

        let by_query = filter_entries(&entries, "alpha", FileCategory::All);
        assert_eq!(by_query.len(), 2);
    }

    #[test]
    fn breadcrumbs_build_cumulative_relative_paths() {
        let crumbs = breadcrumb_segments(true, "Pictures/Kyoto-Trip/RAW");
        assert_eq!(crumbs.len(), 4);
        assert_eq!(crumbs[0].relative_path, "");
        assert_eq!(crumbs[1].label, "Pictures");
        assert_eq!(crumbs[1].relative_path, "Pictures");
        assert_eq!(crumbs[2].label, "Kyoto-Trip");
        assert_eq!(crumbs[2].relative_path, "Pictures/Kyoto-Trip");
        assert_eq!(crumbs[3].label, "RAW");
        assert_eq!(crumbs[3].relative_path, "Pictures/Kyoto-Trip/RAW");
    }

    #[test]
    fn format_size_displays_clean_bytes_and_exact_grouping() {
        assert_eq!(format_human_size(0), "0 B");
        assert_eq!(format_human_size(742), "742 B");
        assert_eq!(format_human_size(2048), "2.00 KiB");
        assert_eq!(format_exact_bytes(5_054_136), "5,054,136");
        assert_eq!(format_size_with_exact(2048), "2.00 KiB (2,048 B)");
    }

    #[test]
    fn unique_file_destination_keeps_name_when_deleted_and_suffixes_when_present() {
        let root = std::env::temp_dir().join(format!(
            "btrfs-snapshots-manager-file-dest-{}",
            chrono::Utc::now().timestamp_nanos_opt().unwrap()
        ));
        std::fs::create_dir(&root).unwrap();

        // Missing file restores to exact original name.
        assert_eq!(
            unique_file_destination(&root, "report.pdf", "2026-12-29 14-00"),
            root.join("report.pdf")
        );

        // Existing file gets timestamped copy preserving extension.
        std::fs::write(root.join("report.pdf"), b"live").unwrap();
        let copy1 = unique_file_destination(&root, "report.pdf", "2026-12-29 14-00");
        assert_eq!(copy1, root.join("report (Restored 2026-12-29 14-00).pdf"));

        std::fs::write(&copy1, b"copy1").unwrap();
        let copy2 = unique_file_destination(&root, "report.pdf", "2026-12-29 14-00");
        assert_eq!(copy2, root.join("report (Restored 2026-12-29 14-00 #2).pdf"));

        // Dotfile keeps dotfile name cleanly.
        std::fs::write(root.join(".bashrc"), b"rc").unwrap();
        assert_eq!(
            unique_file_destination(&root, ".bashrc", "2026-12-29"),
            root.join(".bashrc (Restored 2026-12-29)")
        );

        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn recovery_destination_does_not_select_an_existing_path() {
        let root = std::env::temp_dir().join(format!(
            "btrfs-snapshots-manager-personal-destination-{}",
            chrono::Utc::now().timestamp_nanos_opt().unwrap()
        ));
        std::fs::create_dir(&root).unwrap();
        std::fs::create_dir(root.join("Documents")).unwrap();
        assert_eq!(
            unique_dir_destination(&root, "Documents"),
            root.join("Documents (Recovered 1)")
        );
        std::fs::remove_dir_all(root).unwrap();
    }
}
