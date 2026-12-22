use crate::git_signing;
use crate::glass;
use crate::i18n::{i18n, i18n_fmt};
use crate::model::{Enrollment, GdmSignInMode, YubiKey};
use adw::prelude::*;
use gtk::{gdk, glib};
use std::collections::BTreeSet;
use std::rc::Rc;

const ONBOARDING_SVG: &[u8] = include_bytes!("../data/security-key-onboarding.svg");
const CONNECTED_SVG: &[u8] = include_bytes!("../data/security-key-connected.svg");

#[derive(Clone, Debug)]
pub struct HomeSnapshot {
    pub username: String,
    pub devices: Result<Vec<YubiKey>, String>,
    pub enrollments: Vec<Enrollment>,
    pub gdm_mode: GdmSignInMode,
    pub passwordless_sudo: bool,
    pub git_status: git_signing::GitStatus,
}

#[derive(Clone)]
pub struct HomePage {
    root: gtk::ScrolledWindow,
    content: gtk::Box,
    navigate: Rc<dyn Fn(&str)>,
    retry: Rc<dyn Fn()>,
}

impl HomePage {
    pub fn new(navigate: Rc<dyn Fn(&str)>, retry: Rc<dyn Fn()>) -> Self {
        let content = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .spacing(24)
            .margin_start(24)
            .margin_end(24)
            .margin_top(24)
            .margin_bottom(32)
            .build();
        let clamp = adw::Clamp::builder()
            .maximum_size(980)
            .tightening_threshold(760)
            .child(&content)
            .build();
        let root = gtk::ScrolledWindow::builder()
            .hscrollbar_policy(gtk::PolicyType::Never)
            .vscrollbar_policy(gtk::PolicyType::Automatic)
            .overlay_scrolling(false)
            .child(&clamp)
            .build();
        let page = Self {
            root,
            content,
            navigate,
            retry,
        };
        page.show_loading();
        page
    }

    pub fn widget(&self) -> &gtk::ScrolledWindow {
        &self.root
    }

    pub fn show_loading(&self) {
        clear_box(&self.content);
        let status = adw::StatusPage::builder()
            .title(i18n("Checking connected YubiKeys"))
            .description(i18n("This will only take a moment."))
            .child(
                &gtk::Spinner::builder()
                    .spinning(true)
                    .width_request(30)
                    .height_request(30)
                    .halign(gtk::Align::Center)
                    .build(),
            )
            .vexpand(true)
            .build();
        self.content.append(&status);
    }

    pub fn render(&self, snapshot: &HomeSnapshot, inspected_ssh_keys: Option<usize>) {
        clear_box(&self.content);
        match &snapshot.devices {
            Err(error) => self.render_error(error),
            Ok(devices) if devices.is_empty() => {
                self.render_disconnected(snapshot, inspected_ssh_keys)
            }
            Ok(devices) => self.render_connected(snapshot, devices, inspected_ssh_keys),
        }
    }

    fn render_error(&self, error: &str) {
        let retry = gtk::Button::builder()
            .label(i18n("Try Again"))
            .css_classes(["suggested-action", "pill"])
            .halign(gtk::Align::Center)
            .build();
        let callback = self.retry.clone();
        retry.connect_clicked(move |_| callback());
        let status = adw::StatusPage::builder()
            .icon_name("dialog-warning-symbolic")
            .title(i18n("Could not update security keys"))
            .description(error)
            .child(&retry)
            .vexpand(true)
            .build();
        self.content.append(&status);
    }

    fn render_disconnected(&self, snapshot: &HomeSnapshot, inspected_ssh_keys: Option<usize>) {
        let pam_configured = snapshot
            .enrollments
            .iter()
            .any(|item| item.username == snapshot.username);
        let configured = pam_configured
            || snapshot.git_status.enabled()
            || inspected_ssh_keys.is_some_and(|count| count > 0);

        let spotlight = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .spacing(16)
            .css_classes(if snapshot.passwordless_sudo {
                vec!["card", "yk-spotlight", "yk-spotlight-warning"]
            } else {
                vec!["card", "yk-spotlight"]
            })
            .build();
        let image = illustration(ONBOARDING_SVG, 168, 114);
        image.set_margin_start(22);
        image.set_margin_end(4);
        image.set_margin_top(16);
        image.set_margin_bottom(16);
        image.set_halign(gtk::Align::Start);
        image.set_valign(gtk::Align::Center);
        image.set_hexpand(false);
        spotlight.append(&image);

        let details = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .spacing(6)
            .margin_start(4)
            .margin_end(24)
            .margin_top(18)
            .margin_bottom(18)
            .valign(gtk::Align::Center)
            .hexpand(true)
            .build();

        let status_row = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .spacing(8)
            .halign(gtk::Align::Start)
            .build();
        let dot_color = if snapshot.passwordless_sudo {
            glass::DOT_AMBER
        } else {
            glass::DOT_MUTED
        };
        status_row.append(&glass::make_status_dot(10, dot_color));
        status_row.append(
            &gtk::Label::builder()
                .label(if snapshot.passwordless_sudo {
                    i18n("Attention needed")
                } else if configured {
                    i18n("Waiting for a configured YubiKey")
                } else {
                    i18n("Connect a YubiKey to get started")
                })
                .css_classes(if snapshot.passwordless_sudo {
                    vec!["caption", "warning"]
                } else {
                    vec!["caption", "dim-label"]
                })
                .halign(gtk::Align::Start)
                .build(),
        );
        details.append(&status_row);

        let title = if configured {
            i18n("Connect your YubiKey")
        } else {
            i18n("AnduinOS works more securely with a YubiKey")
        };
        details.append(
            &gtk::Label::builder()
                .label(&title)
                .css_classes(["title-2"])
                .halign(gtk::Align::Start)
                .wrap(true)
                .xalign(0.0)
                .build(),
        );

        let description = if snapshot.passwordless_sudo {
            protection_summary(snapshot, inspected_ssh_keys)
        } else if configured {
            i18n("Your security settings are ready. Connect a configured YubiKey when you need it.")
        } else {
            i18n("Sign in, authorize sudo, and protect SSH and Git identities with a physical touch.")
        };
        details.append(
            &gtk::Label::builder()
                .label(&description)
                .css_classes(["dim-label"])
                .halign(gtk::Align::Start)
                .wrap(true)
                .xalign(0.0)
                .build(),
        );

        if !configured {
            let buy_content = adw::ButtonContent::builder()
                .icon_name("adw-external-link-symbolic")
                .label(i18n("Buy a YubiKey"))
                .build();
            let buy = gtk::Button::builder()
                .child(&buy_content)
                .tooltip_text(i18n("Open the official Yubico Store"))
                .css_classes(["pill"])
                .halign(gtk::Align::Start)
                .margin_top(4)
                .build();
            buy.connect_clicked(move |button| {
                let parent = button.root().and_downcast::<gtk::Window>();
                glib::spawn_future_local(async move {
                    let launcher = gtk::UriLauncher::new("https://www.yubico.com/store/");
                    let _ = launcher.launch_future(parent.as_ref()).await;
                });
            });
            details.append(&buy);
        }

        spotlight.append(&details);
        self.content.append(&spotlight);

        if configured {
            self.content.append(
                &gtk::Label::builder()
                    .label(i18n_fmt(&i18n("Protection for {0}"), &[&snapshot.username]))
                    .css_classes(["title-3"])
                    .halign(gtk::Align::Start)
                    .build(),
            );
            self.content.append(&capability_grid(
                snapshot,
                inspected_ssh_keys,
                self.navigate.clone(),
            ));
            if pam_configured {
                self.content
                    .append(&configured_keys_group(snapshot, &snapshot.username));
            }
        } else {
            self.content.append(&intro_capabilities(self.navigate.clone()));
        }
    }

    fn render_connected(
        &self,
        snapshot: &HomeSnapshot,
        devices: &[YubiKey],
        inspected_ssh_keys: Option<usize>,
    ) {
        let spotlight = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .spacing(16)
            .css_classes(if snapshot.passwordless_sudo {
                vec!["card", "yk-spotlight", "yk-spotlight-warning"]
            } else {
                vec!["card", "yk-spotlight", "yk-spotlight-connected"]
            })
            .build();
        let image = illustration(CONNECTED_SVG, 152, 114);
        image.set_margin_start(22);
        image.set_margin_end(4);
        image.set_margin_top(16);
        image.set_margin_bottom(16);
        image.set_halign(gtk::Align::Start);
        image.set_valign(gtk::Align::Center);
        image.set_hexpand(false);
        spotlight.append(&image);

        let details = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .spacing(6)
            .margin_start(4)
            .margin_end(24)
            .margin_top(18)
            .margin_bottom(18)
            .valign(gtk::Align::Center)
            .hexpand(true)
            .build();

        let status_row = gtk::Box::builder()
            .orientation(gtk::Orientation::Horizontal)
            .spacing(8)
            .halign(gtk::Align::Start)
            .build();
        status_row.append(&glass::make_status_dot(
            10,
            if snapshot.passwordless_sudo {
                glass::DOT_AMBER
            } else {
                glass::DOT_GREEN
            },
        ));
        status_row.append(
            &gtk::Label::builder()
                .label(if snapshot.passwordless_sudo {
                    i18n("Attention needed")
                } else {
                    i18n("Connected")
                })
                .css_classes(if snapshot.passwordless_sudo {
                    vec!["caption", "warning"]
                } else {
                    vec!["caption", "success"]
                })
                .halign(gtk::Align::Start)
                .build(),
        );
        details.append(&status_row);

        details.append(
            &gtk::Label::builder()
                .label(if devices.len() == 1 {
                    i18n("YubiKey connected")
                } else {
                    i18n_fmt(
                        &i18n("{0} YubiKeys connected"),
                        &[&devices.len().to_string()],
                    )
                })
                .css_classes(["title-2"])
                .halign(gtk::Align::Start)
                .wrap(true)
                .xalign(0.0)
                .build(),
        );
        details.append(
            &gtk::Label::builder()
                .label(protection_summary(snapshot, inspected_ssh_keys))
                .css_classes(if snapshot.passwordless_sudo {
                    vec!["warning"]
                } else {
                    vec!["dim-label"]
                })
                .halign(gtk::Align::Start)
                .wrap(true)
                .xalign(0.0)
                .build(),
        );
        if devices.len() == 1 {
            details.append(
                &gtk::Label::builder()
                    .label(device_identity(&devices[0]))
                    .css_classes(["caption", "dim-label"])
                    .halign(gtk::Align::Start)
                    .wrap(true)
                    .xalign(0.0)
                    .build(),
            );
        }
        spotlight.append(&details);
        self.content.append(&spotlight);

        let heading = gtk::Label::builder()
            .label(i18n_fmt(&i18n("Protection for {0}"), &[&snapshot.username]))
            .css_classes(["title-3"])
            .halign(gtk::Align::Start)
            .build();
        self.content.append(&heading);
        self.content.append(&capability_grid(
            snapshot,
            inspected_ssh_keys,
            self.navigate.clone(),
        ));

        let group = adw::PreferencesGroup::builder()
            .title(i18n("Connected YubiKeys"))
            .build();
        for key in devices {
            let row = adw::ActionRow::builder()
                .title(&key.name)
                .subtitle(device_identity(key))
                .build();
            row.add_prefix(
                &gtk::Image::builder()
                    .icon_name("com.anduinos.yubikeymanager-security-key-symbolic")
                    .pixel_size(24)
                    .build(),
            );
            row.add_suffix(
                &gtk::Label::builder()
                    .label(i18n("Connected"))
                    .css_classes(["success", "pill", "caption"])
                    .valign(gtk::Align::Center)
                    .build(),
            );
            group.add(&row);
        }
        self.content.append(&group);
    }
}

fn intro_capabilities(navigate: Rc<dyn Fn(&str)>) -> gtk::FlowBox {
    let flow = capability_flow();
    for (target, icon, title, subtitle) in [
        (
            "login",
            "system-lock-screen-symbolic",
            i18n("Sign-in"),
            i18n("Unlock your account with a touch"),
        ),
        (
            "sudo",
            "security-high-symbolic",
            i18n("Administrator (sudo)"),
            i18n("Secure sudo authorization"),
        ),
        (
            "ssh",
            "network-server-symbolic",
            i18n("SSH & Git"),
            i18n("Protect authentication and commit signing"),
        ),
        (
            "passkeys",
            "dialog-password-symbolic",
            i18n("Passkeys"),
            i18n("Passwordless sign-in for websites and apps"),
        ),
    ] {
        flow.insert(
            &information_card(target, icon, &title, &subtitle, navigate.clone()),
            -1,
        );
    }
    flow
}

fn capability_grid(
    snapshot: &HomeSnapshot,
    inspected_ssh_keys: Option<usize>,
    navigate: Rc<dyn Fn(&str)>,
) -> gtk::FlowBox {
    let flow = capability_flow();
    let gdm_count = enrollment_count(snapshot, "gdm");
    let sudo_count = enrollment_count(snapshot, "sudo");
    let git_enabled = snapshot.git_status.enabled();
    let ssh_state = inspected_ssh_keys
        .map(|count| {
            i18n_fmt(
                &i18n("{0} resident credentials inspected"),
                &[&count.to_string()],
            )
        })
        .unwrap_or_else(|| i18n("Ready to inspect"));

    let cards = [
        (
            "login",
            "system-lock-screen-symbolic",
            i18n("Sign-in"),
            if gdm_count > 0 {
                i18n("Enabled")
            } else {
                i18n("Not configured")
            },
            if gdm_count > 0 {
                match snapshot.gdm_mode {
                    GdmSignInMode::LockScreenOnly => {
                        i18n("Password at boot · YubiKey on lock screen")
                    }
                    GdmSignInMode::TwoFactor => i18n("Password and YubiKey (2FA)"),
                    GdmSignInMode::Passwordless => i18n("YubiKey or account password"),
                }
            } else {
                i18n("Account password")
            },
            gdm_count > 0,
            false,
        ),
        (
            "sudo",
            "security-high-symbolic",
            i18n("Administrator (sudo)"),
            if snapshot.passwordless_sudo {
                i18n("Passwordless")
            } else if sudo_count > 0 {
                i18n("Enabled")
            } else {
                i18n("Not configured")
            },
            if snapshot.passwordless_sudo {
                i18n("sudo authentication is bypassed")
            } else if sudo_count > 0 {
                i18n("YubiKey or account password")
            } else {
                i18n("Account password")
            },
            sudo_count > 0,
            snapshot.passwordless_sudo,
        ),
        (
            "ssh",
            "network-server-symbolic",
            i18n("SSH keys"),
            i18n("Available"),
            ssh_state,
            inspected_ssh_keys.is_some(),
            false,
        ),
        (
            "git",
            "document-edit-symbolic",
            i18n("Git signing"),
            if git_enabled {
                i18n("Enabled")
            } else {
                i18n("Not configured")
            },
            if git_enabled {
                i18n("SSH commit signing")
            } else {
                i18n("Choose a YubiKey-backed SSH key")
            },
            git_enabled,
            false,
        ),
    ];
    for (target, icon, title, state, subtitle, success, warning) in cards {
        flow.insert(
            &capability_button(
                target,
                icon,
                &title,
                &state,
                &subtitle,
                success,
                warning,
                navigate.clone(),
            ),
            -1,
        );
    }
    flow
}

fn capability_flow() -> gtk::FlowBox {
    gtk::FlowBox::builder()
        .selection_mode(gtk::SelectionMode::None)
        .max_children_per_line(2)
        .min_children_per_line(1)
        .column_spacing(16)
        .row_spacing(16)
        .homogeneous(true)
        .build()
}

fn information_card(
    target: &'static str,
    icon: &str,
    title: &str,
    subtitle: &str,
    navigate: Rc<dyn Fn(&str)>,
) -> gtk::Button {
    let content = gtk::Box::builder()
        .orientation(gtk::Orientation::Horizontal)
        .spacing(14)
        .margin_start(16)
        .margin_end(16)
        .margin_top(14)
        .margin_bottom(14)
        .width_request(260)
        .build();
    let icon_tray = adw::Bin::builder()
        .width_request(38)
        .height_request(38)
        .halign(gtk::Align::Start)
        .valign(gtk::Align::Center)
        .hexpand(false)
        .vexpand(false)
        .css_classes(["yk-icon-tray"])
        .child(
            &gtk::Image::builder()
                .icon_name(icon)
                .pixel_size(20)
                .halign(gtk::Align::Center)
                .valign(gtk::Align::Center)
                .css_classes(["accent"])
                .build(),
        )
        .build();
    content.append(&icon_tray);
    let labels = gtk::Box::builder()
        .orientation(gtk::Orientation::Vertical)
        .spacing(3)
        .valign(gtk::Align::Center)
        .hexpand(true)
        .build();
    labels.append(
        &gtk::Label::builder()
            .label(title)
            .css_classes(["heading"])
            .halign(gtk::Align::Start)
            .build(),
    );
    labels.append(
        &gtk::Label::builder()
            .label(subtitle)
            .css_classes(["dim-label", "caption"])
            .halign(gtk::Align::Start)
            .wrap(true)
            .xalign(0.0)
            .build(),
    );
    content.append(&labels);
    content.append(
        &gtk::Image::builder()
            .icon_name("go-next-symbolic")
            .valign(gtk::Align::Center)
            .css_classes(["dim-label"])
            .build(),
    );
    let button = gtk::Button::builder()
        .child(&content)
        .has_frame(false)
        .css_classes(["card", "yk-cap-card"])
        .hexpand(true)
        .build();
    button.connect_clicked(move |_| navigate(target));
    button
}

#[allow(clippy::too_many_arguments)]
fn capability_button(
    target: &'static str,
    icon: &str,
    title: &str,
    state: &str,
    subtitle: &str,
    success: bool,
    warning: bool,
    navigate: Rc<dyn Fn(&str)>,
) -> gtk::Button {
    let content = gtk::Box::builder()
        .orientation(gtk::Orientation::Horizontal)
        .spacing(14)
        .margin_start(16)
        .margin_end(16)
        .margin_top(14)
        .margin_bottom(14)
        .width_request(260)
        .build();
    let icon_tray = adw::Bin::builder()
        .width_request(38)
        .height_request(38)
        .halign(gtk::Align::Start)
        .valign(gtk::Align::Center)
        .hexpand(false)
        .vexpand(false)
        .css_classes(["yk-icon-tray"])
        .child(
            &gtk::Image::builder()
                .icon_name(icon)
                .pixel_size(20)
                .halign(gtk::Align::Center)
                .valign(gtk::Align::Center)
                .css_classes(["accent"])
                .build(),
        )
        .build();
    content.append(&icon_tray);
    let labels = gtk::Box::builder()
        .orientation(gtk::Orientation::Vertical)
        .spacing(4)
        .valign(gtk::Align::Center)
        .hexpand(true)
        .build();
    let title_row = gtk::Box::builder()
        .orientation(gtk::Orientation::Horizontal)
        .spacing(8)
        .build();
    title_row.append(
        &gtk::Label::builder()
            .label(title)
            .css_classes(["heading"])
            .halign(gtk::Align::Start)
            .hexpand(true)
            .wrap(true)
            .xalign(0.0)
            .build(),
    );
    let mut state_classes = vec!["caption", "pill"];
    if warning {
        state_classes.push("warning");
    } else if success {
        state_classes.push("success");
    } else {
        state_classes.push("dim-label");
    }
    title_row.append(
        &gtk::Label::builder()
            .label(state)
            .css_classes(state_classes)
            .valign(gtk::Align::Center)
            .build(),
    );
    labels.append(&title_row);
    labels.append(
        &gtk::Label::builder()
            .label(subtitle)
            .css_classes(["dim-label", "caption"])
            .halign(gtk::Align::Start)
            .wrap(true)
            .xalign(0.0)
            .build(),
    );
    content.append(&labels);
    content.append(
        &gtk::Image::builder()
            .icon_name("go-next-symbolic")
            .valign(gtk::Align::Center)
            .css_classes(["dim-label"])
            .build(),
    );
    let button = gtk::Button::builder()
        .child(&content)
        .has_frame(false)
        .css_classes(["card", "yk-cap-card"])
        .hexpand(true)
        .build();
    button.connect_clicked(move |_| navigate(target));
    button
}

fn configured_keys_group(snapshot: &HomeSnapshot, username: &str) -> adw::PreferencesGroup {
    let group = adw::PreferencesGroup::builder()
        .title(i18n("Configured YubiKeys"))
        .description(i18n(
            "These keys are trusted by this account but are not currently connected.",
        ))
        .build();
    let serials = snapshot
        .enrollments
        .iter()
        .filter(|item| item.username == username)
        .map(|item| item.serial.clone())
        .collect::<BTreeSet<_>>();
    for serial in serials {
        let purposes = snapshot
            .enrollments
            .iter()
            .filter(|item| item.username == username && item.serial == serial)
            .map(|item| match item.purpose.as_str() {
                "sudo" => "sudo".to_string(),
                _ => i18n("Sign-in"),
            })
            .collect::<BTreeSet<_>>()
            .into_iter()
            .collect::<Vec<_>>()
            .join(" · ");
        let row = adw::ActionRow::builder()
            .title(if serial.starts_with("usb-") {
                i18n("YubiKey without hardware serial")
            } else {
                i18n_fmt(&i18n("YubiKey · Serial {0}"), &[&serial])
            })
            .subtitle(i18n_fmt(
                &i18n("Configured for {0} · Not connected"),
                &[&purposes],
            ))
            .build();
        row.add_prefix(
            &gtk::Image::builder()
                .icon_name("com.anduinos.yubikeymanager-security-key-symbolic")
                .pixel_size(24)
                .css_classes(["dim-label"])
                .build(),
        );
        group.add(&row);
    }
    group
}

fn enrollment_count(snapshot: &HomeSnapshot, purpose: &str) -> usize {
    snapshot
        .enrollments
        .iter()
        .filter(|item| item.username == snapshot.username && item.purpose == purpose)
        .count()
}

fn device_identity(key: &YubiKey) -> String {
    let serial = if key.serial.starts_with("usb-") {
        i18n("No hardware serial")
    } else {
        i18n_fmt(&i18n("Serial {0}"), &[&key.serial])
    };
    if key.firmware.is_empty() {
        serial
    } else {
        format!(
            "{} · {}",
            serial,
            i18n_fmt(&i18n("Firmware {0}"), &[&key.firmware])
        )
    }
}

fn illustration(svg: &'static [u8], width: i32, height: i32) -> gtk::Box {
    let bytes = glib::Bytes::from_static(svg);
    let picture = gtk::Picture::builder()
        .content_fit(gtk::ContentFit::Contain)
        .can_shrink(true)
        .build();
    if let Ok(texture) = gdk::Texture::from_bytes(&bytes) {
        picture.set_paintable(Some(&texture));
    }
    let frame = gtk::Box::builder()
        .width_request(width)
        .height_request(height)
        .halign(gtk::Align::Start)
        .valign(gtk::Align::Center)
        .hexpand(false)
        .vexpand(false)
        .build();
    frame.append(&picture);
    frame
}

fn clear_box(container: &gtk::Box) {
    while let Some(child) = container.last_child() {
        container.remove(&child);
    }
}

pub fn protection_summary(snapshot: &HomeSnapshot, inspected_ssh_keys: Option<usize>) -> String {
    let mut active = Vec::new();
    if enrollment_count(snapshot, "gdm") > 0 {
        active.push(i18n("Sign-in"));
    }
    if !snapshot.passwordless_sudo && enrollment_count(snapshot, "sudo") > 0 {
        active.push("sudo".to_string());
    }
    if inspected_ssh_keys.is_some_and(|count| count > 0) {
        active.push("SSH".to_string());
    }
    if snapshot.git_status.enabled() {
        active.push("Git".to_string());
    }

    if snapshot.passwordless_sudo {
        if active.is_empty() {
            return i18n("sudo authentication is bypassed");
        }
        return i18n_fmt(
            &i18n("sudo authentication is bypassed · Protected: {0}"),
            &[&active.join(" · ")],
        );
    }

    if active.is_empty() {
        i18n_fmt(&i18n("Ready to protect {0}"), &[&snapshot.username])
    } else {
        i18n_fmt(&i18n("Protected: {0}"), &[&active.join(" · ")])
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample_snapshot(
        enrollments: Vec<Enrollment>,
        passwordless_sudo: bool,
        git_enabled: bool,
    ) -> HomeSnapshot {
        HomeSnapshot {
            username: "anduin".to_string(),
            devices: Ok(Vec::new()),
            enrollments,
            gdm_mode: GdmSignInMode::LockScreenOnly,
            passwordless_sudo,
            git_status: git_signing::GitStatus {
                available: true,
                values: if git_enabled {
                    git_signing::GitValues {
                        format: Some("ssh".to_string()),
                        signing_key: Some("key::sk-ecdsa".to_string()),
                        sign_commits: Some("true".to_string()),
                        sign_tags: Some("true".to_string()),
                    }
                } else {
                    git_signing::GitValues::default()
                },
            },
        }
    }

    #[test]
    fn protection_summary_highlights_active_layers_and_passwordless_warning() {
        let none = sample_snapshot(vec![], false, false);
        assert!(protection_summary(&none, None).contains("anduin"));

        let protected = sample_snapshot(
            vec![
                Enrollment {
                    username: "anduin".into(),
                    purpose: "gdm".into(),
                    serial: "123".into(),
                    credential: "c".into(),
                },
                Enrollment {
                    username: "anduin".into(),
                    purpose: "sudo".into(),
                    serial: "123".into(),
                    credential: "c".into(),
                },
            ],
            false,
            true,
        );
        let summary = protection_summary(&protected, Some(1));
        assert!(summary.contains("Sign-in"));
        assert!(summary.contains("sudo"));
        assert!(summary.contains("SSH"));
        assert!(summary.contains("Git"));

        let bypass = sample_snapshot(
            vec![Enrollment {
                username: "anduin".into(),
                purpose: "gdm".into(),
                serial: "123".into(),
                credential: "c".into(),
            }],
            true,
            false,
        );
        let bypass_summary = protection_summary(&bypass, None);
        assert!(bypass_summary.contains("bypassed"));
        assert!(bypass_summary.contains("Sign-in"));
        assert!(!bypass_summary.contains("· sudo"));
    }
}
