# Package Development Guide

This guide covers the conventions for maintaining AnduinOS packages.
Package-specific implementation details belong beside the package source;
the [README](README.md) contains the repository overview.

## Package layout and ownership

Keep each package's source, resources, tests, and build helpers in its own
directory alongside its `.aosproj`.

- `src/`: application code and executable entry points.
- `data/`: desktop entries, icons, service units, and other integration files.
- `tests/`: tests owned by the package.
- `po/`: translation sources.
- `screenshots/`: images referenced by AppStream declarations.
- `bin/`, `obj/`, and `target/`: ignored build output.

Use `assets/` or `resources/` when they describe the package's structure
better. Do not move existing files solely to standardize directory names.
Do not put package-specific assertions in shared helpers or make one package's
tests scan unrelated packages.

## Choosing a packaging approach

Choose based on file ownership and upgrade behavior, not just whether a
change is branding.

- Use a standalone package for new applications, resources, or configuration
  that can coexist with upstream packages.
- Derive from an upstream package when its contents must be inherited and
  modified. Review inherited dependencies and maintainer scripts.
- When replacing an upstream package, explicitly review package identity,
  `Provides`, `Conflicts`, and `Replaces`, as applicable. Do not assume that
  `Replaces` alone makes two packages safe to co-install.
- Check exact-version dependencies between upstream packages before changing
  a replacement package's version or identity.
- Never add a hard dependency on a mutually exclusive replacement package
  (especially `anduinos-grub`) from general desktop, UI, or system packages;
  see [Dual-bootloader compatibility](#dual-bootloader-compatibility-anduinos-grub-and-ubuntu-upstream-grub)
  below.

Use maintained projects as references rather than copying incomplete XML
templates: [base-files](base-files/base-files.aosproj) derives system identity
files, while [plymouth-anduinos](plymouth-anduinos/plymouth-anduinos.aosproj)
derives and relocates an upstream theme.

## Engineering controllability and scope discipline

Code generation is inexpensive; long-term OS maintenance, security response,
and cross-release upgrade guarantees are not. Keep this repository compact,
auditable, and bounded in maintenance surface:

- **Minimal delta (Occam's razor):** Prefer standard Ubuntu LTS, upstream
  GNOME, and Flatpak capabilities over custom forks or parallel first-party
  applications. Add a new package or fork only when upstream cannot deliver
  the required behavior cleanly.
- **Separate Core OS from Optional add-ons:** Treat boot, signing, installer,
  snapshot/recovery, driver management, offline updates, and the core desktop
  session as **Core OS** commitments. Keep optional value-add apps (such as
  `anduinos-yubikey-manager`, `anduinos-whisper-*`, `anduinos-why-ai`,
  `anduinos-bash-guess-command`, `anduinos-rime`, `anduinos-ufwall-gtk`, and
  `anduinos-exe-runner`) decoupled so they never introduce reverse dependencies
  into the core boot/update path or block OS security releases.
- **Pin every external dependency and register it:** Every external git repo,
  tarball, binary, or `<UpstreamPackage>` source must be pinned (full commit
  SHA, stable release tag, or signed APT upstream) and listed in the
  [Monthly Update Manual](README.md#monthly-update-manual) — or explicitly
  documented there as on-demand/offline-only (for example, `carapace-bin`
  corpus generation and pinned AI model weights).
- **No fragile assumptions about third-party app internals:** Glue packages
  that integrate external desktop or Flatpak applications (for example,
  `anduinos-exe-runner` integrating Bottles) must probe capabilities at runtime
  and degrade gracefully rather than hardcoding private internal paths or
  undocumented APIs as OS contracts.
- **Actively prune each release cycle:** On every Ubuntu/GNOME cycle, review
  GNOME Shell extensions, temporary compatibility fallbacks (including
  legacy-only pairs such as DING GTK 3 / GTK 4 in
  [README.md §D.3](README.md#d3-special-cased-extensions-desktop-icons-ng-dingrastersoftcom),
  where GTK 3 is frozen to `noble`/`resolute`/`stonking` and retired for Ubuntu 27.04+),
  and one-shot migration helpers. Retire extensions once upstream
  GNOME absorbs the capability and retire migration helpers once their source
  release is out of support.
- **Protect safety-critical packages with tests:** Pure static resource
  packages do not need synthetic tests, but low-level boot, signing, and
  recovery packages (`anduinos-grub`, `anduinos-shim-signed`,
  `anduinos-recovery-env`, etc.) should carry meaningful contract or smoke
  tests rather than remaining untested.

## Versions and target selection

### Lazy package version bumps

Package versions describe shared package code, not the installed OS release.
AnduinOS 2.0 (Resolute) and 2.1 (Stonking) use the same package sources; they do
not need separate long-lived source branches or matching package version sets.

Keep an unchanged package's version. Do not mass-bump packages when releasing
an ISO, advancing the OS version, or adding a supported Ubuntu suite. This
avoids making users download and reinstall unchanged packages through APT.
Repository-only documentation and tests that do not change shipped output do
not require a package version bump.

Bump affected packages when changing installed code, resources, translations,
dependencies, maintainer scripts, or build inputs that require a new package
for existing users. Shared build changes can affect packages outside their
own directories. When an old package needs a change, normally advance it to
our current shared package-code series, rather than the host OS version.

The third component of a package version is independent of OS releases. It
may advance before an OS release with the same number exists; there is no
requirement to keep every package at `2.1.0-X` until AnduinOS 2.1.0 ships.
Either advancing the Debian revision (`2.1.0-1` to `2.1.0-2`) or the package
patch component (`2.1.0-1` to `2.1.1-1`) is allowed. Neither promises a matching
OS release. Preserve already published `2.1.1` and `2.1.2` package versions;
do not downgrade or renumber them for cosmetic consistency.

- An old `2.0.0-1+$(SuiteShortName)` may become
  `2.1.0-1+$(SuiteShortName)` when its contents change.
- A changed `2.1.2-1+$(SuiteShortName)` may become
  `2.1.2-2+$(SuiteShortName)` or `2.1.3-1+$(SuiteShortName)`.
- An untouched 2.0.0 package remains 2.0.0, including in a newer OS release.

This policy was clarified on 2026-11-02 after package patch versions advanced
ahead of the unreleased OS. Avoid disruptive renumbering; the essential
constraints are meaningful changes, increasing APT versions and immutable
published artifacts, rather than visual alignment with an OS release.

Preserve epochs, suite suffixes and upstream-derived version expressions.
Tools with independent upstream versions, notably `apkg`, retain their own
versioning scheme.
Check the complete concrete version with `dpkg --compare-versions` against
the published version for each existing target; even a suffix change can
alter ordering. Verify APT's candidate and normal upgrade path. Direct
`dpkg -i` installation alone does not prove that APT considers it an upgrade.

Never publish different contents under an existing package name, version and
architecture. A successful build is not evidence of publication:
`--skip-existing` preserves already published versions. A necessary rebuild
for an existing target must get a higher version when its shipped contents
change.

### Suites and system identity

Before adding a suite, confirm that the package still serves that release.
One-shot migration and transitional compatibility packages should target only
releases with that legacy upgrade path, not every new suite. For example,
`anduinos-dracut-migration` is Resolute-only; Stonking already starts with
Dracut. Similarly, `alsa-ucm-conf-anduinos` and `firmware-sof-anduinos` are
frozen to legacy suites (`noble-addon`, `resolute-addon`, `stonking-addon`) and
**retired for Ubuntu 27.04 and all later suites**: do not add 27.04+ to their
`TargetSuites`. In `anduinos-desktop-core`, the legacy `-anduinos` audio
entries are already scoped exclusively to `noble`/`resolute`/`stonking`, and
its contract test requires any new suite beyond `stonking-addon` to declare
Ubuntu's official `alsa-ucm-conf` and `firmware-sof-signed` (`Depends` and
`Recommends`) directly (when onboarding 27.04, also update
`anduinos-driver-center`'s audio package checks in
`src/anduinos_driver_center/core.py` and `scripts/driver-helper` to accept and
install the upstream package names). Likewise,
`gnome-shell-extension-desktop-icons-ng-gtk-3-anduinos` (and the three empty
`oldlibs` `gnome-shell-extension-accent-{gtk,icons,user}-theme` transitional
packages) are frozen to legacy suites (`noble-addon`, `resolute-addon`,
`stonking-addon`) and **retired for Ubuntu 27.04 and all later suites**: do not
add 27.04+ to their `TargetSuites`, and add a single-clause GTK 4-only
`<Recommend Include="gnome-shell-extension-desktop-icons-ng-anduinos" Condition="'$(Suite)' == '<new>-addon'" />`
entry in `anduinos-gnome-extensions` (enforced by its contract test). Retire
such helpers and overrides when their supported legacy suites end.

Keep `TargetSuites`, `TargetArchitectures`, conditional inputs, and upstream
suite mappings consistent. Declare only targets the package supports.
Rebuilding unchanged code for a newly supported suite does not by itself
require advancing its shared code version or reissuing existing-suite packages.
For example, an unchanged `2.0.0-1+resolute` package can gain a
`2.0.0-1+stonking` build. Build and validate each target using its appropriate
inputs; shared source does not imply interchangeable binaries.

When output differs between suites, use distinct versions. In particular,
different `arch=all` payloads must not share the same package name and version
across suites. Use `$(SuiteShortName)` with `SuiteShortNameMap`, or `$(Suite)`,
to distinguish suite-specific output. Preserve existing suffixes; a condition
alone does not require a new suffix when the resulting packages are identical.

A Resolute system may legitimately contain `2.0.0`, `2.0.5` and
`2.1.0-1+resolute` package versions at the same time. The package version prefix
does not move that system to Stonking. APT sources select the suite; normal
package updates must not silently change them.

The OS version comes from suite-specific `base-files` identity files:
`os-release`, `lsb-release`, `issue`, and `issue.net`. Resolute reports 2.0.x;
Stonking reports 2.1.x. Users should check Settings (About) or fastfetch for
their OS version, rather than infer it from an individual package. Update OS
identity when releasing that OS, independently of shared package versions.
Application About/version strings describe the application; update them with
that application's release, not merely to match the host OS. Keep affected
first-party Cargo versions and their local entries in `Cargo.lock` consistent;
do not rewrite third-party dependency versions or historical test fixtures.

### Preparing a new AnduinOS release

Review changes since the **last published release**, including package
history, dependencies, maintainer scripts, pinned upstream inputs and shared
build helpers. Identify packages that need delivery under the policy above;
do not automatically bump every changed directory or re-bump changes that
already have an appropriate newer package version. Exclude removed packages.
Record deliberately required rebuilds, rather than turning exceptions into
routine mass version updates. Unchanged packages remain valid in the new OS.

Before publishing, review the complete diff and run `git diff --check`, lint
all `.aosproj` files, `python3 lib/verify-ci-package-needs.py`,
`python3 lib/verify-localizations.py`, and the recursive release test command
below. Verify native build prerequisites on the test host; for example,
`ufwall-gtk` needs `libpcap-dev` for its linked Cargo tests. A missing
prerequisite is not a passing test, and an unexplained test failure must be
resolved before release. Qualify selected package builds and the upgrade path
on the development repository first. `master` publishes development packages;
only merge its history into `prod` after that qualification and explicit
release approval. Do not copy commits or rebuild different content under an
already published version.

## Local validation and CI

Run the package's documented source tests and lint its project before a
build. To lint and build a selected package:

```bash
cd path/to/package
apkg lint
apkg test --profile anduinos-package-release-test
apkg build --all
```

From the repository root, validate CI package coverage and dependency ordering:

```bash
python3 lib/verify-ci-package-needs.py
apkg test --path . --recursive --profile anduinos-package-release-test --report test-results.xml
```

The current [.gitlab-ci.yml](.gitlab-ci.yml) defines:

- `lint-all`: runs `apkg lint` for every package.
- `verify-ci-package-needs`: checks package job coverage, internal
  `Dependency`/`Recommend`/`Suggest` edges, dependency cycles, and mandatory gates.
- `test-all`: waits for lint, then runs only `anduinos-package-release-test`
  across all packages and publishes a JUnit entry-level report.
- Package jobs: merge requests and non-release branches run
  `apkg build --all`; `master` deploys to the development repository and
  `prod` deploys to the production repository.

Every package job must explicitly need `lint-all`, `verify-ci-package-needs`,
and `test-all`, in addition to its internal dependencies. This applies to
merge requests, `master`, `prod`, and other branch builds. Publishing
uses `apkg deploy --all --skip-existing`: when preflight confirms that all
requested targets already exist, the build is skipped.
`--skip-duplicate` is not equivalent; it still builds before skipping
duplicate uploads.

Tests run before package construction even when publishing will skip an
existing version. Do not put tests in `PrebuildCommand` or call them from
`build.sh`. Build hooks remain for constructing production binaries and assets.

### Test entry points and profiles

Keep standalone test code, fixtures, and entry scripts in the package's
`tests/` directory. Rust unit tests may stay beside the code they exercise.
Use a direct command for a simple suite; add a package-owned entry script only
when setup or profile selection requires it. Do not add a wrapper per test.
Keep GUI and model-dependent Python suites in `tests/gui/` and `tests/native/`,
outside ordinary source discovery. Select those directories explicitly rather
than maintaining lists of individual test method names.

```xml
<TestCommand Name="source" Profile="anduinos-package-release-test"
             Run="bash tests/check-source.sh" TimeoutSeconds="600" />
```

Commands run in the package directory, with `APKG_TEST_PROFILE` set. Profile
selection is explicit and exact; it is not a build matrix or a request to
compile every package first. Tests may compile their own minimal artifacts,
but must not build, unpack, or install the package's deb. Entry names are
unique within their profile. Use `apkg test --profile PROFILE --list` to inspect
commands without running them.

The release profile contains deterministic source/native tests. `gui`,
`voice-native`, `voice-cpu`, `desktop-voice`, `performance`,
and `root-loopback` isolate prerequisites that
are not part of ordinary CI. Run only profiles suitable for the machine;
root/loopback and boot qualification require disposable environments.
Package-specific environment variables and manual qualification instructions
belong in that package's documentation.

Missing prerequisites must fail an entry, not silently skip its tests.
Separate timing benchmarks from shared-runner correctness gates. Synchronize
asynchronous tests on observable readiness with bounded deadlines instead of
assuming a fixed sleep is long enough. Tests of maintainer scripts must isolate
both filesystem paths and external commands; a temporary boot directory does
not make calls to the host's service manager safe.
Apkg evaluates command exit status, timeout, and cancellation; it does not
parse unittest, Cargo, or other frameworks' internal results. The JUnit
report records one case per entry. `NotConfigured` means no matching profile,
not a pass, and resource-only packages need not invent tests.

CI pins the new Apkg CLI version. During joint Apkg/package development, use
the locally built CLI; publish that version only after both repositories are
verified. Do not push a CI migration that requires an unavailable CLI version.

## Test quality: behavior, not implementation snapshots

A test must protect an observable outcome, a supported contract, or a safety
boundary. Before adding it, answer: **What realistic defect would make this
test fail, and why would that defect matter to a user?** If the only answer is
"the implementation changed," do not add the test.

| Do not test | Test instead, when useful |
|---|---|
| A directory currently contains exactly five files | Processing inputs produces the correct results and handles missing or invalid inputs |
| A version, default size, application ID, or command array equals a copied literal | Version comparison, size validation, routing, or command execution behaves correctly |
| Source text contains a function name, API call, UI label, or specific coding pattern | Calling the real code produces the expected effect, including failure paths |
| A `.deb` contains the files, permissions, dependencies, or metadata declared in `.aosproj` | Nothing in this repository: generic packaging behavior belongs to Apkg's own tests |
| A resource list or dependency list equals another copy of itself | A genuine consistency requirement or resource validity, without duplicating the inventory |
| A mock returns the value configured by the test | Real application code handles the dependency's success, failure, timeout, or cancellation correctly |

Use these rules when writing or reviewing tests:

- Exercise production code. Mock external boundaries such as hardware, network,
  privileged commands, or clocks; do not mock the behavior being verified or
  reimplement it inside the test.
- Derive expected results from requirements and controlled inputs, not from
  the same calculation or constant that the implementation uses. Exact values
  are appropriate for specified protocol responses and calculated outputs;
  they are not appropriate merely because they occur in today's source.
- Prefer useful failure cases: rejected hostile input causes no mutation;
  failed writes preserve the previous configuration; cancellation prevents
  late results; retries are idempotent; unrelated user data stays untouched.
- Checking that a file exists **after an operation creates it** can be a valid
  behavior assertion. Checking that a checked-in file still exists, or counting
  the current files, is not a substitute for testing behavior. Likewise, valid
  resource syntax and translation placeholders are contracts, not inventories.
- Keep tests independent of harmless refactoring, formatting, version bumps,
  and additions to resource lists. Do not freeze private helper names, source
  line order, UI dimensions, or implementation-specific data structures.
- Do not build, unpack, or install a `.deb` for package tests. Compilation of
  a test program or minimal native component is allowed. Do not recreate Apkg's
  file expansion, condition evaluation, or packaging logic in source tests.
- Isolate destructive and privileged operations from the host. Document any
  hardware, GUI, or VM prerequisites; an unavailable prerequisite or skipped
  test is not evidence that the behavior passed.

Delete tests whose only purpose is to repeat the implementation. A replacement
is not required, and fewer meaningful tests are preferable to more redundant
ones. Pure resource packages do not need invented tests to satisfy a count.
When removing a test, remove its unused helpers and execution references too.
Never update an expected value mechanically just to make a failure green:
first decide whether the requirement was broken or the assertion had no value.

## Desktop and Control Panel integration

Choose visibility according to the intended entry point:

- Control Panel-only tools may deliberately use `NoDisplay=true`.
- Standalone applications should provide a visible desktop entry.
- The Control Panel itself remains a user-facing launcher.

Do not apply a blanket rule that every settings tool must appear in the
applications menu. Check that Control Panel commands and desktop `Exec`
targets match the application's installed entry points. Being a page in the
AnduinOS Control Panel does not make an application a GNOME Control Center
plugin.

Validate desktop entry syntax when modifying a launcher:

```bash
desktop-file-validate path/to/application.desktop
```

Keep desktop IDs, icons, and AppStream declarations consistent. Menu
visibility and AppStream metadata serve different purposes; one does not
prove the other is correct.

## AnduinOS Glass Card UI baseline (v1.3)

Native GTK4 / Libadwaita flagship applications in the AnduinOS desktop family
share the **Glass Card v1.3** ("Thin-Skin, Standard-First") baseline so flagship
tools feel cohesive out of the box while keeping maintenance debt near zero
across future GNOME / Libadwaita upgrades.

### Scope freeze & five iron guardrails

1. **Scope freeze (14 flagship apps only)**: Glass Card is restricted to the 14
   shipped flagship desktop apps (`anduinos-torrent-client`,
   `anduinos-installer-beta`, `anduinos-oobe`, `anduinos-appearance`,
   `anduinos-control-panel`, `anduinos-btrfs-snapshots-manager`,
   `anduinos-driver-center`, `anduinos-rescue-center`, `anduinos-ufwall-gtk`,
   `anduinos-swapcontrol-gtk`, `anduinos-yubikey-manager`, `anduinos-about`,
   `anduinos-offline-updater`, `anduinos-kiosk`) plus the optional developer
   workbench `anduinos-glass-card-demo`. All other utilities and dialogs MUST
   stay **100% vanilla Libadwaita**.
2. **Official public Libadwaita CSS variables only — ZERO private internal selectors**:
   - **Chrome & sidebar**: Set `--headerbar-bg-color`,
     `--headerbar-backdrop-color`, `--headerbar-shade-color`,
     `--headerbar-border-color`, `--view-bg-color`, `--card-shade-color` to
     `transparent`, and set `--sidebar-bg-color`, `--sidebar-backdrop-color`,
     `--sidebar-shade-color`, `--sidebar-border-color` on the window only. Keep
     the inner sidebar container `background-color: transparent;` with **no**
     `border-right`. Libadwaita's `.sidebar-pane` natively renders the 1 px seam
     from `--sidebar-border-color`.
   - **Popovers**: Style popovers exclusively via the official public variable
     `--popover-bg-color` (Libadwaita automatically applies it to both popover
     body and arrow). Keep popovers opaque on Wayland (`xdg_popup` cannot blur
     parent pixels).
   - **Banned internal selectors**: Never target private/internal widget
     sub-nodes such as `overlay-split-view > border`, `popover > contents`,
     `popover > arrow`, `scale trough`, `scale highlight`, or `scale slider`.
     Never use `color-mix(in oklch, ..., transparent)` (GTK 4.22 hue-rotation
     bug) and never stack `opacity` onto `:disabled` widgets (Libadwaita already
     applies `filter: opacity(0.5)`).
3. **Standard GTK4 / Libadwaita widgets only**:
   - Sidebar navigation MUST use standard `Gtk.ListBox` with the
     `.navigation-sidebar` style class (`list.xxx > row:selected`; remember
     GTK4's CSS node for `GtkListBox` is `list`, not `listbox`). Do not hand-roll
     `Gtk.Button` navigation lists with manual `.is-active` state machines.
   - Every `Adw.OverlaySplitView` sidebar header must host a `Gtk.WindowHandle`
     + `Gtk.WindowControls(side=START)` bound to `notify::empty` so left-aligned
     window buttons never disappear or leave dead spacing.
   - Regular apps should consume Libadwaita's native `var(--accent-bg-color)`
     and `var(--accent-color)` directly instead of hardcoding `--accent-bg-color`
     or duplicating an 18-line 9-color CSS + `Gio.Settings` listener (only
     accent pickers/showcases like `anduinos-appearance` / `anduinos-glass-card-demo`
     or intentionally brand-locked surfaces such as Obsidian Pro / Torrent state
     tints should override `--accent-bg-color`).
4. **Thin-skin budget & Zero-CSS graceful degradation (mandatory test gate)**:
   - Keep the Glass Card skin layer thin (~60 lines of tokens + card/row styling)
     and purely additive. Every rule must pass `Gtk.CssProvider` `parsing-error`
     with 0 errors.
   - **Zero-CSS readiness**: Every Glass Card app MUST remain 100% readable,
     properly padded, and fully operable when all application CSS
     (`GTK_STYLE_PROVIDER_PRIORITY_APPLICATION`..`USER`, priority `600–800`) is
     stripped away and only stock Libadwaita remains:
     - Put **structural margins** (sidebar outer margins, header/footer spacing,
       bottom action-bar margins) on native GTK widget properties
       (`margin_start`, `margin_end`, `margin_top`, `margin_bottom`) — never
       exclusively in CSS `padding`.
     - Paint **functional data** (such as accent color swatches or mini desktop
       previews) natively via Cairo (`Gtk.DrawingArea`) or `Gdk.Paintable` —
       never rely solely on CSS `background-color` for functional visibility.
5. **No fleet-wide copy-paste churn**: Existing shipped apps remain frozen
   unless modified for a real feature or bugfix. Before any future fleet-wide
   baseline change (e.g., v2.0), extract a single read-only shared stylesheet
   rather than hand-editing copies across the packages in this repository.

### Shared surface tokens

| Token | Dark | Light |
|---|---|---|
| Card surface (`surface`) | `rgb(255 255 255 / 5%)` | `rgb(255 255 255 / 78%)` |
| Card hover (`surface-hover`) | `rgb(255 255 255 / 9%)` | `rgb(255 255 255 / 94%)` |
| Card border (`surface-border`) | `rgb(255 255 255 / 9%)` | `rgb(15 23 42 / 8%)` |
| Card glint / elevation (`glint`) | Tiered top glint: **Focus `11%`** · **Airy `18%`** · **Obsidian `25%`** (`inset 0 1px 0 rgb(255 255 255 / X%)`) | Tiered elevation + `92%` top glint: **Airy `4%`** · **Focus `9%`** · **Obsidian `14%`** (`0 1px 3px rgb(15 23 42 / X%), inset 0 1px 0 rgb(255 255 255 / 92%)`) |
| Popover surface (`--popover-bg-color`) | `oklch(22% 0.024 255)` | `oklch(99% 0.005 255)` |
| Active nav pill bg (`active-bg`) | `color-mix(in srgb, var(--accent-bg-color) 22%, rgb(255 255 255 / 4%))` | `color-mix(in srgb, var(--accent-bg-color) 13%, rgb(255 255 255 / 78%))` |
| Active nav pill border (`active-border`) | `color-mix(in srgb, var(--accent-color) 32%, transparent)` | `color-mix(in srgb, var(--accent-bg-color) 28%, transparent)` |
| Secondary surface button | bg `rgb(255 255 255 / 8%)`, border `rgb(255 255 255 / 16%)` | bg `rgb(255 255 255 / 86%)`, border `rgb(15 23 42 / 12%)` |
| Corner radii | Main cards `14px` · nav rows `12px` · icon trays `9–10px` · pill buttons `999px` | Same |

### Three-tier sidebar opacity & card glint / elevation

Pick exactly one tier per flagship app (Dark sidebar progresses linearly
`24% → 44% → 64%`; Light Airy and Focus recess consistently `4% → 8%` below
white `78%` glass cards so inputs and cards pop cleanly; Dark card top glint
steps linearly `+7%` from restrained **Focus `11%`** → crystalline **Airy `18%`**
→ flagship **Obsidian `25%`**, and Light card elevation steps linearly `+5%`
across **`4% → 9% → 14%`**):

| Tier | Shipped flagship apps | Dark `--sidebar-*` & `--glass-glint` | Light `--sidebar-*` & `--glass-glint` |
|---|---|---|---|
| **Airy** | Content, welcome, visual personalization (`anduinos-torrent-client`, `anduinos-installer-beta`, `anduinos-oobe` Standard, `anduinos-appearance`, `anduinos-about` Standard) | `bg: rgb(0 0 0 / 24%)`<br>`backdrop: rgb(0 0 0 / 20%)`<br>`shade: rgb(0 0 0 / 18%)`<br>`border: rgb(255 255 255 / 7%)`<br>`glint: inset 0 1px 0 rgb(255 255 255 / 18%)` | `bg: rgb(15 23 42 / 4%)`<br>`backdrop: rgb(15 23 42 / 3%)`<br>`shade: rgb(15 23 42 / 6%)`<br>`border: rgb(15 23 42 / 8%)`<br>`glint: 0 1px 3px rgb(15 23 42 / 4%), inset 0 1px 0 rgb(255 255 255 / 92%)` |
| **Focus** | Serious system configuration, storage, hardware, firewall, memory & security tools (`anduinos-control-panel`, `anduinos-btrfs-snapshots-manager`, `anduinos-driver-center`, `anduinos-rescue-center`, `anduinos-ufwall-gtk`, `anduinos-swapcontrol-gtk`, `anduinos-yubikey-manager`) | `bg: rgb(0 0 0 / 44%)`<br>`backdrop: rgb(0 0 0 / 38%)`<br>`shade: rgb(0 0 0 / 26%)`<br>`border: rgb(255 255 255 / 8%)`<br>`glint: inset 0 1px 0 rgb(255 255 255 / 11%)` | `bg: rgb(15 23 42 / 8%)`<br>`backdrop: rgb(15 23 42 / 6%)`<br>`shade: rgb(15 23 42 / 9%)`<br>`border: rgb(15 23 42 / 10%)`<br>`glint: 0 1px 3px rgb(15 23 42 / 9%), inset 0 1px 0 rgb(255 255 255 / 92%)` |
| **Obsidian** | Rare black-gold Pro surfaces (`anduinos-oobe` Pro, `anduinos-about` Pro, `anduinos-offline-updater`, `anduinos-kiosk`) | `bg: rgb(0 0 0 / 64%)`<br>`backdrop: rgb(0 0 0 / 56%)`<br>`shade: rgb(0 0 0 / 34%)`<br>`border: rgba(212, 178, 106, 0.16)`<br>`glint: inset 0 1px 0 rgb(255 255 255 / 25%)` | `bg: rgb(255 255 255 / 74%)`<br>`backdrop: rgb(255 255 255 / 66%)`<br>`shade: rgb(0 0 0 / 6%)`<br>`border: rgba(154, 117, 42, 0.16)`<br>`glint: 0 1px 3px rgb(15 23 42 / 14%), inset 0 1px 0 rgb(255 255 255 / 92%)` |

Single-page windows without a sidebar (`anduinos-about`,
`anduinos-offline-updater`) use the shared surface tokens, transparent chrome,
and their matching tier's `glint` (Airy for Standard edition, Obsidian for Pro
edition).

## Boot stack policy

### Initramfs (Dracut only)

AnduinOS uses Dracut exclusively and no longer supports `initramfs-tools`.
Package dependencies, initramfs generation, and early-boot hooks must target
Dracut. Do not introduce dependencies on the legacy stack or add hooks for it.
Existing migration and compatibility code supports the transition to Dracut,
not ongoing support for two generators.

See the [Dracut migration design](anduinos-dracut-migration/DESIGN.md) for the
migration and recovery contracts.

### Dual-bootloader compatibility (`anduinos-grub` and Ubuntu upstream GRUB)

Unlike Dracut, **GRUB is permanently a dual-bootloader environment** across all
supported AnduinOS 2.x suites (Resolute, Stonking, and beyond). Every desktop,
UI, installer, driver, snapshot, and system package MUST remain 100% compatible
with—and upgrade cleanly under—**both** bootloader stacks:

1. **AnduinOS GRUB (`anduinos-grub`):** Used on new installations and systems
   where the user opted in (for example, through Secure Boot Status) to gain
   LUKS2 disk-unlock UI, verified Recovery Environment boot, and unified
   `anduinos_boot_policy` timeout/recovery semantics.
2. **Ubuntu upstream GRUB (`grub2-common` + `grub-efi-*-signed` / `grub-pc` +
   `shim-signed`):** Permanently required for **two** real-world environments:
   - **Existing / upgrading users** who installed earlier AnduinOS releases (or
     converted from Ubuntu) and have not switched to `anduinos-grub`. They must
     continue receiving all normal OS, Control Panel, and security updates
     without APT conflicts or held-back packages, and must remain able to switch
     to `anduinos-grub` cleanly whenever they choose.
   - **Installation / Live USB media:** The installer USB **must** boot with
     Ubuntu's upstream Microsoft-signed `shim-signed` and `grub-efi-*-signed`
     so machines with Secure Boot enabled can boot out of the box on first
     power-on without enrolling a machine-local MOK key first.

Follow these non-negotiable engineering rules whenever touching boot-related
packages or `/etc/grub.d/*` / `/etc/default/grub.d/*` configuration:

- **Packaging — never hard-depend on `anduinos-grub` from desktop/UI/system
  packages:** Because `anduinos-grub` declares `Conflicts` with Ubuntu's
  `grub-common`, `grub2-common`, `grub-pc*`, and `grub-efi-*`, adding
  `<Dependency Include="anduinos-grub" />` to a package such as
  `anduinos-control-panel` immediately breaks `apt upgrade` for every user on
  Ubuntu upstream GRUB (and causes APT to refuse the upgrade or try to replace
  the user's bootloader unexpectedly).
  - Instead, depend on `grub2-common`, which is satisfied by **both** Ubuntu
    upstream GRUB and `anduinos-grub` (via `Provides: grub2-common`).
  - If your package requires a minimum version of `anduinos-grub` *when
    `anduinos-grub` happens to be installed*, declare
    `<Breaks>anduinos-grub (&lt;&lt; X.Y.Z)</Breaks>` (paired with a matching
    `Breaks` on `anduinos-grub` if old versions of your package are
    incompatible). In APT semantics, `Breaks` enforces co-upgrading when
    `anduinos-grub` is installed, while doing nothing—and never forcing a
    bootloader switch—when Ubuntu upstream GRUB is installed.
- **Runtime — never assume `anduinos-grub` is installed:** Control Panel,
  Driver Center, Installer, Snapshot Manager, and any generated
  `/etc/grub.d/*` or `/etc/default/grub.d/*` snippet must probe capabilities at
  runtime (for example, checking whether
  `/usr/lib/python3/dist-packages/anduinos_boot_policy.py` exists) and degrade
  cleanly to standard upstream GRUB variables (`GRUB_TIMEOUT`,
  `GRUB_TIMEOUT_STYLE`) when `anduinos-grub` is absent. Never emit a config
  that works only under `anduinos-grub` and silently breaks or becomes a no-op
  under Ubuntu upstream GRUB.
- **Testing — test both bootloaders:** Boot-touching packages must verify both
  the `anduinos-grub` path and the stock Ubuntu GRUB path (and include
  packaging contract tests ensuring `anduinos-grub` is not introduced as a hard
  dependency).

## Settings databases and maintainer scripts

Do not duplicate global settings-cache updates in individual packages'
maintainer scripts.

- Install AnduinOS dconf defaults under `/etc/dconf/db/anduinos.d/`.
  [anduinos-dconf-runtime](anduinos-dconf-runtime/scripts/postinst.sh) owns
  the database update: it runs `dconf update` on live systems and
  `dconf compile` in chroots to avoid host D-Bus notifications.
- Leave compilation of system-wide schemas under
  `/usr/share/glib-2.0/schemas/` to the system's package triggers.
- Compile extension-private schemas during the build and ship
  `gschemas.compiled`; the global schema trigger does not cover those paths.

Keep maintainer scripts idempotent and safe in installation chroots. Do not
hide failures of operations required for a usable or bootable system.
