// Run production controller methods with a fake clock; no desktop input injection.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const timers = new Map();
let sequence = 0;
const context = {
    Extension: class {}, _: value => value,
    Gio: {DBusProxy: {makeProxyWrapper: () => class {}}},
    GLib: {
        PRIORITY_DEFAULT: 0, SOURCE_REMOVE: false,
        timeout_add: (_priority, _delay, callback) => {
            timers.set(++sequence, callback);
            return sequence;
        },
        Source: {remove: id => timers.delete(id)},
    },
    Meta: {WindowType: {NORMAL: 0, DESKTOP: 1, DOCK: 2}},
};
let source = fs.readFileSync(new URL('../data/voice-typing@anduinos.com/extension.js', import.meta.url), 'utf8');
source = source.replace(/^import .*;\n/gm, '').replace('export default class ', 'class ');
const className = source.match(/class (\w+) extends Extension/)[1];
vm.runInNewContext(source + `\nglobalThis.Controller = ${className};`, context);
const controller = new context.Controller();
Object.assign(controller, {
    _enabled: true, _uiState: 'listening', _finishPending: false, _clientError: null,
    _finalQueue: [], _previewTimer: 0, _pasteTimer: 0, _repositionTimer: 0, _proxy: {},
    _settings: {get_boolean: () => false, get_uint: () => 0},
    _hidePreview: () => {}, _showPreview: () => {},
    _setUiState(state) { this._uiState = state; },
});
const calls = [], inserted = [];
controller._call = method => calls.push(method);
controller._insertText = text => {
    inserted.push(text);
    if (controller._finalQueue.length)
        controller._previewAndInsert(...controller._finalQueue.shift());
};
function drain() {
    while (timers.size) {
        const [id, callback] = timers.entries().next().value;
        timers.delete(id);
        callback();
    }
}
controller._stopListening();
assert.equal(controller._uiState, 'ready');
assert.equal(controller._finishPending, true);
assert.deepEqual(calls, ['Finish']);
controller._previewAndInsert('first');
controller._previewAndInsert('second');
drain();
assert.deepEqual(inserted, ['first', 'second']);
controller._previewAndInsert('cancel me');
controller._closeUi();
controller._previewAndInsert('late result');
drain();
assert.deepEqual(inserted, ['first', 'second']);
assert.equal(calls.at(-1), 'Quit');
assert.equal(controller._finishPending, false);
// Exercise the real clipboard/paste scheduling as well as the preview queue.
let clipboard = '';
const pasted = [];
context.Main = {inputMethod: {content_purpose: 0}};
context.Clutter = {InputContentPurpose: {PASSWORD: 1, PIN: 2}};
context.St = {ClipboardType: {CLIPBOARD: 0}};
context.global = {display: {focus_window: {get_wm_class: () => 'org.gnome.Ptyxis'}}};
controller._clipboard = {set_text: (_kind, text) => { clipboard = text; }};
const terminalPasteModes = [];
controller._pressPaste = terminal => {
    terminalPasteModes.push(terminal);
    pasted.push(clipboard);
};
controller._insertText = context.Controller.prototype._insertText;
controller._uiState = 'ready';
controller._finishPending = true;
const acknowledged = [];
controller._proxyReady = true;
controller._proxy.ReportDeliveryRemote = ticket => acknowledged.push(ticket);
controller._previewAndInsert('one', 41);
controller._previewAndInsert('two', 42);
drain();
assert.deepEqual(pasted, ['one ', 'two ']);
assert.deepEqual(terminalPasteModes, [true, true]);
assert.deepEqual(acknowledged, [41, 42]);
controller._previewAndInsert('cancel before paste');
const [previewId, previewCallback] = timers.entries().next().value;
timers.delete(previewId);
previewCallback();
controller._closeUi();
drain();
assert.deepEqual(pasted, ['one ', 'two ']);
assert.deepEqual(acknowledged, [41, 42]);
assert.notEqual(clipboard, 'must not paste ');
assert.notEqual(clipboard, 'must not paste');
// A password field gaining focus during the 35 ms paste delay is protected too.
controller._uiState = 'ready';
controller._finishPending = true;
controller._previewAndInsert('must not paste', 43);
const [raceId, raceCallback] = timers.entries().next().value;
timers.delete(raceId);
raceCallback();
context.Main.inputMethod.content_purpose = 1;
drain();
assert.deepEqual(pasted, ['one ', 'two ']);
assert.deepEqual(acknowledged, [41, 42]);
assert.notEqual(clipboard, 'must not paste ');
assert.notEqual(clipboard, 'must not paste');
console.log('Finish retains final text; final bursts stay ordered; close cancels pending/late text.');

// Target-window filtering, fallback reactivation, and trailing-idle error retention.
context.Main.inputMethod.content_purpose = 0;
const dingDesktop = {
    get_window_type: () => 0,
    get_wm_class: () => 'gjs',
    get_title: () => 'Desktop Icons 1',
    customJS_ding: {keepAtBottom: true},
};
const dingPreAttach = {
    get_window_type: () => 0,
    get_wm_class: () => 'gjs',
    get_title: () => 'Desktop Icons 1',
};
const dingRenamePopup = {
    get_window_type: () => 0,
    get_wm_class: () => 'gjs',
    get_title: () => 'Rename…',
    customJS_ding: {keepAtBottom: false},
};
const settingsWin = {
    get_window_type: () => 0,
    get_wm_class: () => 'com.anduinos.VoiceTyping.Settings',
    get_title: () => 'Voice Typing',
};
const editorWin = {
    get_window_type: () => 0,
    get_wm_class: () => 'org.gnome.TextEditor',
    get_title: () => 'Document 1',
    minimized: false,
};
context.global.display.list_all_windows = () => [dingDesktop, dingPreAttach, dingRenamePopup, settingsWin, editorWin];
assert.equal(controller._isValidTargetWindow(dingDesktop), false);
assert.equal(controller._isValidTargetWindow(dingPreAttach), false);
assert.equal(controller._isValidTargetWindow(settingsWin), false);
assert.equal(controller._isValidTargetWindow({get_window_type: () => 1}), false);
assert.equal(controller._isValidTargetWindow(dingRenamePopup), true);
assert.equal(controller._isValidTargetWindow(editorWin), true);

// When focus is on DING desktop or null, _insertText reactivates _targetWindow and pastes.
let activatedCalls = 0;
context.Main.activateWindow = win => {
    activatedCalls++;
    // Simulate asynchronous XWayland/Wayland activation completing on the second check.
    if (activatedCalls >= 2)
        context.global.display.focus_window = win;
};
context.global.display.focus_window = dingDesktop;
controller._targetWindow = editorWin;
controller._uiState = 'ready';
controller._finishPending = true;
controller._previewAndInsert('hello', 50);
drain();
assert.equal(activatedCalls, 2);
assert.equal(pasted.at(-1), 'hello ');
assert.equal(terminalPasteModes.at(-1), false);
assert.equal(acknowledged.at(-1), 50);

// Top-taskbar overlay positioning (permanent & auto-hidden), Z-order raising, and live reposition scheduling.
let raised = 0;
let lastPos = null;
const mockParent = {
    get_last_child: () => null,
    set_child_above_sibling: (_actor, sibling) => {
        assert.equal(sibling, null);
        raised++;
    },
};
controller._root = {
    visible: true, width: 520,
    get_parent: () => mockParent,
    set_position: (x, y) => { lastPos = [x, y]; },
    show() { this.visible = true; },
    hide() { this.visible = false; },
};
controller._settings.get_int = () => 0;
context.Main.layoutManager = {
    primaryMonitor: {index: 0, x: 0, y: 0, width: 1920, height: 1080},
    panelBox: {
        width: 1920, height: 48, translation_y: 48,
        get_transformed_position: () => [0, 1080],
    },
};
context.global.workspace_manager = {
    get_active_workspace: () => ({
        get_work_area_for_monitor: () => ({x: 0, y: 0, width: 1920, height: 1080}),
    }),
};
// Bottom auto-hidden taskbar keeps overlay at y = 4.
controller._positionOverlay();
assert.deepEqual(lastPos, [700, 4]);
assert.equal(raised, 1);
// Top auto-hidden taskbar (hidden at panelY = -48, translation_y = -48) offsets overlay to y = 52 via _scheduleReposition().
context.Main.layoutManager.panelBox = {
    width: 1920, height: 48, translation_y: -48,
    get_transformed_position: () => [0, -48],
};
controller._scheduleReposition();
controller._scheduleReposition();
assert.equal(timers.size, 1);
drain();
assert.equal(controller._repositionTimer, 0);
assert.deepEqual(lastPos, [700, 52]);
assert.equal(raised, 2);
// Left vertical taskbar (width 48, height 1080) must NOT push overlay off-screen.
context.Main.layoutManager.panelBox = {
    width: 48, height: 1080, translation_y: 0,
    get_transformed_position: () => [0, 0],
};
controller._positionOverlay();
assert.deepEqual(lastPos, [700, 4]);

// Calibration is cancellable active preparation, not recording or an error.
const statuses = [], invoked = [];
Object.assign(controller, {
    _uiState: 'listening', _finishPending: false, _clientError: null,
    _root: {show() {}, hide() {}},
    _bar: {add_style_class_name() {}, remove_style_class_name() {}},
    _micButton: {add_style_class_name() {}, remove_style_class_name() {}},
    _statusLabel: {}, _languageButton: {},
    _positionOverlay() {}, _emitUiState: detail => statuses.push(detail),
    _invoke: method => invoked.push(method),
});
controller._settings.get_string = () => 'auto';
context._ = text => text.includes('%d') ? 'localized countdown: %d' : `translated:${text}`;
controller._setState('calibrating', 'countdown:quick:10');
assert.equal(controller._uiState, 'listening');
assert.equal(controller._statusLabel.text,
    'localized countdown: 10');
assert.equal(statuses.at(-1), controller._statusLabel.text);
assert.deepEqual(invoked, []);
controller._setState('calibrating', 'countdown:full:60');
assert.equal(controller._statusLabel.text,
    'localized countdown: 60');
context._ = text => `translated:${text}`;
controller._setState('preparing', 'Loading speech model…');
assert.equal(controller._statusLabel.text, 'translated:Loading speech model…');
controller._stopListening();
assert.equal(calls.at(-1), 'Finish');
assert.equal(controller._uiState, 'ready');
controller._uiState = 'closed';
controller._finishPending = false;
controller._setState('calibrating', 'late calibration notice');
assert.equal(invoked.at(-1), 'Quit');
assert.equal(controller._uiState, 'closed');
console.log('Calibration localizes the countdown and remains cancellable.');

// Dictating on an empty desktop with no valid target window stops active capture and retains error across trailing idle.
context.global.display.focus_window = dingDesktop;
controller._targetWindow = null;
controller._uiState = 'listening';
controller._state = 'listening';
controller._finishPending = false;
controller._previewAndInsert('lost on desktop', 51);
drain();
assert.equal(invoked.at(-1), 'Stop');
assert.equal(controller._statusLabel.text, 'translated:Select a text field before dictating');
controller._setState('idle', 'Ready');
assert.equal(controller._statusLabel.text, 'translated:Select a text field before dictating');

// Shell shutdown can arrive after chrome actors have already been disposed.
controller._root = {hide() { throw new Error('actor already disposed'); }};
controller._proxy = {get_name_owner: () => ':1.123'};
controller._proxyReady = true;
controller._quitForShellShutdown();
assert.equal(controller._enabled, false);
assert.equal(controller._uiState, 'closed');
assert.equal(invoked.at(-1), 'Quit');
console.log('Shell shutdown stops the daemon without accessing disposed actors.');
