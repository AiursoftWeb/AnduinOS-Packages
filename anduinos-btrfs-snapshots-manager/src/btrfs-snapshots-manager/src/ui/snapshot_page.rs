use std::cell::{Cell, RefCell};
use std::collections::HashSet;
use std::rc::Rc;

use adw::prelude::*;
use adw::subclass::prelude::*;
use gtk::{gio, glib};
use libadwaita as adw;

use snapshots_manager_common::AutomationConfig;
use snapshots_manager_common::apt_history::AptHistoryReport;

use crate::dbus_client::{
    PendingRecovery, RecoveryDeployment, RecoveryEngineStatus, SnapshotsManagerHelperClient,
    VerificationResult,
};
use crate::i18n::{tr, trf};

use super::history;
use super::snapshot_model::{
    PagePresentation, SnapshotCapabilities, SnapshotDateGroup, SnapshotItem, SnapshotScope,
    enrich_system_snapshots, format_integer_grouped, group_snapshots_by_date, ltr_isolate,
};

const ROLLBACK_RESTART_COUNTDOWN_SECONDS: u32 = 60;
const PAGE_CLAMP_MAX_WIDTH: i32 = 1000;

fn page_clamp(child: &impl IsA<gtk::Widget>) -> adw::Clamp {
    let clamp = adw::Clamp::new();
    clamp.set_maximum_size(PAGE_CLAMP_MAX_WIDTH);
    clamp.set_tightening_threshold(PAGE_CLAMP_MAX_WIDTH);
    clamp.set_child(Some(child));
    clamp
}

#[derive(Clone, Debug)]
enum FactoryResetPreparation {
    Ready {
        item: SnapshotItem,
        factory_home_available: bool,
    },
    MissingFactorySnapshot,
    Unsupported,
}

#[derive(Clone, Copy, Debug, Default, Eq, PartialEq)]
pub(super) enum PendingBannerAction {
    #[default]
    None,
    Cancel,
    Reconcile,
}

mod imp {
    use super::*;

    #[derive(Default)]
    pub struct SnapshotPage {
        pub scope: Cell<SnapshotScope>,
        pub parent: glib::WeakRef<adw::ApplicationWindow>,
        pub items: RefCell<Vec<SnapshotItem>>,
        pub selected: RefCell<HashSet<String>>,
        pub query: RefCell<String>,
        pub available: Cell<bool>,
        pub refreshing: Cell<bool>,
        pub refresh_pending: Cell<bool>,
        pub selection_mode: Cell<bool>,
        pub controls: RefCell<Option<gtk::Box>>,
        pub primary_actions: RefCell<Option<gtk::Box>>,
        pub search: RefCell<Option<gtk::SearchEntry>>,
        pub create: RefCell<Option<gtk::Button>>,
        pub browse_latest: RefCell<Option<gtk::Button>>,
        pub selection_toggle: RefCell<Option<gtk::ToggleButton>>,
        pub selection_revealer: RefCell<Option<gtk::Revealer>>,
        pub selection_label: RefCell<Option<gtk::Label>>,
        pub delete_selected: RefCell<Option<gtk::Button>>,
        pub status_strip_revealer: RefCell<Option<gtk::Revealer>>,
        pub status_strip_box: RefCell<Option<gtk::Box>>,
        pub status_strip_icon: RefCell<Option<gtk::Image>>,
        pub status_strip_label: RefCell<Option<gtk::Label>>,
        pub status_strip_pill: RefCell<Option<gtk::Label>>,
        pub status_strip_actions: RefCell<Option<gtk::Box>>,
        pub status_strip_auto_btn: RefCell<Option<gtk::Button>>,
        pub status_strip_disk_btn: RefCell<Option<gtk::Button>>,
        pub stack: RefCell<Option<gtk::Stack>>,
        pub groups_box: RefCell<Option<gtk::Box>>,
        pub empty: RefCell<Option<adw::StatusPage>>,
        pub no_matches: RefCell<Option<adw::StatusPage>>,
        pub unsupported: RefCell<Option<adw::StatusPage>>,
        pub error: RefCell<Option<adw::StatusPage>>,
        pub issue_banner: RefCell<Option<adw::Banner>>,
        pub pending_banner: RefCell<Option<adw::Banner>>,
        pub(super) pending_banner_action: Cell<PendingBannerAction>,
    }

    #[glib::object_subclass]
    impl ObjectSubclass for SnapshotPage {
        const NAME: &'static str = "SnapshotsManagerSnapshotPage";
        type Type = super::SnapshotPage;
        type ParentType = gtk::Box;
    }

    impl ObjectImpl for SnapshotPage {
        fn dispose(&self) {
            self.items.borrow_mut().clear();
            self.selected.borrow_mut().clear();
            self.controls.borrow_mut().take();
            self.primary_actions.borrow_mut().take();
            self.search.borrow_mut().take();
            self.create.borrow_mut().take();
            self.browse_latest.borrow_mut().take();
            self.selection_toggle.borrow_mut().take();
            self.selection_revealer.borrow_mut().take();
            self.selection_label.borrow_mut().take();
            self.delete_selected.borrow_mut().take();
            self.status_strip_revealer.borrow_mut().take();
            self.status_strip_box.borrow_mut().take();
            self.status_strip_icon.borrow_mut().take();
            self.status_strip_label.borrow_mut().take();
            self.status_strip_pill.borrow_mut().take();
            self.status_strip_actions.borrow_mut().take();
            self.status_strip_auto_btn.borrow_mut().take();
            self.status_strip_disk_btn.borrow_mut().take();
            self.stack.borrow_mut().take();
            self.groups_box.borrow_mut().take();
            self.empty.borrow_mut().take();
            self.no_matches.borrow_mut().take();
            self.unsupported.borrow_mut().take();
            self.error.borrow_mut().take();
            self.issue_banner.borrow_mut().take();
            self.pending_banner.borrow_mut().take();
        }
    }

    impl WidgetImpl for SnapshotPage {}
    impl BoxImpl for SnapshotPage {}
}

glib::wrapper! {
    pub struct SnapshotPage(ObjectSubclass<imp::SnapshotPage>)
        @extends gtk::Widget, gtk::Box,
        @implements gtk::Accessible, gtk::Buildable, gtk::ConstraintTarget;
}

impl SnapshotScope {
    fn noun(self) -> String {
        match self {
            Self::System => tr("system snapshot"),
            Self::Home => tr("Home snapshot"),
        }
    }

    fn automatic_title(self) -> String {
        match self {
            Self::System => tr("Automatic System Snapshots"),
            Self::Home => tr("Automatic Home Snapshots"),
        }
    }
}

impl SnapshotPage {
    pub fn new(parent: &adw::ApplicationWindow, scope: SnapshotScope) -> Self {
        let page: Self = glib::Object::builder()
            .property("orientation", gtk::Orientation::Vertical)
            .build();
        page.imp().scope.set(scope);
        page.imp().parent.set(Some(parent));
        page.setup_ui();
        page
    }

    pub fn widget(&self) -> &gtk::Widget {
        self.upcast_ref()
    }

    pub fn focus_search(&self) {
        if let Some(search) = self.imp().search.borrow().as_ref() {
            search.grab_focus();
        }
    }

    pub fn create_snapshot(&self) {
        if let Some(button) = self.imp().create.borrow().as_ref() {
            button.emit_clicked();
        }
    }

    pub fn begin_factory_reset(&self) {
        let Some(parent) = self.parent() else {
            return;
        };
        let weak = self.downgrade();
        run_operation(
            &parent,
            &tr("Checking factory reset availability…"),
            move || {
                let client = SnapshotsManagerHelperClient::new()?;
                let status = client.recovery_engine_status()?;
                let Some(target) = factory_reset_target(&status)? else {
                    if status.available && status.layout.root_filesystem.as_deref() == Some("btrfs") {
                        return Ok(FactoryResetPreparation::MissingFactorySnapshot);
                    }
                    return Ok(FactoryResetPreparation::Unsupported);
                };
                client.check_factory_reset_readiness(target.id.clone(), false)?;
                Ok(FactoryResetPreparation::Ready {
                    item: SnapshotItem::from(target),
                    factory_home_available: status.factory_home_available,
                })
            },
            move |parent, result| match result {
                Ok(FactoryResetPreparation::Ready {
                    item,
                    factory_home_available,
                }) => {
                    if let Some(page) = weak.upgrade() {
                        page.confirm_factory_reset_impact(&item, factory_home_available);
                    }
                }
                Ok(FactoryResetPreparation::MissingFactorySnapshot) => show_information(
                    parent,
                    &tr("Factory Reset Is Not Available"),
                    &tr(
                        "The initial “New OS” factory recovery point was not found (it may have been deleted), so factory reset is unavailable on this installation.",
                    ),
                ),
                Ok(FactoryResetPreparation::Unsupported) => show_information(
                    parent,
                    &tr("Factory Reset Is Not Available"),
                    &tr(
                        "This system does not support factory reset. Reinstall AnduinOS and choose the Btrfs filesystem to enable it.",
                    ),
                ),
                Err(problem) => show_information(
                    parent,
                    &tr("Factory Reset Is Not Ready"),
                    &problem.to_string(),
                ),
            },
        );
    }

    pub fn add_toolbar_wrap_setter(&self, breakpoint: &adw::Breakpoint) {
        if let Some(controls) = self.imp().controls.borrow().as_ref() {
            breakpoint.add_setter(
                controls,
                "orientation",
                Some(&gtk::Orientation::Vertical.to_value()),
            );
        }
    }

    pub fn add_compact_setters(&self, breakpoint: &adw::Breakpoint) {
        self.add_toolbar_wrap_setter(breakpoint);
        if let Some(primary_actions) = self.imp().primary_actions.borrow().as_ref() {
            breakpoint.add_setter(
                primary_actions,
                "orientation",
                Some(&gtk::Orientation::Vertical.to_value()),
            );
        }
        if let Some(status_strip_box) = self.imp().status_strip_box.borrow().as_ref() {
            breakpoint.add_setter(
                status_strip_box,
                "orientation",
                Some(&gtk::Orientation::Vertical.to_value()),
            );
        }
    }

    fn setup_ui(&self) {
        self.set_spacing(0);
        let scope = self.imp().scope.get();

        let issue_banner = adw::Banner::new("");
        issue_banner.set_revealed(false);
        self.append(&issue_banner);
        let pending_banner = adw::Banner::new("");
        pending_banner.set_revealed(false);
        let weak = self.downgrade();
        pending_banner.connect_button_clicked(move |_| {
            if let Some(page) = weak.upgrade() {
                match page.imp().pending_banner_action.get() {
                    PendingBannerAction::Cancel => page.cancel_pending_rollback(),
                    PendingBannerAction::Reconcile => page.reconcile_pending_rollback(),
                    PendingBannerAction::None => {}
                }
            }
        });
        self.append(&pending_banner);

        let controls = gtk::Box::new(gtk::Orientation::Horizontal, 10);
        controls.set_margin_top(18);
        controls.set_margin_bottom(12);
        controls.set_margin_start(24);
        controls.set_margin_end(24);
        let primary_actions = gtk::Box::new(gtk::Orientation::Horizontal, 8);

        let create = icon_label_button("list-add-symbolic", &tr("Create Snapshot Now"));
        create.set_tooltip_text(Some(&trf("Create a {0} now", &[&scope.noun()])));

        let browse_latest = if scope == SnapshotScope::Home {
            let browse_btn =
                icon_label_button("document-open-recent-symbolic", &tr("Browse & Recover Files"));
            browse_btn.add_css_class("suggested-action");
            browse_btn.set_tooltip_text(Some(&tr(
                "Browse your latest personal snapshot to preview and recover files",
            )));
            browse_btn.set_sensitive(false);
            create.add_css_class("bsm-btn-secondary");
            primary_actions.append(&browse_btn);
            primary_actions.append(&create);
            Some(browse_btn)
        } else {
            create.add_css_class("suggested-action");
            let automate = icon_label_button(
                "preferences-system-time-symbolic",
                &tr("Auto Snapshot Settings"),
            );
            automate.add_css_class("bsm-btn-secondary");
            automate.set_tooltip_text(Some(&scope.automatic_title()));
            let weak_auto = self.downgrade();
            automate.connect_clicked(move |_| {
                if let Some(page) = weak_auto.upgrade() {
                    page.open_automation();
                }
            });
            primary_actions.append(&create);
            primary_actions.append(&automate);
            None
        };
        controls.append(&primary_actions);

        let search_actions = gtk::Box::new(gtk::Orientation::Horizontal, 6);
        search_actions.set_hexpand(true);
        search_actions.set_halign(gtk::Align::Fill);
        let search = gtk::SearchEntry::new();
        search.add_css_class("bsm-search");
        search.set_width_chars(8);
        search.set_placeholder_text(Some(&match scope {
            SnapshotScope::Home => tr("Search personal snapshots…"),
            SnapshotScope::System => tr("Search by name, kernel, or reason…"),
        }));
        search.set_hexpand(true);
        let selection_toggle = gtk::ToggleButton::new();
        selection_toggle.add_css_class("bsm-btn-secondary");
        selection_toggle.set_icon_name("object-select-symbolic");
        selection_toggle.set_tooltip_text(Some(&tr("Select Snapshots")));
        search_actions.append(&search);
        search_actions.append(&selection_toggle);
        controls.append(&search_actions);

        let controls_clamp = page_clamp(&controls);
        self.append(&controls_clamp);

        // Inline status strip (User Data Time Machine indicator & low-space pause shortcut)
        let status_strip_box = gtk::Box::new(gtk::Orientation::Horizontal, 10);
        status_strip_box.add_css_class("bsm-status-strip");
        status_strip_box.set_margin_start(24);
        status_strip_box.set_margin_end(24);
        status_strip_box.set_margin_bottom(12);

        let status_strip_leading = gtk::Box::new(gtk::Orientation::Horizontal, 8);
        status_strip_leading.set_hexpand(true);
        status_strip_leading.set_valign(gtk::Align::Center);
        let status_strip_icon = gtk::Image::from_icon_name("security-high-symbolic");
        status_strip_icon.set_pixel_size(16);
        status_strip_icon.set_valign(gtk::Align::Center);
        let status_strip_label = gtk::Label::new(None);
        status_strip_label.add_css_class("caption");
        status_strip_label.set_halign(gtk::Align::Start);
        status_strip_label.set_wrap(true);
        status_strip_label.set_wrap_mode(gtk::pango::WrapMode::WordChar);
        status_strip_leading.append(&status_strip_icon);
        status_strip_leading.append(&status_strip_label);
        status_strip_box.append(&status_strip_leading);

        let status_strip_pill = gtk::Label::new(None);
        status_strip_pill.add_css_class("bsm-pill");
        status_strip_pill.add_css_class("bsm-badge-live");
        status_strip_pill.set_halign(gtk::Align::Start);
        status_strip_pill.set_valign(gtk::Align::Center);
        status_strip_pill.set_visible(false);
        status_strip_box.append(&status_strip_pill);

        let status_strip_actions = gtk::Box::new(gtk::Orientation::Horizontal, 6);
        status_strip_actions.set_valign(gtk::Align::Center);
        let status_strip_auto_btn = gtk::Button::with_label(&tr("Auto Snapshot Settings"));
        status_strip_auto_btn.add_css_class("bsm-btn-secondary");
        status_strip_auto_btn.add_css_class("bsm-row-action-btn");
        let status_strip_disk_btn = gtk::Button::with_label(&tr("Disk Info"));
        status_strip_disk_btn.add_css_class("bsm-btn-secondary");
        status_strip_disk_btn.add_css_class("bsm-row-action-btn");
        status_strip_actions.append(&status_strip_auto_btn);
        status_strip_actions.append(&status_strip_disk_btn);
        status_strip_actions.set_visible(false);
        status_strip_box.append(&status_strip_actions);

        let status_strip_clamp = page_clamp(&status_strip_box);
        let status_strip_revealer = gtk::Revealer::new();
        status_strip_revealer.set_transition_type(gtk::RevealerTransitionType::SlideDown);
        status_strip_revealer.set_reveal_child(false);
        status_strip_revealer.set_child(Some(&status_strip_clamp));
        self.append(&status_strip_revealer);

        let selection_bar = gtk::Box::new(gtk::Orientation::Horizontal, 12);
        selection_bar.add_css_class("bsm-selection-bar");
        selection_bar.set_margin_start(24);
        selection_bar.set_margin_end(24);
        selection_bar.set_margin_bottom(10);
        let selection_label = gtk::Label::new(Some(&tr("No snapshots selected")));
        selection_label.set_hexpand(true);
        selection_label.set_halign(gtk::Align::Start);
        let cancel_selection = gtk::Button::with_label(&tr("Cancel"));
        cancel_selection.add_css_class("flat");
        let delete_selected = gtk::Button::with_label(&tr("Delete Selected"));
        delete_selected.add_css_class("destructive-action");
        delete_selected.set_sensitive(false);
        selection_bar.append(&selection_label);
        selection_bar.append(&cancel_selection);
        selection_bar.append(&delete_selected);
        let selection_clamp = page_clamp(&selection_bar);
        let selection_revealer = gtk::Revealer::new();
        selection_revealer.set_transition_type(gtk::RevealerTransitionType::SlideDown);
        selection_revealer.set_child(Some(&selection_clamp));
        self.append(&selection_revealer);

        let stack = gtk::Stack::new();
        stack.set_vexpand(true);
        stack.set_transition_type(gtk::StackTransitionType::Crossfade);
        let loading = status_page("content-loading-symbolic", &tr("Loading snapshots…"), None);
        stack.add_named(&loading, Some("loading"));
        let empty = status_page(
            "document-open-recent-symbolic",
            &tr("No snapshots yet"),
            Some(&tr("Create one now or turn on automatic snapshots.")),
        );
        stack.add_named(&empty, Some("empty"));
        let no_matches = status_page(
            "system-search-symbolic",
            &tr("No matching snapshots"),
            Some(&tr("Try a different name, date, or snapshot reason.")),
        );
        stack.add_named(&no_matches, Some("no-matches"));
        let unsupported = status_page(
            "drive-harddisk-symbolic",
            &tr("Snapshots are not available on this computer"),
            Some(&tr(
                "Disk Snapshots Manager requires the standard AnduinOS Btrfs layout.",
            )),
        );
        stack.add_named(&unsupported, Some("unsupported"));
        let error = status_page(
            "dialog-error-symbolic",
            &tr("Snapshots could not be loaded"),
            None,
        );
        stack.add_named(&error, Some("error"));

        let scrolled = gtk::ScrolledWindow::new();
        scrolled.set_overlay_scrolling(true);
        scrolled.set_hscrollbar_policy(gtk::PolicyType::Never);
        scrolled.set_vscrollbar_policy(gtk::PolicyType::Automatic);
        let groups_box = gtk::Box::new(gtk::Orientation::Vertical, 18);
        groups_box.set_margin_top(6);
        groups_box.set_margin_bottom(24);
        groups_box.set_margin_start(24);
        groups_box.set_margin_end(24);
        let clamp = page_clamp(&groups_box);
        scrolled.set_child(Some(&clamp));
        stack.add_named(&scrolled, Some("content"));
        self.append(&stack);

        *self.imp().controls.borrow_mut() = Some(controls);
        *self.imp().primary_actions.borrow_mut() = Some(primary_actions);
        *self.imp().search.borrow_mut() = Some(search.clone());
        *self.imp().create.borrow_mut() = Some(create.clone());
        *self.imp().browse_latest.borrow_mut() = browse_latest.clone();
        *self.imp().selection_toggle.borrow_mut() = Some(selection_toggle.clone());
        *self.imp().selection_revealer.borrow_mut() = Some(selection_revealer);
        *self.imp().selection_label.borrow_mut() = Some(selection_label);
        *self.imp().delete_selected.borrow_mut() = Some(delete_selected.clone());
        *self.imp().status_strip_revealer.borrow_mut() = Some(status_strip_revealer);
        *self.imp().status_strip_box.borrow_mut() = Some(status_strip_box);
        *self.imp().status_strip_icon.borrow_mut() = Some(status_strip_icon);
        *self.imp().status_strip_label.borrow_mut() = Some(status_strip_label);
        *self.imp().status_strip_pill.borrow_mut() = Some(status_strip_pill);
        *self.imp().status_strip_actions.borrow_mut() = Some(status_strip_actions);
        *self.imp().status_strip_auto_btn.borrow_mut() = Some(status_strip_auto_btn.clone());
        *self.imp().status_strip_disk_btn.borrow_mut() = Some(status_strip_disk_btn.clone());
        *self.imp().stack.borrow_mut() = Some(stack);
        *self.imp().groups_box.borrow_mut() = Some(groups_box);
        *self.imp().empty.borrow_mut() = Some(empty);
        *self.imp().no_matches.borrow_mut() = Some(no_matches);
        *self.imp().unsupported.borrow_mut() = Some(unsupported);
        *self.imp().error.borrow_mut() = Some(error);
        *self.imp().issue_banner.borrow_mut() = Some(issue_banner);
        *self.imp().pending_banner.borrow_mut() = Some(pending_banner);

        let weak = self.downgrade();
        search.connect_search_changed(move |entry| {
            if let Some(page) = weak.upgrade() {
                *page.imp().query.borrow_mut() = entry.text().to_string();
                page.render();
            }
        });
        let weak = self.downgrade();
        create.connect_clicked(move |_| {
            if let Some(page) = weak.upgrade() {
                page.show_create_dialog();
            }
        });
        if let Some(browse_btn) = browse_latest {
            let weak = self.downgrade();
            browse_btn.connect_clicked(move |_| {
                if let Some(page) = weak.upgrade() {
                    page.browse_latest_snapshot();
                }
            });
        }
        let weak = self.downgrade();
        status_strip_auto_btn.connect_clicked(move |_| {
            if let Some(page) = weak.upgrade() {
                page.open_automation();
            }
        });
        let weak = self.downgrade();
        status_strip_disk_btn.connect_clicked(move |_| {
            if let Some(page) = weak.upgrade() {
                page.open_disk();
            }
        });
        let weak = self.downgrade();
        selection_toggle.connect_toggled(move |toggle| {
            if let Some(page) = weak.upgrade() {
                page.set_selection_mode(toggle.is_active());
            }
        });
        let weak = self.downgrade();
        cancel_selection.connect_clicked(move |_| {
            if let Some(page) = weak.upgrade() {
                page.set_selection_mode(false);
            }
        });
        let weak = self.downgrade();
        delete_selected.connect_clicked(move |_| {
            if let Some(page) = weak.upgrade() {
                page.confirm_selected_delete();
            }
        });

        let key = gtk::EventControllerKey::new();
        let weak = self.downgrade();
        key.connect_key_pressed(move |_, key, _, _| {
            if key == gtk::gdk::Key::Escape
                && let Some(page) = weak.upgrade()
                && page.imp().selection_mode.get()
            {
                page.set_selection_mode(false);
                return glib::Propagation::Stop;
            }
            glib::Propagation::Proceed
        });
        self.add_controller(key);
    }

    fn open_automation(&self) {
        if let Some(parent) = self.parent() {
            let scope_name = match self.imp().scope.get() {
                SnapshotScope::System => "system",
                SnapshotScope::Home => "home",
            };
            let _ = gtk::prelude::WidgetExt::activate_action(
                parent.upcast_ref::<gtk::Widget>(),
                "win.open-automation",
                Some(&scope_name.to_variant()),
            );
        }
    }

    fn open_disk(&self) {
        if let Some(parent) = self.parent() {
            let _ = gtk::prelude::WidgetExt::activate_action(
                parent.upcast_ref::<gtk::Widget>(),
                "win.open-disk",
                None,
            );
        }
    }

    fn browse_latest_snapshot(&self) {
        let latest = self
            .imp()
            .items
            .borrow()
            .iter()
            .find(|item| item.state == "ready")
            .cloned();
        if let Some(item) = latest {
            self.browse(&item);
        }
    }

    fn parent(&self) -> Option<adw::ApplicationWindow> {
        self.imp().parent.upgrade()
    }

    pub fn refresh(&self) {
        if self.imp().refreshing.replace(true) {
            self.imp().refresh_pending.set(true);
            return;
        }
        if self.imp().items.borrow().is_empty()
            && let Some(stack) = self.imp().stack.borrow().as_ref()
        {
            stack.set_visible_child_name("loading");
        }
        let scope = self.imp().scope.get();
        let weak = self.downgrade();
        glib::spawn_future_local(async move {
            let loaded = gio::spawn_blocking(move || {
                let client = SnapshotsManagerHelperClient::new()?;
                let status = client.recovery_engine_status()?;
                let space_status = client.get_automatic_space_status().ok();
                let auto_config = client.get_automation_config().ok();
                let apt_history = if scope == SnapshotScope::System {
                    client.get_apt_history().ok()
                } else {
                    None
                };
                Ok::<_, anyhow::Error>((status, space_status, auto_config, apt_history))
            })
            .await
            .map_err(|_| anyhow::anyhow!("The snapshot query stopped unexpectedly"))
            .and_then(|result| result);
            let Some(page) = weak.upgrade() else {
                return;
            };
            page.imp().refreshing.set(false);
            match loaded {
                Ok((status, space_status, auto_config, apt_history)) => {
                    page.apply_status(status, space_status, auto_config, apt_history);
                }
                Err(problem) => page.show_load_error(&problem.to_string()),
            }
            if page.imp().refresh_pending.replace(false) {
                page.refresh();
            }
        });
    }

    fn apply_status(
        &self,
        mut status: RecoveryEngineStatus,
        space_status: Option<(bool, bool)>,
        auto_config: Option<AutomationConfig>,
        apt_history: Option<AptHistoryReport>,
    ) {
        self.imp().available.set(status.available);
        if !status.available {
            let description = status
                .error
                .clone()
                .or_else(|| {
                    (!status.layout.issues.is_empty()).then(|| status.layout.issues.join("\n"))
                })
                .unwrap_or_else(|| {
                    if let Some(filesystem) = status.layout.root_filesystem.as_deref() {
                        trf("The root filesystem is {0}.", &[filesystem])
                    } else if !status.layout.support.is_empty() {
                        status.layout.support.clone()
                    } else {
                        tr("Disk Snapshots Manager requires the standard AnduinOS Btrfs layout.")
                    }
                });
            if let Some(page) = self.imp().unsupported.borrow().as_ref() {
                page.set_description(Some(&description));
            }
            if let Some(stack) = self.imp().stack.borrow().as_ref() {
                stack.set_visible_child_name("unsupported");
            }
            if let Some(browse_btn) = self.imp().browse_latest.borrow().as_ref() {
                browse_btn.set_sensitive(false);
            }
            if let Some(revealer) = self.imp().status_strip_revealer.borrow().as_ref() {
                revealer.set_reveal_child(false);
            }
            self.update_banners(&status);
            return;
        }

        let scope = self.imp().scope.get();
        self.update_banners(&status);
        self.update_status_strip(space_status, auto_config.as_ref());

        let package_counts = std::mem::take(&mut status.system_package_counts);
        let mut items = match scope {
            SnapshotScope::System => status
                .deployments
                .drain(..)
                .map(|value| {
                    let count = package_counts.get(&value.id).copied();
                    let space = status.system_sizes.get(&value.id).copied();
                    let mut item = SnapshotItem::from(value);
                    item.summary = count
                        .map(|count| trf("{0} packages", &[&format_integer_grouped(count)]));
                    item.space = space;
                    item
                })
                .collect::<Vec<_>>(),
            SnapshotScope::Home => status
                .personal_snapshots
                .drain(..)
                .map(|value| {
                    let space = status.personal_sizes.get(&value.id).copied();
                    let mut item = SnapshotItem::from(value);
                    item.space = space;
                    item
                })
                .collect::<Vec<_>>(),
        };
        items.sort_by_key(|item| std::cmp::Reverse(item.created_at));
        if scope == SnapshotScope::System {
            enrich_system_snapshots(&mut items, &package_counts, apt_history.as_ref());
        }
        let has_ready = items.iter().any(|item| item.state == "ready");
        if let Some(browse_btn) = self.imp().browse_latest.borrow().as_ref() {
            browse_btn.set_sensitive(has_ready);
        }
        *self.imp().items.borrow_mut() = items;
        self.imp().selected.borrow_mut().clear();
        self.set_selection_mode(false);
        self.render();
    }

    fn update_status_strip(
        &self,
        space_status: Option<(bool, bool)>,
        auto_config: Option<&AutomationConfig>,
    ) {
        let Some(revealer) = self.imp().status_strip_revealer.borrow().clone() else {
            return;
        };
        let Some(strip_box) = self.imp().status_strip_box.borrow().clone() else {
            return;
        };
        let Some(icon) = self.imp().status_strip_icon.borrow().clone() else {
            return;
        };
        let Some(label) = self.imp().status_strip_label.borrow().clone() else {
            return;
        };
        let Some(pill) = self.imp().status_strip_pill.borrow().clone() else {
            return;
        };
        let Some(actions) = self.imp().status_strip_actions.borrow().clone() else {
            return;
        };
        let Some(disk_btn) = self.imp().status_strip_disk_btn.borrow().clone() else {
            return;
        };

        let scope = self.imp().scope.get();
        let paused = match (scope, space_status) {
            (SnapshotScope::System, Some((system_paused, _))) => system_paused,
            (SnapshotScope::Home, Some((_, home_paused))) => home_paused,
            _ => false,
        };

        icon.remove_css_class("bsm-status-ok");
        icon.remove_css_class("bsm-status-warn");
        icon.remove_css_class("dim-label");
        strip_box.remove_css_class("bsm-status-strip-warn");

        if paused {
            strip_box.add_css_class("bsm-status-strip-warn");
            icon.set_icon_name(Some("dialog-warning-symbolic"));
            icon.add_css_class("bsm-status-warn");
            label.set_label(&match scope {
                SnapshotScope::System => tr(
                    "Automatic system snapshots are paused until more disk space is available.",
                ),
                SnapshotScope::Home => {
                    tr("Automatic Home snapshots are paused until more disk space is available.")
                }
            });
            pill.set_visible(false);
            disk_btn.set_visible(true);
            actions.set_visible(true);
            revealer.set_reveal_child(true);
            return;
        }

        if scope == SnapshotScope::Home
            && let Some(config) = auto_config
        {
            if config.home.is_auto_snapshot_enabled {
                icon.set_icon_name(Some("security-high-symbolic"));
                icon.add_css_class("bsm-status-ok");
                label.set_label(&tr(
                    "Personal Files Time Machine is active — protects your Home folder without touching system updates.",
                ));
                pill.set_label(&trf(
                    "Every {0} h",
                    &[&config.home.snapshot_interval_hours.to_string()],
                ));
                pill.set_visible(true);
                actions.set_visible(false);
            } else {
                icon.set_icon_name(Some("dialog-information-symbolic"));
                icon.add_css_class("dim-label");
                label.set_label(&tr("Automatic Home snapshots are turned off."));
                pill.set_visible(false);
                disk_btn.set_visible(false);
                actions.set_visible(true);
            }
            revealer.set_reveal_child(true);
            return;
        }

        revealer.set_reveal_child(false);
    }

    fn update_banners(&self, status: &RecoveryEngineStatus) {
        let scope = self.imp().scope.get();
        let issue_count = match scope {
            SnapshotScope::System => status.issues.len(),
            SnapshotScope::Home => status.personal_issues.len(),
        };
        if let Some(banner) = self.imp().issue_banner.borrow().as_ref() {
            banner.set_title(&trf(
                "{0} snapshot record(s) need attention",
                &[&issue_count.to_string()],
            ));
            banner.set_revealed(issue_count > 0);
        }
        if let Some(banner) = self.imp().pending_banner.borrow().as_ref() {
            if let Some(pending) = status.pending.as_ref().filter(|pending| match scope {
                SnapshotScope::System => !pending.home_only,
                SnapshotScope::Home => pending.reset_home,
            }) {
                let target = pending_target_title(status, pending, scope);
                let presentation = pending_banner_presentation(target, pending);
                banner.set_title(&presentation.title);
                self.imp().pending_banner_action.set(presentation.action);
                let button = match presentation.action {
                    PendingBannerAction::Cancel => Some(tr("Cancel Rollback")),
                    PendingBannerAction::Reconcile => Some(tr("Retry Recovery")),
                    PendingBannerAction::None => None,
                };
                banner.set_button_label(button.as_deref());
                banner.set_revealed(true);
            } else {
                self.imp()
                    .pending_banner_action
                    .set(PendingBannerAction::None);
                banner.set_button_label(None);
                banner.set_revealed(false);
            }
        }
    }

    fn show_load_error(&self, message: &str) {
        self.imp().available.set(false);
        if let Some(page) = self.imp().error.borrow().as_ref() {
            page.set_description(Some(message));
        }
        if let Some(stack) = self.imp().stack.borrow().as_ref() {
            stack.set_visible_child_name("error");
        }
    }

    fn render(&self) {
        if !self.imp().available.get() {
            return;
        }
        let Some(groups_box) = self.imp().groups_box.borrow().clone() else {
            return;
        };
        while let Some(child) = groups_box.first_child() {
            groups_box.remove(&child);
        }
        let needle = self.imp().query.borrow().trim().to_lowercase();
        let all_items = self.imp().items.borrow();
        let latest_ready_id = all_items
            .iter()
            .find(|item| item.state == "ready")
            .map(|item| item.id.clone());
        let visible = all_items
            .iter()
            .filter(|item| matches_snapshot_query(item, &needle))
            .cloned()
            .collect::<Vec<_>>();
        let presentation = PagePresentation::after_load(
            true,
            all_items.len(),
            visible.len(),
            &needle,
        );
        drop(all_items);

        if let Some(stack) = self.imp().stack.borrow().as_ref() {
            stack.set_visible_child_name(match presentation {
                PagePresentation::Empty => "empty",
                PagePresentation::NoMatches => "no-matches",
                _ => "content",
            });
        }

        let today = chrono::Local::now().date_naive();
        for (group, group_items) in group_snapshots_by_date(&visible, today) {
            let section = gtk::Box::new(gtk::Orientation::Vertical, 8);
            let heading = gtk::Label::new(Some(&date_group_heading(group)));
            heading.add_css_class("bsm-group-heading");
            heading.set_halign(gtk::Align::Start);
            heading.set_margin_start(2);
            section.append(&heading);

            let list = gtk::ListBox::new();
            list.add_css_class("boxed-list");
            list.set_selection_mode(gtk::SelectionMode::None);
            for item in group_items {
                let is_latest_ready = latest_ready_id.as_deref() == Some(item.id.as_str());
                list.append(&self.snapshot_row(&item, is_latest_ready));
            }
            section.append(&list);
            groups_box.append(&section);
        }
        self.update_selection();
    }

    fn snapshot_row(&self, item: &SnapshotItem, is_latest_ready: bool) -> gtk::ListBoxRow {
        let scope = self.imp().scope.get();
        let capabilities = SnapshotCapabilities::for_item(scope, item);
        let row = gtk::ListBoxRow::new();
        row.set_activatable(false);
        row.set_selectable(false);
        row.update_property(&[gtk::accessible::Property::Label(&item.title)]);

        let outer = gtk::Box::new(gtk::Orientation::Horizontal, 12);
        outer.set_margin_top(12);
        outer.set_margin_bottom(12);
        outer.set_margin_start(14);
        outer.set_margin_end(14);

        if self.imp().selection_mode.get() {
            let check = gtk::CheckButton::new();
            check.set_valign(gtk::Align::Center);
            check.set_sensitive(capabilities.can_select());
            check.set_active(self.imp().selected.borrow().contains(&item.id));
            check.set_tooltip_text(Some(&tr("Select snapshot")));
            let id = item.id.clone();
            let weak = self.downgrade();
            check.connect_toggled(move |check| {
                if let Some(page) = weak.upgrade() {
                    if check.is_active() {
                        page.imp().selected.borrow_mut().insert(id.clone());
                    } else {
                        page.imp().selected.borrow_mut().remove(&id);
                    }
                    page.update_selection();
                }
            });
            outer.append(&check);
        }

        // Status icon well
        let icon_well = gtk::Box::new(gtk::Orientation::Horizontal, 0);
        icon_well.add_css_class("bsm-snap-icon-well");
        if let Some(tint) = snapshot_icon_well_class(item) {
            icon_well.add_css_class(tint);
        }
        icon_well.set_size_request(34, 34);
        icon_well.set_hexpand(false);
        icon_well.set_vexpand(false);
        icon_well.set_valign(gtk::Align::Center);
        icon_well.set_tooltip_text(Some(&snapshot_state(item)));
        let state_icon = gtk::Image::from_icon_name(snapshot_icon(item));
        state_icon.set_pixel_size(16);
        state_icon.set_hexpand(true);
        state_icon.set_halign(gtk::Align::Center);
        state_icon.set_valign(gtk::Align::Center);
        icon_well.append(&state_icon);
        outer.append(&icon_well);

        // Center info column (clean 2-line hierarchy matching Prototypes 01 & 02)
        let info = gtk::Box::new(gtk::Orientation::Vertical, 6);
        info.set_hexpand(true);
        info.set_valign(gtk::Align::Center);

        // Line 1: Title + optional System highlight pills (+N / -M pkgs, Kernel changed)
        let title_row = gtk::Box::new(gtk::Orientation::Horizontal, 8);
        title_row.set_hexpand(true);
        let title_label = gtk::Label::new(Some(&item.title));
        title_label.add_css_class("bsm-snap-title");
        title_label.set_halign(gtk::Align::Start);
        title_label.set_ellipsize(gtk::pango::EllipsizeMode::End);
        title_label.set_tooltip_text(Some(&item.title));
        title_row.append(&title_label);

        if scope == SnapshotScope::System {
            if let Some(counter) = item.package_delta.and_then(|d| d.compact_counter()) {
                let delta_pill = gtk::Label::new(Some(&trf("{0} pkgs", &[&ltr_isolate(&counter)])));
                delta_pill.add_css_class("bsm-pill");
                delta_pill.add_css_class("bsm-badge-changed");
                delta_pill.add_css_class("bsm-mono");
                delta_pill.set_valign(gtk::Align::Center);
                title_row.append(&delta_pill);
            }
            if item.kernel_changed {
                let kernel_pill = gtk::Label::new(Some(&tr("Kernel changed")));
                kernel_pill.add_css_class("bsm-pill");
                kernel_pill.add_css_class("bsm-badge-amber");
                kernel_pill.set_valign(gtk::Align::Center);
                title_row.append(&kernel_pill);
            }
        }
        info.append(&title_row);

        // Line 2: Capsule pills (Kind, Protection, Non-ready State, System Kernel)
        let pills_row = gtk::Box::new(gtk::Orientation::Horizontal, 6);
        let kind_pill = gtk::Label::new(Some(&localized_kind_badge(item)));
        kind_pill.add_css_class("bsm-pill");
        if matches!(item.kind.as_str(), "manual" | "factory") {
            kind_pill.add_css_class("bsm-badge-changed");
        }
        kind_pill.set_valign(gtk::Align::Center);
        pills_row.append(&kind_pill);

        if item.kind == "factory" {
            pills_row.append(&icon_pill(
                "changes-prevent-symbolic",
                &tr("Protected"),
                "bsm-badge-amber",
            ));
        } else if item.keep_forever {
            pills_row.append(&icon_pill(
                "changes-prevent-symbolic",
                &tr("Keep Forever"),
                "bsm-badge-amber",
            ));
        }

        if item.state != "ready" {
            let state_pill = gtk::Label::new(Some(&snapshot_state(item)));
            state_pill.add_css_class("bsm-pill");
            state_pill.add_css_class(if item.state == "broken" {
                "bsm-badge-deleted"
            } else {
                "bsm-badge-amber"
            });
            state_pill.set_valign(gtk::Align::Center);
            pills_row.append(&state_pill);
        }

        if scope == SnapshotScope::System
            && let Some(kernel) = &item.kernel
        {
            let kernel_text = trf("Kernel {0}", &[&ltr_isolate(kernel)]);
            let kernel_pill = gtk::Label::new(Some(&kernel_text));
            kernel_pill.add_css_class("bsm-pill");
            kernel_pill.add_css_class("bsm-mono");
            kernel_pill.set_ellipsize(gtk::pango::EllipsizeMode::End);
            kernel_pill.set_max_width_chars(24);
            kernel_pill.set_tooltip_text(Some(&kernel_text));
            kernel_pill.set_valign(gtk::Align::Center);
            pills_row.append(&kernel_pill);
        }

        // Calm metadata inline alongside pills on Line 2 (with tooltip on narrow viewports)
        let meta_text = snapshot_meta_line(scope, item, is_latest_ready);
        let meta_label = gtk::Label::new(Some(&meta_text));
        meta_label.add_css_class("caption");
        meta_label.add_css_class("dim-label");
        meta_label.set_halign(gtk::Align::Start);
        meta_label.set_valign(gtk::Align::Center);
        meta_label.set_hexpand(true);
        meta_label.set_margin_start(4);
        meta_label.set_ellipsize(gtk::pango::EllipsizeMode::End);
        meta_label.set_tooltip_text(Some(&meta_text));
        pills_row.append(&meta_label);

        info.append(&pills_row);

        outer.append(&info);

        // Row action group
        let group = gio::SimpleActionGroup::new();
        let weak = self.downgrade();
        let item_details = item.clone();
        add_row_action(&group, "details", true, move || {
            if let Some(page) = weak.upgrade() {
                page.show_snapshot_details(&item_details);
            }
        });
        let weak = self.downgrade();
        let item_browse = item.clone();
        add_row_action(&group, "browse", capabilities.can_browse, move || {
            if let Some(page) = weak.upgrade() {
                page.browse(&item_browse);
            }
        });
        let weak = self.downgrade();
        let item_rollback = item.clone();
        add_row_action(&group, "rollback", capabilities.can_restore, move || {
            if let Some(page) = weak.upgrade() {
                page.verify_then_confirm_rollback(item_rollback.clone());
            }
        });
        let weak = self.downgrade();
        let item_rename = item.clone();
        add_row_action(&group, "rename", capabilities.can_rename, move || {
            if let Some(page) = weak.upgrade() {
                page.show_rename_dialog(&item_rename);
            }
        });
        let weak = self.downgrade();
        let item_verify = item.clone();
        add_row_action(&group, "verify", capabilities.can_verify, move || {
            if let Some(page) = weak.upgrade() {
                page.verify_snapshot(&item_verify.id);
            }
        });
        let weak = self.downgrade();
        let item_pin = item.clone();
        add_row_action(&group, "pin", capabilities.can_pin, move || {
            if let Some(page) = weak.upgrade() {
                page.set_pinned(&item_pin, !item_pin.keep_forever);
            }
        });
        let weak = self.downgrade();
        let item_delete = item.clone();
        add_row_action(&group, "delete", capabilities.can_delete, move || {
            if let Some(page) = weak.upgrade() {
                if item_delete.kind == "factory" {
                    page.confirm_factory_delete(item_delete.id.clone());
                } else {
                    page.confirm_delete(vec![item_delete.id.clone()]);
                }
            }
        });
        row.insert_action_group("snapshot", Some(&group));

        // Right suffix actions (de-noised secondary controls; whole-Home rollback moved into overflow menu)
        let actions_box = gtk::Box::new(gtk::Orientation::Horizontal, 8);
        actions_box.set_valign(gtk::Align::Center);
        actions_box.set_hexpand(false);

        match scope {
            SnapshotScope::Home => {
                let browse_btn = icon_label_button("folder-symbolic", &tr("Browse Files"));
                browse_btn.add_css_class("bsm-btn-secondary");
                browse_btn.add_css_class("bsm-row-action-btn");
                browse_btn.set_sensitive(capabilities.can_browse);
                let weak = self.downgrade();
                let item_click = item.clone();
                browse_btn.connect_clicked(move |_| {
                    if let Some(page) = weak.upgrade() {
                        page.browse(&item_click);
                    }
                });
                actions_box.append(&browse_btn);
            }
            SnapshotScope::System => {
                let browse_btn = icon_label_button("folder-symbolic", &tr("Browse"));
                browse_btn.add_css_class("bsm-btn-secondary");
                browse_btn.add_css_class("bsm-row-action-btn");
                browse_btn.set_sensitive(capabilities.can_browse);
                browse_btn.set_tooltip_text(Some(&tr("Browse Files")));
                let weak = self.downgrade();
                let item_click = item.clone();
                browse_btn.connect_clicked(move |_| {
                    if let Some(page) = weak.upgrade() {
                        page.browse(&item_click);
                    }
                });
                actions_box.append(&browse_btn);

                let rollback_btn = icon_label_button("edit-undo-symbolic", &tr("Roll Back…"));
                rollback_btn.add_css_class("bsm-btn-secondary");
                rollback_btn.add_css_class("bsm-row-action-btn");
                rollback_btn.set_sensitive(capabilities.can_restore);
                let weak = self.downgrade();
                let item_click = item.clone();
                rollback_btn.connect_clicked(move |_| {
                    if let Some(page) = weak.upgrade() {
                        page.verify_then_confirm_rollback(item_click.clone());
                    }
                });
                actions_box.append(&rollback_btn);
            }
        }

        let menu_model = gio::Menu::new();
        menu_model.append(Some(&tr("Rename")), Some("snapshot.rename"));
        if item.kind != "factory" {
            menu_model.append(
                Some(&if item.keep_forever {
                    tr("Allow automatic cleanup")
                } else {
                    tr("Keep Forever")
                }),
                Some("snapshot.pin"),
            );
        }
        menu_model.append(
            Some(&tr("Check Snapshot Availability")),
            Some("snapshot.verify"),
        );
        menu_model.append(Some(&tr("Properties")), Some("snapshot.details"));
        if scope == SnapshotScope::Home {
            let home_rollback = gio::Menu::new();
            home_rollback.append(
                Some(&tr("Roll Back Entire Home…")),
                Some("snapshot.rollback"),
            );
            menu_model.append_section(None, &home_rollback);
        }
        let destructive = gio::Menu::new();
        destructive.append(Some(&tr("Delete Snapshot")), Some("snapshot.delete"));
        menu_model.append_section(None, &destructive);

        let menu = gtk::MenuButton::builder()
            .icon_name("view-more-symbolic")
            .tooltip_text(tr("Snapshot Actions"))
            .valign(gtk::Align::Center)
            .menu_model(&menu_model)
            .build();
        menu.add_css_class("bsm-btn-secondary");
        actions_box.append(&menu);

        outer.append(&actions_box);
        row.set_child(Some(&outer));
        row
    }

    fn show_snapshot_details(&self, item: &SnapshotItem) {
        let Some(parent) = self.parent() else {
            return;
        };
        if let Some(space) = item.space {
            show_space_details(&parent, &item.title, space);
            return;
        }

        let scope = match self.imp().scope.get() {
            SnapshotScope::System => "system",
            SnapshotScope::Home => "home",
        };
        let id = item.id.clone();
        let title = item.title.clone();
        let weak = self.downgrade();
        run_operation(
            &parent,
            &tr("Calculating snapshot size…"),
            move || SnapshotsManagerHelperClient::new()?.measure_snapshot_space(scope, id),
            move |parent, result| match result {
                Ok(space) => {
                    show_space_details(parent, &title, space);
                    if let Some(page) = weak.upgrade() {
                        page.refresh();
                    }
                }
                Err(problem) => show_error(parent, &problem.to_string()),
            },
        );
    }

    fn browse(&self, item: &SnapshotItem) {
        let Some(parent) = self.parent() else {
            return;
        };
        match self.imp().scope.get() {
            SnapshotScope::System => {
                history::show_system_snapshot_browser(&parent, &item.id, &item.title)
            }
            SnapshotScope::Home => {
                history::show_snapshot_browser(&parent, &item.id, &item.title)
            }
        }
    }

    fn set_selection_mode(&self, active: bool) {
        if self.imp().selection_mode.replace(active) == active {
            return;
        }
        if !active {
            self.imp().selected.borrow_mut().clear();
        }
        if let Some(toggle) = self.imp().selection_toggle.borrow().as_ref()
            && toggle.is_active() != active
        {
            toggle.set_active(active);
        }
        if let Some(revealer) = self.imp().selection_revealer.borrow().as_ref() {
            revealer.set_reveal_child(active);
        }
        self.render();
    }

    fn update_selection(&self) {
        let count = self.imp().selected.borrow().len();
        if let Some(label) = self.imp().selection_label.borrow().as_ref() {
            label.set_label(&if count == 0 {
                tr("No snapshots selected")
            } else {
                trf("{0} snapshot(s) selected", &[&count.to_string()])
            });
        }
        if let Some(delete) = self.imp().delete_selected.borrow().as_ref() {
            delete.set_sensitive(count > 0);
        }
    }

    fn show_create_dialog(&self) {
        let Some(parent) = self.parent() else {
            return;
        };
        let scope = self.imp().scope.get();
        let dialog = adw::MessageDialog::new(
            Some(&parent),
            Some(&trf("Create {0}", &[&scope.noun()])),
            Some(&tr("The snapshot is created immediately.")),
        );
        let list = gtk::ListBox::new();
        list.add_css_class("boxed-list");
        let name = adw::EntryRow::new();
        name.set_title(&tr("Name (optional)"));
        let keep = adw::SwitchRow::new();
        keep.set_title(&tr("Keep Forever"));
        keep.set_subtitle(&tr("Otherwise automatic cleanup may remove it later."));
        list.append(&name);
        list.append(&keep);
        dialog.set_extra_child(Some(&list));
        dialog.add_response("cancel", &tr("Cancel"));
        dialog.add_response("create", &tr("Create"));
        dialog.set_response_appearance("create", adw::ResponseAppearance::Suggested);
        dialog.set_default_response(Some("create"));
        let weak = self.downgrade();
        dialog.connect_response(None, move |_, response| {
            if response != "create" {
                return;
            }
            let Some(page) = weak.upgrade() else {
                return;
            };
            let title = if name.text().trim().is_empty() {
                trf(
                    "{0} · Manual Snapshot",
                    &[&chrono::Local::now().format("%Y-%m-%d %H:%M").to_string()],
                )
            } else {
                name.text().trim().to_string()
            };
            let pinned = keep.is_active();
            page.run_mutation(&tr("Creating snapshot…"), move || {
                let client = SnapshotsManagerHelperClient::new()?;
                match scope {
                    SnapshotScope::System => {
                        let result = client.create_deployment(title, "Manual".into(), pinned)?;
                        if !result.0 {
                            anyhow::bail!(result.1);
                        }
                    }
                    SnapshotScope::Home => {
                        client.create_personal_snapshot(title, "Manual".into(), pinned)?;
                    }
                }
                Ok(())
            });
        });
        dialog.present();
    }

    fn confirm_selected_delete(&self) {
        let ids = self.imp().selected.borrow().iter().cloned().collect();
        self.confirm_delete(ids);
    }

    fn confirm_delete(&self, ids: Vec<String>) {
        if ids.is_empty() {
            return;
        }
        let Some(parent) = self.parent() else {
            return;
        };
        let dialog = adw::MessageDialog::new(
            Some(&parent),
            Some(&tr("Delete Snapshots?")),
            Some(&trf(
                "Delete {0} selected snapshot(s)? This cannot be undone.",
                &[&ids.len().to_string()],
            )),
        );
        dialog.add_response("cancel", &tr("Cancel"));
        dialog.add_response("delete", &tr("Delete"));
        dialog.set_response_appearance("delete", adw::ResponseAppearance::Destructive);
        let weak = self.downgrade();
        dialog.connect_response(None, move |_, response| {
            if response != "delete" {
                return;
            }
            let Some(page) = weak.upgrade() else {
                return;
            };
            let ids = ids.clone();
            let scope = page.imp().scope.get();
            page.run_mutation(&tr("Deleting snapshots…"), move || {
                let client = SnapshotsManagerHelperClient::new()?;
                match scope {
                    SnapshotScope::System => client.delete_deployments(ids),
                    SnapshotScope::Home => client.delete_personal_snapshots(ids),
                }
            });
        });
        dialog.present();
    }

    fn confirm_factory_delete(&self, id: String) {
        let Some(parent) = self.parent() else {
            return;
        };
        let dialog = adw::MessageDialog::new(
            Some(&parent),
            Some(&tr("Delete Factory Recovery Point?")),
            Some(&tr(
                "Deleting New OS disables factory recovery for this snapshot category. Current files and other snapshots are kept.",
            )),
        );
        dialog.add_response("cancel", &tr("Cancel"));
        dialog.add_response("delete", &tr("Delete and Disable Factory Recovery"));
        dialog.set_response_appearance("delete", adw::ResponseAppearance::Destructive);
        dialog.set_default_response(Some("cancel"));
        dialog.set_close_response("cancel");
        let scope = self.imp().scope.get();
        let weak = self.downgrade();
        dialog.connect_response(None, move |_, response| {
            if response != "delete" {
                return;
            }
            let Some(page) = weak.upgrade() else {
                return;
            };
            let id = id.clone();
            page.run_mutation(&tr("Deleting factory recovery point…"), move || {
                let client = SnapshotsManagerHelperClient::new()?;
                match scope {
                    SnapshotScope::System => client.delete_factory_deployment(id),
                    SnapshotScope::Home => client.delete_factory_personal_snapshot(id),
                }
            });
        });
        dialog.present();
    }

    fn verify_snapshot(&self, id: &str) {
        let id = id.to_string();
        let scope = self.imp().scope.get();
        let Some(parent) = self.parent() else {
            return;
        };
        run_operation(
            &parent,
            &tr("Checking snapshot…"),
            move || {
                let client = SnapshotsManagerHelperClient::new()?;
                match scope {
                    SnapshotScope::System => client.verify_snapshot(id),
                    SnapshotScope::Home => client.verify_personal_snapshot(id),
                }
            },
            move |parent, result| match result {
                Ok(result) => show_verification_result(parent, result),
                Err(problem) => show_error(parent, &problem.to_string()),
            },
        );
    }

    fn show_rename_dialog(&self, item: &SnapshotItem) {
        let Some(parent) = self.parent() else {
            return;
        };
        let dialog = adw::MessageDialog::new(
            Some(&parent),
            Some(&tr("Rename Snapshot")),
            Some(&tr("Only the display name changes.")),
        );
        let list = gtk::ListBox::new();
        list.add_css_class("boxed-list");
        let entry = adw::EntryRow::new();
        entry.set_title(&tr("Name"));
        entry.set_text(&item.title);
        list.append(&entry);
        dialog.set_extra_child(Some(&list));
        dialog.add_response("cancel", &tr("Cancel"));
        dialog.add_response("rename", &tr("Rename"));
        dialog.set_response_appearance("rename", adw::ResponseAppearance::Suggested);
        dialog.set_default_response(Some("rename"));
        let weak = self.downgrade();
        let id = item.id.clone();
        dialog.connect_response(None, move |_, response| {
            let title = entry.text().trim().to_string();
            if response != "rename" || title.is_empty() {
                return;
            }
            let Some(page) = weak.upgrade() else {
                return;
            };
            let id = id.clone();
            let scope = page.imp().scope.get();
            page.run_mutation(&tr("Renaming snapshot…"), move || {
                let client = SnapshotsManagerHelperClient::new()?;
                match scope {
                    SnapshotScope::System => client.rename_deployment(id, title),
                    SnapshotScope::Home => client.rename_personal_snapshot(id, title),
                }
            });
        });
        dialog.present();
    }

    fn set_pinned(&self, item: &SnapshotItem, pinned: bool) {
        let id = item.id.clone();
        let scope = self.imp().scope.get();
        self.run_mutation(&tr("Updating snapshot protection…"), move || {
            let client = SnapshotsManagerHelperClient::new()?;
            match scope {
                SnapshotScope::System => {
                    let result = client.set_deployment_pinned(id, pinned)?;
                    if !result.0 {
                        anyhow::bail!(result.1);
                    }
                }
                SnapshotScope::Home => {
                    client.set_personal_snapshot_pinned(id, pinned)?;
                }
            }
            Ok(())
        });
    }

    fn verify_then_confirm_rollback(&self, item: SnapshotItem) {
        let Some(parent) = self.parent() else {
            return;
        };
        let id = item.id.clone();
        let scope = self.imp().scope.get();
        let weak = self.downgrade();
        run_operation(
            &parent,
            &tr("Checking rollback safety…"),
            move || {
                let client = SnapshotsManagerHelperClient::new()?;
                let result = match scope {
                    SnapshotScope::System => client.verify_snapshot(id.clone())?,
                    SnapshotScope::Home => client.verify_personal_snapshot(id.clone())?,
                };
                if result.is_valid {
                    match scope {
                        SnapshotScope::System => client.check_deployment_restore_readiness(id)?,
                        SnapshotScope::Home => client.check_personal_restore_readiness(id)?,
                    }
                }
                Ok(result)
            },
            move |parent, result| match result {
                Ok(result) if result.is_valid => {
                    if let Some(page) = weak.upgrade() {
                        page.confirm_rollback_impact(&item);
                    }
                }
                Ok(result) => show_verification_result(parent, result),
                Err(problem) => show_error(parent, &problem.to_string()),
            },
        );
    }

    fn confirm_rollback_impact(&self, item: &SnapshotItem) {
        let Some(parent) = self.parent() else {
            return;
        };
        let dialog = rollback_confirmation(&parent, &item.title, self.imp().scope.get());
        let weak = self.downgrade();
        let id = item.id.clone();
        dialog.connect_response(None, move |_, response| {
            if response == "rollback"
                && let Some(page) = weak.upgrade()
            {
                page.schedule_rollback(id.clone());
            }
        });
        dialog.present();
    }

    fn confirm_factory_reset_impact(&self, item: &SnapshotItem, factory_home_available: bool) {
        let Some(parent) = self.parent() else {
            return;
        };
        let (dialog, erase_home, purge_history) =
            super::factory_reset::confirmation(&parent, factory_home_available);
        let weak = self.downgrade();
        let id = item.id.clone();
        dialog.connect_response(None, move |_, response| {
            if response == "reset"
                && let Some(page) = weak.upgrade()
            {
                page.schedule_factory_reset(
                    id.clone(),
                    erase_home.is_active(),
                    purge_history.is_active(),
                );
            }
        });
        dialog.present();
    }

    fn schedule_factory_reset(&self, id: String, reset_home: bool, purge_history: bool) {
        let Some(parent) = self.parent() else {
            return;
        };
        let weak = self.downgrade();
        run_operation(
            &parent,
            &tr("Preparing factory reset…"),
            move || {
                let client = SnapshotsManagerHelperClient::new()?;
                client.check_factory_reset_readiness(id.clone(), reset_home)?;
                let result = if purge_history {
                    client.schedule_factory_reset_with_history_cleanup(id)?
                } else {
                    client.schedule_factory_reset(id, reset_home)?
                };
                if !result.0 {
                    anyhow::bail!(result.1);
                }
                Ok(())
            },
            move |parent, result| match result {
                Ok(()) => {
                    if let Some(page) = weak.upgrade() {
                        page.refresh();
                    }
                    show_rollback_ready(parent);
                }
                Err(problem) => show_error(parent, &problem.to_string()),
            },
        );
    }

    fn schedule_rollback(&self, id: String) {
        let Some(parent) = self.parent() else {
            return;
        };
        let weak = self.downgrade();
        let scope = self.imp().scope.get();
        run_operation(
            &parent,
            &tr("Preparing safe rollback…"),
            move || {
                let client = SnapshotsManagerHelperClient::new()?;
                let result = match scope {
                    SnapshotScope::System => client.schedule_deployment_restore(id)?,
                    SnapshotScope::Home => client.schedule_personal_restore(id)?,
                };
                if !result.0 {
                    anyhow::bail!(result.1);
                }
                Ok(())
            },
            move |parent, result| match result {
                Ok(()) => {
                    if let Some(page) = weak.upgrade() {
                        page.refresh();
                    }
                    show_rollback_ready(parent);
                }
                Err(problem) => show_error(parent, &problem.to_string()),
            },
        );
    }

    fn cancel_pending_rollback(&self) {
        let Some(parent) = self.parent() else {
            return;
        };
        let weak = self.downgrade();
        run_operation(
            &parent,
            &tr("Cancelling rollback…"),
            move || {
                let result = SnapshotsManagerHelperClient::new()?.cancel_deployment_restore()?;
                if !result.0 {
                    anyhow::bail!(result.1);
                }
                Ok(())
            },
            move |parent, result| match result {
                Ok(()) => {
                    if let Some(page) = weak.upgrade() {
                        page.refresh();
                    }
                }
                Err(problem) => show_error(parent, &problem.to_string()),
            },
        );
    }

    fn reconcile_pending_rollback(&self) {
        let Some(parent) = self.parent() else {
            return;
        };
        let weak = self.downgrade();
        run_operation(
            &parent,
            &tr("Checking recovery state…"),
            move || {
                let result = SnapshotsManagerHelperClient::new()?.reconcile_deployment_restore()?;
                if !result.0 {
                    anyhow::bail!(result.1);
                }
                Ok(())
            },
            move |parent, result| match result {
                Ok(()) => {
                    if let Some(page) = weak.upgrade() {
                        page.refresh();
                    }
                }
                Err(problem) => show_error(parent, &problem.to_string()),
            },
        );
    }

    fn run_mutation<F>(&self, title: &str, operation: F)
    where
        F: FnOnce() -> anyhow::Result<()> + Send + 'static,
    {
        let Some(parent) = self.parent() else {
            return;
        };
        let weak = self.downgrade();
        run_operation(
            &parent,
            title,
            operation,
            move |parent, result| match result {
                Ok(()) => {
                    if let Some(page) = weak.upgrade() {
                        page.refresh();
                    }
                }
                Err(problem) => show_error(parent, &problem.to_string()),
            },
        );
    }
}

fn status_page(icon: &str, title: &str, description: Option<&str>) -> adw::StatusPage {
    let page = adw::StatusPage::new();
    page.set_icon_name(Some(icon));
    page.set_title(title);
    page.set_description(description);
    page
}

fn add_row_action<F>(group: &gio::SimpleActionGroup, name: &str, enabled: bool, callback: F)
where
    F: Fn() + 'static,
{
    let action = gio::SimpleAction::new(name, None);
    action.set_enabled(enabled);
    action.connect_activate(move |_, _| callback());
    group.add_action(&action);
}

fn icon_label_button(icon_name: &str, text: &str) -> gtk::Button {
    let button = gtk::Button::new();
    let content = gtk::Box::new(gtk::Orientation::Horizontal, 6);
    content.set_halign(gtk::Align::Center);
    content.set_valign(gtk::Align::Center);
    let icon = gtk::Image::from_icon_name(icon_name);
    icon.set_pixel_size(14);
    let label = gtk::Label::new(Some(text));
    content.append(&icon);
    content.append(&label);
    button.set_child(Some(&content));
    button
}

fn icon_pill(icon_name: &str, text: &str, css_class: &str) -> gtk::Box {
    let pill = gtk::Box::new(gtk::Orientation::Horizontal, 4);
    pill.add_css_class("bsm-pill");
    pill.add_css_class(css_class);
    pill.set_valign(gtk::Align::Center);
    let icon = gtk::Image::from_icon_name(icon_name);
    icon.set_pixel_size(11);
    let label = gtk::Label::new(Some(text));
    pill.append(&icon);
    pill.append(&label);
    pill
}

fn date_group_heading(group: SnapshotDateGroup) -> String {
    match group {
        SnapshotDateGroup::Today => tr("Today"),
        SnapshotDateGroup::Yesterday => tr("Yesterday"),
        SnapshotDateGroup::EarlierThisWeek => tr("Earlier This Week"),
        SnapshotDateGroup::Older => tr("Older"),
        SnapshotDateGroup::FactoryBaseline => tr("Factory Recovery Point"),
    }
}

fn matches_snapshot_query(item: &SnapshotItem, needle: &str) -> bool {
    if needle.is_empty() {
        return true;
    }
    item.title.to_lowercase().contains(needle)
        || item.reason.to_lowercase().contains(needle)
        || item.kind.to_lowercase().contains(needle)
        || item.state.to_lowercase().contains(needle)
        || localized_kind_badge(item).to_lowercase().contains(needle)
        || item
            .kernel
            .as_deref()
            .is_some_and(|kernel| kernel.to_lowercase().contains(needle))
}

fn snapshot_meta_line(scope: SnapshotScope, item: &SnapshotItem, is_latest_ready: bool) -> String {
    let time = item
        .created_at
        .with_timezone(&chrono::Local)
        .format("%Y-%m-%d %H:%M")
        .to_string();
    let mut parts = vec![time];
    if scope == SnapshotScope::Home && is_latest_ready {
        parts.push(tr("Latest recovery point"));
    }
    if scope == SnapshotScope::System
        && let Some(summary) = &item.summary
    {
        parts.push(summary.clone());
    }
    if let Some(size) = item.space.and_then(|space| space.referenced_bytes) {
        parts.push(snapshots_manager_common::format_bytes(size));
    }
    parts.join(" · ")
}

fn localized_kind_badge(item: &SnapshotItem) -> String {
    match item.kind.as_str() {
        "automatic" => tr("Automatic"),
        "apt-pre" => tr("Before Package Change"),
        "apt-post" => tr("After Package Change"),
        "pre-rollback" => tr("Before Rollback"),
        "factory" => tr("Factory Baseline"),
        "manual" => tr("Manual"),
        "imported" => tr("Imported"),
        _ if !item.reason.trim().is_empty() => item.reason.clone(),
        _ => tr("Snapshot"),
    }
}

fn snapshot_state(item: &SnapshotItem) -> String {
    if item.kind == "factory" {
        return tr("Permanently protected");
    }
    if item.keep_forever {
        return tr("Permanently protected");
    }
    match item.state.as_str() {
        "ready" => tr("Ready"),
        "creating" => tr("Creating"),
        "incomplete" => tr("Incomplete"),
        "broken" => tr("Damaged"),
        "deleting" => tr("Deleting"),
        _ => tr("Unknown state"),
    }
}

fn snapshot_icon(item: &SnapshotItem) -> &'static str {
    if item.kind == "factory" {
        "security-high-symbolic"
    } else if item.keep_forever {
        "changes-prevent-symbolic"
    } else {
        match item.state.as_str() {
            "ready" => "object-select-symbolic",
            "creating" | "deleting" => "content-loading-symbolic",
            "broken" => "dialog-error-symbolic",
            "incomplete" => "dialog-warning-symbolic",
            _ => "document-open-recent-symbolic",
        }
    }
}

fn snapshot_icon_well_class(item: &SnapshotItem) -> Option<&'static str> {
    if item.kind == "factory" {
        Some("bsm-snap-icon-factory")
    } else if item.keep_forever {
        Some("bsm-snap-icon-pinned")
    } else {
        match item.state.as_str() {
            "ready" => Some("bsm-snap-icon-ready"),
            "broken" => Some("bsm-snap-icon-error"),
            "incomplete" => Some("bsm-snap-icon-warn"),
            _ => None,
        }
    }
}

pub(crate) fn launch_system_rollback_from_window(
    parent: &adw::Window,
    deployment_id: String,
    title: String,
) {
    let parent_win: gtk::Window = parent.clone().upcast();
    let id_for_check = deployment_id.clone();
    let title_for_dialog = title.clone();
    run_operation(
        &parent_win,
        &tr("Checking rollback safety…"),
        move || {
            let client = SnapshotsManagerHelperClient::new()?;
            let result = client.verify_snapshot(id_for_check.clone())?;
            if result.is_valid {
                client.check_deployment_restore_readiness(id_for_check)?;
            }
            Ok(result)
        },
        move |parent_win, result| match result {
            Ok(result) if result.is_valid => {
                let dialog = rollback_confirmation(parent_win, &title_for_dialog, SnapshotScope::System);
                let weak_parent = parent_win.downgrade();
                let id_for_schedule = deployment_id.clone();
                dialog.connect_response(None, move |_, response| {
                    if response != "rollback" {
                        return;
                    }
                    let Some(parent_win) = weak_parent.upgrade() else {
                        return;
                    };
                    let id = id_for_schedule.clone();
                    run_operation(
                        &parent_win,
                        &tr("Preparing safe rollback…"),
                        move || {
                            let client = SnapshotsManagerHelperClient::new()?;
                            let result = client.schedule_deployment_restore(id)?;
                            if !result.0 {
                                anyhow::bail!(result.1);
                            }
                            Ok(())
                        },
                        |parent_win, result| match result {
                            Ok(()) => show_rollback_ready(parent_win),
                            Err(problem) => show_error(parent_win, &problem.to_string()),
                        },
                    );
                });
                dialog.present();
            }
            Ok(result) => show_verification_result(parent_win, result),
            Err(problem) => show_error(parent_win, &problem.to_string()),
        },
    );
}

pub(crate) fn rollback_confirmation(
    parent: &impl IsA<gtk::Window>,
    title: &str,
    scope: SnapshotScope,
) -> adw::MessageDialog {
    let parent = parent.as_ref();
    let dialog = adw::MessageDialog::new(
        Some(parent),
        Some(&trf("Roll Back to {0}?", &[title])),
        Some(&tr(
            "Preparing the rollback will arm recovery immediately and automatically restart this computer within 60 seconds. Save your work before continuing.",
        )),
    );
    let list = gtk::ListBox::new();
    list.set_selection_mode(gtk::SelectionMode::None);
    list.add_css_class("boxed-list");
    let home = scope == SnapshotScope::Home;
    list.append(&impact_row(
        &tr("System files and packages"),
        &if home {
            tr("Will not change")
        } else {
            tr("Return to the selected snapshot (including /etc settings and account passwords)")
        },
        "drive-harddisk-symbolic",
    ));
    list.append(&impact_row(
        &tr("All users’ files and settings"),
        &if home {
            tr("Return to the selected snapshot")
        } else {
            tr("Will not change")
        },
        "folder-documents-symbolic",
    ));
    let content = gtk::Box::new(gtk::Orientation::Vertical, 12);
    content.append(&list);
    let note = gtk::Label::new(Some(&tr(
        "A safety snapshot is created first. Snapshot history is kept.",
    )));
    note.set_wrap(true);
    note.add_css_class("dim-label");
    content.append(&note);
    dialog.set_default_size((parent.width() - 48).clamp(300, 580), -1);
    dialog.set_extra_child(Some(&content));
    dialog.set_default_response(Some("cancel"));
    dialog.set_close_response("cancel");
    dialog.add_response("cancel", &tr("Cancel"));
    dialog.add_response("rollback", &tr("Prepare and Restart"));
    dialog.set_response_appearance("rollback", adw::ResponseAppearance::Destructive);
    dialog
}

fn impact_row(title: &str, subtitle: &str, icon: &str) -> adw::ActionRow {
    let row = adw::ActionRow::new();
    row.set_title(title);
    row.set_subtitle(subtitle);
    row.add_prefix(&gtk::Image::from_icon_name(icon));
    row
}

#[derive(Debug, Eq, PartialEq)]
struct PendingBannerPresentation {
    title: String,
    action: PendingBannerAction,
}

fn pending_target_title<'a>(
    status: &'a RecoveryEngineStatus,
    pending: &'a PendingRecovery,
    scope: SnapshotScope,
) -> &'a str {
    match scope {
        SnapshotScope::System => status
            .deployments
            .iter()
            .find(|item| item.id == pending.target_deployment_id)
            .map(|item| item.title.as_str())
            .unwrap_or(&pending.target_deployment_id),
        SnapshotScope::Home => {
            let id = pending.factory_home_snapshot_id.as_deref().unwrap_or("");
            status
                .personal_snapshots
                .iter()
                .find(|item| item.id == id)
                .map(|item| {
                    if item.kind == "factory" {
                        "New OS"
                    } else {
                        item.title.as_str()
                    }
                })
                .unwrap_or(id)
        }
    }
}

fn pending_banner_presentation(
    target: &str,
    pending: &PendingRecovery,
) -> PendingBannerPresentation {
    let (title, action) = match pending.phase.as_str() {
        "preparing" => (
            trf("Preparing rollback to {0}…", &[target]),
            PendingBannerAction::Cancel,
        ),
        "armed" => (
            trf("Rollback to {0} is ready. Restart to apply it.", &[target]),
            PendingBannerAction::Cancel,
        ),
        "applying" => (
            trf(
                "Rollback to {0} is being applied during startup.",
                &[target],
            ),
            PendingBannerAction::None,
        ),
        "booted-unconfirmed" => (
            trf(
                "Rollback to {0} was applied, but system confirmation has not completed.",
                &[target],
            ),
            PendingBannerAction::Reconcile,
        ),
        "reverting" => (
            tr("Rollback confirmation failed. Restoring the previous state."),
            PendingBannerAction::None,
        ),
        "reverted" => (
            tr("The rollback was reverted, but recovery cleanup has not completed."),
            PendingBannerAction::Reconcile,
        ),
        "confirmed" => (
            tr("The rollback completed, but recovery cleanup has not completed."),
            PendingBannerAction::Reconcile,
        ),
        "failed" => (
            pending.failure.as_deref().map_or_else(
                || tr("The rollback failed. Recovery cleanup has not completed."),
                |failure| trf("The rollback failed: {0}", &[failure]),
            ),
            PendingBannerAction::Reconcile,
        ),
        phase => (
            trf(
                "Recovery for {0} is in an unknown state ({1}).",
                &[target, phase],
            ),
            PendingBannerAction::None,
        ),
    };
    PendingBannerPresentation { title, action }
}

fn factory_reset_target(
    status: &RecoveryEngineStatus,
) -> anyhow::Result<Option<RecoveryDeployment>> {
    if let Some(error) = status.error.as_deref() {
        anyhow::bail!("Could not inspect factory recovery support: {error}");
    }
    if !status.available || status.layout.root_filesystem.as_deref() != Some("btrfs") {
        return Ok(None);
    }
    if !status.issues.is_empty() {
        anyhow::bail!("System snapshot metadata contains unresolved issues");
    }
    if !status.layout.issues.is_empty() {
        anyhow::bail!("The Btrfs recovery layout contains unresolved issues");
    }
    if status.pending.is_some() {
        anyhow::bail!("Another system restore is already pending");
    }
    let factories = status
        .deployments
        .iter()
        .filter(|record| record.kind == "factory")
        .collect::<Vec<_>>();
    let factory = match factories.as_slice() {
        [] => return Ok(None),
        [factory] => *factory,
        _ => anyhow::bail!("More than one factory recovery point is registered"),
    };
    if factory.title != "New OS" || factory.state != "ready" || !factory.pinned {
        anyhow::bail!("The factory recovery point is damaged or no longer protected");
    }
    Ok(Some(factory.clone()))
}

fn run_operation<W, F, T, C>(parent: &W, title: &str, operation: F, complete: C)
where
    W: IsA<gtk::Window>,
    F: FnOnce() -> anyhow::Result<T> + Send + 'static,
    T: Send + 'static,
    C: FnOnce(&W, anyhow::Result<T>) + 'static,
{
    let progress = adw::Window::builder()
        .transient_for(parent)
        .modal(true)
        .deletable(false)
        .resizable(false)
        .default_width(360)
        .default_height(140)
        .title(tr("Disk Snapshots Manager"))
        .build();
    let content = gtk::Box::new(gtk::Orientation::Vertical, 16);
    content.set_margin_top(24);
    content.set_margin_bottom(24);
    content.set_margin_start(28);
    content.set_margin_end(28);
    let spinner = gtk::Spinner::new();
    spinner.set_spinning(true);
    spinner.set_halign(gtk::Align::Center);
    let label = gtk::Label::new(Some(title));
    label.add_css_class("heading");
    label.set_wrap(true);
    content.append(&spinner);
    content.append(&label);
    progress.set_content(Some(&content));
    progress.present();

    let weak_parent = parent.downgrade();
    let weak_progress = progress.downgrade();
    glib::spawn_future_local(async move {
        let result = gio::spawn_blocking(operation)
            .await
            .map_err(|_| anyhow::anyhow!("The background operation stopped unexpectedly"))
            .and_then(|result| result);
        if let Some(progress) = weak_progress.upgrade() {
            progress.close();
        }
        if let Some(parent) = weak_parent.upgrade() {
            complete(&parent, result);
        }
    });
}

fn show_verification_result(parent: &impl IsA<gtk::Window>, result: VerificationResult) {
    let mut details = if result.is_valid {
        tr("This snapshot is available for recovery.")
    } else if result.errors.is_empty() {
        tr("This snapshot is not available for recovery.")
    } else {
        result.errors.join("\n")
    };
    if !result.warnings.is_empty() {
        details.push_str("\n\n");
        details.push_str(&tr("Warnings"));
        details.push_str(":\n");
        details.push_str(&result.warnings.join("\n"));
    }
    show_information(parent, &tr("Snapshot Check Complete"), &details);
}

fn show_space_details(
    parent: &adw::ApplicationWindow,
    snapshot_title: &str,
    space: snapshots_manager_common::SnapshotSpace,
) {
    let dialog = adw::MessageDialog::new(
        Some(parent),
        Some(&tr("Snapshot Details")),
        Some(snapshot_title),
    );
    let rows = gtk::ListBox::new();
    rows.add_css_class("boxed-list");
    rows.append(&space_detail_row(&tr("Total"), space.referenced_bytes));
    rows.append(&space_detail_row(
        &tr("Exclusive Data"),
        space.exclusive_bytes,
    ));
    rows.append(&space_detail_row(&tr("Shared Data"), space.shared_bytes));
    let measured = space
        .measured_at_unix_seconds
        .and_then(|seconds| chrono::DateTime::<chrono::Utc>::from_timestamp(seconds, 0))
        .map(|time| {
            time.with_timezone(&chrono::Local)
                .format("%Y-%m-%d %H:%M:%S")
                .to_string()
        })
        .unwrap_or_else(|| tr("Not calculated"));
    let measured_row = adw::ActionRow::new();
    measured_row.set_title(&tr("Measured"));
    measured_row.set_subtitle(&measured);
    rows.append(&measured_row);
    dialog.set_extra_child(Some(&rows));
    dialog.add_response("close", &tr("Close"));
    dialog.present();
}

fn space_detail_row(title: &str, bytes: Option<u64>) -> adw::ActionRow {
    let row = adw::ActionRow::new();
    row.set_title(title);
    row.set_subtitle(&bytes.map_or_else(
        || tr("Unable to calculate"),
        snapshots_manager_common::format_bytes,
    ));
    row
}

fn show_rollback_ready(parent: &impl IsA<gtk::Window>) {
    let parent = parent.as_ref();
    let dialog = adw::MessageDialog::new(
        Some(parent),
        Some(&tr("Restart Required — Rollback Armed")),
        Some(&format!(
            "{}\n\n{}",
            tr("Rollback is ready. Save your work; this computer will restart within 60 seconds."),
            tr(
                "Recovery may restart this computer again. You may need to unlock encrypted disks again."
            ),
        )),
    );
    dialog.add_response(
        "restart",
        &restart_countdown_label(ROLLBACK_RESTART_COUNTDOWN_SECONDS),
    );
    dialog.set_response_appearance("restart", adw::ResponseAppearance::Destructive);
    // Once recovery is armed there is deliberately no defer path. Closing the
    // warning is equivalent to requesting the required restart immediately.
    dialog.set_close_response("restart");

    let reboot_requested = Rc::new(Cell::new(false));
    let weak = parent.downgrade();
    let response_reboot_requested = reboot_requested.clone();
    dialog.connect_response(None, move |_, response| {
        if response == "restart"
            && !response_reboot_requested.replace(true)
            && let Some(parent) = weak.upgrade()
        {
            request_system_reboot_from_ui(&parent);
        }
    });

    let remaining = Rc::new(Cell::new(ROLLBACK_RESTART_COUNTDOWN_SECONDS));
    let countdown_remaining = remaining.clone();
    let countdown_dialog = dialog.downgrade();
    let countdown_parent = parent.downgrade();
    let countdown_reboot_requested = reboot_requested.clone();
    glib::timeout_add_seconds_local(1, move || {
        if countdown_reboot_requested.get() {
            return glib::ControlFlow::Break;
        }

        let seconds = countdown_remaining.get().saturating_sub(1);
        countdown_remaining.set(seconds);
        if seconds == 0 {
            countdown_reboot_requested.set(true);
            if let Some(dialog) = countdown_dialog.upgrade() {
                dialog.close();
            }
            if let Some(parent) = countdown_parent.upgrade() {
                request_system_reboot_from_ui(&parent);
            } else {
                std::thread::spawn(|| {
                    let _ = request_system_reboot();
                });
            }
            return glib::ControlFlow::Break;
        }

        if let Some(dialog) = countdown_dialog.upgrade() {
            dialog.set_response_label("restart", &restart_countdown_label(seconds));
        }
        glib::ControlFlow::Continue
    });
    dialog.present();
}

fn restart_countdown_label(seconds: u32) -> String {
    trf("Restart Now ({0} s)", &[&seconds.to_string()])
}

fn request_system_reboot_from_ui(parent: &impl IsA<gtk::Window>) {
    run_operation(
        parent,
        &tr("Requesting restart…"),
        request_system_reboot,
        |parent, result| {
            if let Err(problem) = result {
                show_error(parent, &problem.to_string());
            }
        },
    );
}

fn request_system_reboot() -> anyhow::Result<()> {
    request_system_reboot_with(std::path::Path::new("/usr/bin/systemctl"))
}

fn request_system_reboot_with(program: &std::path::Path) -> anyhow::Result<()> {
    let output = std::process::Command::new(program)
        .arg("reboot")
        .output()
        .map_err(|error| anyhow::anyhow!("Could not start the system restart request: {error}"))?;
    if output.status.success() {
        return Ok(());
    }
    let bytes = if output.stderr.is_empty() {
        &output.stdout
    } else {
        &output.stderr
    };
    let diagnostic = String::from_utf8_lossy(bytes)
        .chars()
        .map(|character| {
            if character.is_control() {
                ' '
            } else {
                character
            }
        })
        .take(2000)
        .collect::<String>();
    let diagnostic = diagnostic.trim();
    if diagnostic.is_empty() {
        anyhow::bail!("The system restart request was refused ({})", output.status);
    }
    anyhow::bail!("The system restart request was refused: {diagnostic}")
}

fn show_error(parent: &impl IsA<gtk::Window>, message: &str) {
    let localized;
    let message = if message.contains("This older snapshot requires offline recovery.") {
        localized = tr(
            "Restore this older snapshot using Live Rescue Center from an installation USB, or use Recovery Environment.",
        );
        localized.as_str()
    } else {
        message
    };
    show_information(parent, &tr("Operation Failed"), message);
}

fn show_information(parent: &impl IsA<gtk::Window>, title: &str, message: &str) {
    let dialog = adw::MessageDialog::new(Some(parent), Some(title), Some(message));
    dialog.add_response("close", &tr("Close"));
    dialog.present();
}

#[cfg(test)]
mod tests {
    use std::os::unix::fs::PermissionsExt;

    use super::*;

    fn factory_status() -> RecoveryEngineStatus {
        RecoveryEngineStatus {
            factory_home_available: true,
            available: true,
            deployments: vec![RecoveryDeployment {
                id: "aaaaaaaa-1111-4222-8333-bbbbbbbbbbbb".into(),
                kind: "factory".into(),
                state: "ready".into(),
                created_at: chrono::Utc::now(),
                title: "New OS".into(),
                reason: "Initial AnduinOS installation".into(),
                kernel_release: Some("test-kernel".into()),
                pinned: true,
            }],
            pending: None,
            issues: Vec::new(),
            layout: crate::dbus_client::LayoutSummary {
                support: "supported".into(),
                root_filesystem: Some("btrfs".into()),
                issues: Vec::new(),
            },
            error: None,
            personal_snapshots: Vec::new(),
            personal_issues: Vec::new(),
            system_package_counts: std::collections::HashMap::new(),
            system_sizes: std::collections::HashMap::new(),
            personal_sizes: std::collections::HashMap::new(),
        }
    }

    #[test]
    fn factory_reset_requires_one_healthy_protected_factory_record() {
        let status = factory_status();
        assert_eq!(
            factory_reset_target(&status).unwrap().unwrap().title,
            "New OS"
        );

        let mut missing = factory_status();
        missing.deployments.clear();
        assert!(factory_reset_target(&missing).unwrap().is_none());

        let mut unprotected = factory_status();
        unprotected.deployments[0].pinned = false;
        assert!(factory_reset_target(&unprotected).is_err());

        let mut ext4 = factory_status();
        ext4.available = false;
        ext4.layout.root_filesystem = Some("ext4".into());
        assert!(factory_reset_target(&ext4).unwrap().is_none());
    }

    fn pending(phase: &str) -> PendingRecovery {
        PendingRecovery {
            target_deployment_id: "target".into(),
            home_only: false,
            reset_home: false,
            factory_home_snapshot_id: None,
            phase: phase.into(),
            failure: None,
        }
    }

    #[test]
    fn rollback_can_only_be_cancelled_before_early_boot() {
        for phase in ["preparing", "armed"] {
            assert_eq!(
                pending_banner_presentation("LKG", &pending(phase)).action,
                PendingBannerAction::Cancel
            );
        }
        for phase in [
            "applying",
            "booted-unconfirmed",
            "reverting",
            "reverted",
            "confirmed",
            "failed",
        ] {
            assert!(
                pending_banner_presentation("LKG", &pending(phase)).action
                    != PendingBannerAction::Cancel,
                "phase {phase} unexpectedly allowed cancellation"
            );
        }
    }

    #[test]
    fn completed_or_unconfirmed_phases_offer_safe_reconciliation() {
        for phase in ["booted-unconfirmed", "reverted", "confirmed", "failed"] {
            assert_eq!(
                pending_banner_presentation("LKG", &pending(phase)).action,
                PendingBannerAction::Reconcile,
                "phase {phase} did not offer reconciliation"
            );
        }
    }

    #[test]
    fn booted_unconfirmed_is_not_presented_as_merely_prepared() {
        let presentation = pending_banner_presentation("LKG", &pending("booted-unconfirmed"));
        assert!(presentation.title.contains("confirmation"));
        assert!(!presentation.title.contains("prepared"));
    }

    #[test]
    fn reboot_request_waits_for_and_reports_command_failure() {
        assert!(request_system_reboot_with(std::path::Path::new("/usr/bin/true")).is_ok());

        let script = std::env::temp_dir().join(format!(
            "snapshots-manager-reboot-test-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        std::fs::write(
            &script,
            "#!/bin/sh\nprintf 'Operation denied due to active block inhibitor\\n' >&2\nexit 1\n",
        )
        .unwrap();
        std::fs::set_permissions(&script, std::fs::Permissions::from_mode(0o700)).unwrap();
        let error = request_system_reboot_with(&script).unwrap_err();
        assert!(error.to_string().contains("active block inhibitor"));
        std::fs::remove_file(script).unwrap();
    }

    #[test]
    fn restart_countdown_label_shows_remaining_seconds() {
        assert!(restart_countdown_label(60).contains("60"));
        assert!(restart_countdown_label(1).contains('1'));
    }
}
