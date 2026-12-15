import GLib from 'gi://GLib';
import Gio from 'gi://Gio';
import GioUnix from 'gi://GioUnix';

// Behavioral harness for patched Stonking DING GTK 4 app/desktopMenu.js
// "Appearance Settings" menu entry and launch handler without requiring
// a running Mutter/GTK display session.
function assert(cond, msg) {
    if (!cond)
        throw new Error(`Assertion failed: ${msg}`);
}

const extDir = ARGV[0];
const tmpDir = ARGV[1];

function writeFile(relPath, content) {
    const full = GLib.build_filenamev([tmpDir, relPath]);
    GLib.mkdir_with_parents(GLib.path_get_dirname(full), 0o755);
    GLib.file_set_contents(full, content);
    return full;
}

function readExt(relPath) {
    const [ok, bytes] = GLib.file_get_contents(GLib.build_filenamev([extDir, relPath]));
    assert(ok, `read ${relPath}`);
    return new TextDecoder().decode(bytes);
}

// Lightweight stubs so gjs can load app/desktopMenu.js as an ES module.
writeFile('stubs/dbusUtils.js', `
export const RemoteFileOperations = {
    isAvailable: false,
    UndoRemote() {},
    RedoRemote() {},
    UndoStatus() { return 0; },
};
`);
writeFile('stubs/prefs.js', `
export function showPreferences() {}
export const desktopSettings = {
    get_boolean() { return false; },
    set_boolean() {},
    get_string() { return 'NAME'; },
    set_string() {},
};
`);
writeFile('stubs/templatesScriptsManager.js', `
export const TemplatesScriptsManagerFlags = { HIDE_EXTENSIONS: 1 };
export class TemplatesScriptsManager {
    createMenu() { return null; }
}
`);
writeFile('stubs/desktopIconsUtil.js', `
import Gio from 'gi://Gio';
export function getTemplatesDir() { return Gio.File.new_for_path('/tmp'); }
export function getDesktopDir() { return Gio.File.new_for_path('/tmp'); }
export function launchTerminal() {}
`);
writeFile('stubs/enums.js', readExt('app/enums.js'));
writeFile('stubs/gtk.js', 'export default { PopoverMenu: {}, PopoverMenuFlags: { NESTED: 0 } };\n');
writeFile('stubs/gdk.js', `
export const launchContexts = [];
export default {
    CURRENT_TIME: 0,
    Display: {
        get_default() {
            return {
                get_app_launch_context() {
                    const ctx = {
                        timestamp: null,
                        set_timestamp(ts) { this.timestamp = ts; },
                    };
                    launchContexts.push(ctx);
                    return ctx;
                },
            };
        },
    },
};
`);
writeFile('stubs/giounix.js', `
export const state = {
    availableApps: new Set(['anduinos-appearance.desktop']),
    launched: [],
};
export default {
    DesktopAppInfo: {
        new(desktopId) {
            if (!state.availableApps.has(desktopId))
                return null;
            return {
                desktopId,
                launch(files, context) {
                    state.launched.push({desktopId, files, context});
                    return true;
                },
            };
        },
    },
};
`);

const menuHelperSrc = readExt('app/menuHelper.js')
    .replace("import * as Prefs from './preferences.js';", "import * as Prefs from './stubs/prefs.js';");
writeFile('menuHelper.js', menuHelperSrc);

const desktopMenuSrc = readExt('app/desktopMenu.js')
    .replace("import * as DBusUtils from './dbusUtils.js';", "import * as DBusUtils from './stubs/dbusUtils.js';")
    .replace("import GioUnix from 'gi://GioUnix';", "import GioUnix from './stubs/giounix.js';")
    .replace("import Gtk from 'gi://Gtk?version=4.0';", "import Gtk from './stubs/gtk.js';")
    .replace("import Gdk from 'gi://Gdk?version=4.0';", "import Gdk from './stubs/gdk.js';")
    .replace("import * as Prefs from './preferences.js';", "import * as Prefs from './stubs/prefs.js';")
    .replace("import * as TemplatesScriptsManager from './templatesScriptsManager.js';", "import * as TemplatesScriptsManager from './stubs/templatesScriptsManager.js';")
    .replace("import * as DesktopIconsUtil from './desktopIconsUtil.js';", "import * as DesktopIconsUtil from './stubs/desktopIconsUtil.js';")
    .replace("import * as Enums from './enums.js';", "import * as Enums from './stubs/enums.js';");
const desktopMenuPath = writeFile('desktopMenu.js', desktopMenuSrc);

const {DesktopMenu} = await import(`file://${desktopMenuPath}`);
const {state: gioUnixState} = await import(`file://${tmpDir}/stubs/giounix.js`);
const {launchContexts} = await import(`file://${tmpDir}/stubs/gdk.js`);

const actions = new Map();
const fakeMainApp = {
    add_action(action) { actions.set(action.get_name(), action); },
    set_accels_for_action() {},
};
const fakeDesktopManager = {
    updateClipboard: () => Promise.resolve(false),
};
const fakeDbusManager = {
    doNotify() {},
};

function readSections(menuModel) {
    const sections = [];
    const nSections = menuModel.get_n_items();
    for (let i = 0; i < nSections; i++) {
        const link = menuModel.get_item_link(i, Gio.MENU_LINK_SECTION);
        assert(link !== null, `section ${i} must exist`);
        const items = [];
        for (let j = 0; j < link.get_n_items(); j++) {
            const label = link.get_item_attribute_value(j, Gio.MENU_ATTRIBUTE_LABEL, null)?.unpack() ?? null;
            const action = link.get_item_attribute_value(j, Gio.MENU_ATTRIBUTE_ACTION, null)?.unpack() ?? null;
            items.push({label, action});
        }
        sections.push(items);
    }
    return sections;
}

const menu = new DesktopMenu(fakeDesktopManager, fakeMainApp, fakeDbusManager);

// Case 1: When anduinos-appearance.desktop exists, Appearance Settings is
// appended at the bottom of the last section below Display Settings.
const sectionsWithApp = readSections(menu._createDesktopBackgroundMenu());
const lastSectionWithApp = sectionsWithApp[sectionsWithApp.length - 1];
assert(lastSectionWithApp.length === 3, `expected 3 items in bottom section, got ${lastSectionWithApp.length}`);
assert(lastSectionWithApp[0].action === 'app.show-settings', 'first item must be Desktop Icons Settings');
assert(lastSectionWithApp[1].action === 'app.display-settings', 'second item must be Display Settings');
assert(lastSectionWithApp[2].label === 'Appearance Settings', `expected label Appearance Settings, got ${lastSectionWithApp[2].label}`);
assert(lastSectionWithApp[2].action === 'app.appearance-settings', 'third item must trigger app.appearance-settings');

// Case 2: Activating appearance-settings launches anduinos-appearance.desktop
// with a GdkAppLaunchContext timestamped to Gdk.CURRENT_TIME.
const appearanceAction = actions.get('appearance-settings');
assert(appearanceAction !== undefined, 'appearance-settings action must be registered');
appearanceAction.activate(null);
assert(gioUnixState.launched.length === 1, 'expected exactly 1 launch');
assert(gioUnixState.launched[0].desktopId === 'anduinos-appearance.desktop', 'must launch anduinos-appearance.desktop');
assert(launchContexts.length === 1 && launchContexts[0].timestamp === 0, 'launch context must set Gdk.CURRENT_TIME');

// Case 3: When anduinos-appearance.desktop is missing, menu hides the item
// and activating the action degrades safely without throwing or launching.
gioUnixState.availableApps.clear();
const sectionsWithoutApp = readSections(menu._createDesktopBackgroundMenu());
const lastSectionWithoutApp = sectionsWithoutApp[sectionsWithoutApp.length - 1];
assert(lastSectionWithoutApp.length === 2, `expected 2 items when absent, got ${lastSectionWithoutApp.length}`);
assert(lastSectionWithoutApp[1].action === 'app.display-settings', 'Display Settings must be last when absent');
appearanceAction.activate(null);
assert(gioUnixState.launched.length === 1, 'activating missing desktop entry must not launch');

// Case 4: Real GioUnix.DesktopAppInfo.new() resolves a NoDisplay=true
// anduinos-appearance.desktop from XDG_DATA_DIRS.
const realAppInfo = GioUnix.DesktopAppInfo.new('anduinos-appearance.desktop');
assert(realAppInfo !== null, 'real GioUnix.DesktopAppInfo must resolve NoDisplay=true anduinos-appearance.desktop');
assert(realAppInfo.get_nodisplay() === true, 'shipped anduinos-appearance.desktop is expected to have NoDisplay=true');

print('4 GTK4 DING desktop menu behavioral cases passed');
