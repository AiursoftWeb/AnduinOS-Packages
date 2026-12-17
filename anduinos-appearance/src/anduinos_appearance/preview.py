"""Shared Cairo taskbar previews."""

import math


ICON_COLORS = [
    (0.95, 0.45, 0.20),
    (0.25, 0.55, 0.95),
    (0.25, 0.75, 0.45),
    (0.90, 0.25, 0.25),
    (0.85, 0.65, 0.15),
]


def rounded_rect(cr, x, y, w, h, radius):
    cr.new_sub_path()
    cr.arc(x + w - radius, y + radius, radius, -math.pi / 2, 0)
    cr.arc(x + w - radius, y + h - radius, radius, 0, math.pi / 2)
    cr.arc(x + radius, y + h - radius, radius, math.pi / 2, math.pi)
    cr.arc(x + radius, y + radius, radius, math.pi, 3 * math.pi / 2)
    cr.close_path()


def _draw_icons(cr, x, y, icon_w, icon_h, icon_r, icon_gap, count):
    for index in range(count):
        icon_x = x + index * (icon_w + icon_gap)
        rounded_rect(cr, icon_x, y, icon_w, icon_h, icon_r)
        cr.set_source_rgb(*ICON_COLORS[index % len(ICON_COLORS)])
        cr.fill()


def _draw_start_button(cr, x, y, w, h):
    rounded_rect(cr, x, y, w, h, 2.6)
    cr.set_source_rgb(0.25, 0.55, 0.95)
    cr.fill()
    cr.set_source_rgb(1, 1, 1)
    center_x, center_y = x + w / 2, y + h / 2
    size = max(2.2, min(w, h) * 0.25)
    cr.set_line_width(1.35)
    cr.move_to(center_x - size, center_y)
    cr.line_to(center_x + size, center_y)
    cr.move_to(center_x, center_y - size)
    cr.line_to(center_x, center_y + size)
    cr.stroke()


def _draw_sys_tray(cr, right_x, center_y, *, dot_count=4, dot_step=9.0, dot_r=2.2):
    """Draw a right-aligned tray dot strip ending at right_x."""
    if dot_count <= 0:
        return
    start_x = right_x - (dot_count - 1) * dot_step - dot_r
    cr.set_source_rgba(1, 1, 1, 0.46)
    for index in range(dot_count):
        cr.arc(start_x + index * dot_step, center_y, dot_r, 0, 2 * math.pi)
        cr.fill()


def _draw_clock(cr, right_x, baseline_y, font_size):
    """Draw right-aligned '12:34' and return its left x coordinate."""
    cr.set_source_rgba(1, 1, 1, 0.62)
    cr.select_font_face("sans-serif")
    cr.set_font_size(font_size)
    ext = cr.text_extents("12:34")
    text_x = right_x - ext.width - ext.x_bearing
    cr.move_to(text_x, baseline_y)
    cr.show_text("12:34")
    return text_x


def draw_preview(area, cr, w, h, style: str, position: str):
    """Draw a desktop preview with the taskbar on the requested edge."""
    del area
    start_centered = style == "eleven"
    icons_centered = style in ("eleven", "separated")
    compact = w < 320 or h < 76

    bar_thick = 15 if compact else 18
    icon_count = 5
    icon_w = 10 if compact else 14
    icon_h = icon_w
    icon_r = 2.4 if compact else 3.0
    icon_gap = 3.5 if compact else 5.0
    start_w = 13 if compact else 18
    start_h = 9 if compact else 12
    start_gap = 7 if compact else 11

    cr.set_source_rgb(0.12, 0.12, 0.14)
    cr.rectangle(0, 0, w, h)
    cr.fill()

    if style == 'gnome':
        # GNOME's top bar: overview pill at left, clock centered, tray at right.
        cr.set_source_rgb(0.05, 0.05, 0.06)
        cr.rectangle(0, 0, w, bar_thick)
        cr.fill()
        cr.set_source_rgba(1, 1, 1, 0.8)
        pill_h = 3.6 if compact else 4.0
        rounded_rect(cr, 7, (bar_thick - pill_h) / 2, 11 if compact else 13, pill_h, 2)
        cr.fill()
        cr.select_font_face('sans-serif')
        cr.set_font_size(6.2 if compact else 7.0)
        ext = cr.text_extents('12:34')
        cr.move_to((w - ext.width) / 2 - ext.x_bearing, bar_thick * 0.72)
        cr.show_text('12:34')
        _draw_sys_tray(
            cr,
            w - 6,
            bar_thick / 2,
            dot_count=3 if compact else 4,
            dot_step=6.5 if compact else 8.5,
            dot_r=1.8 if compact else 2.2,
        )
        return

    if position == "bottom":
        bar_x, bar_y, bar_w, bar_h = 0, h - bar_thick, w, bar_thick
    elif position == "top":
        bar_x, bar_y, bar_w, bar_h = 0, 0, w, bar_thick
    elif position == "left":
        bar_x, bar_y, bar_w, bar_h = 0, 0, bar_thick, h
    else:
        bar_x, bar_y, bar_w, bar_h = w - bar_thick, 0, bar_thick, h

    horizontal = position in ("bottom", "top")
    cr.set_source_rgba(0.18, 0.18, 0.20, 0.85)
    cr.rectangle(bar_x, bar_y, bar_w, bar_h)
    cr.fill()
    cr.set_source_rgba(1, 1, 1, 0.07)
    cr.set_line_width(1)
    if position == "bottom":
        cr.move_to(bar_x, bar_y)
        cr.line_to(bar_x + bar_w, bar_y)
    elif position == "top":
        cr.move_to(bar_x, bar_y + bar_h)
        cr.line_to(bar_x + bar_w, bar_y + bar_h)
    elif position == "left":
        cr.move_to(bar_x + bar_w, bar_y)
        cr.line_to(bar_x + bar_w, bar_y + bar_h)
    else:
        cr.move_to(bar_x, bar_y)
        cr.line_to(bar_x, bar_y + bar_h)
    cr.stroke()

    if horizontal:
        padding = 6
        start_y = bar_y + (bar_h - start_h) / 2
        icons_y = bar_y + (bar_h - icon_h) / 2
        icons_width = icon_count * icon_w + (icon_count - 1) * icon_gap

        # Right side: clock at the far right edge, tray dots immediately to its left.
        clock_font = 5.8 if compact else 6.8
        clock_left = _draw_clock(
            cr, bar_x + bar_w - padding, bar_y + bar_h * 0.72, clock_font
        )
        tray_gap = 6.0 if compact else 9.0
        tray_dots = 2 if bar_w < 210 else (3 if compact else 4)
        tray_step = 6.2 if compact else 8.5
        tray_r = 1.7 if compact else 2.1
        tray_right = clock_left - tray_gap
        tray_width = (tray_dots - 1) * tray_step + tray_r * 2
        right_reserved_x = tray_right - tray_width - (6.0 if compact else 10.0)
        _draw_sys_tray(
            cr,
            tray_right,
            bar_y + bar_h / 2,
            dot_count=tray_dots,
            dot_step=tray_step,
            dot_r=tray_r,
        )

        if start_centered:
            group_width = start_w + start_gap + icons_width
            group_x = bar_x + (bar_w - group_width) / 2
            # Guard against narrow widths colliding with the right tray.
            max_group_x = right_reserved_x - group_width
            if group_x > max_group_x:
                group_x = max(bar_x + padding, max_group_x)
            _draw_start_button(cr, group_x, start_y, start_w, start_h)
            _draw_icons(
                cr,
                group_x + start_w + start_gap,
                icons_y,
                icon_w,
                icon_h,
                icon_r,
                icon_gap,
                icon_count,
            )
        elif icons_centered:
            _draw_start_button(cr, bar_x + padding, start_y, start_w, start_h)
            icons_x = bar_x + (bar_w - icons_width) / 2
            min_icons_x = bar_x + padding + start_w + 6
            max_icons_x = right_reserved_x - icons_width
            if icons_x > max_icons_x:
                icons_x = max(min_icons_x, max_icons_x)
            _draw_icons(
                cr,
                icons_x,
                icons_y,
                icon_w,
                icon_h,
                icon_r,
                icon_gap,
                icon_count,
            )
        else:
            _draw_start_button(cr, bar_x + padding, start_y, start_w, start_h)
            _draw_icons(
                cr,
                bar_x + padding + start_w + start_gap,
                icons_y,
                icon_w,
                icon_h,
                icon_r,
                icon_gap,
                icon_count,
            )
    else:
        vertical_start_size = bar_thick - 4
        start_x = bar_x + (bar_thick - vertical_start_size) / 2
        start_y = bar_y + 5
        _draw_start_button(
            cr, start_x, start_y, vertical_start_size, vertical_start_size
        )
        vertical_icon_size = bar_thick - 6
        v_gap = 3.0 if compact else 4.5
        v_count = 3 if h < 66 else icon_count
        icons_height = v_count * vertical_icon_size + (v_count - 1) * v_gap
        min_y = start_y + vertical_start_size + 5
        max_y = bar_y + bar_h - 14 - icons_height
        if icons_centered:
            icons_y = max(min_y, min(max_y, bar_y + (bar_h - icons_height) / 2))
        else:
            icons_y = min_y
        icon_x = bar_x + (bar_thick - vertical_icon_size) / 2
        for index in range(v_count):
            icon_y = icons_y + index * (vertical_icon_size + v_gap)
            rounded_rect(
                cr, icon_x, icon_y,
                vertical_icon_size, vertical_icon_size, icon_r,
            )
            cr.set_source_rgb(*ICON_COLORS[index % len(ICON_COLORS)])
            cr.fill()
        if h >= 68:
            cr.set_source_rgba(1, 1, 1, 0.50)
            cr.select_font_face("sans-serif")
            cr.set_font_size(5.0 if compact else 5.5)
            cr.move_to(bar_x + 1.5, bar_y + bar_h - 5)
            cr.show_text("12:34")
