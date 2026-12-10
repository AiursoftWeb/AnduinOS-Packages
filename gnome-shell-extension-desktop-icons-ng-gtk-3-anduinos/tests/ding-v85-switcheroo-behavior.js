const {GLib} = imports.gi;

// Behavioral harness for patched DING v85 (GTK 3) app/dbusUtils.js SwitcherooControl
// dual-GPU gating without requiring a GTK 3 typelib or running system bus.
function assert(cond, msg) {
    if (!cond) {
        throw new Error(`Assertion failed: ${msg}`);
    }
}

const extDir = ARGV[0];
const [ok, bytes] = GLib.file_get_contents(GLib.build_filenamev([extDir, 'app/dbusUtils.js']));
assert(ok, 'read app/dbusUtils.js');
const src = new TextDecoder().decode(bytes);

// Verify source wiring invariants before evaluating hasDiscreteGpuData.
assert(!src.includes('discreteGpuAvailable = SwitcherooControl.isAvailable;'),
    'v85 dbusUtils.js must not mirror SwitcherooControl.isAvailable directly');
assert(src.includes("SwitcherooControl.connectToProxy('g-properties-changed'"),
    'v85 dbusUtils.js must subscribe to g-properties-changed');
assert(src.includes('hasDiscreteGpuData(SwitcherooControl.proxyNoCheck)'),
    'v85 dbusUtils.js must check hasDiscreteGpuData(SwitcherooControl.proxyNoCheck)');

// Extract and evaluate the exact patched hasDiscreteGpuData implementation.
const match = src.match(/function hasDiscreteGpuData\(proxy\)\s*\{[\s\S]*?\n\}/);
assert(match !== null, 'v85 dbusUtils.js must define hasDiscreteGpuData(proxy)');
const hasDiscreteGpuData = new Function(`${match[0]}; return hasDiscreteGpuData;`)();

const boolV = value => GLib.Variant.new_boolean(value);
const strvV = values => GLib.Variant.new_strv(values);

assert(hasDiscreteGpuData(null) === false, 'null proxy must be false');
assert(hasDiscreteGpuData({
    HasDualGpu: false,
    NumGPUs: 1,
    GPUs: [{
        Default: boolV(true),
        Discrete: boolV(true),
        Environment: strvV(['__GLX_VENDOR_LIBRARY_NAME', 'nvidia', '__NV_PRIME_RENDER_OFFLOAD', '1']),
    }],
}) === false, 'single-GPU NVIDIA desktop must return false');

assert(hasDiscreteGpuData({
    HasDualGpu: true,
    NumGPUs: 1,
    GPUs: [{Default: boolV(true), Environment: strvV(['DRI_PRIME', '1'])}],
}) === false, 'all-default GPUs must return false');

assert(hasDiscreteGpuData({
    HasDualGpu: true,
    NumGPUs: 2,
    GPUs: [
        {Default: boolV(true)},
        {Default: boolV(false), Environment: strvV([])},
    ],
}) === false, 'empty Environment on non-default GPU must return false');

assert(hasDiscreteGpuData({
    HasDualGpu: true,
    NumGPUs: 2,
    GPUs: [
        {Default: boolV(true), Environment: strvV([])},
        {Default: boolV(false), Environment: strvV(['__NV_PRIME_RENDER_OFFLOAD', '1', '__GLX_VENDOR_LIBRARY_NAME', 'nvidia'])},
    ],
}) === true, 'dual-GPU Optimus laptop must return true');

assert(hasDiscreteGpuData({
    HasDualGpu: true,
    NumGPUs: 2,
    GPUs: [
        {Default: boolV(true), Environment: strvV([])},
        {Default: boolV(false), Environment: strvV(['DRI_PRIME', '1'])},
    ],
}) === true, 'dual-GPU AMD laptop must return true');

print('6 v85 DING switcheroo-control behavioral cases passed');
