use std::cell::{Cell, RefCell};
use std::rc::Rc;
use std::time::Duration;

use adw::prelude::*;
use gtk::glib;

use crate::glass;
use crate::i18n::{i18n, i18n_fmt};
use crate::swap::resource_protection::{InstallEvent, InstallOutcome};

const MAX_OUTPUT_CHARS: i32 = 200_000;
const TRIM_OUTPUT_CHARS: i32 = 50_000;

/// Show a modal "in progress" dialog over `parent`, with a spinning indicator and message.
/// Runs `task` on a background thread so the UI stays responsive.
/// Returns the task result when done, then closes the dialog.
pub async fn run_with_progress<F, T>(
    parent: &gtk::Window,
    message: &str,
    task: F,
) -> Result<T, String>
where
    F: FnOnce() -> Result<T, String> + Send + 'static,
    T: Send + 'static,
{
    let dialog = gtk::Window::builder()
        .transient_for(parent)
        .modal(true)
        .deletable(false)
        .resizable(false)
        .default_width(360)
        .default_height(120)
        .title(&i18n("Swap Control"))
        .build();

    let box_ = gtk::Box::builder()
        .orientation(gtk::Orientation::Vertical)
        .spacing(16)
        .margin_start(28)
        .margin_end(28)
        .margin_top(24)
        .margin_bottom(24)
        .build();

    let spinner = gtk::Spinner::builder()
        .halign(gtk::Align::Center)
        .spinning(true)
        .width_request(32)
        .height_request(32)
        .build();
    box_.append(&spinner);

    let label = gtk::Label::builder()
        .label(message)
        .halign(gtk::Align::Center)
        .wrap(true)
        .css_classes(["heading"])
        .build();
    box_.append(&label);

    dialog.set_child(Some(&box_));
    let dialog_guard = dialog.connect_close_request(|_| glib::Propagation::Stop);
    dialog.present();

    let guard = parent.connect_close_request(|_| glib::Propagation::Stop);
    let application = parent.application();
    let hold = application.as_ref().map(|app| app.hold());
    // Run work on background thread — GTK main loop stays free.
    let result = tokio::task::spawn_blocking(task)
        .await
        .map_err(|e| i18n_fmt(&i18n("Task panicked: {0}"), &[&e.to_string()]));
    parent.disconnect(guard);
    dialog.disconnect(dialog_guard);
    dialog.close();
    drop(hold);
    result?
}

/// Modal streaming package-install dialog matching Driver Center / Control Panel:
/// title bar, live status label, pulsing progress bar, collapsible "Advanced Output"
/// terminal view (auto-expanded on failure), and a Close button unlocked on finish.
pub struct StreamingInstallDialog {
    pub window: adw::Window,
    pub header: adw::HeaderBar,
    pub status_label: gtk::Label,
    pub progress_bar: gtk::ProgressBar,
    pub advanced_expander: gtk::Expander,
    pub output_view: gtk::TextView,
    pub close_button: gtk::Button,
    running: Rc<Cell<bool>>,
    pulse_source: Rc<RefCell<Option<glib::SourceId>>>,
}

impl StreamingInstallDialog {
    pub fn new(parent: Option<&gtk::Window>, title: &str, initial_status: &str) -> Self {
        let mut builder = adw::Window::builder()
            .modal(true)
            .deletable(false)
            .default_width(640)
            .default_height(360)
            .title(title);
        if let Some(p) = parent {
            builder = builder.transient_for(p);
        }
        let window = builder.build();
        glass::apply_glass_window(&window);

        let running = Rc::new(Cell::new(true));
        let running_close = Rc::clone(&running);
        window.connect_close_request(move |_| {
            if running_close.get() {
                glib::Propagation::Stop
            } else {
                glib::Propagation::Proceed
            }
        });

        let header = adw::HeaderBar::builder()
            .show_start_title_buttons(false)
            .show_end_title_buttons(false)
            .build();

        let body = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .spacing(12)
            .margin_start(20)
            .margin_end(20)
            .margin_top(12)
            .margin_bottom(20)
            .build();

        let status_label = gtk::Label::builder()
            .label(initial_status)
            .halign(gtk::Align::Fill)
            .xalign(0.0)
            .wrap(true)
            .css_classes(["heading"])
            .build();
        body.append(&status_label);

        let progress_bar = gtk::ProgressBar::builder()
            .hexpand(true)
            .build();
        body.append(&progress_bar);

        let output_view = gtk::TextView::builder()
            .editable(false)
            .cursor_visible(false)
            .monospace(true)
            .wrap_mode(gtk::WrapMode::WordChar)
            .top_margin(8)
            .bottom_margin(8)
            .left_margin(12)
            .right_margin(12)
            .build();
        let output_scroll = gtk::ScrolledWindow::builder()
            .min_content_height(180)
            .vexpand(true)
            .hexpand(true)
            .margin_top(6)
            .margin_bottom(6)
            .hscrollbar_policy(gtk::PolicyType::Never)
            .child(&output_view)
            .build();
        let output_card = gtk::Box::builder()
            .orientation(gtk::Orientation::Vertical)
            .margin_top(8)
            .overflow(gtk::Overflow::Hidden)
            .css_classes(["card"])
            .build();
        output_card.append(&output_scroll);

        let advanced_expander = gtk::Expander::builder()
            .label(&i18n("Advanced Output"))
            .expanded(false)
            .vexpand(true)
            .child(&output_card)
            .build();
        body.append(&advanced_expander);

        let close_button = gtk::Button::builder()
            .label(&i18n("Close"))
            .sensitive(false)
            .build();
        let weak_win = window.downgrade();
        close_button.connect_clicked(move |_| {
            if let Some(w) = weak_win.upgrade() {
                w.close();
            }
        });
        body.append(&close_button);

        let toolbar_view = adw::ToolbarView::builder().content(&body).build();
        toolbar_view.add_top_bar(&header);
        window.set_content(Some(&toolbar_view));

        let weak_bar = progress_bar.downgrade();
        let source_id = glib::timeout_add_local(Duration::from_millis(100), move || {
            if let Some(bar) = weak_bar.upgrade() {
                bar.pulse();
                glib::ControlFlow::Continue
            } else {
                glib::ControlFlow::Break
            }
        });

        Self {
            window,
            header,
            status_label,
            progress_bar,
            advanced_expander,
            output_view,
            close_button,
            running,
            pulse_source: Rc::new(RefCell::new(Some(source_id))),
        }
    }

    pub fn append_output(&self, chunk: &str) {
        if chunk.is_empty() {
            return;
        }
        let buf = self.output_view.buffer();
        let mut end = buf.end_iter();
        buf.insert(&mut end, chunk);

        let count = buf.char_count();
        if count > MAX_OUTPUT_CHARS {
            let mut start = buf.start_iter();
            let mut cutoff = buf.iter_at_offset(count - (MAX_OUTPUT_CHARS - TRIM_OUTPUT_CHARS));
            buf.delete(&mut start, &mut cutoff);
        }

        let end_after = buf.end_iter();
        let mark = buf.create_mark(None, &end_after, false);
        self.output_view.scroll_mark_onscreen(&mark);
        buf.delete_mark(&mark);
    }

    pub fn finish(&self, outcome: &InstallOutcome, success_message: &str) {
        self.running.set(false);
        if let Some(id) = self.pulse_source.borrow_mut().take() {
            id.remove();
        }
        self.window.set_deletable(true);
        self.header.set_show_end_title_buttons(true);
        self.close_button.set_sensitive(true);

        for cls in ["success", "error"] {
            self.status_label.remove_css_class(cls);
        }

        match outcome {
            InstallOutcome::Succeeded => {
                self.progress_bar.set_fraction(1.0);
                self.status_label.set_label(success_message);
                self.status_label.add_css_class("success");
            }
            InstallOutcome::Cancelled => {
                self.progress_bar.set_fraction(0.0);
                self.status_label.set_label(&i18n("Authentication cancelled"));
            }
            InstallOutcome::Failed(detail) => {
                self.progress_bar.set_fraction(0.0);
                self.status_label.set_label(&i18n("Installation failed"));
                self.status_label.add_css_class("error");
                if !detail.is_empty() {
                    let mut line = detail.clone();
                    if !line.ends_with('\n') {
                        line.push('\n');
                    }
                    self.append_output(&line);
                }
                self.advanced_expander.set_expanded(true);
            }
        }
    }

    pub fn is_running(&self) -> bool {
        self.running.get()
    }
}

/// Present a modal streaming install dialog, forward output chunks until completion,
/// invoke `on_finished` once the install finishes, and invoke `on_closed` when dismissed.
pub fn run_streaming_install_dialog<F, C>(
    parent: Option<&gtk::Window>,
    title: &str,
    initial_status: &str,
    success_message: String,
    receiver: async_channel::Receiver<InstallEvent>,
    on_finished: F,
    on_closed: C,
) where
    F: FnOnce(&InstallOutcome) + 'static,
    C: FnOnce() + 'static,
{
    let dialog = Rc::new(StreamingInstallDialog::new(parent, title, initial_status));

    let parent_guard = parent.map(|p| {
        let id = p.connect_close_request(|_| glib::Propagation::Stop);
        (p.clone(), id)
    });
    let hold = parent
        .and_then(|p| p.application())
        .map(|app| app.hold());

    let on_closed_cell = Rc::new(RefCell::new(Some(on_closed)));
    let on_closed_cb = Rc::clone(&on_closed_cell);
    dialog.window.connect_close_request(move |_| {
        if let Some(cb) = on_closed_cb.borrow_mut().take() {
            cb();
        }
        glib::Propagation::Proceed
    });
    let on_destroy_cb = Rc::clone(&on_closed_cell);
    dialog.window.connect_destroy(move |_| {
        if let Some(cb) = on_destroy_cb.borrow_mut().take() {
            cb();
        }
    });

    dialog.window.present();

    let dialog_async = Rc::clone(&dialog);
    glib::spawn_future_local(async move {
        let mut final_outcome = InstallOutcome::Failed(i18n("Installation failed"));
        while let Ok(event) = receiver.recv().await {
            match event {
                InstallEvent::Output(chunk) => dialog_async.append_output(&chunk),
                InstallEvent::Finished(outcome) => {
                    final_outcome = outcome;
                    break;
                }
            }
        }

        if let Some((parent_win, guard_id)) = parent_guard {
            parent_win.disconnect(guard_id);
        }
        dialog_async.finish(&final_outcome, &success_message);
        on_finished(&final_outcome);
        drop(hold);
    });
}
