#include <assert.h>
#include <limits.h>
#include <stdio.h>
#include <string.h>

#include "../src/input.h"

#define WORDS(max_bit) (((max_bit) / (sizeof(unsigned long) * CHAR_BIT)) + 1)

static void set_bit(unsigned long *bits, unsigned int bit)
{
    const unsigned int per_word = (unsigned int)(sizeof(unsigned long) * CHAR_BIT);
    bits[bit / per_word] |= (1UL << (bit % per_word));
}

static void emit(struct recovery_input_router *r,
    struct recovery_input_device *d,
    uint16_t type,
    uint16_t code,
    int32_t value)
{
    struct input_event ev;
    memset(&ev, 0, sizeof(ev));
    ev.type = type;
    ev.code = code;
    ev.value = value;
    recovery_input_router_feed(r, d, &ev);
}

static void test_classification(void)
{
    struct recovery_input_caps caps;

    /* 1. Logitech MX Anywhere 3: EV_REL + hi-res wheel */
    {
        unsigned long rel[WORDS(REL_MAX)] = {0};
        unsigned long key[WORDS(KEY_MAX)] = {0};
        set_bit(rel, REL_X);
        set_bit(rel, REL_Y);
        set_bit(rel, REL_WHEEL);
        set_bit(rel, REL_WHEEL_HI_RES);
        set_bit(key, BTN_LEFT);
        set_bit(key, BTN_RIGHT);
        set_bit(key, BTN_MIDDLE);
        assert(recovery_input_classify_bits(rel, NULL, key, NULL, &caps));
        assert(caps.pointer_kind == RECOVERY_PTR_REL);
        assert(caps.has_hi_res_wheel);
        assert(caps.has_wheel);
        assert(!caps.is_pointing_stick);
        assert(!caps.is_keyboard);
    }

    /* 2. ThinkPad TrackPoint: EV_REL + INPUT_PROP_POINTING_STICK */
    {
        unsigned long rel[WORDS(REL_MAX)] = {0};
        unsigned long prop[WORDS(INPUT_PROP_MAX)] = {0};
        set_bit(rel, REL_X);
        set_bit(rel, REL_Y);
        set_bit(prop, INPUT_PROP_POINTER);
        set_bit(prop, INPUT_PROP_POINTING_STICK);
        assert(recovery_input_classify_bits(rel, NULL, NULL, prop, &caps));
        assert(caps.pointer_kind == RECOVERY_PTR_REL);
        assert(caps.is_pointing_stick);
    }

    /* 3. ThinkPad Synaptics Touchpad: EV_ABS + INPUT_PROP_POINTER + BTN_TOOL_FINGER */
    {
        unsigned long abs[WORDS(ABS_MAX)] = {0};
        unsigned long key[WORDS(KEY_MAX)] = {0};
        unsigned long prop[WORDS(INPUT_PROP_MAX)] = {0};
        set_bit(abs, ABS_X);
        set_bit(abs, ABS_Y);
        set_bit(key, BTN_LEFT);
        set_bit(key, BTN_TOUCH);
        set_bit(key, BTN_TOOL_FINGER);
        set_bit(key, BTN_TOOL_DOUBLETAP);
        set_bit(prop, INPUT_PROP_POINTER);
        set_bit(prop, INPUT_PROP_BUTTONPAD);
        assert(recovery_input_classify_bits(NULL, abs, key, prop, &caps));
        assert(caps.pointer_kind == RECOVERY_PTR_TOUCHPAD);
        assert(!caps.has_prop_direct);
    }

    /* 4. QEMU virtio-tablet: EV_ABS + EVIOCGPROP == 0 -> must stay ABS, not touchpad */
    {
        unsigned long abs[WORDS(ABS_MAX)] = {0};
        unsigned long key[WORDS(KEY_MAX)] = {0};
        unsigned long prop[WORDS(INPUT_PROP_MAX)] = {0};
        set_bit(abs, ABS_X);
        set_bit(abs, ABS_Y);
        set_bit(key, BTN_LEFT);
        assert(recovery_input_classify_bits(NULL, abs, key, prop, &caps));
        assert(caps.pointer_kind == RECOVERY_PTR_ABS);
        assert(!caps.has_prop_direct);
    }

    /* 5. Real touchscreen: EV_ABS + INPUT_PROP_DIRECT */
    {
        unsigned long abs[WORDS(ABS_MAX)] = {0};
        unsigned long key[WORDS(KEY_MAX)] = {0};
        unsigned long prop[WORDS(INPUT_PROP_MAX)] = {0};
        set_bit(abs, ABS_X);
        set_bit(abs, ABS_Y);
        set_bit(key, BTN_TOUCH);
        set_bit(prop, INPUT_PROP_DIRECT);
        assert(recovery_input_classify_bits(NULL, abs, key, prop, &caps));
        assert(caps.pointer_kind == RECOVERY_PTR_ABS);
        assert(caps.has_prop_direct);
    }

    /* 6. Combo dongle: mouse + keyboard on same event node */
    {
        unsigned long rel[WORDS(REL_MAX)] = {0};
        unsigned long key[WORDS(KEY_MAX)] = {0};
        set_bit(rel, REL_X);
        set_bit(rel, REL_Y);
        set_bit(key, BTN_LEFT);
        set_bit(key, KEY_ENTER);
        assert(recovery_input_classify_bits(rel, NULL, key, NULL, &caps));
        assert(caps.pointer_kind == RECOVERY_PTR_REL);
        assert(caps.is_keyboard);
    }
}

static void test_unified_cursor_and_clamp(void)
{
    struct recovery_input_router r;
    recovery_input_router_init(&r, 1920, 1080);
    assert(r.cursor_x == 960 && r.cursor_y == 540);

    struct recovery_input_caps mouse_caps = {
        .pointer_kind = RECOVERY_PTR_REL,
        .has_hi_res_wheel = true,
        .has_wheel = true,
    };
    struct recovery_input_caps tp_caps = {
        .pointer_kind = RECOVERY_PTR_TOUCHPAD,
        .min_x = 1472,
        .max_x = 5472,
        .min_y = 1408,
        .max_y = 4448,
    };
    struct recovery_input_device *mouse = recovery_input_router_add(&r, &mouse_caps);
    struct recovery_input_device *tp = recovery_input_router_add(&r, &tp_caps);

    /* Move way past left edge: must clamp immediately with zero dead travel. */
    emit(&r, mouse, EV_REL, REL_X, -5000);
    assert(r.cursor_x == 0);
    emit(&r, mouse, EV_REL, REL_X, 25);
    assert(r.cursor_x == 25);

    /* Move to top-right with mouse, then press ClickPad BTN_LEFT -> clicks at same cursor. */
    emit(&r, mouse, EV_REL, REL_X, 500);
    emit(&r, mouse, EV_REL, REL_Y, -500);
    assert(r.cursor_x == 525 && r.cursor_y == 40);

    emit(&r, tp, EV_KEY, BTN_LEFT, 1);
    assert(r.pointer_pressed);
    assert(r.cursor_x == 525 && r.cursor_y == 40);
    emit(&r, tp, EV_KEY, BTN_LEFT, 0);
    assert(!r.pointer_pressed);

    /* Unplugging a device while button is held must release pointer_pressed. */
    emit(&r, mouse, EV_KEY, BTN_LEFT, 1);
    assert(r.pointer_pressed);
    recovery_input_router_remove(&r, mouse);
    assert(!r.pointer_pressed);
}

static void test_touchpad_relative_and_doubletap_scroll(void)
{
    struct recovery_input_router r;
    recovery_input_router_init(&r, 1000, 1000);

    struct recovery_input_caps tp_caps = {
        .pointer_kind = RECOVERY_PTR_TOUCHPAD,
        .min_x = 1000,
        .max_x = 5000, /* span 4000 -> 1000 * 1.3 = 1300 px full sweep */
        .min_y = 1000,
        .max_y = 5000,
        .init_x = 3000,
        .init_y = 3000,
    };
    struct recovery_input_device *tp = recovery_input_router_add(&r, &tp_caps);

    /* Touch down: BTN_TOUCH must NOT trigger pointer_pressed. */
    emit(&r, tp, EV_KEY, BTN_TOUCH, 1);
    emit(&r, tp, EV_ABS, ABS_X, 3000);
    emit(&r, tp, EV_ABS, ABS_Y, 3000);
    emit(&r, tp, EV_SYN, SYN_REPORT, 0);
    assert(!r.pointer_pressed);
    assert(r.cursor_x == 500 && r.cursor_y == 500);

    /* Slide right by 1000 raw units -> +325 px (1000 * 1300 / 4000). */
    emit(&r, tp, EV_ABS, ABS_X, 4000);
    emit(&r, tp, EV_ABS, ABS_Y, 2000);
    emit(&r, tp, EV_SYN, SYN_REPORT, 0);
    assert(!r.pointer_pressed);
    assert(r.cursor_x == 825 && r.cursor_y == 175);

    /* Lift finger (BTN_TOUCH=0) and clutch back to left side of pad: cursor must NOT jump! */
    emit(&r, tp, EV_KEY, BTN_TOUCH, 0);
    emit(&r, tp, EV_SYN, SYN_REPORT, 0);
    emit(&r, tp, EV_KEY, BTN_TOUCH, 1);
    emit(&r, tp, EV_ABS, ABS_X, 1500);
    emit(&r, tp, EV_ABS, ABS_Y, 4500);
    emit(&r, tp, EV_SYN, SYN_REPORT, 0);
    assert(r.cursor_x == 825 && r.cursor_y == 175);

    /* Put down second finger (BTN_TOOL_DOUBLETAP=1): transition resets tracking, no jump. */
    emit(&r, tp, EV_KEY, BTN_TOOL_DOUBLETAP, 1);
    emit(&r, tp, EV_ABS, ABS_X, 2500);
    emit(&r, tp, EV_ABS, ABS_Y, 2500);
    emit(&r, tp, EV_SYN, SYN_REPORT, 0);
    assert(r.cursor_x == 825 && r.cursor_y == 175);
    assert(recovery_input_router_take_scroll_px(&r) == 0);

    /* Two-finger swipe UP (ABS_Y decreases by 1000): scrolls content up (dy = -325), cursor stays! */
    emit(&r, tp, EV_ABS, ABS_Y, 1500);
    emit(&r, tp, EV_SYN, SYN_REPORT, 0);
    assert(r.cursor_x == 825 && r.cursor_y == 175);
    assert(recovery_input_router_take_scroll_px(&r) == -325);

    /* ABS_MT_TRACKING_ID == -1 while BTN_TOUCH is still 1 must NOT reset tracking. */
    emit(&r, tp, EV_ABS, ABS_MT_TRACKING_ID, -1);
    emit(&r, tp, EV_ABS, ABS_Y, 2500);
    emit(&r, tp, EV_SYN, SYN_REPORT, 0);
    assert(recovery_input_router_take_scroll_px(&r) == 325);

    /* SYN_DROPPED resets tracking cleanly. */
    emit(&r, tp, EV_SYN, SYN_DROPPED, 0);
    emit(&r, tp, EV_ABS, ABS_Y, 4000);
    emit(&r, tp, EV_SYN, SYN_REPORT, 0);
    assert(recovery_input_router_take_scroll_px(&r) == 0);
}

static void test_wheel_and_trackpoint_scroll(void)
{
    struct recovery_input_router r;
    recovery_input_router_init(&r, 1920, 1080);

    /* Hi-res mouse (MX Anywhere 3): emits both REL_WHEEL_HI_RES and REL_WHEEL; must not double-count. */
    struct recovery_input_caps hires_caps = {
        .pointer_kind = RECOVERY_PTR_REL,
        .has_hi_res_wheel = true,
        .has_wheel = true,
    };
    struct recovery_input_device *hires = recovery_input_router_add(&r, &hires_caps);
    emit(&r, hires, EV_REL, REL_WHEEL_HI_RES, -60);
    assert(recovery_input_router_take_scroll_px(&r) == -30);
    emit(&r, hires, EV_REL, REL_WHEEL_HI_RES, -60);
    emit(&r, hires, EV_REL, REL_WHEEL, -1); /* Ignored because has_hi_res_wheel == true */
    assert(recovery_input_router_take_scroll_px(&r) == -30);

    /* Legacy mouse: only REL_WHEEL. */
    struct recovery_input_caps legacy_caps = {
        .pointer_kind = RECOVERY_PTR_REL,
        .has_hi_res_wheel = false,
        .has_wheel = true,
    };
    struct recovery_input_device *legacy = recovery_input_router_add(&r, &legacy_caps);
    emit(&r, legacy, EV_REL, REL_WHEEL, 2);
    assert(recovery_input_router_take_scroll_px(&r) == 120);

    /* ThinkPad TrackPoint: BTN_MIDDLE held + REL_Y > 0 scrolls down (negative dy) without moving cursor. */
    struct recovery_input_caps stick_caps = {
        .pointer_kind = RECOVERY_PTR_REL,
        .is_pointing_stick = true,
    };
    struct recovery_input_device *stick = recovery_input_router_add(&r, &stick_caps);
    int start_x = r.cursor_x;
    int start_y = r.cursor_y;
    emit(&r, stick, EV_KEY, BTN_MIDDLE, 1);
    emit(&r, stick, EV_REL, REL_X, 10);
    emit(&r, stick, EV_REL, REL_Y, 10);
    assert(r.cursor_x == start_x && r.cursor_y == start_y);
    assert(recovery_input_router_take_scroll_px(&r) == -30);

    /* Release BTN_MIDDLE -> normal cursor motion resumes. */
    emit(&r, stick, EV_KEY, BTN_MIDDLE, 0);
    emit(&r, stick, EV_REL, REL_Y, 10);
    assert(r.cursor_y == start_y + 10);
    assert(recovery_input_router_take_scroll_px(&r) == 0);
}

static void test_abs_tablet_and_touchscreen(void)
{
    struct recovery_input_router r;
    recovery_input_router_init(&r, 1000, 500);

    /* QEMU virtio-tablet: uses BTN_LEFT. */
    struct recovery_input_caps tablet_caps = {
        .pointer_kind = RECOVERY_PTR_ABS,
        .has_prop_direct = false,
        .min_x = 0,
        .max_x = 32767,
        .min_y = 0,
        .max_y = 32767,
    };
    struct recovery_input_device *tablet = recovery_input_router_add(&r, &tablet_caps);
    emit(&r, tablet, EV_ABS, ABS_X, 32767);
    emit(&r, tablet, EV_ABS, ABS_Y, 0);
    emit(&r, tablet, EV_KEY, BTN_LEFT, 1);
    emit(&r, tablet, EV_SYN, SYN_REPORT, 0);
    assert(r.cursor_x == 999 && r.cursor_y == 0);
    assert(r.pointer_pressed);
    emit(&r, tablet, EV_KEY, BTN_LEFT, 0);
    assert(!r.pointer_pressed);

    /* Touchscreen: uses BTN_TOUCH. */
    struct recovery_input_caps ts_caps = {
        .pointer_kind = RECOVERY_PTR_ABS,
        .has_prop_direct = true,
        .min_x = 0,
        .max_x = 1000,
        .min_y = 0,
        .max_y = 500,
    };
    struct recovery_input_device *ts = recovery_input_router_add(&r, &ts_caps);
    emit(&r, ts, EV_ABS, ABS_X, 250);
    emit(&r, ts, EV_ABS, ABS_Y, 250);
    emit(&r, ts, EV_KEY, BTN_TOUCH, 1);
    emit(&r, ts, EV_SYN, SYN_REPORT, 0);
    assert(r.cursor_x == 249 && r.cursor_y == 249);
    assert(r.pointer_pressed);
    emit(&r, ts, EV_KEY, BTN_TOUCH, 0);
    assert(!r.pointer_pressed);
}

static void test_keyboard_and_page_scroll(void)
{
    struct recovery_input_router r;
    recovery_input_router_init(&r, 1920, 1080);

    struct recovery_input_caps kb_caps = {.is_keyboard = true};
    struct recovery_input_device *kb = recovery_input_router_add(&r, &kb_caps);

    /* PageUp / PageDown route to page_scroll_steps, NOT keypad queue. */
    emit(&r, kb, EV_KEY, KEY_PAGEDOWN, 1);
    emit(&r, kb, EV_KEY, KEY_PAGEDOWN, 0);
    emit(&r, kb, EV_KEY, KEY_PAGEUP, 1);
    emit(&r, kb, EV_KEY, KEY_PAGEUP, 2); /* autorepeat */
    assert(recovery_input_router_take_page_steps(&r) == 1);
    struct recovery_key_event kev;
    assert(!recovery_input_router_pop_key(&r, &kev));

    /* Shift+Tab -> LV_KEY_PREV, Tab -> LV_KEY_NEXT, KPENTER -> LV_KEY_ENTER. */
    emit(&r, kb, EV_KEY, KEY_LEFTSHIFT, 1);
    emit(&r, kb, EV_KEY, KEY_TAB, 1);
    emit(&r, kb, EV_KEY, KEY_LEFTSHIFT, 0);
    emit(&r, kb, EV_KEY, KEY_TAB, 1);
    emit(&r, kb, EV_KEY, KEY_KPENTER, 1);

    assert(recovery_input_router_pop_key(&r, &kev) && kev.key == 11 && kev.pressed);
    assert(recovery_input_router_pop_key(&r, &kev) && kev.key == 9 && kev.pressed);
    assert(recovery_input_router_pop_key(&r, &kev) && kev.key == 10 && kev.pressed);
    assert(!recovery_input_router_pop_key(&r, &kev));
}

static void test_mt_only_slot_isolation(void)
{
    struct recovery_input_router r;
    recovery_input_router_init(&r, 1000, 1000);

    /* Pure-MT touchpad (no ABS_X/Y, only ABS_MT_POSITION_X/Y): must ignore slot != 0. */
    struct recovery_input_caps mt_tp_caps = {
        .pointer_kind = RECOVERY_PTR_TOUCHPAD,
        .use_mt_pos = true,
        .min_x = 0,
        .max_x = 4000,
        .min_y = 0,
        .max_y = 4000,
    };
    struct recovery_input_device *tp = recovery_input_router_add(&r, &mt_tp_caps);

    /* Two-finger touch: slot 0 at y=2000, slot 1 at y=3500. */
    emit(&r, tp, EV_KEY, BTN_TOUCH, 1);
    emit(&r, tp, EV_KEY, BTN_TOOL_DOUBLETAP, 1);
    emit(&r, tp, EV_ABS, ABS_MT_SLOT, 0);
    emit(&r, tp, EV_ABS, ABS_MT_POSITION_X, 1000);
    emit(&r, tp, EV_ABS, ABS_MT_POSITION_Y, 2000);
    emit(&r, tp, EV_ABS, ABS_MT_SLOT, 1);
    emit(&r, tp, EV_ABS, ABS_MT_POSITION_X, 3000);
    emit(&r, tp, EV_ABS, ABS_MT_POSITION_Y, 3500);
    emit(&r, tp, EV_SYN, SYN_REPORT, 0);
    assert(recovery_input_router_take_scroll_px(&r) == 0);

    /* Both fingers move down by +1000: slot 0 -> 3000, slot 1 -> 4500.
     * Only slot 0's +1000 delta (+325 px) must be applied; slot 1 must not corrupt it. */
    emit(&r, tp, EV_ABS, ABS_MT_SLOT, 0);
    emit(&r, tp, EV_ABS, ABS_MT_POSITION_Y, 3000);
    emit(&r, tp, EV_ABS, ABS_MT_SLOT, 1);
    emit(&r, tp, EV_ABS, ABS_MT_POSITION_Y, 4500);
    emit(&r, tp, EV_SYN, SYN_REPORT, 0);
    assert(recovery_input_router_take_scroll_px(&r) == 325);

    /* Pure-MT touchscreen: slot 1 coordinates must not hijack cursor from slot 0. */
    struct recovery_input_caps mt_ts_caps = {
        .pointer_kind = RECOVERY_PTR_ABS,
        .has_prop_direct = true,
        .use_mt_pos = true,
        .min_x = 0,
        .max_x = 1000,
        .min_y = 0,
        .max_y = 1000,
    };
    struct recovery_input_device *ts = recovery_input_router_add(&r, &mt_ts_caps);
    emit(&r, ts, EV_ABS, ABS_MT_SLOT, 0);
    emit(&r, ts, EV_ABS, ABS_MT_TRACKING_ID, 1);
    emit(&r, ts, EV_ABS, ABS_MT_POSITION_X, 200);
    emit(&r, ts, EV_ABS, ABS_MT_POSITION_Y, 300);
    emit(&r, ts, EV_ABS, ABS_MT_SLOT, 1);
    emit(&r, ts, EV_ABS, ABS_MT_TRACKING_ID, 2);
    emit(&r, ts, EV_ABS, ABS_MT_POSITION_X, 900);
    emit(&r, ts, EV_ABS, ABS_MT_POSITION_Y, 900);
    emit(&r, ts, EV_SYN, SYN_REPORT, 0);
    assert(r.cursor_x == 199 && r.cursor_y == 299);
    assert(r.pointer_pressed);

    /* Lifting slot 1 while slot 0 stays pressed must NOT release pointer_pressed. */
    emit(&r, ts, EV_ABS, ABS_MT_SLOT, 1);
    emit(&r, ts, EV_ABS, ABS_MT_TRACKING_ID, -1);
    emit(&r, ts, EV_SYN, SYN_REPORT, 0);
    assert(r.pointer_pressed);

    /* Lifting slot 0 releases pointer_pressed. */
    emit(&r, ts, EV_ABS, ABS_MT_SLOT, 0);
    emit(&r, ts, EV_ABS, ABS_MT_TRACKING_ID, -1);
    emit(&r, ts, EV_SYN, SYN_REPORT, 0);
    assert(!r.pointer_pressed);
}

int main(void)
{
    test_classification();
    test_unified_cursor_and_clamp();
    test_touchpad_relative_and_doubletap_scroll();
    test_wheel_and_trackpoint_scroll();
    test_abs_tablet_and_touchscreen();
    test_keyboard_and_page_scroll();
    test_mt_only_slot_isolation();
    printf("All recovery input unit tests passed.\n");
    return 0;
}
