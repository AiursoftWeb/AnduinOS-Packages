/*
 * Unified Linux evdev input router for AnduinOS Recovery Environment.
 */
#define _GNU_SOURCE

#include "input.h"

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <stdio.h>
#include <string.h>
#include <sys/inotify.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <unistd.h>

#ifndef RECOVERY_INPUT_NO_LVGL
#include <lvgl/lvgl.h>
#else
/* Match LVGL's lv_key_t values when compiling standalone unit tests. */
enum {
    LV_KEY_UP = 17,
    LV_KEY_DOWN = 18,
    LV_KEY_RIGHT = 19,
    LV_KEY_LEFT = 20,
    LV_KEY_ESC = 27,
    LV_KEY_DEL = 127,
    LV_KEY_BACKSPACE = 8,
    LV_KEY_ENTER = 10,
    LV_KEY_NEXT = 9,
    LV_KEY_PREV = 11,
    LV_KEY_HOME = 2,
    LV_KEY_END = 3,
};
#endif

#define EVDEV_DIR "/dev/input/"
#define WHEEL_PX_PER_NOTCH 60
#define WHEEL_HI_RES_UNITS_PER_NOTCH 120
#define TRACKPOINT_SCROLL_PX_PER_UNIT 3
#define TOUCHPAD_SPAN_NUM 13
#define TOUCHPAD_SPAN_DEN 10

static inline bool bit_is_set(const unsigned long *bits, unsigned int bit)
{
    const unsigned int per_word = (unsigned int)(sizeof(unsigned long) * CHAR_BIT);
    return (bits[bit / per_word] & (1UL << (bit % per_word))) != 0;
}

static inline int clamp_int(int value, int lo, int hi)
{
    if (value < lo) {
        return lo;
    }
    if (value > hi) {
        return hi;
    }
    return value;
}

static int map_abs_coord(int value, int in_min, int in_max, int out_max)
{
    if (out_max <= 0) {
        return 0;
    }
    if (in_max <= in_min) {
        return clamp_int(value, 0, out_max);
    }
    int64_t scaled = (int64_t)(value - in_min) * (int64_t)out_max / (int64_t)(in_max - in_min);
    if (scaled < 0) {
        return 0;
    }
    if (scaled > out_max) {
        return out_max;
    }
    return (int)scaled;
}

static void recompute_pointer_pressed(struct recovery_input_router *router)
{
    bool pressed = false;
    for (int i = 0; i < RECOVERY_INPUT_MAX_DEVICES; i++) {
        if (router->devices[i].active && router->devices[i].btn_down) {
            pressed = true;
            break;
        }
    }
    router->pointer_pressed = pressed;
}

static void enqueue_key(struct recovery_input_router *router, uint32_t key, bool pressed)
{
    int next_tail = (router->key_tail + 1) % RECOVERY_INPUT_KEY_QUEUE_CAP;
    if (next_tail == router->key_head) {
        /* Drop oldest event on overflow so latest input always gets through. */
        router->key_head = (router->key_head + 1) % RECOVERY_INPUT_KEY_QUEUE_CAP;
    }
    router->key_queue[router->key_tail].key = key;
    router->key_queue[router->key_tail].pressed = pressed;
    router->key_tail = next_tail;
}

static uint32_t translate_key(uint16_t code, bool shift_down)
{
    switch (code) {
    case KEY_UP:
        return LV_KEY_UP;
    case KEY_DOWN:
        return LV_KEY_DOWN;
    case KEY_RIGHT:
        return LV_KEY_RIGHT;
    case KEY_LEFT:
        return LV_KEY_LEFT;
    case KEY_ESC:
        return LV_KEY_ESC;
    case KEY_DELETE:
        return LV_KEY_DEL;
    case KEY_BACKSPACE:
        return LV_KEY_BACKSPACE;
    case KEY_ENTER:
    case KEY_KPENTER:
    case KEY_SPACE:
        return LV_KEY_ENTER;
    case KEY_TAB:
        return shift_down ? LV_KEY_PREV : LV_KEY_NEXT;
    case KEY_NEXT:
        return LV_KEY_NEXT;
    case KEY_PREVIOUS:
        return LV_KEY_PREV;
    case KEY_HOME:
        return LV_KEY_HOME;
    case KEY_END:
        return LV_KEY_END;
    default:
        return 0;
    }
}

bool recovery_input_classify_bits(const unsigned long *rel_bits,
    const unsigned long *abs_bits,
    const unsigned long *key_bits,
    const unsigned long *prop_bits,
    struct recovery_input_caps *out)
{
    memset(out, 0, sizeof(*out));

    if (rel_bits && bit_is_set(rel_bits, REL_X) && bit_is_set(rel_bits, REL_Y)) {
        out->pointer_kind = RECOVERY_PTR_REL;
        out->is_pointing_stick = prop_bits && bit_is_set(prop_bits, INPUT_PROP_POINTING_STICK);
        out->has_hi_res_wheel = bit_is_set(rel_bits, REL_WHEEL_HI_RES);
        out->has_wheel = bit_is_set(rel_bits, REL_WHEEL);
    } else if (abs_bits) {
        bool has_abs_xy = bit_is_set(abs_bits, ABS_X) && bit_is_set(abs_bits, ABS_Y);
        bool has_mt_xy =
            bit_is_set(abs_bits, ABS_MT_POSITION_X) && bit_is_set(abs_bits, ABS_MT_POSITION_Y);
        if (has_abs_xy || has_mt_xy) {
            bool is_direct = prop_bits && bit_is_set(prop_bits, INPUT_PROP_DIRECT);
            bool is_pointer_prop = prop_bits && bit_is_set(prop_bits, INPUT_PROP_POINTER);
            bool has_finger_tool = key_bits && bit_is_set(key_bits, BTN_TOOL_FINGER);

            out->has_prop_direct = is_direct;
            out->use_mt_pos = !has_abs_xy && has_mt_xy;
            if (!is_direct && (is_pointer_prop || has_finger_tool)) {
                out->pointer_kind = RECOVERY_PTR_TOUCHPAD;
            } else {
                out->pointer_kind = RECOVERY_PTR_ABS;
            }
        }
    }

    if (key_bits) {
        if (bit_is_set(key_bits, KEY_ENTER) || bit_is_set(key_bits, KEY_KPENTER) ||
            bit_is_set(key_bits, KEY_TAB) || bit_is_set(key_bits, KEY_ESC) ||
            bit_is_set(key_bits, KEY_UP) || bit_is_set(key_bits, KEY_DOWN) ||
            bit_is_set(key_bits, KEY_LEFT) || bit_is_set(key_bits, KEY_RIGHT)) {
            out->is_keyboard = true;
        }
    }

    return out->pointer_kind != RECOVERY_PTR_NONE || out->is_keyboard;
}

void recovery_input_router_init(struct recovery_input_router *router, int width, int height)
{
    memset(router, 0, sizeof(*router));
    router->width = width > 0 ? width : 1;
    router->height = height > 0 ? height : 1;
    router->cursor_x = router->width / 2;
    router->cursor_y = router->height / 2;
    for (int i = 0; i < RECOVERY_INPUT_MAX_DEVICES; i++) {
        router->devices[i].fd = -1;
    }
}

struct recovery_input_device *recovery_input_router_add(
    struct recovery_input_router *router, const struct recovery_input_caps *caps)
{
    for (int i = 0; i < RECOVERY_INPUT_MAX_DEVICES; i++) {
        if (!router->devices[i].active) {
            struct recovery_input_device *dev = &router->devices[i];
            memset(dev, 0, sizeof(*dev));
            dev->active = true;
            dev->fd = -1;
            dev->caps = *caps;
            dev->cur_abs_x = caps->init_x;
            dev->cur_abs_y = caps->init_y;
            return dev;
        }
    }
    return NULL;
}

void recovery_input_router_remove(
    struct recovery_input_router *router, struct recovery_input_device *dev)
{
    if (!dev || !dev->active) {
        return;
    }
    dev->active = false;
    dev->fd = -1;
    dev->btn_down = false;
    recompute_pointer_pressed(router);
}

static void feed_rel(struct recovery_input_router *router,
    struct recovery_input_device *dev,
    const struct input_event *ev)
{
    if (ev->type == EV_REL) {
        if (ev->code == REL_X) {
            if (!(dev->caps.is_pointing_stick && dev->middle_down)) {
                router->cursor_x = clamp_int(router->cursor_x + ev->value, 0, router->width - 1);
            }
        } else if (ev->code == REL_Y) {
            if (dev->caps.is_pointing_stick && dev->middle_down) {
                router->scroll_y_px -= ev->value * TRACKPOINT_SCROLL_PX_PER_UNIT;
            } else {
                router->cursor_y = clamp_int(router->cursor_y + ev->value, 0, router->height - 1);
            }
        } else if (ev->code == REL_WHEEL_HI_RES && dev->caps.has_hi_res_wheel) {
            int total = dev->wheel_rem + ev->value * WHEEL_PX_PER_NOTCH;
            router->scroll_y_px += total / WHEEL_HI_RES_UNITS_PER_NOTCH;
            dev->wheel_rem = total % WHEEL_HI_RES_UNITS_PER_NOTCH;
        } else if (ev->code == REL_WHEEL && !dev->caps.has_hi_res_wheel) {
            router->scroll_y_px += ev->value * WHEEL_PX_PER_NOTCH;
        }
    } else if (ev->type == EV_KEY) {
        if (ev->code == BTN_LEFT) {
            dev->btn_down = ev->value != 0;
            recompute_pointer_pressed(router);
        } else if (ev->code == BTN_MIDDLE) {
            dev->middle_down = ev->value != 0;
        }
    }
}

static void reset_touchpad_tracking(struct recovery_input_device *dev)
{
    dev->has_prev = false;
    dev->rem_x = 0;
    dev->rem_y = 0;
}

static void feed_touchpad(struct recovery_input_router *router,
    struct recovery_input_device *dev,
    const struct input_event *ev)
{
    uint16_t x_code = dev->caps.use_mt_pos ? ABS_MT_POSITION_X : ABS_X;
    uint16_t y_code = dev->caps.use_mt_pos ? ABS_MT_POSITION_Y : ABS_Y;

    if (ev->type == EV_ABS) {
        if (ev->code == ABS_MT_SLOT) {
            dev->mt_slot = ev->value;
        } else if (!dev->caps.use_mt_pos || dev->mt_slot == 0) {
            if (ev->code == x_code) {
                dev->cur_abs_x = ev->value;
                dev->frame_moved = true;
            } else if (ev->code == y_code) {
                dev->cur_abs_y = ev->value;
                dev->frame_moved = true;
            }
        }
    } else if (ev->type == EV_KEY) {
        if (ev->code == BTN_LEFT) {
            dev->btn_down = ev->value != 0;
            recompute_pointer_pressed(router);
        } else if (ev->code == BTN_TOUCH) {
            /* Only trust BTN_TOUCH == 0 for lift, never ABS_MT_TRACKING_ID == -1. */
            dev->touching = ev->value != 0;
            if (!dev->touching) {
                dev->mt_slot = 0;
                reset_touchpad_tracking(dev);
            }
        } else if (ev->code == BTN_TOOL_DOUBLETAP) {
            bool next = ev->value != 0;
            if (next != dev->double_tap) {
                dev->double_tap = next;
                reset_touchpad_tracking(dev);
            }
        }
    } else if (ev->type == EV_SYN) {
        if (ev->code == SYN_DROPPED) {
            dev->mt_slot = 0;
            reset_touchpad_tracking(dev);
            dev->frame_moved = false;
        } else if (ev->code == SYN_REPORT) {
            if (dev->touching && dev->frame_moved) {
                if (!dev->has_prev) {
                    dev->prev_x = dev->cur_abs_x;
                    dev->prev_y = dev->cur_abs_y;
                    dev->has_prev = true;
                } else {
                    int dx_raw = dev->cur_abs_x - dev->prev_x;
                    int dy_raw = dev->cur_abs_y - dev->prev_y;
                    dev->prev_x = dev->cur_abs_x;
                    dev->prev_y = dev->cur_abs_y;

                    int span_x = dev->caps.max_x - dev->caps.min_x;
                    int span_y = dev->caps.max_y - dev->caps.min_y;
                    if (span_x <= 0) {
                        span_x = 1000;
                    }
                    if (span_y <= 0) {
                        span_y = 1000;
                    }

                    int64_t num_x =
                        (int64_t)dx_raw * router->width * TOUCHPAD_SPAN_NUM / TOUCHPAD_SPAN_DEN +
                        dev->rem_x;
                    int64_t num_y =
                        (int64_t)dy_raw * router->height * TOUCHPAD_SPAN_NUM / TOUCHPAD_SPAN_DEN +
                        dev->rem_y;
                    int px_x = (int)(num_x / span_x);
                    int px_y = (int)(num_y / span_y);
                    dev->rem_x = (int)(num_x % span_x);
                    dev->rem_y = (int)(num_y % span_y);

                    if (dev->double_tap) {
                        router->scroll_y_px += px_y;
                    } else {
                        router->cursor_x =
                            clamp_int(router->cursor_x + px_x, 0, router->width - 1);
                        router->cursor_y =
                            clamp_int(router->cursor_y + px_y, 0, router->height - 1);
                    }
                }
            }
            dev->frame_moved = false;
        }
    }
}

static void feed_abs(struct recovery_input_router *router,
    struct recovery_input_device *dev,
    const struct input_event *ev)
{
    uint16_t x_code = dev->caps.use_mt_pos ? ABS_MT_POSITION_X : ABS_X;
    uint16_t y_code = dev->caps.use_mt_pos ? ABS_MT_POSITION_Y : ABS_Y;

    if (ev->type == EV_ABS) {
        if (ev->code == ABS_MT_SLOT) {
            dev->mt_slot = ev->value;
        } else if (!dev->caps.use_mt_pos || dev->mt_slot == 0) {
            if (ev->code == x_code) {
                dev->cur_abs_x = ev->value;
                dev->frame_moved = true;
            } else if (ev->code == y_code) {
                dev->cur_abs_y = ev->value;
                dev->frame_moved = true;
            } else if (dev->caps.has_prop_direct && ev->code == ABS_MT_TRACKING_ID) {
                dev->btn_down = ev->value != -1;
                recompute_pointer_pressed(router);
            }
        }
    } else if (ev->type == EV_KEY) {
        /* Virtual tablets emit BTN_LEFT; real touchscreens emit BTN_TOUCH. */
        if (ev->code == BTN_LEFT || ev->code == BTN_TOUCH) {
            dev->btn_down = ev->value != 0;
            recompute_pointer_pressed(router);
        }
    } else if (ev->type == EV_SYN && ev->code == SYN_REPORT) {
        if (dev->frame_moved) {
            router->cursor_x =
                map_abs_coord(dev->cur_abs_x, dev->caps.min_x, dev->caps.max_x, router->width - 1);
            router->cursor_y =
                map_abs_coord(dev->cur_abs_y, dev->caps.min_y, dev->caps.max_y, router->height - 1);
            dev->frame_moved = false;
        }
    }
}

static void feed_keyboard(struct recovery_input_router *router,
    struct recovery_input_device *dev,
    const struct input_event *ev)
{
    if (ev->type != EV_KEY) {
        return;
    }
    if (ev->code == KEY_LEFTSHIFT || ev->code == KEY_RIGHTSHIFT) {
        dev->shift_down = ev->value != 0;
        return;
    }
    if (ev->code == KEY_PAGEUP) {
        if (ev->value != 0) {
            router->page_scroll_steps += 1;
        }
        return;
    }
    if (ev->code == KEY_PAGEDOWN) {
        if (ev->value != 0) {
            router->page_scroll_steps -= 1;
        }
        return;
    }

    uint32_t lv_key = translate_key(ev->code, dev->shift_down);
    if (!lv_key) {
        return;
    }
    if (ev->value == 2) {
        /* Repeat: emit release+press so LVGL repeats navigation cleanly. */
        enqueue_key(router, lv_key, false);
        enqueue_key(router, lv_key, true);
    } else {
        enqueue_key(router, lv_key, ev->value != 0);
    }
}

void recovery_input_router_feed(struct recovery_input_router *router,
    struct recovery_input_device *dev,
    const struct input_event *ev)
{
    if (!router || !dev || !dev->active || !ev) {
        return;
    }

    switch (dev->caps.pointer_kind) {
    case RECOVERY_PTR_REL:
        feed_rel(router, dev, ev);
        break;
    case RECOVERY_PTR_TOUCHPAD:
        feed_touchpad(router, dev, ev);
        break;
    case RECOVERY_PTR_ABS:
        feed_abs(router, dev, ev);
        break;
    case RECOVERY_PTR_NONE:
        break;
    }

    if (dev->caps.is_keyboard) {
        feed_keyboard(router, dev, ev);
    }
}

int recovery_input_router_take_scroll_px(struct recovery_input_router *router)
{
    int px = router->scroll_y_px;
    router->scroll_y_px = 0;
    return px;
}

int recovery_input_router_take_page_steps(struct recovery_input_router *router)
{
    int steps = router->page_scroll_steps;
    router->page_scroll_steps = 0;
    return steps;
}

bool recovery_input_router_pop_key(
    struct recovery_input_router *router, struct recovery_key_event *out)
{
    if (router->key_head == router->key_tail) {
        return false;
    }
    *out = router->key_queue[router->key_head];
    router->key_head = (router->key_head + 1) % RECOVERY_INPUT_KEY_QUEUE_CAP;
    return true;
}

#ifndef RECOVERY_INPUT_NO_LVGL

#define ULONG_WORDS(max_bit) (((max_bit) / (sizeof(unsigned long) * CHAR_BIT)) + 1)

static struct recovery_input_router g_router;
static int g_inotify_fd = -1;
static bool g_watch_active;
static lv_indev_t *g_pointer_indev;
static lv_indev_t *g_keypad_indev;
static recovery_scroll_target_fn g_scroll_target;
static void *g_scroll_user_data;

static bool probe_evdev_fd(int fd, struct recovery_input_caps *caps)
{
    unsigned long rel_bits[ULONG_WORDS(REL_MAX)] = {0};
    unsigned long abs_bits[ULONG_WORDS(ABS_MAX)] = {0};
    unsigned long key_bits[ULONG_WORDS(KEY_MAX)] = {0};
    unsigned long prop_bits[ULONG_WORDS(INPUT_PROP_MAX)] = {0};

    bool has_rel = ioctl(fd, EVIOCGBIT(EV_REL, sizeof(rel_bits)), rel_bits) >= 0;
    bool has_abs = ioctl(fd, EVIOCGBIT(EV_ABS, sizeof(abs_bits)), abs_bits) >= 0;
    bool has_key = ioctl(fd, EVIOCGBIT(EV_KEY, sizeof(key_bits)), key_bits) >= 0;
    bool has_prop = ioctl(fd, EVIOCGPROP(sizeof(prop_bits)), prop_bits) >= 0;

    if (!recovery_input_classify_bits(has_rel ? rel_bits : NULL,
            has_abs ? abs_bits : NULL,
            has_key ? key_bits : NULL,
            has_prop ? prop_bits : NULL,
            caps)) {
        return false;
    }

    if (caps->pointer_kind == RECOVERY_PTR_TOUCHPAD || caps->pointer_kind == RECOVERY_PTR_ABS) {
        struct input_absinfo info;
        unsigned int x_code = caps->use_mt_pos ? ABS_MT_POSITION_X : ABS_X;
        unsigned int y_code = caps->use_mt_pos ? ABS_MT_POSITION_Y : ABS_Y;
        if (ioctl(fd, EVIOCGABS(x_code), &info) == 0) {
            caps->min_x = info.minimum;
            caps->max_x = info.maximum;
            caps->init_x = info.value;
        }
        if (ioctl(fd, EVIOCGABS(y_code), &info) == 0) {
            caps->min_y = info.minimum;
            caps->max_y = info.maximum;
            caps->init_y = info.value;
        }
    }

    return true;
}

static void try_open_device(const char *name)
{
    if (strncmp(name, "event", 5) != 0) {
        return;
    }

    char path[64];
    if (snprintf(path, sizeof(path), EVDEV_DIR "%s", name) >= (int)sizeof(path)) {
        return;
    }

    int fd = open(path, O_RDONLY | O_NONBLOCK | O_NOCTTY | O_CLOEXEC);
    if (fd < 0) {
        return;
    }

    struct stat sb;
    if (fstat(fd, &sb) != 0) {
        close(fd);
        return;
    }

    for (int i = 0; i < RECOVERY_INPUT_MAX_DEVICES; i++) {
        struct recovery_input_device *existing = &g_router.devices[i];
        if (existing->active && existing->dev_id == (uint64_t)sb.st_dev &&
            existing->ino_id == (uint64_t)sb.st_ino) {
            close(fd);
            return;
        }
    }

    struct recovery_input_caps caps;
    if (!probe_evdev_fd(fd, &caps)) {
        close(fd);
        return;
    }

    struct recovery_input_device *dev = recovery_input_router_add(&g_router, &caps);
    if (!dev) {
        close(fd);
        return;
    }

    dev->fd = fd;
    dev->dev_id = (uint64_t)sb.st_dev;
    dev->ino_id = (uint64_t)sb.st_ino;
}

static bool init_inotify_watch(void)
{
    if (g_inotify_fd < 0) {
        return false;
    }
    if (inotify_add_watch(g_inotify_fd, EVDEV_DIR, IN_CREATE) < 0) {
        return false;
    }
    DIR *dir = opendir(EVDEV_DIR);
    if (!dir) {
        return false;
    }
    struct dirent *entry;
    while ((entry = readdir(dir)) != NULL) {
        try_open_device(entry->d_name);
    }
    closedir(dir);
    return true;
}

static void poll_hotplug(void)
{
    if (!g_watch_active) {
        g_watch_active = init_inotify_watch();
        return;
    }

    union {
        struct inotify_event ev;
        uint8_t buf[sizeof(struct inotify_event) + NAME_MAX + 1];
    } data;

    ssize_t n;
    while ((n = read(g_inotify_fd, data.buf, sizeof(data.buf))) > 0) {
        for (uint8_t *p = data.buf; p < data.buf + n;) {
            struct inotify_event *ev = (struct inotify_event *)p;
            if (ev->mask & IN_IGNORED) {
                g_watch_active = false;
                return;
            }
            if (!(ev->mask & IN_ISDIR) && ev->len > 0) {
                try_open_device(ev->name);
            }
            p += sizeof(struct inotify_event) + ev->len;
        }
    }
}

static void drain_devices(void)
{
    poll_hotplug();

    for (int i = 0; i < RECOVERY_INPUT_MAX_DEVICES; i++) {
        struct recovery_input_device *dev = &g_router.devices[i];
        if (!dev->active || dev->fd < 0) {
            continue;
        }
        struct input_event ev;
        ssize_t n;
        while ((n = read(dev->fd, &ev, sizeof(ev))) == (ssize_t)sizeof(ev)) {
            recovery_input_router_feed(&g_router, dev, &ev);
        }
        if (n == 0 || (n < 0 && errno != EAGAIN && errno != EINTR)) {
            close(dev->fd);
            recovery_input_router_remove(&g_router, dev);
        }
    }
}

static void apply_pending_scroll(void)
{
    int scroll_px = recovery_input_router_take_scroll_px(&g_router);
    int page_steps = recovery_input_router_take_page_steps(&g_router);
    if (!scroll_px && !page_steps) {
        return;
    }
    if (!g_scroll_target) {
        return;
    }

    lv_obj_t *target = g_scroll_target(g_router.cursor_x, g_router.cursor_y, g_scroll_user_data);
    if (!target) {
        return;
    }

    int total_dy = scroll_px;
    if (page_steps) {
        int32_t viewport = lv_obj_get_content_height(target);
        int32_t step = viewport > 120 ? (viewport * 3) / 4 : 240;
        total_dy += page_steps * step;
    }
    if (total_dy != 0) {
        lv_obj_scroll_by_bounded(target, 0, total_dy, LV_ANIM_OFF);
    }
}

static void pointer_read_cb(lv_indev_t *indev, lv_indev_data_t *data)
{
    (void)indev;
    drain_devices();
    apply_pending_scroll();
    data->point.x = g_router.cursor_x;
    data->point.y = g_router.cursor_y;
    data->state = g_router.pointer_pressed ? LV_INDEV_STATE_PRESSED : LV_INDEV_STATE_RELEASED;
}

static void keypad_read_cb(lv_indev_t *indev, lv_indev_data_t *data)
{
    (void)indev;
    drain_devices();
    apply_pending_scroll();

    struct recovery_key_event ev;
    if (recovery_input_router_pop_key(&g_router, &ev)) {
        g_router.last_key = ev.key;
        g_router.last_key_pressed = ev.pressed;
        data->continue_reading = g_router.key_head != g_router.key_tail;
    }
    data->key = g_router.last_key;
    data->state = g_router.last_key_pressed ? LV_INDEV_STATE_PRESSED : LV_INDEV_STATE_RELEASED;
}

bool recovery_input_start(lv_display_t *display,
    lv_obj_t *cursor,
    lv_group_t *initial_group,
    recovery_scroll_target_fn scroll_target,
    void *scroll_user_data)
{
    int width = lv_display_get_horizontal_resolution(display);
    int height = lv_display_get_vertical_resolution(display);
    recovery_input_router_init(&g_router, width, height);

    g_scroll_target = scroll_target;
    g_scroll_user_data = scroll_user_data;

    g_inotify_fd = inotify_init1(IN_NONBLOCK | IN_CLOEXEC);
    if (g_inotify_fd < 0) {
        return false;
    }
    g_watch_active = init_inotify_watch();

    g_pointer_indev = lv_indev_create();
    if (!g_pointer_indev) {
        return false;
    }
    lv_indev_set_type(g_pointer_indev, LV_INDEV_TYPE_POINTER);
    lv_indev_set_read_cb(g_pointer_indev, pointer_read_cb);
    if (cursor) {
        lv_indev_set_cursor(g_pointer_indev, cursor);
        lv_obj_set_pos(cursor, g_router.cursor_x, g_router.cursor_y);
    }

    g_keypad_indev = lv_indev_create();
    if (!g_keypad_indev) {
        return false;
    }
    lv_indev_set_type(g_keypad_indev, LV_INDEV_TYPE_KEYPAD);
    lv_indev_set_read_cb(g_keypad_indev, keypad_read_cb);
    if (initial_group) {
        lv_indev_set_group(g_keypad_indev, initial_group);
    }

    return true;
}

void recovery_input_set_group(lv_group_t *group)
{
    if (g_keypad_indev) {
        lv_indev_set_group(g_keypad_indev, group);
    }
}

#endif
