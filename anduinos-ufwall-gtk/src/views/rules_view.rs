use adw::prelude::*;
use adw::subclass::prelude::*;
use gtk::glib;

use crate::i18n::i18n;
use crate::ufw::backend;
use crate::ufw::show_error;
use crate::ufw::types::{UfwRule, UfwStatus};
use crate::widgets::add_rule_dialog::AddRuleDialog;
use crate::widgets::rule_row::RuleRow;

mod imp {
    use super::*;
    use std::cell::RefCell;

    #[derive(Default)]
    pub struct RulesView {
        pub search_group: RefCell<Option<adw::PreferencesGroup>>,
        pub rules_group: RefCell<Option<adw::PreferencesGroup>>,
        pub empty_state: RefCell<Option<adw::StatusPage>>,
        pub reset_btn: RefCell<Option<gtk::Button>>,
        pub added_rows: RefCell<Vec<gtk::Widget>>,
        pub current_rules: RefCell<Vec<UfwRule>>,
        pub search_entry: RefCell<Option<gtk::SearchEntry>>,
        pub on_navigate: RefCell<Option<Box<dyn Fn(&str)>>>,
        pub on_changed: RefCell<Option<Box<dyn Fn()>>>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for RulesView {
        const NAME: &'static str = "RulesView";
        type Type = super::RulesView;
        type ParentType = adw::Bin;
    }

    impl ObjectImpl for RulesView {
        fn constructed(&self) {
            self.parent_constructed();
            self.obj().setup_ui();
        }
    }

    impl WidgetImpl for RulesView {}
    impl BinImpl for RulesView {}
}

glib::wrapper! {
    pub struct RulesView(ObjectSubclass<imp::RulesView>)
        @extends gtk::Widget, adw::Bin,
        @implements gtk::Accessible, gtk::Buildable, gtk::ConstraintTarget;
}

impl RulesView {
    pub fn new() -> Self {
        glib::Object::builder().build()
    }

    pub fn set_on_navigate<F: Fn(&str) + 'static>(&self, cb: F) {
        *self.imp().on_navigate.borrow_mut() = Some(Box::new(cb));
    }

    pub fn set_on_changed<F: Fn() + 'static>(&self, cb: F) {
        *self.imp().on_changed.borrow_mut() = Some(Box::new(cb));
    }

    fn notify_changed(&self) {
        if let Some(cb) = self.imp().on_changed.borrow().as_ref() {
            cb();
        } else {
            self.refresh_rules();
        }
    }

    fn setup_ui(&self) {
        let imp = self.imp();

        let page = adw::PreferencesPage::new();

        // Search entry for filtering rules (hidden when 0 rules)
        let search_entry = gtk::SearchEntry::builder()
            .placeholder_text(i18n("Search rules..."))
            .css_classes(["ufw-search"])
            .build();
        let search_group = adw::PreferencesGroup::builder().visible(false).build();
        search_group.add(&search_entry);
        page.add(&search_group);

        let rules_group = adw::PreferencesGroup::builder()
            .title(i18n("Firewall Rules"))
            .build();

        // Empty-state status page with direct bridge to Application Profiles
        let profiles_cta = gtk::Button::builder()
            .label(i18n("Browse Application Profiles"))
            .css_classes(["suggested-action", "pill"])
            .halign(gtk::Align::Center)
            .build();
        let weak_cta = self.downgrade();
        profiles_cta.connect_clicked(move |_| {
            if let Some(view) = weak_cta.upgrade() {
                if let Some(cb) = view.imp().on_navigate.borrow().as_ref() {
                    cb("profiles");
                }
            }
        });

        let empty_state = adw::StatusPage::builder()
            .title(i18n("No Rules"))
            .description(i18n(
                "There are no custom rules configured yet. Allow a preset app profile or add a rule manually.",
            ))
            .icon_name("security-high-symbolic")
            .child(&profiles_cta)
            .build();
        rules_group.add(&empty_state);

        page.add(&rules_group);

        let weak_self = self.downgrade();
        search_entry.connect_search_changed(move |entry| {
            if let Some(view) = weak_self.upgrade() {
                view.apply_filter(entry.text().to_string());
            }
        });

        let add_btn = gtk::Button::builder()
            .label(i18n("Add Rule"))
            .css_classes(["suggested-action"])
            .valign(gtk::Align::Center)
            .build();

        let weak_add = self.downgrade();
        add_btn.connect_clicked(move |_| {
            if let Some(view) = weak_add.upgrade() {
                if let Some(root) = view.root() {
                    let dialog = AddRuleDialog::new();
                    let weak_saved = view.downgrade();
                    dialog.set_on_saved(move || {
                        if let Some(v) = weak_saved.upgrade() {
                            v.notify_changed();
                        }
                    });
                    dialog.present(Some(&root));
                }
            }
        });

        let reset_btn = gtk::Button::builder()
            .label(i18n("Delete All"))
            .css_classes(["destructive-action"])
            .valign(gtk::Align::Center)
            .visible(false)
            .build();

        let weak_reset = self.downgrade();
        reset_btn.connect_clicked(move |_| {
            if let Some(view) = weak_reset.upgrade() {
                let dialog = adw::AlertDialog::builder()
                    .heading(i18n("Delete All Rules?"))
                    .body(i18n(
                        "This will delete all custom rules. This action cannot be undone.",
                    ))
                    .build();
                dialog.add_response("cancel", &i18n("Cancel"));
                dialog.add_response("delete_all", &i18n("Delete All"));
                dialog.set_response_appearance("delete_all", adw::ResponseAppearance::Destructive);
                dialog.set_default_response(Some("cancel"));
                dialog.set_close_response("cancel");

                let v = view.downgrade();
                let parent_window = view.root().and_then(|r| r.downcast::<gtk::Window>().ok());
                dialog.choose(
                    parent_window.as_ref(),
                    gtk::gio::Cancellable::NONE,
                    move |response| {
                        if response == "delete_all" {
                            if let Some(view) = v.upgrade() {
                                glib::spawn_future_local(async move {
                                    let result = tokio::task::spawn_blocking(move || {
                                        backend::delete_all_rules()
                                    })
                                    .await
                                    .unwrap();
                                    match result {
                                        Ok(_) => view.notify_changed(),
                                        Err(e) => {
                                            show_error(&view, &i18n("Error"), &e.to_string());
                                        }
                                    }
                                });
                            }
                        }
                    },
                );
            }
        });

        let header_box = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .spacing(8)
            .valign(gtk::Align::Center)
            .build();
        header_box.append(&reset_btn);
        header_box.append(&add_btn);

        rules_group.set_header_suffix(Some(&header_box));

        self.set_child(Some(&page));

        *imp.search_group.borrow_mut() = Some(search_group);
        *imp.search_entry.borrow_mut() = Some(search_entry);
        *imp.rules_group.borrow_mut() = Some(rules_group);
        *imp.empty_state.borrow_mut() = Some(empty_state);
        *imp.reset_btn.borrow_mut() = Some(reset_btn);
    }

    pub fn update(&self, status: &UfwStatus) {
        let imp = self.imp();
        self.set_sensitive(status.active);

        *imp.current_rules.borrow_mut() = status.rules.clone();

        let has_rules = !status.rules.is_empty();
        if let Some(sg) = imp.search_group.borrow().as_ref() {
            sg.set_visible(has_rules);
        }
        if let Some(btn) = imp.reset_btn.borrow().as_ref() {
            btn.set_visible(has_rules);
            btn.set_sensitive(has_rules);
        }

        self.render_rows();
    }

    fn render_rows(&self) {
        let imp = self.imp();

        if let Some(group) = imp.rules_group.borrow().as_ref() {
            for row in imp.added_rows.borrow().iter() {
                group.remove(row);
            }
            imp.added_rows.borrow_mut().clear();

            let rules = imp.current_rules.borrow().clone();
            let has_rules = !rules.is_empty();

            if let Some(empty) = imp.empty_state.borrow().as_ref() {
                empty.set_visible(!has_rules);
            }

            if !has_rules {
                return;
            }

            let filter = imp
                .search_entry
                .borrow()
                .as_ref()
                .map(|e| e.text().to_string().trim().to_lowercase())
                .unwrap_or_default();

            let weak_self = self.downgrade();
            let mut added = imp.added_rows.borrow_mut();
            let mut shown = 0usize;

            for rule in &rules {
                if !filter.is_empty() {
                    let port_lower = rule.port.to_lowercase();
                    let from_lower = rule.from.to_lowercase();
                    let to_lower = rule.to.to_lowercase();
                    if !port_lower.contains(&filter)
                        && !from_lower.contains(&filter)
                        && !to_lower.contains(&filter)
                    {
                        continue;
                    }
                }

                let weak_edit = weak_self.clone();
                let on_edit = Box::new(move |num: u32| {
                    if let Some(view) = weak_edit.upgrade() {
                        view.on_edit_rule(num);
                    }
                });
                let weak_del = weak_self.clone();
                let on_deleted = Box::new(move || {
                    if let Some(view) = weak_del.upgrade() {
                        view.notify_changed();
                    }
                });
                let row = RuleRow::new(rule, on_edit, on_deleted);
                group.add(&row);
                added.push(row.upcast::<gtk::Widget>());
                shown += 1;
            }

            if shown == 0 {
                let no_match = adw::ActionRow::builder()
                    .title(i18n("No matching rules"))
                    .subtitle(i18n("Try a different port, address, or clear the search filter."))
                    .activatable(false)
                    .build();
                group.add(&no_match);
                added.push(no_match.upcast::<gtk::Widget>());
            }
        }
    }

    fn refresh_rules(&self) {
        let weak_self = self.downgrade();
        glib::spawn_future_local(async move {
            let result = tokio::task::spawn_blocking(backend::read_status)
                .await
                .unwrap();
            if let Some(view) = weak_self.upgrade() {
                match result {
                    Ok(status) => view.update(&status),
                    Err(e) => {
                        eprintln!("refresh_rules: failed to read status: {}", e);
                    }
                }
            }
        });
    }

    fn on_edit_rule(&self, num: u32) {
        let imp = self.imp();
        let rules = imp.current_rules.borrow();
        if let Some(rule) = rules.iter().find(|r| r.number == num) {
            if let Some(root) = self.root() {
                let dialog = AddRuleDialog::new();
                dialog.set_edit_data(rule);
                let weak_saved = self.downgrade();
                dialog.set_on_saved(move || {
                    if let Some(v) = weak_saved.upgrade() {
                        v.notify_changed();
                    }
                });
                dialog.present(Some(&root));
            }
        }
    }

    fn apply_filter(&self, _filter: String) {
        self.render_rows();
    }
}

impl Default for RulesView {
    fn default() -> Self {
        Self::new()
    }
}
