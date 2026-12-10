import GLib from 'gi://GLib';

// Behavioral harness for patched DING GTK 4 app/dbusUtils.js SwitcherooControl
// dual-GPU gating without requiring a running system bus or GTK display.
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

writeFile('stubs/gdk.js', 'export default {};\n');
writeFile('stubs/gdkwayland.js', 'export default {};\n');
writeFile('stubs/desktopIconsUtil.js', 'export function waitDelayMs() { return Promise.resolve(); }\n');
writeFile('stubs/dbusInterfaces.js', readExt('app/dbusInterfaces.js'));
writeFile('stubs/enums.js', readExt('app/enums.js'));

const dbusSrc = readExt('app/dbusUtils.js')
    .replace("import Gdk from 'gi://Gdk?version=4.0';", "import Gdk from './stubs/gdk.js';")
    .replace("import GdkWayland from 'gi://GdkWayland';", "import GdkWayland from './stubs/gdkwayland.js';")
    .replace("import * as DBusInterfaces from './dbusInterfaces.js';", "import * as DBusInterfaces from './stubs/dbusInterfaces.js';")
    .replace("import * as DesktopIconsUtil from './desktopIconsUtil.js';", "import * as DesktopIconsUtil from './stubs/desktopIconsUtil.js';")
    .replace("import * as Enums from './enums.js';", "import * as Enums from './stubs/enums.js';");
const dbusPath = writeFile('dbusUtils.js', dbusSrc);

const DBusUtils = await import(`file://${dbusPath}`);
assert(typeof DBusUtils.hasDiscreteGpuData === 'function', 'hasDiscreteGpuData must be exported');

const boolV = value => GLib.Variant.new_boolean(value);
const strvV = values => GLib.Variant.new_strv(values);

// Case 1: null / missing proxy
assert(DBusUtils.hasDiscreteGpuData(null) === false, 'null proxy must be false');
assert(DBusUtils.hasDiscreteGpuData(undefined) === false, 'undefined proxy must be false');

// Case 2: Single-GPU RTX 4090 / RTX 3050 desktop (HasDualGpu=false, sole GPU is Default=true)
assert(DBusUtils.hasDiscreteGpuData({
    HasDualGpu: false,
    NumGPUs: 1,
    GPUs: [{
        Name: GLib.Variant.new_string('NVIDIA GeForce RTX 4090'),
        Default: boolV(true),
        Discrete: boolV(true),
        Environment: strvV(['__GLX_VENDOR_LIBRARY_NAME', 'nvidia', '__NV_PRIME_RENDER_OFFLOAD', '1']),
    }],
}) === false, 'single-GPU NVIDIA desktop must not advertise discrete offload');

// Case 3: HasDualGpu=true but no non-default GPU
assert(DBusUtils.hasDiscreteGpuData({
    HasDualGpu: true,
    NumGPUs: 1,
    GPUs: [{
        Default: boolV(true),
        Environment: strvV(['DRI_PRIME', '1']),
    }],
}) === false, 'all-default GPUs list must return false');

// Case 4: HasDualGpu=true but non-default GPU lacks usable Environment pairs
assert(DBusUtils.hasDiscreteGpuData({
    HasDualGpu: true,
    NumGPUs: 2,
    GPUs: [
        {Default: boolV(true), Environment: strvV([])},
        {Default: boolV(false), Environment: strvV([])},
    ],
}) === false, 'non-default GPU with empty Environment must return false');

assert(DBusUtils.hasDiscreteGpuData({
    HasDualGpu: true,
    NumGPUs: 2,
    GPUs: [
        {Default: boolV(true)},
        {Default: boolV(false)},
    ],
}) === false, 'non-default GPU without Environment key must return false');

// Case 5: Real dual-GPU Optimus laptop (iGPU Default=true + NVIDIA dGPU Default=false)
assert(DBusUtils.hasDiscreteGpuData({
    HasDualGpu: true,
    NumGPUs: 2,
    GPUs: [
        {Default: boolV(true), Environment: strvV(['DRI_PRIME', 'pci-0000_00_02_0'])},
        {
            Default: boolV(false),
            Discrete: boolV(true),
            Environment: strvV(['__GLX_VENDOR_LIBRARY_NAME', 'nvidia', '__NV_PRIME_RENDER_OFFLOAD', '1']),
        },
    ],
}) === true, 'dual-GPU Optimus laptop must expose discrete offload');

// Case 6: Real dual-GPU AMD hybrid laptop (iGPU + dGPU DRI_PRIME)
assert(DBusUtils.hasDiscreteGpuData({
    HasDualGpu: true,
    NumGPUs: 2,
    GPUs: [
        {Default: boolV(true), Environment: strvV([])},
        {Default: boolV(false), Environment: strvV(['DRI_PRIME', '1'])},
    ],
}) === true, 'dual-GPU AMD hybrid laptop must expose discrete offload');

print('6 GTK4 DING switcheroo-control behavioral cases passed');
