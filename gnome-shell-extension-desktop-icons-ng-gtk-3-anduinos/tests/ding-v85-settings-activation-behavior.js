const {GLib} = imports.gi;

// Behavioral harness for patched DING v85 (GTK 3) app/desktopManager.js
// _launchSettingsPanel() without requiring a running GTK 3 / Wayland display.
function assert(cond, msg) {
    if (!cond) {
        throw new Error(`Assertion failed: ${msg}`);
    }
}

const extDir = ARGV[0];
const [ok, bytes] = GLib.file_get_contents(GLib.build_filenamev([extDir, 'app/desktopManager.js']));
assert(ok, 'read app/desktopManager.js');
const src = new TextDecoder().decode(bytes);

// Verify source wiring invariants before evaluating _launchSettingsPanel.
assert(src.includes("this._launchSettingsPanel('background', 'gnome-background-panel.desktop');"),
    'v85 desktopManager.js must route Change Background through _launchSettingsPanel');
assert(src.includes("this._launchSettingsPanel('display', 'gnome-display-panel.desktop');"),
    'v85 desktopManager.js must route Display Settings through _launchSettingsPanel');

const match = src.match(/    _launchSettingsPanel\(panelId, fallbackDesktopId\)\s*\{[\s\S]*?\n    \}/);
assert(match !== null, 'v85 desktopManager.js must define _launchSettingsPanel');

const launchContexts = [];
const dbusCalls = [];
const launched = [];
const availableApps = new Set([
    'org.gnome.Settings.desktop',
    'gnome-background-panel.desktop',
    'gnome-display-panel.desktop',
]);

const fakeGtk = {
    get_current_event_time() {
        return 4242;
    },
};
const fakeGdk = {
    Display: {
        get_default() {
            return {
                get_app_launch_context() {
                    const ctx = {
                        timestamp: null,
                        set_timestamp(ts) {
                            this.timestamp = ts;
                        },
                    };
                    launchContexts.push(ctx);
                    return ctx;
                },
            };
        },
    },
};
const fakeGio = {
    DBusCallFlags: {NONE: 0},
    DBus: {
        session: {
            call(busName, objectPath, ifaceName, methodName, params, replyType, flags, timeout, cancellable, cb) {
                dbusCalls.push({
                    busName,
                    objectPath,
                    ifaceName,
                    methodName,
                    params: params ? params.recursiveUnpack() : null,
                    flags,
                });
                if (cb) {
                    cb({call_finish() { return null; }}, null);
                }
            },
        },
    },
};
const fakeGioUnix = {
    DesktopAppInfo: {
        new(desktopId) {
            if (!availableApps.has(desktopId)) {
                return null;
            }
            return {
                desktopId,
                launch(files, context) {
                    launched.push({desktopId, files, context});
                    return true;
                },
            };
        },
    },
};

const fnSrc = match[0].replace('_launchSettingsPanel(', 'function _launchSettingsPanel(');
const _launchSettingsPanel = new Function(
    'GLib', 'Gtk', 'Gdk', 'Gio', 'GioUnix',
    `${fnSrc}\nreturn _launchSettingsPanel;`
)(GLib, fakeGtk, fakeGdk, fakeGio, fakeGioUnix);

// Case 1: background panel selects 'background' via D-Bus launch-panel with empty
// platform_data and activates org.gnome.Settings.desktop with event timestamp.
_launchSettingsPanel('background', 'gnome-background-panel.desktop');
assert(dbusCalls.length === 1, `expected 1 D-Bus call, got ${dbusCalls.length}`);
assert(dbusCalls[0].busName === 'org.gnome.Settings', 'must target org.gnome.Settings');
assert(dbusCalls[0].objectPath === '/org/gnome/Settings', 'must target /org/gnome/Settings');
assert(dbusCalls[0].ifaceName === 'org.gtk.Actions', 'must target org.gtk.Actions');
assert(dbusCalls[0].methodName === 'Activate', 'must invoke Activate');
assert(dbusCalls[0].params[0] === 'launch-panel', 'action name must be launch-panel');
assert(dbusCalls[0].params[1][0][0] === 'background', 'panel id must be background');
assert(Object.keys(dbusCalls[0].params[2]).length === 0, 'launch-panel must pass empty platform_data');
assert(launched.length === 1 && launched[0].desktopId === 'org.gnome.Settings.desktop',
    'must activate org.gnome.Settings.desktop');
assert(launchContexts.length === 1 && launchContexts[0].timestamp === 4242,
    'launch context must receive Gtk.get_current_event_time()');

// Case 2: display panel uses the same token-preserving path.
_launchSettingsPanel('display', 'gnome-display-panel.desktop');
assert(dbusCalls.length === 2, 'expected 2 D-Bus calls after display');
assert(dbusCalls[1].params[1][0][0] === 'display', 'panel id must be display');
assert(launched.length === 2 && launched[1].desktopId === 'org.gnome.Settings.desktop',
    'display must activate org.gnome.Settings.desktop');

// Case 3: fallback to panel desktop files when org.gnome.Settings.desktop is absent.
availableApps.delete('org.gnome.Settings.desktop');
_launchSettingsPanel('background', 'gnome-background-panel.desktop');
_launchSettingsPanel('display', 'gnome-display-panel.desktop');
assert(dbusCalls.length === 2, 'fallback must not call org.gnome.Settings over D-Bus');
assert(launched.length === 4, 'fallback must launch panel desktop files');
assert(launched[2].desktopId === 'gnome-background-panel.desktop', 'background fallback mismatch');
assert(launched[3].desktopId === 'gnome-display-panel.desktop', 'display fallback mismatch');

// Case 4: missing org.gnome.Settings.desktop and fallback degrades safely without throwing.
availableApps.clear();
_launchSettingsPanel('background', 'gnome-background-panel.desktop');
_launchSettingsPanel('display', 'gnome-display-panel.desktop');
assert(launched.length === 4, 'missing desktop entries must not launch');

print('4 v85 DING settings activation behavioral cases passed');
