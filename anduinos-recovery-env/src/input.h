/*
 * Unified Linux evdev input router for AnduinOS Recovery Environment.
 *
 * Scope boundary (intentional):
 *   - Unified shared cursor across all mice, TrackPoints, touchpads, and
 *     absolute pointers, clamped immediately to the display bounds.
 *   - Touchpads (EV_ABS without INPUT_PROP_DIRECT, with INPUT_PROP_POINTER or
 *     BTN_TOOL_FINGER) move the cursor by normalized relative deltas, click
 *     only on physical BTN_LEFT (never BTN_TOUCH), and scroll vertically when
 *     BTN_TOOL_DOUBLETAP is active.
 *   - Absolute pointers (touchscreens with INPUT_PROP_DIRECT and virtual
 *     tablets such as QEMU virtio-tablet) map directly to display coordinates
 *     and accept both BTN_LEFT and BTN_TOUCH.
 *   - Mouse wheel (REL_WHEEL_HI_RES preferred, REL_WHEEL fallback), TrackPoint
 *     middle-button scroll (INPUT_PROP_POINTING_STICK + BTN_MIDDLE), and
 *     KEY_PAGEUP / KEY_PAGEDOWN scroll the container under the cursor or active
 *     page.
 *
 * Out of scope by design (do not add here):
 *   - Tap-to-click, palm rejection, pointer acceleration curves, right-click
 *     zones, edge scrolling, or custom multi-touch slot clustering.
 *   - udevd / libinput dependencies or patches to upstream LVGL.
 */
#ifndef RECOVERY_INPUT_H
#define RECOVERY_INPUT_H

#include <linux/input.h>
#include <stdbool.h>
#include <stdint.h>

#define RECOVERY_INPUT_MAX_DEVICES 32
#define RECOVERY_INPUT_KEY_QUEUE_CAP 64

enum recovery_pointer_kind {
    RECOVERY_PTR_NONE = 0,
    RECOVERY_PTR_REL,
    RECOVERY_PTR_TOUCHPAD,
    RECOVERY_PTR_ABS,
};

struct recovery_input_caps {
    enum recovery_pointer_kind pointer_kind;
    bool is_keyboard;
    bool is_pointing_stick;
    bool has_prop_direct;
    bool has_wheel;
    bool has_hi_res_wheel;
    bool use_mt_pos;
    int min_x;
    int max_x;
    int min_y;
    int max_y;
    int init_x;
    int init_y;
};

struct recovery_input_device {
    bool active;
    int fd;
    uint64_t dev_id;
    uint64_t ino_id;
    struct recovery_input_caps caps;

    bool btn_down;
    bool middle_down;
    bool shift_down;
    bool touching;
    bool double_tap;
    bool has_prev;
    bool frame_moved;
    int mt_slot;
    int cur_abs_x;
    int cur_abs_y;
    int prev_x;
    int prev_y;
    int rem_x;
    int rem_y;
    int wheel_rem;
};

struct recovery_key_event {
    uint32_t key;
    bool pressed;
};

struct recovery_input_router {
    int width;
    int height;
    int cursor_x;
    int cursor_y;
    bool pointer_pressed;
    int scroll_y_px;
    int page_scroll_steps;

    struct recovery_input_device devices[RECOVERY_INPUT_MAX_DEVICES];
    struct recovery_key_event key_queue[RECOVERY_INPUT_KEY_QUEUE_CAP];
    int key_head;
    int key_tail;
    uint32_t last_key;
    bool last_key_pressed;
};

/* Pure state-machine API (used by both recovery-gui and C unit tests). */
void recovery_input_router_init(struct recovery_input_router *router, int width, int height);
struct recovery_input_device *recovery_input_router_add(
    struct recovery_input_router *router, const struct recovery_input_caps *caps);
void recovery_input_router_remove(
    struct recovery_input_router *router, struct recovery_input_device *dev);
void recovery_input_router_feed(struct recovery_input_router *router,
    struct recovery_input_device *dev,
    const struct input_event *ev);
int recovery_input_router_take_scroll_px(struct recovery_input_router *router);
int recovery_input_router_take_page_steps(struct recovery_input_router *router);
bool recovery_input_router_pop_key(
    struct recovery_input_router *router, struct recovery_key_event *out);
bool recovery_input_classify_bits(const unsigned long *rel_bits,
    const unsigned long *abs_bits,
    const unsigned long *key_bits,
    const unsigned long *prop_bits,
    struct recovery_input_caps *out);

#ifndef RECOVERY_INPUT_NO_LVGL
#include <lvgl/lvgl.h>

typedef lv_obj_t *(*recovery_scroll_target_fn)(int x, int y, void *user_data);

bool recovery_input_start(lv_display_t *display,
    lv_obj_t *cursor,
    lv_group_t *initial_group,
    recovery_scroll_target_fn scroll_target,
    void *scroll_user_data);
void recovery_input_set_group(lv_group_t *group);
#endif

#endif
