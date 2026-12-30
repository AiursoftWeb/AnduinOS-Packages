import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import St from 'gi://St';

import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {Extension, gettext as _} from 'resource:///org/gnome/shell/extensions/extension.js';

const BUS_NAME = 'com.anduinos.VoiceTyping';
const OBJECT_PATH = '/com/anduinos/VoiceTyping';
const UI_OBJECT_PATH = '/com/anduinos/VoiceTyping/UI';
const UI_INTERFACE = 'com.anduinos.VoiceTyping.UI';
const SETTINGS_SCHEMA = 'com.anduinos.voice-typing';
const SHORTCUT = 'toggle-shortcut';
const SETTINGS_WM_CLASS = 'com.anduinos.VoiceTyping.Settings';

const UI_STATE = Object.freeze({
    CLOSED: 'closed',
    READY: 'ready',
    LISTENING: 'listening',
});
const TOGGLE_TRANSITION = Object.freeze({
    [UI_STATE.CLOSED]: UI_STATE.LISTENING,
    [UI_STATE.READY]: UI_STATE.LISTENING,
    [UI_STATE.LISTENING]: UI_STATE.READY,
});
const ACTIVE_DAEMON_STATES = new Set(['calibrating', 'preparing', 'listening', 'recognizing', 'no-speech']);

const DBUS_XML = `
<node>
  <interface name="com.anduinos.VoiceTyping">
    <method name="Start"/>
    <method name="Stop"/>
    <method name="Finish"/>
    <method name="Quit"/>
    <method name="ReportDelivery"><arg type="u" direction="in"/></method>
    <signal name="DeliveryTicket"><arg type="u"/></signal>
    <method name="GetState">
      <arg name="state" type="s" direction="out"/>
      <arg name="detail" type="s" direction="out"/>
    </method>
    <signal name="StateChanged"><arg type="s"/><arg type="s"/></signal>
    <signal name="LevelChanged"><arg type="d"/></signal>
    <signal name="Transcript"><arg type="s"/><arg type="b"/></signal>
  </interface>
</node>`;

const VoiceProxy = Gio.DBusProxy.makeProxyWrapper(DBUS_XML);

const UI_DBUS_XML = `
<node>
  <interface name="${UI_INTERFACE}">
    <method name="Toggle"/>
    <method name="Start"/>
    <method name="Stop"/>
    <method name="Dismiss"/>
    <method name="GetState">
      <arg name="state" type="s" direction="out"/>
      <arg name="detail" type="s" direction="out"/>
    </method>
    <signal name="StateChanged"><arg type="s"/><arg type="s"/></signal>
  </interface>
</node>`;

// Extraction-only marker: gettext requires an initialized extension instance.
// Keep raw msgids here and translate them at the runtime display call sites.
const N_ = text => text;

const STATE_TEXT = {
    idle: N_('Ready'),
    preparing: N_('Loading speech model…'),
    calibrating: N_('Measuring performance — microphone off'),
    listening: N_('Listening…'),
    recognizing: N_('Recognizing…'),
    finishing: N_('Finishing recognition…'),
    testing: N_('Testing microphone…'),
    'no-speech': N_('No speech detected'),
    error: N_('Microphone unavailable'),
};

const CALIBRATION_TEXT = {
    quick: N_('Performance test… %ds'),
    full: N_('Performance test… %ds'),
};

const LANGUAGE_TEXT = {
    auto: N_('Auto'), zh: N_('Simplified Chinese'),
    'zh-Hans': N_('Simplified Chinese'), 'zh-Hant': N_('Traditional Chinese'),
    en: N_('English'), es: N_('Spanish'),
    fr: N_('French'), de: N_('German'), ja: N_('Japanese'), ko: N_('Korean'),
    ru: N_('Russian'), pt: N_('Portuguese'),
};

function stateText(state, detail) {
    if (state === 'calibrating') {
        const match = /^countdown:(quick|full):(\d+)$/.exec(detail ?? '');
        if (match)
            return _(CALIBRATION_TEXT[match[1]]).replace('%d', match[2]);
    }
    return _(STATE_TEXT[state] ?? detail ?? state);
}

export default class VoiceTypingExtension extends Extension {
    enable() {
        this._enabled = true;
        this._shutdownSignal = global.connect('shutdown', () =>
            this._quitForShellShutdown());
        this._proxySignalIds = [];
        this._settings = new Gio.Settings({schema_id: SETTINGS_SCHEMA});
        this._state = 'idle';
        this._detail = _('Ready');
        this._uiState = UI_STATE.CLOSED;
        this._clientError = null;
        this._targetWindow = this._isValidTargetWindow(global.display.focus_window)
            ? global.display.focus_window
            : null;
        this._previewTimer = 0;
        this._pasteTimer = 0;
        this._repositionTimer = 0;
        this._finishPending = false;
        this._finalQueue = [];
        this._deliveryTicket = 0;
        this._proxy = null;
        this._proxyReady = false;
        this._pendingCall = null;
        this._liveSettingSignal = this._settings.connect(
            'changed::live-transcription',
            () => {
                if (!this._settings.get_boolean('live-transcription') &&
                    !this._previewTimer)
                    this._hidePreview();
            },
        );
        this._microphoneGicon = new Gio.FileIcon({
            file: this.dir.get_child('audio-input-microphone.svg'),
        });
        this._buildOverlay();
        this._exportUiController();
        // GNOME 51 removed the global Clutter getter; retain older Shell support.
        const backend = typeof Clutter.get_default_backend === 'function'
            ? Clutter.get_default_backend()
            : global.stage.context.get_backend();
        this._virtualKeyboard = backend
            .get_default_seat()
            .create_virtual_device(Clutter.InputDeviceType.KEYBOARD_DEVICE);
        this._clipboard = St.Clipboard.get_default();
        this._focusSignal = global.display.connect('notify::focus-window', () => {
            const focused = global.display.focus_window;
            if (this._isValidTargetWindow(focused))
                this._targetWindow = focused;
        });
        Main.wm.addKeybinding(
            SHORTCUT,
            this._settings,
            Meta.KeyBindingFlags.IGNORE_AUTOREPEAT,
            Shell.ActionMode.NORMAL | Shell.ActionMode.OVERVIEW,
            () => this._toggleFromShortcut(),
        );
    }

    _connectProxy() {
        if (this._proxy)
            return;
        this._proxy = new VoiceProxy(
            Gio.DBus.session,
            BUS_NAME,
            OBJECT_PATH,
            (proxy, error) => {
                if (!this._enabled)
                    return;
                if (error) {
                    const failedMethod = this._pendingCall;
                    this._pendingCall = null;
                    this._proxy = null;
                    this._proxyReady = false;
                    if (failedMethod === 'Start')
                        this._setUiState(UI_STATE.READY, _('Ready'));
                    this._setState('error', error.message);
                    return;
                }
                this._proxyReady = true;
                this._proxySignalIds.push(
                    proxy.connectSignal('StateChanged', (_source, _sender, [state, detail]) =>
                        this._setState(state, detail)),
                    proxy.connectSignal('LevelChanged', (_source, _sender, [level]) =>
                        this._setLevel(level)),
                    proxy.connectSignal('DeliveryTicket', (_source, _sender, [ticket]) => {
                        this._deliveryTicket = ticket;
                    }),
                    proxy.connectSignal('Transcript', (_source, _sender, [text, final]) => {
                        if (final) {
                            this._previewAndInsert(text, this._deliveryTicket);
                            this._deliveryTicket = 0;
                        } else
                            this._showPartial(text);
                    }),
                );
                const pendingCall = this._pendingCall;
                this._pendingCall = null;
                if (pendingCall)
                    this._invoke(pendingCall);
                else
                    proxy.GetStateRemote((result, callError) => {
                        if (!callError && result)
                            this._setState(result[0], result[1]);
                    });
            },
        );
    }

    disable() {
        this._enabled = false;
        this._finalQueue = [];
        this._finishPending = false;
        this._clientError = null;
        if (this._shutdownSignal)
            global.disconnect(this._shutdownSignal);
        this._shutdownSignal = 0;
        this._uiController?.unexport();
        this._uiController = null;
        if (this._proxyReady && this._proxy?.get_name_owner())
            this._invoke('Quit');
        Main.wm.removeKeybinding(SHORTCUT);
        if (this._focusSignal)
            global.display.disconnect(this._focusSignal);
        this._focusSignal = 0;
        if (this._workareasSignal)
            global.display.disconnect(this._workareasSignal);
        this._workareasSignal = 0;
        if (this._uiGroupSignal)
            Main.uiGroup.disconnect(this._uiGroupSignal);
        this._uiGroupSignal = 0;
        if (this._monitorSignal)
            Main.layoutManager.disconnect(this._monitorSignal);
        this._monitorSignal = 0;
        if (this._previewTimer)
            GLib.Source.remove(this._previewTimer);
        if (this._pasteTimer)
            GLib.Source.remove(this._pasteTimer);
        if (this._repositionTimer)
            GLib.Source.remove(this._repositionTimer);
        this._previewTimer = 0;
        this._pasteTimer = 0;
        this._repositionTimer = 0;
        if (this._liveSettingSignal)
            this._settings.disconnect(this._liveSettingSignal);
        this._liveSettingSignal = 0;
        if (this._stageDragSignal)
            global.stage.disconnect(this._stageDragSignal);
        this._stageDragSignal = 0;
        if (this._proxy) {
            for (const identifier of this._proxySignalIds)
                this._proxy.disconnectSignal(identifier);
        }
        this._proxySignalIds = [];
        if (this._root) {
            Main.layoutManager.removeChrome(this._root);
            this._root.destroy();
        }
        this._root = null;
        this._bar = null;
        this._preview = null;
        this._proxy = null;
        this._proxyReady = false;
        this._pendingCall = null;
        this._virtualKeyboard?.run_dispose();
        this._virtualKeyboard = null;
        this._settings = null;
        this._clipboard = null;
        this._targetWindow = null;
        this._microphoneGicon = null;
    }

    _quitForShellShutdown() {
        this._enabled = false;
        this._uiState = UI_STATE.CLOSED;
        // Shell may already have disposed chrome actors before this signal.
        // Only stop work here; actor cleanup belongs to Shell/disable().
        // Never activate an unused daemon while the session is closing.
        if (this._proxyReady && this._proxy?.get_name_owner())
            this._invoke('Quit');
    }

    _exportUiController() {
        this._uiController = Gio.DBusExportedObject.wrapJSObject(UI_DBUS_XML, {
            Toggle: () => this._toggleUi(),
            Start: () => this._startListening(),
            Stop: () => this._stopListening(),
            Dismiss: () => this._closeUi(),
            GetState: () => [this._uiState, this._uiDetail()],
        });
        this._uiController.export(Gio.DBus.session, UI_OBJECT_PATH);
    }

    _buildOverlay() {
        this._root = new St.BoxLayout({
            orientation: Clutter.Orientation.VERTICAL,
            style_class: 'voice-typing-root',
            visible: false,
            reactive: false,
        });
        this._bar = new St.BoxLayout({
            style_class: 'voice-typing-bar',
            reactive: true,
            can_focus: false,
            y_align: Clutter.ActorAlign.CENTER,
        });
        this._root.add_child(this._bar);

        this._handle = new St.Button({
            child: new St.Icon({icon_name: 'list-drag-handle-symbolic', icon_size: 15}),
            style_class: 'voice-typing-handle',
            reactive: true,
            can_focus: false,
            track_hover: true,
        });
        this._handle.connect('button-press-event', (_actor, event) => this._startDrag(event));
        this._bar.add_child(this._handle);

        this._micButton = new St.Button({
            child: new St.Icon({gicon: this._microphoneGicon, icon_size: 21}),
            style_class: 'voice-typing-microphone',
            reactive: true,
            can_focus: false,
            track_hover: true,
        });
        this._micButton.connect('clicked', () => this._toggleUi());
        this._bar.add_child(this._micButton);

        this._wave = new St.BoxLayout({
            style_class: 'voice-typing-wave',
            y_align: Clutter.ActorAlign.CENTER,
        });
        this._levelBars = [];
        for (let index = 0; index < 5; index++) {
            const levelBar = new St.Widget({style_class: 'voice-typing-level-bar'});
            this._wave.add_child(levelBar);
            this._levelBars.push(levelBar);
        }
        this._bar.add_child(this._wave);

        this._statusLabel = new St.Label({
            text: _('Ready'),
            style_class: 'voice-typing-status',
            y_align: Clutter.ActorAlign.CENTER,
            x_expand: true,
        });
        this._bar.add_child(this._statusLabel);

        this._preview = new St.Label({
            style_class: 'voice-typing-preview',
            visible: false,
            y_align: Clutter.ActorAlign.CENTER,
            x_expand: true,
        });
        this._preview.clutter_text.set_single_line_mode(true);
        this._preview.clutter_text.set_ellipsize(3);
        this._bar.add_child(this._preview);

        this._languageButton = new St.Button({
            label: _('Auto') + ' ▾',
            style_class: 'voice-typing-language',
            can_focus: false,
            track_hover: true,
        });
        this._languageButton.connect('clicked', () => this._openSettings());
        this._bar.add_child(this._languageButton);

        const close = new St.Button({
            child: new St.Icon({icon_name: 'window-close-symbolic', icon_size: 16}),
            style_class: 'voice-typing-action',
            can_focus: false,
            track_hover: true,
        });
        close.connect('clicked', () => this._dismissOverlay());
        this._bar.add_child(close);

        Main.layoutManager.addChrome(this._root, {
            affectsStruts: false,
            trackFullscreen: false,
        });
        this._root.connect('notify::width', () => this._positionOverlay());
        this._monitorSignal = Main.layoutManager.connect('monitors-changed', () => this._positionOverlay());
        this._workareasSignal = global.display.connect('workareas-changed', () => this._positionOverlay());
        this._uiGroupSignal = Main.uiGroup.connect('child-added', (_container, actor) => {
            if (actor !== this._root && this._root?.visible)
                this._scheduleReposition();
        });
        this._setLevel(0);
    }

    _scheduleReposition() {
        if (this._repositionTimer)
            return;
        this._repositionTimer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 50, () => {
            this._repositionTimer = 0;
            this._positionOverlay();
            return GLib.SOURCE_REMOVE;
        });
    }

    _isValidTargetWindow(win) {
        if (!win || win.minimized)
            return false;
        if (typeof Meta !== 'undefined' && Meta.WindowType &&
            typeof win.get_window_type === 'function') {
            const type = win.get_window_type();
            if (type === Meta.WindowType.DESKTOP || type === Meta.WindowType.DOCK)
                return false;
        }
        if (win.customJS_ding === true || win.customJS_ding?.keepAtBottom ||
            win.customJS_ding?._keepAtBottom)
            return false;
        const wmClass = win.get_wm_class?.() ?? '';
        if (wmClass === SETTINGS_WM_CLASS)
            return false;
        const title = win.get_title?.() ?? '';
        if (/^(gjs|.*ding.*)$/i.test(wmClass) && /^Desktop Icons \d+$/.test(title))
            return false;
        if (typeof global !== 'undefined') {
            if (typeof global.display?.list_all_windows === 'function' &&
                !global.display.list_all_windows().includes(win))
                return false;
            const activeWorkspace = global.workspace_manager?.get_active_workspace?.();
            if (activeWorkspace && typeof win.located_on_workspace === 'function' &&
                !win.located_on_workspace(activeWorkspace))
                return false;
        }
        return true;
    }

    _toggleFromShortcut() {
        this._toggleUi();
    }

    _toggleUi() {
        const target = TOGGLE_TRANSITION[this._uiState];
        if (target === UI_STATE.LISTENING)
            this._startListening();
        else
            this._stopListening();
    }

    _startListening() {
        this._deliveryTicket = 0;
        this._finishPending = false;
        this._clientError = null;
        this._finalQueue = [];
        if (this._previewTimer)
            GLib.Source.remove(this._previewTimer);
        if (this._pasteTimer)
            GLib.Source.remove(this._pasteTimer);
        this._previewTimer = 0;
        this._pasteTimer = 0;
        const focused = global.display.focus_window;
        if (this._isValidTargetWindow(focused))
            this._targetWindow = focused;
        else if (!this._isValidTargetWindow(this._targetWindow))
            this._targetWindow = null;
        this._setUiState(UI_STATE.LISTENING, _('Listening…'));
        this._call('Start');
    }

    _stopListening() {
        if (this._uiState === UI_STATE.CLOSED)
            return;
        this._finishPending = true;
        this._setUiState(UI_STATE.READY, _('Finishing recognition…'));
        if (this._proxy || this._pendingCall)
            this._call('Finish');
    }

    _dismissOverlay() {
        this._closeUi();
    }

    _closeUi() {
        this._deliveryTicket = 0;
        this._finishPending = false;
        this._clientError = null;
        this._finalQueue = [];
        this._setUiState(UI_STATE.CLOSED, _('Off'));
        this._hidePreview();
        if (this._previewTimer)
            GLib.Source.remove(this._previewTimer);
        if (this._pasteTimer)
            GLib.Source.remove(this._pasteTimer);
        this._previewTimer = 0;
        this._pasteTimer = 0;
        // Do not auto-start an already stopped daemon merely to ask it to quit.
        if (this._proxy || this._pendingCall)
            this._call('Quit');
    }

    _call(method) {
        if (!this._proxyReady) {
            this._pendingCall = method;
            this._connectProxy();
            return;
        }
        this._invoke(method);
    }

    _invoke(method) {
        const remote = this._proxy[`${method}Remote`];
        if (remote)
            remote.call(this._proxy, (_result, error) => {
                if (error) {
                    if (method === 'Start' && this._uiState === UI_STATE.LISTENING)
                        this._setUiState(UI_STATE.READY, _('Ready'));
                    this._setState('error', error.message);
                }
            });
    }

    _setUiState(state, detail) {
        if (!Object.values(UI_STATE).includes(state))
            throw new Error(`Invalid Voice Typing UI state: ${state}`);
        this._uiState = state;
        this._bar?.remove_style_class_name('listening');
        this._bar?.remove_style_class_name('error');
        this._micButton?.remove_style_class_name('listening');
        if (state === UI_STATE.LISTENING) {
            this._bar?.add_style_class_name('listening');
            this._micButton?.add_style_class_name('listening');
        } else {
            this._setLevel(0);
            this._hidePreview();
        }
        if (this._statusLabel && detail)
            this._statusLabel.text = detail;
        if (state === UI_STATE.CLOSED) {
            this._root?.hide();
        } else {
            this._root?.show();
            this._positionOverlay();
        }
        this._emitUiState(detail ?? this._uiDetail());
    }

    _uiDetail() {
        if (this._uiState === UI_STATE.CLOSED)
            return _('Off');
        if (this._uiState === UI_STATE.READY)
            return _('Ready');
        return ACTIVE_DAEMON_STATES.has(this._state)
            ? stateText(this._state, this._detail ?? 'Listening…')
            : _('Listening…');
    }

    _emitUiState(detail) {
        this._uiController?.emit_signal(
            'StateChanged',
            new GLib.Variant('(ss)', [this._uiState, detail]),
        );
    }

    _setState(state, detail) {
        if (!this._enabled || !this._root)
            return;
        if (state === 'idle' && this._clientError) {
            const message = this._clientError;
            this._clientError = null;
            this._state = 'idle';
            this._setState('error', message);
            return;
        }
        this._state = state;
        if (state === 'finishing' && this._uiState !== UI_STATE.CLOSED)
            this._finishPending = true;
        this._detail = detail;
        if (ACTIVE_DAEMON_STATES.has(state) &&
            this._uiState !== UI_STATE.LISTENING && !this._finishPending) {
            this._invoke(this._uiState === UI_STATE.CLOSED ? 'Quit' : 'Stop');
            return;
        }
        if (!ACTIVE_DAEMON_STATES.has(state) &&
            this._uiState === UI_STATE.LISTENING) {
            this._setUiState(UI_STATE.READY, detail || _('Ready'));
        }
        this._statusLabel.text = state === 'finishing'
            ? _(detail || STATE_TEXT.finishing)
            : stateText(state, detail);
        this._bar.remove_style_class_name('listening');
        this._bar.remove_style_class_name('error');
        this._micButton.remove_style_class_name('listening');
        if (state === 'listening' || state === 'recognizing' || state === 'no-speech') {
            this._bar.add_style_class_name('listening');
            this._micButton.add_style_class_name('listening');
        } else if (state === 'error') {
            this._bar.add_style_class_name('error');
            this._statusLabel.text = detail || _(STATE_TEXT.error);
        }
        const language = this._settings.get_string('language') || 'auto';
        this._languageButton.label = `${_(LANGUAGE_TEXT[language] ?? language)} ▾`;
        if (this._uiState !== UI_STATE.CLOSED) {
            this._root.show();
            this._positionOverlay();
            this._emitUiState(ACTIVE_DAEMON_STATES.has(state)
                ? this._uiDetail() : detail || this._uiDetail());
        } else {
            this._root.hide();
        }
        if (!ACTIVE_DAEMON_STATES.has(state))
            this._setLevel(0);
        if (!ACTIVE_DAEMON_STATES.has(state) &&
            !this._previewTimer)
            this._hidePreview();
    }

    _setLevel(level) {
        if (!this._enabled || !this._levelBars)
            return;
        const activeBars = Math.round(Math.max(0, Math.min(1, level)) * this._levelBars.length);
        this._levelBars.forEach((bar, index) => {
            const distance = Math.abs(index - 2);
            const height = index < activeBars ? 13 - distance * 2 : 4;
            bar.set_height(height);
            bar.opacity = index < activeBars ? 255 : 80;
        });
    }

    _previewAndInsert(text, ticket = 0) {
        if (!this._enabled || this._uiState === UI_STATE.CLOSED ||
            (this._uiState !== UI_STATE.LISTENING && !this._finishPending) || !text)
            return;
        // Final results may arrive in a burst after slow inference. Never replace
        // a pending final/clipboard paste with the next phrase.
        if (this._previewTimer || this._pasteTimer) {
            this._finalQueue.push([text, ticket]);
            return;
        }
        const delay = this._settings.get_boolean('show-preview')
            ? this._settings.get_uint('preview-delay')
            : 0;
        if (delay > 0) {
            this._showPreview(text);
        }
        this._previewTimer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, delay, () => {
            this._previewTimer = 0;
            this._hidePreview();
            this._insertText(text, ticket);
            return GLib.SOURCE_REMOVE;
        });
    }

    _showPartial(text) {
        if (!this._enabled || this._uiState !== UI_STATE.LISTENING || !text ||
            this._previewTimer)
            return;
        this._showPreview(text);
    }

    _showPreview(text) {
        this._statusLabel.hide();
        this._preview.text = text;
        this._preview.show();
        this._positionOverlay();
    }

    _hidePreview() {
        this._preview?.hide();
        this._statusLabel?.show();
        this._positionOverlay();
    }

    _reportInsertError(message) {
        this._finalQueue = [];
        this._finishPending = false;
        const daemonActive = ACTIVE_DAEMON_STATES.has(this._state) || this._state === 'finishing';
        this._clientError = daemonActive ? message : null;
        if (daemonActive && this._proxyReady)
            this._invoke('Stop');
        this._setState('error', message);
    }

    _insertText(text, ticket = 0) {
        const purpose = Main.inputMethod?.content_purpose;
        const currentFocus = global.display.focus_window;
        const hasValidCurrentFocus = this._isValidTargetWindow(currentFocus);
        if (hasValidCurrentFocus && Clutter.InputContentPurpose &&
            [Clutter.InputContentPurpose.PASSWORD, Clutter.InputContentPurpose.PIN].includes(purpose)) {
            this._reportInsertError(_('Voice typing is disabled in password fields'));
            return;
        }
        const focused = hasValidCurrentFocus
            ? currentFocus
            : (this._isValidTargetWindow(this._targetWindow) ? this._targetWindow : null);
        if (!focused) {
            this._reportInsertError(_('Select a text field before dictating'));
            return;
        }
        this._targetWindow = focused;
        const needActivate = currentFocus !== focused;
        if (needActivate)
            Main.activateWindow?.(focused);
        const prepared = this._prepareSpacing(text);
        if (this._pasteTimer)
            GLib.Source.remove(this._pasteTimer);
        let activateRetries = needActivate ? 4 : 0;
        const schedulePaste = () => {
            this._pasteTimer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 35, () => {
                this._pasteTimer = 0;
                if (global.display.focus_window !== focused) {
                    if (activateRetries > 0 && this._isValidTargetWindow(focused)) {
                        activateRetries--;
                        Main.activateWindow?.(focused);
                        schedulePaste();
                        return GLib.SOURCE_REMOVE;
                    }
                    this._reportInsertError(_('Select a text field before dictating'));
                    return GLib.SOURCE_REMOVE;
                }
                // Focus/purpose may change during the clipboard-to-paste delay.
                const purposeNow = Main.inputMethod?.content_purpose;
                if (Clutter.InputContentPurpose &&
                    [Clutter.InputContentPurpose.PASSWORD, Clutter.InputContentPurpose.PIN].includes(purposeNow)) {
                    this._reportInsertError(_('Voice typing is disabled in password fields'));
                    return GLib.SOURCE_REMOVE;
                }
                const windowClass = (focused.get_wm_class() ?? '').toLowerCase();
                const terminal = ['terminal', 'kgx', 'console', 'ptyxis', 'alacritty', 'kitty', 'konsole']
                    .some(name => windowClass.includes(name));
                this._clipboard.set_text(St.ClipboardType.CLIPBOARD, prepared);
                this._pressPaste(terminal);
                // This acknowledges dispatch of the compositor paste shortcut, not
                // proof that a target application accepted or rendered the text.
                if (ticket && this._proxyReady)
                    this._proxy.ReportDeliveryRemote(ticket, () => {});
                if (this._finalQueue.length)
                    this._previewAndInsert(...this._finalQueue.shift());
                return GLib.SOURCE_REMOVE;
            });
        };
        schedulePaste();
    }

    _prepareSpacing(text) {
        if (/^[\n\t]+$/.test(text) || /^[,.;:!?，。；：！？]+$/.test(text))
            return text;
        const containsCjk = /[\u3400-\u9fff\u3040-\u30ff\uac00-\ud7af]/u.test(text);
        return containsCjk || /\s$/.test(text) ? text : `${text} `;
    }

    _pressPaste(terminal) {
        const time = Clutter.get_current_event_time() * 1000;
        const press = key => this._virtualKeyboard.notify_keyval(time, key, Clutter.KeyState.PRESSED);
        const release = key => this._virtualKeyboard.notify_keyval(time, key, Clutter.KeyState.RELEASED);
        press(Clutter.KEY_Control_L);
        if (terminal)
            press(Clutter.KEY_Shift_L);
        press(Clutter.KEY_v);
        release(Clutter.KEY_v);
        if (terminal)
            release(Clutter.KEY_Shift_L);
        release(Clutter.KEY_Control_L);
    }

    _raiseOverlay() {
        const parent = this._root?.get_parent?.();
        if (parent && parent.get_last_child?.() !== this._root)
            parent.set_child_above_sibling?.(this._root, null);
    }

    _topOverlayY(monitor) {
        let topEdge = monitor.y;
        const workspace = typeof global !== 'undefined'
            ? global.workspace_manager?.get_active_workspace?.()
            : null;
        const workArea = workspace?.get_work_area_for_monitor?.(monitor.index);
        if (workArea && workArea.y > topEdge &&
            workArea.y <= monitor.y + Math.floor(monitor.height / 4))
            topEdge = workArea.y;
        const panelBox = Main.layoutManager?.panelBox;
        if (panelBox && panelBox.height > 0 && panelBox.width > panelBox.height &&
            panelBox.height <= Math.floor(monitor.height / 4) &&
            typeof panelBox.get_transformed_position === 'function') {
            const [panelX, panelY] = panelBox.get_transformed_position();
            const restingY = panelY - (panelBox.translation_y ?? 0);
            if (panelX < monitor.x + monitor.width &&
                panelX + panelBox.width > monitor.x &&
                Math.abs(restingY - monitor.y) <= 2)
                topEdge = Math.max(topEdge, monitor.y + panelBox.height);
        }
        return topEdge + 4;
    }

    _positionOverlay() {
        if (!this._root || !this._root.visible)
            return;
        this._raiseOverlay();
        const monitor = Main.layoutManager.primaryMonitor;
        if (!monitor)
            return;
        const offset = this._settings.get_int('overlay-x');
        const x = Math.max(
            monitor.x + 8,
            Math.min(monitor.x + monitor.width - this._root.width - 8,
                monitor.x + Math.round((monitor.width - this._root.width) / 2) + offset),
        );
        this._root.set_position(x, this._topOverlayY(monitor));
    }

    _startDrag(event) {
        if (event.get_button() !== Clutter.BUTTON_PRIMARY)
            return Clutter.EVENT_PROPAGATE;
        const [startX] = event.get_coords();
        const actorStartX = this._root.x;
        if (this._stageDragSignal)
            this._finishDrag();
        this._stageDragSignal = global.stage.connect('captured-event', (_stage, captured) => {
            if (captured.type() === Clutter.EventType.MOTION) {
                // A release outside the handle is not guaranteed to reach this
                // callback.  Never treat a later hover as part of the old drag.
                if (!(captured.get_state() & Clutter.ModifierType.BUTTON1_MASK)) {
                    this._finishDrag();
                    return Clutter.EVENT_PROPAGATE;
                }
                const [currentX] = captured.get_coords();
                const monitor = Main.layoutManager.primaryMonitor;
                const x = Math.max(
                    monitor.x + 8,
                    Math.min(monitor.x + monitor.width - this._root.width - 8,
                        actorStartX + currentX - startX),
                );
                this._root.set_x(x);
                return Clutter.EVENT_STOP;
            }
            if (captured.type() === Clutter.EventType.BUTTON_RELEASE &&
                captured.get_button() === Clutter.BUTTON_PRIMARY) {
                this._finishDrag();
                return Clutter.EVENT_STOP;
            }
            return Clutter.EVENT_PROPAGATE;
        });
        return Clutter.EVENT_STOP;
    }

    _finishDrag() {
        if (!this._stageDragSignal)
            return;
        global.stage.disconnect(this._stageDragSignal);
        this._stageDragSignal = 0;
        const monitor = Main.layoutManager.primaryMonitor;
        if (!monitor || !this._root || !this._settings)
            return;
        const centered = monitor.x + Math.round((monitor.width - this._root.width) / 2);
        this._settings.set_int('overlay-x', Math.round(this._root.x - centered));
    }

    _openSettings() {
        try {
            Gio.Subprocess.new(['anduinos-whisper-gtk'], Gio.SubprocessFlags.NONE);
        } catch (error) {
            this._setState('error', error.message);
        }
    }
}
