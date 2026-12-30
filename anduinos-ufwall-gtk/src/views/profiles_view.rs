use adw::prelude::*;
use adw::subclass::prelude::*;
use gtk::glib;
use std::cell::{Cell, RefCell};
use std::collections::HashSet;
use std::rc::Rc;

use crate::i18n::i18n;
use crate::ufw::backend;
use crate::ufw::show_error;
use crate::ufw::types::{AppProfile, UfwRule};

/// Pure, testable multi-field search matcher for Application Profiles.
///
/// Matches against profile title (raw + localized), ports (e.g. `22`, `445`),
/// and description (raw + localized, e.g. `smb`, `ssh`, `http`).
pub fn profile_matches_query(
    profile: &AppProfile,
    localized_title: &str,
    localized_desc: &str,
    query: &str,
) -> bool {
    let q = query.trim().to_lowercase();
    if q.is_empty() {
        return true;
    }
    let haystack = [
        profile.title.to_lowercase(),
        localized_title.to_lowercase(),
        profile.ports.to_lowercase(),
        profile.description.to_lowercase(),
        localized_desc.to_lowercase(),
    ];
    q.split_whitespace()
        .all(|token| haystack.iter().any(|field| field.contains(token)))
}

/// Count how many profiles are currently allowed by the active UFW rules.
pub fn count_allowed_profiles(rules: &[UfwRule], profiles: &[AppProfile]) -> usize {
    profiles
        .iter()
        .filter(|p| backend::is_app_allowed(rules, p))
        .count()
}

/// Heuristic: does the search query look like a custom port / port-range spec
/// (e.g. `8080`, `80,443/tcp`, `6000:6010/udp`) that can pre-fill Quick Allow Port?
pub fn looks_like_port_spec(query: &str) -> bool {
    let trimmed = query.trim();
    if trimmed.is_empty() || !trimmed.chars().any(|c| c.is_ascii_digit()) {
        return false;
    }
    let lowered = trimmed.to_lowercase();
    let base = lowered
        .strip_suffix("/tcp")
        .or_else(|| lowered.strip_suffix("/udp"))
        .unwrap_or(&lowered);
    !base.is_empty()
        && base
            .chars()
            .all(|c| c.is_ascii_digit() || matches!(c, ',' | ':' | '-'))
}

mod imp {
    use super::*;

    pub struct ProfilesView {
        pub stack: RefCell<Option<gtk::Stack>>,
        pub profiles_group: RefCell<Option<adw::PreferencesGroup>>,
        pub search_entry: RefCell<Option<gtk::SearchEntry>>,
        pub added_rows: RefCell<Vec<gtk::Widget>>,
        pub current_rules: RefCell<Vec<UfwRule>>,
        pub all_profiles: RefCell<Vec<AppProfile>>,
        pub is_updating: Rc<Cell<bool>>,
        pub quick_port_entry: RefCell<Option<adw::EntryRow>>,
        /// Profiles currently being toggled (prevents race conditions).
        pub in_flight: Rc<RefCell<HashSet<String>>>,
        pub on_changed: RefCell<Option<Box<dyn Fn()>>>,
    }

    impl Default for ProfilesView {
        fn default() -> Self {
            Self {
                stack: Default::default(),
                profiles_group: Default::default(),
                search_entry: Default::default(),
                added_rows: Default::default(),
                current_rules: Default::default(),
                all_profiles: Default::default(),
                is_updating: Rc::new(Cell::new(false)),
                quick_port_entry: Default::default(),
                in_flight: Rc::new(RefCell::new(HashSet::new())),
                on_changed: Default::default(),
            }
        }
    }

    #[glib::object_subclass]
    impl ObjectSubclass for ProfilesView {
        const NAME: &'static str = "ProfilesView";
        type Type = super::ProfilesView;
        type ParentType = adw::Bin;
    }

    impl ObjectImpl for ProfilesView {
        fn constructed(&self) {
            self.parent_constructed();
            self.obj().setup_ui();
        }
    }

    impl WidgetImpl for ProfilesView {}
    impl BinImpl for ProfilesView {}
}

glib::wrapper! {
    pub struct ProfilesView(ObjectSubclass<imp::ProfilesView>)
        @extends gtk::Widget, adw::Bin,
        @implements gtk::Accessible, gtk::Buildable, gtk::ConstraintTarget;
}

impl ProfilesView {
    pub fn new() -> Self {
        glib::Object::builder().build()
    }

    pub fn set_on_changed<F: Fn() + 'static>(&self, cb: F) {
        *self.imp().on_changed.borrow_mut() = Some(Box::new(cb));
    }

    fn notify_changed(&self) {
        if let Some(cb) = self.imp().on_changed.borrow().as_ref() {
            cb();
        }
    }

    fn setup_ui(&self) {
        let imp = self.imp();

        let page = adw::PreferencesPage::new();

        // 1. Quick-add group: manual port entry at top of profiles
        let quick_add_group = adw::PreferencesGroup::builder()
            .title(i18n("Quick Allow Port"))
            .description(i18n("e.g. 80,443/tcp or 8080"))
            .build();

        let port_entry = adw::EntryRow::builder()
            .title(i18n("Port / Protocol"))
            .build();

        let allow_btn = gtk::Button::builder()
            .label(i18n("Allow"))
            .css_classes(["suggested-action"])
            .valign(gtk::Align::Center)
            .build();
        port_entry.add_suffix(&allow_btn);

        quick_add_group.add(&port_entry);
        page.add(&quick_add_group);

        // 2. Multi-field search for Application Profiles
        let search_group = adw::PreferencesGroup::builder().build();
        let search_entry = gtk::SearchEntry::builder()
            .placeholder_text(i18n("Search apps, ports, or descriptions..."))
            .css_classes(["ufw-search"])
            .build();
        search_group.add(&search_entry);
        page.add(&search_group);

        let weak_search = self.downgrade();
        search_entry.connect_search_changed(move |_| {
            if let Some(view) = weak_search.upgrade() {
                view.render_profiles();
            }
        });

        // 3. Profiles list
        let profiles_group = adw::PreferencesGroup::builder()
            .title(i18n("Application Profiles"))
            .description(i18n(
                "Enabling a preset allows inbound traffic on its ports from all networks.",
            ))
            .build();
        page.add(&profiles_group);

        // Connect quick-add button
        let weak_port_entry = port_entry.downgrade();
        let weak_self = self.downgrade();
        allow_btn.connect_clicked(move |_| {
            if let (Some(entry), Some(view)) = (weak_port_entry.upgrade(), weak_self.upgrade()) {
                view.on_quick_add(&entry);
            }
        });

        // Enter key in entry also triggers add
        let weak_self2 = self.downgrade();
        port_entry.connect_activate(move |entry| {
            if let Some(view) = weak_self2.upgrade() {
                view.on_quick_add(entry);
            }
        });

        let empty_state = adw::StatusPage::builder()
            .title(i18n("No Profiles"))
            .description(i18n("No application profiles found"))
            .icon_name("application-x-executable-symbolic")
            .build();

        let stack = gtk::Stack::builder()
            .transition_type(gtk::StackTransitionType::Crossfade)
            .build();
        stack.add_named(&page, Some("profiles"));
        stack.add_named(&empty_state, Some("empty"));

        self.set_child(Some(&stack));

        *imp.quick_port_entry.borrow_mut() = Some(port_entry);
        *imp.search_entry.borrow_mut() = Some(search_entry);
        *imp.profiles_group.borrow_mut() = Some(profiles_group);
        *imp.stack.borrow_mut() = Some(stack);
    }

    fn on_quick_add(&self, entry: &adw::EntryRow) {
        let port = entry.text().to_string();
        if port.trim().is_empty() {
            return;
        }

        let params = crate::ufw::types::RuleParams {
            port: port.trim().to_string(),
            action: crate::ufw::types::Action::Allow,
            direction: None,
            protocol: None,
            from: None,
            to: None,
            interface: None,
            comment: None,
            insert_position: None,
        };

        entry.set_sensitive(false);
        let weak_entry = entry.downgrade();
        let weak_self = self.downgrade();

        glib::spawn_future_local(async move {
            let result = tokio::task::spawn_blocking(move || backend::add_rule(&params))
                .await
                .unwrap();

            if let Some(entry) = weak_entry.upgrade() {
                entry.set_sensitive(true);
                match result {
                    Ok(_) => {
                        entry.set_text("");
                        if let Some(view) = weak_self.upgrade() {
                            view.notify_changed();
                        }
                    }
                    Err(e) => {
                        if let Some(view) = weak_self.upgrade() {
                            show_error(&view, &i18n("Error"), &e.to_string());
                        }
                    }
                }
            }
        });
    }

    pub fn update_rules(&self, rules: &[UfwRule]) {
        let imp = self.imp();
        *imp.current_rules.borrow_mut() = rules.to_vec();
        if !imp.all_profiles.borrow().is_empty() {
            self.render_profiles();
        }
    }

    pub fn update_profiles(&self, profiles: Vec<AppProfile>) {
        let imp = self.imp();
        *imp.all_profiles.borrow_mut() = profiles;
        self.render_profiles();
    }

    fn render_profiles(&self) {
        let imp = self.imp();
        imp.is_updating.set(true);

        if let Some(group) = imp.profiles_group.borrow().as_ref() {
            for row in imp.added_rows.borrow().iter() {
                group.remove(row);
            }
            imp.added_rows.borrow_mut().clear();

            let profiles = imp.all_profiles.borrow().clone();
            if profiles.is_empty() {
                if let Some(stack) = imp.stack.borrow().as_ref() {
                    stack.set_visible_child_name("empty");
                }
                imp.is_updating.set(false);
                return;
            }

            if let Some(stack) = imp.stack.borrow().as_ref() {
                stack.set_visible_child_name("profiles");
            }

            let query = imp
                .search_entry
                .borrow()
                .as_ref()
                .map(|e| e.text().to_string())
                .unwrap_or_default();

            let rules = imp.current_rules.borrow();
            let mut matched_count = 0usize;

            for profile in &profiles {
                let localized_title = i18n(&profile.title);
                let localized_desc = i18n(&profile.description);
                if !profile_matches_query(profile, &localized_title, &localized_desc, &query) {
                    continue;
                }
                matched_count += 1;

                let is_allowed = backend::is_app_allowed(&rules, profile);

                let switch = adw::SwitchRow::builder()
                    .title(&profile.title)
                    .subtitle(&format!("{} ({})", localized_desc, profile.ports))
                    .active(is_allowed)
                    .build();

                let is_updating = imp.is_updating.clone();
                let profile_name = profile.name.clone();
                let profile_ports = profile.ports.clone();
                let in_flight = imp.in_flight.clone();
                let weak_view = self.downgrade();

                switch.connect_active_notify(move |sw| {
                    if is_updating.get() {
                        return;
                    }
                    let active = sw.is_active();
                    let name_clone = profile_name.clone();
                    let ports_clone = profile_ports.clone();
                    let flight_key = if !name_clone.is_empty() {
                        name_clone.clone()
                    } else {
                        ports_clone.clone()
                    };

                    // Prevent concurrent toggles on the same profile
                    if in_flight.borrow().contains(&flight_key) {
                        let was = !active;
                        is_updating.set(true);
                        sw.set_active(was);
                        is_updating.set(false);
                        return;
                    }
                    in_flight.borrow_mut().insert(flight_key.clone());

                    let rules_snapshot = weak_view
                        .upgrade()
                        .map(|v| v.imp().current_rules.borrow().clone())
                        .unwrap_or_default();

                    let sw_clone = sw.clone();
                    let in_flight_clone = in_flight.clone();
                    let key_for_cleanup = flight_key.clone();
                    let is_updating_clone = is_updating.clone();
                    let weak_v = weak_view.clone();

                    glib::spawn_future_local(glib::clone!(
                        #[weak]
                        sw_clone,
                        async move {
                            sw_clone.set_sensitive(false);

                            let result = tokio::task::spawn_blocking(move || {
                                if active {
                                    backend::allow_app(&ports_clone)
                                } else {
                                    backend::delete_app_profile(
                                        &name_clone,
                                        &ports_clone,
                                        &rules_snapshot,
                                    )
                                }
                            })
                            .await
                            .unwrap();

                            in_flight_clone.borrow_mut().remove(&key_for_cleanup);

                            match result {
                                Ok(_) => {
                                    sw_clone.set_sensitive(true);
                                    if let Some(view) = weak_v.upgrade() {
                                        view.notify_changed();
                                    }
                                }
                                Err(e) => {
                                    // Revert cleanly on Polkit cancel or backend failure
                                    is_updating_clone.set(true);
                                    sw_clone.set_active(!active);
                                    is_updating_clone.set(false);
                                    sw_clone.set_sensitive(true);
                                    show_error(&sw_clone, &i18n("Error"), &e.to_string());
                                }
                            }
                        }
                    ));
                });

                group.add(&switch);
                imp.added_rows
                    .borrow_mut()
                    .push(switch.upcast::<gtk::Widget>());
            }

            if matched_count == 0 {
                let empty_row = adw::ActionRow::builder()
                    .title(i18n("No matching profiles"))
                    .subtitle(i18n(
                        "Use Quick Allow Port above to open a custom port or range.",
                    ))
                    .activatable(false)
                    .build();

                let jump_btn = gtk::Button::builder()
                    .label(i18n("Use Quick Allow Port"))
                    .css_classes(["suggested-action"])
                    .valign(gtk::Align::Center)
                    .build();

                let query_copy = query.trim().to_string();
                let weak_view = self.downgrade();
                jump_btn.connect_clicked(move |_| {
                    if let Some(view) = weak_view.upgrade() {
                        if let Some(entry) = view.imp().quick_port_entry.borrow().as_ref() {
                            if looks_like_port_spec(&query_copy) {
                                entry.set_text(&query_copy);
                            }
                            entry.grab_focus();
                        }
                    }
                });

                empty_row.add_suffix(&jump_btn);
                group.add(&empty_row);
                imp.added_rows
                    .borrow_mut()
                    .push(empty_row.upcast::<gtk::Widget>());
            }
        }

        imp.is_updating.set(false);
    }
}

impl Default for ProfilesView {
    fn default() -> Self {
        Self::new()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ufw::types::{Action, Direction};

    fn sample_profile(title: &str, ports: &str, desc: &str) -> AppProfile {
        AppProfile {
            name: title.to_string(),
            title: title.to_string(),
            description: desc.to_string(),
            ports: ports.to_string(),
        }
    }

    #[test]
    fn search_matches_title_port_and_description() {
        let ssh = sample_profile("OpenSSH", "22/tcp", "Secure shell server");
        let samba = sample_profile("Samba", "137,138/udp|139,445/tcp", "SMB/CIFS file sharing");

        assert!(profile_matches_query(&ssh, "OpenSSH", "Secure shell server", "22"));
        assert!(profile_matches_query(&ssh, "OpenSSH", "Secure shell server", "ssh"));
        assert!(profile_matches_query(&samba, "Samba", "SMB/CIFS file sharing", "smb"));
        assert!(profile_matches_query(&samba, "Samba", "SMB/CIFS file sharing", "445"));
        assert!(!profile_matches_query(&ssh, "OpenSSH", "Secure shell server", "445"));
    }

    #[test]
    fn looks_like_port_spec_detects_ports_and_rejects_words() {
        assert!(looks_like_port_spec("8080"));
        assert!(looks_like_port_spec("80,443/tcp"));
        assert!(looks_like_port_spec("6000:6010/udp"));
        assert!(!looks_like_port_spec("smb"));
        assert!(!looks_like_port_spec(""));
    }

    #[test]
    fn count_allowed_profiles_matches_active_rules() {
        let ssh = sample_profile("OpenSSH", "22/tcp", "Secure shell");
        let http = sample_profile("HTTP", "80/tcp", "Web server");
        let rules = vec![UfwRule {
            number: 1,
            to: "22/tcp".to_string(),
            action: Action::Allow,
            direction: Direction::In,
            from: "Anywhere".to_string(),
            port: "22/tcp".to_string(),
            v6: false,
            interface: None,
            comment: None,
        }];
        assert_eq!(count_allowed_profiles(&rules, &[ssh, http]), 1);
    }
}
