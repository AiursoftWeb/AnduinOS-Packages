use std::collections::HashMap;

use chrono::{DateTime, Local, NaiveDate, TimeZone, Utc};
use snapshots_manager_common::apt_history::{AptHistoryReport, AptOperation, AptTransaction};

use crate::dbus_client::{PersonalSnapshot, RecoveryDeployment};

const APT_TRANSACTION_MATCH_WINDOW_SECONDS: i64 = 180;

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub enum SnapshotScope {
    #[default]
    System,
    Home,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum SnapshotDateGroup {
    Today,
    Yesterday,
    EarlierThisWeek,
    Older,
    FactoryBaseline,
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct PackageChangeDelta {
    pub installed: usize,
    pub upgraded: usize,
    pub removed: usize,
    pub net_count_delta: Option<isize>,
}

impl PackageChangeDelta {
    pub fn from_transaction(transaction: &AptTransaction) -> Option<Self> {
        let mut installed = 0usize;
        let mut upgraded = 0usize;
        let mut removed = 0usize;
        for change in &transaction.changes {
            match change.operation {
                AptOperation::Install => installed += 1,
                AptOperation::Upgrade | AptOperation::Downgrade | AptOperation::Reinstall => {
                    upgraded += 1;
                }
                AptOperation::Remove | AptOperation::Purge => removed += 1,
            }
        }
        if installed == 0 && upgraded == 0 && removed == 0 {
            None
        } else {
            Some(Self {
                installed,
                upgraded,
                removed,
                net_count_delta: None,
            })
        }
    }

    pub fn from_net_delta(delta: isize) -> Option<Self> {
        if delta == 0 {
            None
        } else {
            Some(Self {
                installed: 0,
                upgraded: 0,
                removed: 0,
                net_count_delta: Some(delta),
            })
        }
    }

    /// Compact signed counter suitable for a pill badge (e.g. "+4 / -1", "+12", "-3", "↑5").
    pub fn compact_counter(&self) -> Option<String> {
        if self.installed > 0 && self.removed > 0 {
            return Some(format!("+{} / -{}", self.installed, self.removed));
        }
        if self.installed > 0 && self.upgraded > 0 {
            return Some(format!("+{} / ↑{}", self.installed, self.upgraded));
        }
        if self.removed > 0 && self.upgraded > 0 {
            return Some(format!("↑{} / -{}", self.upgraded, self.removed));
        }
        if self.installed > 0 {
            return Some(format!("+{}", self.installed));
        }
        if self.removed > 0 {
            return Some(format!("-{}", self.removed));
        }
        if self.upgraded > 0 {
            return Some(format!("↑{}", self.upgraded));
        }
        match self.net_count_delta {
            Some(delta) if delta > 0 => Some(format!("+{delta}")),
            Some(delta) if delta < 0 => Some(format!("-{}", delta.unsigned_abs())),
            _ => None,
        }
    }
}

#[derive(Debug, Clone)]
pub struct SnapshotItem {
    pub id: String,
    pub title: String,
    pub created_at: DateTime<Utc>,
    pub reason: String,
    pub kind: String,
    pub state: String,
    pub keep_forever: bool,
    pub kernel: Option<String>,
    pub kernel_changed: bool,
    pub package_count: Option<usize>,
    pub package_delta: Option<PackageChangeDelta>,
    pub summary: Option<String>,
    pub space: Option<snapshots_manager_common::SnapshotSpace>,
}

pub fn classify_date_group(
    created_local_date: NaiveDate,
    today: NaiveDate,
    kind: &str,
) -> SnapshotDateGroup {
    if kind == "factory" {
        return SnapshotDateGroup::FactoryBaseline;
    }
    let days = today.signed_duration_since(created_local_date).num_days();
    if days <= 0 {
        SnapshotDateGroup::Today
    } else if days == 1 {
        SnapshotDateGroup::Yesterday
    } else if days <= 6 {
        SnapshotDateGroup::EarlierThisWeek
    } else {
        SnapshotDateGroup::Older
    }
}

pub fn group_snapshots_by_date(
    items: &[SnapshotItem],
    today: NaiveDate,
) -> Vec<(SnapshotDateGroup, Vec<SnapshotItem>)> {
    let mut today_items = Vec::new();
    let mut yesterday_items = Vec::new();
    let mut week_items = Vec::new();
    let mut older_items = Vec::new();
    let mut factory_items = Vec::new();

    for item in items {
        let local_date = item.created_at.with_timezone(&Local).date_naive();
        match classify_date_group(local_date, today, &item.kind) {
            SnapshotDateGroup::Today => today_items.push(item.clone()),
            SnapshotDateGroup::Yesterday => yesterday_items.push(item.clone()),
            SnapshotDateGroup::EarlierThisWeek => week_items.push(item.clone()),
            SnapshotDateGroup::Older => older_items.push(item.clone()),
            SnapshotDateGroup::FactoryBaseline => factory_items.push(item.clone()),
        }
    }

    let mut groups = Vec::new();
    for (group, bucket) in [
        (SnapshotDateGroup::Today, today_items),
        (SnapshotDateGroup::Yesterday, yesterday_items),
        (SnapshotDateGroup::EarlierThisWeek, week_items),
        (SnapshotDateGroup::Older, older_items),
        (SnapshotDateGroup::FactoryBaseline, factory_items),
    ] {
        if !bucket.is_empty() {
            groups.push((group, bucket));
        }
    }
    groups
}

/// Populate package counts, kernel change indicators, and real package deltas on
/// newest-first sorted System snapshots.
pub fn enrich_system_snapshots(
    items: &mut [SnapshotItem],
    package_counts: &HashMap<String, usize>,
    apt_history: Option<&AptHistoryReport>,
) {
    for item in items.iter_mut() {
        item.package_count = package_counts.get(&item.id).copied();
        item.kernel_changed = false;
        item.package_delta = None;
    }

    for idx in 0..items.len() {
        let (head, tail) = items.split_at_mut(idx + 1);
        let current = &mut head[idx];
        if current.state != "ready" {
            continue;
        }
        let older_ready = tail.iter().find(|older| older.state == "ready");

        if let Some(older) = older_ready
            && let (Some(curr_k), Some(prev_k)) = (&current.kernel, &older.kernel)
            && curr_k != prev_k
        {
            current.kernel_changed = true;
        }

        if matches!(current.kind.as_str(), "apt-pre" | "apt-post")
            && let Some(report) = apt_history
            && let Some(delta) = match_apt_transaction_delta(current, report)
        {
            current.package_delta = Some(delta);
            continue;
        }

        if current.kind != "factory"
            && let Some(older) = older_ready
            && let (Some(curr_count), Some(prev_count)) =
                (current.package_count, older.package_count)
        {
            let diff = curr_count as isize - prev_count as isize;
            current.package_delta = PackageChangeDelta::from_net_delta(diff);
        }
    }
}

fn match_apt_transaction_delta(
    item: &SnapshotItem,
    report: &AptHistoryReport,
) -> Option<PackageChangeDelta> {
    let target_ts = item.created_at.timestamp();
    let mut best: Option<(i64, &AptTransaction)> = None;
    for tx in &report.transactions {
        let anchor_naive = if item.kind == "apt-post" {
            tx.end.unwrap_or(tx.start)
        } else {
            tx.start
        };
        let Some(anchor_ts) = Local
            .from_local_datetime(&anchor_naive)
            .earliest()
            .map(|dt| dt.timestamp())
        else {
            continue;
        };
        let distance = (anchor_ts - target_ts).abs();
        if distance <= APT_TRANSACTION_MATCH_WINDOW_SECONDS
            && best.is_none_or(|(best_dist, _)| distance < best_dist)
        {
            best = Some((distance, tx));
        }
    }
    best.and_then(|(_, tx)| PackageChangeDelta::from_transaction(tx))
}

pub fn format_integer_grouped(value: usize) -> String {
    let digits = value.to_string();
    let mut out = String::with_capacity(digits.len() + digits.len() / 3);
    for (idx, ch) in digits.chars().enumerate() {
        let rem = digits.len() - idx;
        if idx > 0 && rem.is_multiple_of(3) {
            out.push(',');
        }
        out.push(ch);
    }
    out
}

pub fn ltr_isolate(text: &str) -> String {
    format!("\u{2066}{text}\u{2069}")
}

#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct SnapshotCapabilities {
    pub can_browse: bool,
    pub can_verify: bool,
    pub can_restore: bool,
    pub can_delete: bool,
    pub can_select: bool,
    pub can_pin: bool,
    pub can_rename: bool,
}

impl SnapshotCapabilities {
    pub fn for_item(scope: SnapshotScope, item: &SnapshotItem) -> Self {
        let stable = !matches!(item.state.as_str(), "creating" | "deleting");
        match scope {
            SnapshotScope::System => {
                let browsable = item.state == "ready";
                let factory = item.kind == "factory";
                let deletable_state =
                    matches!(item.state.as_str(), "ready" | "incomplete" | "broken");
                Self {
                    can_browse: browsable,
                    can_verify: stable,
                    can_restore: item.state == "ready",
                    can_delete: deletable_state && (!item.keep_forever || factory),
                    can_select: deletable_state && !item.keep_forever && !factory,
                    can_pin: item.state == "ready" && !factory,
                    can_rename: stable && !factory,
                }
            }
            SnapshotScope::Home => Self {
                can_browse: item.state == "ready",
                can_verify: stable,
                can_restore: item.state == "ready",
                can_delete: matches!(item.state.as_str(), "ready" | "broken")
                    && (!item.keep_forever || item.kind == "factory"),
                can_select: matches!(item.state.as_str(), "ready" | "broken")
                    && !item.keep_forever
                    && item.kind != "factory",
                can_pin: item.state == "ready" && item.kind != "factory",
                can_rename: stable && item.kind != "factory",
            },
        }
    }

    pub fn can_select(self) -> bool {
        self.can_select
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PagePresentation {
    Unsupported,
    Empty,
    NoMatches,
    Content,
}

impl PagePresentation {
    pub fn after_load(available: bool, total: usize, visible: usize, query: &str) -> Self {
        if !available {
            Self::Unsupported
        } else if total == 0 {
            Self::Empty
        } else if visible == 0 && !query.trim().is_empty() {
            Self::NoMatches
        } else {
            Self::Content
        }
    }
}

impl From<RecoveryDeployment> for SnapshotItem {
    fn from(value: RecoveryDeployment) -> Self {
        Self {
            id: value.id,
            title: value.title,
            created_at: value.created_at,
            reason: value.reason,
            kind: value.kind,
            state: value.state,
            keep_forever: value.pinned,
            kernel: value.kernel_release,
            kernel_changed: false,
            package_count: None,
            package_delta: None,
            summary: None,
            space: None,
        }
    }
}

impl From<PersonalSnapshot> for SnapshotItem {
    fn from(value: PersonalSnapshot) -> Self {
        Self {
            id: value.id,
            title: if value.kind == "factory" {
                "New OS".into()
            } else {
                value.title
            },
            created_at: value.created_at,
            reason: value.reason,
            kind: value.kind,
            state: value.state,
            keep_forever: value.pinned,
            kernel: None,
            kernel_changed: false,
            package_count: None,
            package_delta: None,
            summary: None,
            space: None,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn item(state: &str, pinned: bool) -> SnapshotItem {
        SnapshotItem {
            id: "id".into(),
            title: "Snapshot".into(),
            created_at: Utc::now(),
            reason: String::new(),
            kind: "manual".into(),
            state: state.into(),
            keep_forever: pinned,
            kernel: None,
            kernel_changed: false,
            package_count: None,
            package_delta: None,
            summary: None,
            space: None,
        }
    }

    #[test]
    fn ready_system_snapshot_exposes_all_supported_actions() {
        let capabilities =
            SnapshotCapabilities::for_item(SnapshotScope::System, &item("ready", false));
        assert!(capabilities.can_browse);
        assert!(capabilities.can_verify);
        assert!(capabilities.can_restore);
        assert!(capabilities.can_delete);
        assert!(capabilities.can_pin);
        assert!(capabilities.can_rename);
    }

    #[test]
    fn ready_system_snapshot_is_always_reusable() {
        let capabilities =
            SnapshotCapabilities::for_item(SnapshotScope::System, &item("ready", false));
        assert!(capabilities.can_restore);
    }

    #[test]
    fn completed_rollback_fallback_is_an_ordinary_deletable_snapshot() {
        let mut fallback = item("ready", false);
        fallback.kind = "pre-rollback".into();
        let capabilities = SnapshotCapabilities::for_item(SnapshotScope::System, &fallback);
        assert!(capabilities.can_delete);
        assert!(capabilities.can_pin);
    }

    #[test]
    fn damaged_snapshots_can_be_checked_and_safely_removed() {
        for state in ["broken", "incomplete"] {
            let capabilities =
                SnapshotCapabilities::for_item(SnapshotScope::System, &item(state, false));
            assert!(capabilities.can_verify, "{state}");
            assert!(capabilities.can_delete, "{state}");
            assert!(!capabilities.can_browse, "{state}");
            assert!(!capabilities.can_restore, "{state}");
        }
    }

    #[test]
    fn home_exposes_browsing_and_whole_snapshot_restore() {
        let capabilities =
            SnapshotCapabilities::for_item(SnapshotScope::Home, &item("ready", false));
        assert!(capabilities.can_browse);
        assert!(capabilities.can_restore);
    }

    #[test]
    fn pinned_snapshots_are_not_batch_selectable() {
        let capabilities =
            SnapshotCapabilities::for_item(SnapshotScope::Home, &item("ready", true));
        assert!(!capabilities.can_delete);
        assert!(!capabilities.can_select());
        assert!(capabilities.can_pin);
    }

    #[test]
    fn both_factory_scopes_have_identical_visible_protected_capabilities() {
        let mut factory = item("ready", true);
        factory.kind = "factory".into();
        let system = SnapshotCapabilities::for_item(SnapshotScope::System, &factory);
        let home = SnapshotCapabilities::for_item(SnapshotScope::Home, &factory);
        assert!(home.can_restore && home.can_browse && home.can_delete);
        assert!(!home.can_pin && !home.can_rename && !home.can_select);
        assert_eq!(system.can_restore, home.can_restore);
        assert_eq!(system.can_browse, home.can_browse);
        assert_eq!(system.can_delete, home.can_delete);
    }

    #[test]
    fn factory_snapshot_requires_its_dedicated_delete_flow() {
        let mut factory = item("ready", true);
        factory.kind = "factory".into();
        factory.title = "New OS".into();
        let capabilities = SnapshotCapabilities::for_item(SnapshotScope::System, &factory);
        assert!(capabilities.can_restore);
        assert!(capabilities.can_delete);
        assert!(!capabilities.can_select());
        assert!(!capabilities.can_pin);
        assert!(!capabilities.can_rename);
    }

    #[test]
    fn page_presentation_distinguishes_empty_search_and_unsupported() {
        assert_eq!(
            PagePresentation::after_load(false, 3, 3, ""),
            PagePresentation::Unsupported
        );
        assert_eq!(
            PagePresentation::after_load(true, 0, 0, ""),
            PagePresentation::Empty
        );
        assert_eq!(
            PagePresentation::after_load(true, 3, 0, "missing"),
            PagePresentation::NoMatches
        );
        assert_eq!(
            PagePresentation::after_load(true, 3, 2, ""),
            PagePresentation::Content
        );
    }

    #[test]
    fn date_grouping_splits_today_yesterday_week_older_and_factory() {
        let today = NaiveDate::from_ymd_opt(2026, 12, 29).unwrap();
        assert_eq!(
            classify_date_group(today, today, "automatic"),
            SnapshotDateGroup::Today
        );
        assert_eq!(
            classify_date_group(
                NaiveDate::from_ymd_opt(2026, 12, 28).unwrap(),
                today,
                "manual"
            ),
            SnapshotDateGroup::Yesterday
        );
        assert_eq!(
            classify_date_group(
                NaiveDate::from_ymd_opt(2026, 12, 23).unwrap(),
                today,
                "apt-pre"
            ),
            SnapshotDateGroup::EarlierThisWeek
        );
        assert_eq!(
            classify_date_group(
                NaiveDate::from_ymd_opt(2026, 12, 22).unwrap(),
                today,
                "automatic"
            ),
            SnapshotDateGroup::Older
        );
        assert_eq!(
            classify_date_group(today, today, "factory"),
            SnapshotDateGroup::FactoryBaseline
        );
    }

    #[test]
    fn enrich_system_snapshots_detects_kernel_changes_and_package_deltas() {
        use snapshots_manager_common::apt_history::AptPackageChange;

        let now = Utc::now();
        let mut s_new = item("ready", false);
        s_new.id = "new".into();
        s_new.kind = "apt-pre".into();
        s_new.created_at = now;
        s_new.kernel = Some("7.0.0-48-generic".into());

        let mut s_mid = item("ready", false);
        s_mid.id = "mid".into();
        s_mid.kind = "manual".into();
        s_mid.created_at = now - chrono::Duration::hours(2);
        s_mid.kernel = Some("7.0.0-46-generic".into());

        let mut s_factory = item("ready", true);
        s_factory.id = "factory".into();
        s_factory.kind = "factory".into();
        s_factory.created_at = now - chrono::Duration::days(10);
        s_factory.kernel = Some("7.0.0-46-generic".into());

        let mut items = vec![s_new, s_mid, s_factory];
        let mut counts = HashMap::new();
        counts.insert("new".into(), 2580);
        counts.insert("mid".into(), 2574);
        counts.insert("factory".into(), 2562);

        let local_start = now.with_timezone(&Local).naive_local();
        let report = AptHistoryReport {
            transactions: vec![AptTransaction {
                start: local_start,
                end: Some(local_start),
                command_line: Some("apt install foo".into()),
                requested_by: None,
                changes: vec![
                    AptPackageChange {
                        operation: AptOperation::Install,
                        package: "pkg-a".into(),
                        old_version: None,
                        new_version: Some("1.0".into()),
                        automatic: false,
                    },
                    AptPackageChange {
                        operation: AptOperation::Install,
                        package: "pkg-b".into(),
                        old_version: None,
                        new_version: Some("1.0".into()),
                        automatic: true,
                    },
                    AptPackageChange {
                        operation: AptOperation::Remove,
                        package: "pkg-old".into(),
                        old_version: Some("0.9".into()),
                        new_version: None,
                        automatic: false,
                    },
                ],
            }],
            issues: Vec::new(),
        };

        enrich_system_snapshots(&mut items, &counts, Some(&report));
        assert!(items[0].kernel_changed);
        assert_eq!(
            items[0].package_delta.and_then(|d| d.compact_counter()),
            Some("+2 / -1".into())
        );
        assert!(!items[1].kernel_changed);
        assert_eq!(
            items[1].package_delta.and_then(|d| d.compact_counter()),
            Some("+12".into())
        );
        assert!(!items[2].kernel_changed);
        assert_eq!(items[2].package_delta, None);
        assert_eq!(format_integer_grouped(2578), "2,578");
        assert_eq!(format_integer_grouped(999), "999");
        assert_eq!(ltr_isolate("+2 / -1"), "\u{2066}+2 / -1\u{2069}");
    }
}
