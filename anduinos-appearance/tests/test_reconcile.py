"""Cartesian-product property and specification tests for declarative state reconciliation."""

from __future__ import annotations

import itertools
import json
import pathlib
import sys
import unittest

SRC = pathlib.Path(__file__).parents[1] / "src"
sys.path.insert(0, str(SRC))

from anduinos_appearance import layout  # noqa: E402
from anduinos_appearance.reconcile import (  # noqa: E402
    ACCENT_SUFFIXES,
    DconfOp,
    TaskbarState,
    ThemeState,
    apply_dconf_ops,
    compile_taskbar_plan,
    compile_theme_plan,
    diff_dconf_ops,
    fluent_gtk_theme_for,
    fluent_icon_theme_for,
    read_taskbar_state_from_map,
    read_theme_state_from_map,
    reconcile_taskbar_state,
)


class FakeDconfStore:
    """In-memory dconf store mirroring real GVariant read/write/reset semantics."""

    def __init__(self, initial: dict[str, str] | None = None) -> None:
        self.data: dict[str, str] = dict(initial or {})
        self.writes: list[DconfOp] = []

    def read(self, key: str) -> str | None:
        return self.data.get(key)

    def apply(self, ops: tuple[DconfOp, ...]) -> bool:
        for op in ops:
            self.writes.append(op)
            if op.action == "write":
                assert op.value is not None
                self.data[op.key] = op.value
            elif op.action == "reset":
                self.data.pop(op.key, None)
            else:
                raise AssertionError(f"Unknown op action: {op.action}")
        return True


class ThemeReconcileCartesianTests(unittest.TestCase):
    def test_all_36_theme_combinations_compile_and_round_trip_idempotently(self):
        accents = tuple(ACCENT_SUFFIXES.keys())
        self.assertEqual(len(accents), 9)

        count = 0
        for dark, accent, icon_pack in itertools.product(
            (False, True), accents, ("anduinos", "default")
        ):
            count += 1
            desired = ThemeState(dark=dark, accent=accent, icon_pack=icon_pack)
            plan = compile_theme_plan(desired, current_gtk_theme="Fluent-round-Dark")

            self.assertEqual(
                plan["color-scheme"], "prefer-dark" if dark else "prefer-light"
            )
            self.assertEqual(plan["accent-color"], accent)
            self.assertEqual(plan["gtk-theme"], fluent_gtk_theme_for(accent, dark))
            expected_icon = (
                fluent_icon_theme_for(accent, dark)
                if icon_pack == "anduinos"
                else "Adwaita"
            )
            self.assertEqual(plan["icon-theme"], expected_icon)

            # Round-trip: reading back the applied values reproduces desired state.
            round_tripped = read_theme_state_from_map(plan)
            self.assertEqual(round_tripped, desired)

        self.assertEqual(count, 36)

    def test_switching_default_icons_back_to_anduinos_preserves_accent_and_polarity(self):
        # Regression: purple accent + dark -> default icons -> AnduinOS icons
        # must restore Fluent-purple-dark, never hardcoded blue Fluent-dark.
        s1 = ThemeState(dark=True, accent="purple", icon_pack="anduinos")
        p1 = compile_theme_plan(s1, current_gtk_theme="Fluent-round-Dark")
        self.assertEqual(p1["icon-theme"], "Fluent-purple-dark")

        s2 = ThemeState(dark=True, accent="purple", icon_pack="default")
        p2 = compile_theme_plan(s2, current_gtk_theme=p1["gtk-theme"])
        self.assertEqual(p2["icon-theme"], "Adwaita")

        s3 = ThemeState(dark=True, accent="purple", icon_pack="anduinos")
        p3 = compile_theme_plan(s3, current_gtk_theme=p2["gtk-theme"])
        self.assertEqual(p3["icon-theme"], "Fluent-purple-dark")

        # Light mode + slate accent uses Fluent-grey-light (matching brgvos).
        s4 = ThemeState(dark=False, accent="slate", icon_pack="anduinos")
        p4 = compile_theme_plan(s4, current_gtk_theme=p3["gtk-theme"])
        self.assertEqual(p4["gtk-theme"], "Fluent-round-grey-Light")
        self.assertEqual(p4["icon-theme"], "Fluent-grey-light")

    def test_theme_order_independence_across_all_transitions(self):
        # Applying (dark, accent, icon_pack) in any order converges identically.
        base_gtk = "Fluent-round-Dark"
        target = ThemeState(dark=False, accent="teal", icon_pack="anduinos")
        orders = [
            [
                ThemeState(dark=False, accent="blue", icon_pack="default"),
                ThemeState(dark=False, accent="teal", icon_pack="default"),
                target,
            ],
            [
                ThemeState(dark=True, accent="blue", icon_pack="anduinos"),
                ThemeState(dark=True, accent="teal", icon_pack="anduinos"),
                target,
            ],
            [
                ThemeState(dark=True, accent="teal", icon_pack="default"),
                ThemeState(dark=False, accent="teal", icon_pack="default"),
                target,
            ],
        ]
        results = []
        for steps in orders:
            gtk_theme = base_gtk
            plan = {}
            for step in steps:
                plan = compile_theme_plan(step, current_gtk_theme=gtk_theme)
                gtk_theme = plan.get("gtk-theme", gtk_theme)
            results.append(plan)
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[1], results[2])

    def test_non_fluent_custom_gtk_theme_is_never_overwritten(self):
        plan = compile_theme_plan(
            ThemeState(dark=True, accent="green", icon_pack="anduinos"),
            current_gtk_theme="Adwaita-dark",
        )
        self.assertNotIn("gtk-theme", plan)
        self.assertEqual(plan["color-scheme"], "prefer-dark")
        self.assertEqual(plan["accent-color"], "green")
        self.assertEqual(plan["icon-theme"], "Fluent-green-dark")


class TaskbarReconcileCartesianTests(unittest.TestCase):
    def test_all_288_taskbar_combinations_satisfy_invariants_and_round_trip(self):
        styles = ("classic", "separated", "eleven")
        positions = ("bottom", "top", "left", "right")
        sizes = (38, 48, 56)
        activities_opts = (False, True)
        group_opts = (False, True)
        launcher_opts = (False, True)

        count = 0
        for style, pos, size_px, show_act, group_apps, use_launchers in itertools.product(
            styles, positions, sizes, activities_opts, group_opts, launcher_opts
        ):
            count += 1
            desired = TaskbarState(
                style=style,
                position=pos,
                size_px=size_px,
                show_activities=show_act,
                group_apps=group_apps,
                use_launchers=use_launchers,
                monitors=("0", "1", "2"),
                screen_height=1080,
            )
            store = FakeDconfStore()
            ok = reconcile_taskbar_state(
                desired,
                read_fn=store.read,
                apply_fn=store.apply,
                explicit_size=True,
                include_activities=True,
                include_grouping=True,
            )
            self.assertTrue(ok)

            # 1. Optical Start icon invariant holds in all 288 states.
            self.assertEqual(
                store.data[f"{layout.ARC}/menu-button-icon-size"],
                str(layout.start_button_icon_size(size_px)),
            )

            # 2. GVariant single-quoted JSON values parse cleanly for all monitors.
            for json_key in (
                f"{layout.DTP}/panel-sizes",
                f"{layout.DTP}/panel-positions",
                f"{layout.DTP}/panel-element-positions",
            ):
                raw = store.data[json_key]
                self.assertTrue(raw.startswith("'") and raw.endswith("'"), json_key)
                parsed = json.loads(raw[1:-1])
                self.assertEqual(set(parsed.keys()), {"0", "1", "2"})

            self.assertEqual(
                json.loads(store.data[f"{layout.DTP}/panel-sizes"][1:-1]),
                {"0": size_px, "1": size_px, "2": size_px},
            )
            self.assertEqual(store.data[f"{layout.DTP}/panel-size"], str(size_px))

            # 3. Eleven invariants vs Classic/Separated invariants.
            if style == "eleven":
                self.assertNotIn(f"{layout.ARC}/menu-arrow-rise", store.data)
                self.assertEqual(store.data[f"{layout.DTP}/group-apps"], "true")
                self.assertEqual(
                    store.data[f"{layout.DTP}/group-apps-use-launchers"], "true"
                )
                self.assertEqual(store.data[f"{layout.ARC}/menu-height"], "650")
            else:
                self.assertEqual(
                    store.data[f"{layout.ARC}/menu-arrow-rise"], "(true, -8)"
                )
                self.assertEqual(
                    store.data[f"{layout.DTP}/group-apps"],
                    "true" if group_apps else "false",
                )
                self.assertEqual(
                    store.data[f"{layout.DTP}/group-apps-use-launchers"],
                    "true" if use_launchers else "false",
                )
                self.assertEqual(store.data[f"{layout.ARC}/menu-height"], "785")

            # 4. Round-trip reading reproduces canonical state.
            actual = read_taskbar_state_from_map(store.data, screen_height=1080)
            expected_canonical = TaskbarState(
                style=style,
                position=pos,
                size_px=size_px,
                monitor_sizes=(("0", size_px), ("1", size_px), ("2", size_px)),
                show_activities=show_act,
                group_apps=True if style == "eleven" else group_apps,
                use_launchers=True if style == "eleven" else use_launchers,
                monitors=("0", "1", "2"),
                screen_height=1080,
            )
            self.assertEqual(actual, expected_canonical)

            # 5. Idempotence + diff-only: re-applying same state emits ZERO writes!
            writes_before = len(store.writes)
            reconcile_taskbar_state(
                actual,
                read_fn=store.read,
                apply_fn=store.apply,
                explicit_size=True,
                include_activities=True,
                include_grouping=True,
            )
            self.assertEqual(len(store.writes), writes_before)

        self.assertEqual(count, 288)

    def test_order_independence_for_every_pair_of_independent_taskbar_actions(self):
        # Starting from Classic + Bottom + Standard(48) + Activities=False + Group=True,
        # reaching Separated + Left + Spacious(56) + Activities=True + Group=False
        # must produce the exact same dconf state regardless of click order!
        initial = TaskbarState(
            style="classic",
            position="bottom",
            size_px=48,
            show_activities=False,
            group_apps=True,
            use_launchers=False,
            monitors=("0", "1", "2"),
            screen_height=1080,
        )
        mutations = [
            ("style", {"style": "separated"}),
            ("position", {"position": "left"}),
            ("size", {"size_px": 56}),
            ("activities", {"show_activities": True}),
            ("grouping", {"group_apps": False, "use_launchers": True}),
        ]

        reference_data = None
        for perm in itertools.permutations(mutations):
            store = FakeDconfStore()
            reconcile_taskbar_state(
                initial,
                read_fn=store.read,
                apply_fn=store.apply,
                explicit_size=True,
                include_activities=True,
                include_grouping=True,
            )
            for name, patch in perm:
                cur = read_taskbar_state_from_map(store.data, screen_height=1080)
                nxt = TaskbarState(
                    style=patch.get("style", cur.style),
                    position=patch.get("position", cur.position),
                    size_px=patch.get("size_px", cur.size_px),
                    monitor_sizes=cur.monitor_sizes,
                    show_activities=patch.get("show_activities", cur.show_activities),
                    group_apps=patch.get("group_apps", cur.group_apps),
                    use_launchers=patch.get("use_launchers", cur.use_launchers),
                    monitors=cur.monitors,
                    screen_height=1080,
                )
                reconcile_taskbar_state(
                    nxt,
                    read_fn=store.read,
                    apply_fn=store.apply,
                    explicit_size=(name == "size"),
                    include_activities=(name == "activities"),
                    include_grouping=(name == "grouping"),
                )
            if reference_data is None:
                reference_data = dict(store.data)
            else:
                self.assertEqual(
                    store.data,
                    reference_data,
                    f"Order divergence for permutation {[m[0] for m in perm]}",
                )

    def test_diff_only_size_change_touches_only_size_and_start_icon_keys(self):
        store = FakeDconfStore()
        base = TaskbarState(
            style="eleven",
            position="bottom",
            size_px=48,
            show_activities=False,
            group_apps=True,
            use_launchers=True,
            monitors=("0", "1", "2"),
            screen_height=1080,
        )
        reconcile_taskbar_state(
            base,
            read_fn=store.read,
            apply_fn=store.apply,
            explicit_size=True,
            include_activities=True,
            include_grouping=True,
        )
        store.writes.clear()

        resized = TaskbarState(
            style="eleven",
            position="bottom",
            size_px=56,
            show_activities=False,
            group_apps=True,
            use_launchers=True,
            monitors=("0", "1", "2"),
            screen_height=1080,
        )
        reconcile_taskbar_state(
            resized,
            read_fn=store.read,
            apply_fn=store.apply,
            explicit_size=True,
            include_activities=True,
            include_grouping=True,
        )
        touched_keys = {op.key for op in store.writes}
        self.assertEqual(
            touched_keys,
            {
                f"{layout.DTP}/panel-sizes",
                f"{layout.DTP}/panel-size",
                f"{layout.ARC}/menu-button-icon-size",
            },
        )

    def test_per_monitor_custom_sizes_are_preserved_when_switching_layout(self):
        store = FakeDconfStore(
            {
                f"{layout.DTP}/panel-anchors": '\'{"DP-1": {}}\'',
                f"{layout.DTP}/panel-sizes": '\'{"0": 52, "DP-1": 60}\'',
            }
        )
        cur = read_taskbar_state_from_map(store.data, screen_height=1080)
        nxt = TaskbarState(
            style="classic",
            position="bottom",
            size_px=cur.size_px,
            monitor_sizes=cur.monitor_sizes,
            show_activities=cur.show_activities,
            group_apps=cur.group_apps,
            use_launchers=cur.use_launchers,
            monitors=cur.monitors,
            screen_height=1080,
        )
        reconcile_taskbar_state(
            nxt,
            read_fn=store.read,
            apply_fn=store.apply,
            explicit_size=False,
        )
        written = json.loads(store.data[f"{layout.DTP}/panel-sizes"][1:-1])
        self.assertEqual(written["0"], 52)
        self.assertEqual(written["DP-1"], 60)

    def test_diff_dconf_ops_skips_matching_writes_and_already_unset_resets(self):
        ops = (
            DconfOp("write", "/a/b", "1"),
            DconfOp("write", "/a/c", "2"),
            DconfOp("reset", "/a/d"),
            DconfOp("reset", "/a/e"),
        )
        current = {"/a/b": "1", "/a/c": "old", "/a/d": "something"}
        diffed = diff_dconf_ops(ops, current.get)
        self.assertEqual(
            diffed,
            (
                DconfOp("write", "/a/c", "2"),
                DconfOp("reset", "/a/d"),
            ),
        )


if __name__ == "__main__":
    unittest.main()
