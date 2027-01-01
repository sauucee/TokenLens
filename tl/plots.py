"""Lightweight GTK charts. The pointer and keyboard inspect the same buckets."""
import math
from datetime import date

import cairo
import gi
gi.require_version('Gtk', '4.0')
gi.require_version('PangoCairo', '1.0')
from gi.repository import Gdk, Gtk, Pango, PangoCairo

from .report import name

DARK = {
    'paper': '#17181a', 'rail': '#202124', 'top': '#27282c', 'ink': '#f5f5f6',
    'secondary': '#cdced3', 'muted': '#a1a3ac', 'line': '#343539', 'hover': '#2b2c30',
    'plate': '#242529', 'selected': '#3a3b41', 'accent': '#6cdbb8', 'active': '#263e38',
    'warning': '#ffbc79', 'plot': '#60d6ac', 'prior': '#a2a6b8', 'empty': '#343639',
    'hermes': '#959eff', 'codex': '#60d6ac', 'zcode': '#f4b870', 'opencode': '#db93c1',
    'claude': '#d9a05b', 'deepseek': '#6f9cf2',
    'gemini': '#80aaff', 'qwen': '#b69cf7', 'pi': '#f19c9c', 'goose': '#b8cb7c',
    'continue': '#69cbd2', 'cline': '#d2b99b', 'roo': '#e59fc6', 'sdk': '#a4b3c9',
    'input': '#a79af4', 'cache_read': '#68d3b2', 'cache_write': '#729edf', 'output': '#eeb478',
}
LIGHT = {
    'paper': '#ffffff', 'rail': '#f5f6f7', 'top': '#ffffff', 'ink': '#1c1d21',
    'secondary': '#444650', 'muted': '#646774', 'line': '#e2e3e7', 'hover': '#eceef0',
    'plate': '#f1f2f4', 'selected': '#ffffff', 'accent': '#00765d', 'active': '#d8efe7',
    'warning': '#a55512', 'plot': '#078664', 'prior': '#80859c', 'empty': '#e4e6e9',
    'hermes': '#6874db', 'codex': '#149774', 'zcode': '#d48224', 'opencode': '#bc5998',
    'claude': '#b07330', 'deepseek': '#3b6bd6',
    'gemini': '#396cc8', 'qwen': '#8056c4', 'pi': '#b94747', 'goose': '#6b7e2c',
    'continue': '#227f87', 'cline': '#8a6742', 'roo': '#a64e81', 'sdk': '#5c708b',
    'input': '#8372ce', 'cache_read': '#159771', 'cache_write': '#5284d5', 'output': '#db8a34',
}


def rgb(value):
    return tuple(int(value[i:i + 2], 16) / 255 for i in (1, 3, 5))


def color(cr, value, alpha=1.0):
    cr.set_source_rgba(*rgb(value), alpha)


def rect(cr, x, y, w, h, radius, *, top=False):
    radius = min(radius, w / 2, h if top else h / 2)
    cr.new_sub_path()
    cr.arc(x + radius, y + radius, radius, math.pi, 1.5 * math.pi)
    cr.arc(x + w - radius, y + radius, radius, 1.5 * math.pi, 2 * math.pi)
    if top:
        cr.line_to(x + w, y + h)
        cr.line_to(x, y + h)
    else:
        cr.arc(x + w - radius, y + h - radius, radius, 0, math.pi / 2)
        cr.arc(x + radius, y + h - radius, radius, math.pi / 2, math.pi)
    cr.close_path()


def dot(value, size=8):
    area = Gtk.DrawingArea(content_width=size, content_height=size, valign=Gtk.Align.CENTER)

    def draw(_area, cr, w, h):
        color(cr, value)
        cr.arc(w / 2, h / 2, min(w, h) / 2, 0, math.tau)
        cr.fill()

    area.set_draw_func(draw)
    return area


def glyph(symbol, size=18):
    """Monochrome strokes follow the button's foreground in both appearances."""
    area = Gtk.DrawingArea(content_width=size, content_height=size,
                           halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)

    def draw(widget, cr, w, h):
        rgba = widget.get_color()
        cr.set_source_rgba(rgba.red, rgba.green, rgba.blue, rgba.alpha)
        cr.scale(w / 20, h / 20)
        cr.set_line_width(1.65)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        if symbol == 'Overview':
            for x in (2, 11.5):
                for y in (2, 11.5):
                    rect(cr, x, y, 6.5, 6.5, 1.5)
        elif symbol == 'Models':
            cr.move_to(10, 1.5)
            cr.line_to(18.5, 6)
            cr.line_to(10, 10.5)
            cr.line_to(1.5, 6)
            cr.close_path()
            for y in (10, 14):
                cr.move_to(1.5, y)
                cr.line_to(10, y + 4.5)
                cr.line_to(18.5, y)
        elif symbol == 'Sessions':
            cr.arc(10, 10, 8, 0, math.tau)
            cr.move_to(10, 5.5)
            cr.line_to(10, 10)
            cr.line_to(13.5, 12)
        elif symbol == 'all':
            for x, y in ((10, 5), (5.6, 13), (14.4, 13)):
                cr.new_sub_path()
                cr.arc(x, y, 3.1, 0, math.tau)
        elif symbol == 'trend':
            cr.set_line_width(2)
            cr.move_to(1.5, 15)
            cr.line_to(7, 8)
            cr.line_to(11.5, 12)
            cr.line_to(18.5, 4)
        elif symbol == 'bars':
            cr.set_line_width(2.5)
            for x, y in ((3, 11), (8, 6), (13, 9), (18, 3)):
                cr.move_to(x, 17)
                cr.line_to(x, y)
        elif symbol == 'compare':
            cr.move_to(2, 10)
            cr.line_to(7, 5)
            cr.line_to(12, 9)
            cr.line_to(18, 3)
            cr.stroke()
            cr.set_dash([2, 3])
            cr.move_to(2, 17)
            cr.line_to(7, 12)
            cr.line_to(12, 16)
            cr.line_to(18, 10)
        elif symbol == 'prior':
            cr.set_dash([3, 4])
            cr.move_to(1, 10)
            cr.line_to(19, 10)
        elif symbol == 'info':
            cr.arc(10, 10, 8, 0, math.tau)
            cr.move_to(10, 9.5)
            cr.line_to(10, 14)
            cr.move_to(10, 6.1)
            cr.line_to(10, 6.5)
        cr.stroke()

    area.set_draw_func(draw)
    return area


def composition(split, palette):
    """One proportional strip. Zero values get no colored area."""
    area = Gtk.DrawingArea(content_height=12, hexpand=True, valign=Gtk.Align.CENTER)
    total = sum(split.values())

    def draw(_widget, cr, w, h):
        if not total:
            return
        rect(cr, 0, 0, w, h, 4)
        cr.clip()
        x = 0
        for key, value in split.items():
            if value:
                end = x + value * w / total
                color(cr, palette[key])
                cr.rectangle(x, 0, end - x, h)
                cr.fill()
                x = end

    area.set_draw_func(draw)
    return area


class Text:
    """Reuse one layout per paint, preserving GTK font scaling and DPI units."""
    def __init__(self, widget, cr, scale=0.9):
        self.cr = cr
        self.palette = widget.palette
        self.layout = widget.create_pango_layout('')
        self.font = self.layout.get_context().get_font_description().copy()
        size = self.font.get_size() * scale
        if self.font.get_size_is_absolute():
            self.font.set_absolute_size(size)
        else:
            self.font.set_size(round(size))

    def width(self, value, bold=False):
        self.font.set_weight(Pango.Weight.SEMIBOLD if bold else Pango.Weight.NORMAL)
        self.layout.set_font_description(self.font)
        self.layout.set_text(str(value), -1)
        return self.layout.get_pixel_size()[0]

    def __call__(self, value, x, y, shade='muted', align=0, bold=False):
        w = self.width(value, bold)
        h = self.layout.get_pixel_size()[1]
        color(self.cr, self.palette[shade])
        self.cr.move_to(round(x - w * align), round(y - h / 2))
        PangoCairo.show_layout(self.cr, self.layout)


class InteractiveChart(Gtk.DrawingArea):
    def __init__(self, height):
        super().__init__(content_height=height, hexpand=True, focusable=True,
                         css_classes=['point'])
        # GTK owns the controllers and paint callback. Connecting bound
        # methods here would retain every replaced chart and its window.
        self.set_draw_func(type(self)._draw)
        self.set_cursor_from_name('pointer')
        self.selected = None
        self.locked = False
        self._listen(Gtk.EventControllerMotion(), motion='motion', leave='leave')
        self._listen(Gtk.GestureClick(button=1), released='clicked')
        self._listen(Gtk.EventControllerKey(), **{'key-pressed': 'key'})
        self._listen(Gtk.EventControllerFocus(), leave='clear')

    def _listen(self, controller, **signals):
        for signal, method in signals.items():
            controller.connect(signal, InteractiveChart._dispatch, getattr(type(self), '_' + method))
        self.add_controller(controller)

    @staticmethod
    def _dispatch(controller, *args):
        chart = controller.get_widget()
        if chart is not None:
            return args[-1](chart, controller, *args[:-1])

    def _select(self, index):
        if self.selected != index:
            self.selected = index
            self._describe()
            self.queue_draw()

    def _leave(self, _controller):
        if not self.locked:
            self._select(None)

    def _clear(self, *_):
        self.locked = False
        self._select(None)


class Activity(InteractiveChart):
    """Thirteen calendar weeks, Monday first, with no cells for future days."""
    def __init__(self, on_day):
        super().__init__(height=118)
        self.on_day = on_day
        self.days = []
        self.values = []
        self.current = None
        self.palette = DARK
        self._describe()

    def update(self, days, agent, current, palette):
        self.palette = palette
        self.days = [date.fromisoformat(key) for key in days]
        self.values = [v.get(agent, 0) if agent else sum(v.values()) for v in days.values()]
        self.current = current
        if self.selected is not None and self.selected >= len(self.days):
            self._clear()
        self._describe()
        self.queue_draw()

    def _describe(self):
        if self.selected is None:
            desc = 'Daily activity. Use the arrow keys to inspect days and Enter to open a day.'
        else:
            day = self.days[self.selected]
            desc = f'{day:%a, %b} {day.day} · {self.values[self.selected]:,} tokens'
        self.update_property([Gtk.AccessibleProperty.LABEL], [desc])
        self.set_tooltip_text(desc)

    @staticmethod
    def _grid(w, h):
        pitch = min(w / 13, (h - 20) / 7)
        return pitch, (w - 13 * pitch) / 2, h - 7 * pitch

    def _index(self, x, y):
        pitch, left, top = self._grid(self.get_width(), self.get_height())
        if pitch <= 0:
            return None
        week, day = int((x - left) // pitch), int((y - top) // pitch)
        index = week * 7 + day
        if 0 <= week < 13 and 0 <= day < 7 and index < len(self.days):
            return index
        return None

    def _motion(self, _controller, x, y):
        self.locked = False
        self._select(self._index(x, y))

    def _clicked(self, _controller, _press, x, y):
        index = self._index(x, y)
        if index is not None:
            self.on_day(self.days[index])

    def _key(self, _controller, key, _code, _state):
        if not self.days:
            return False
        last = len(self.days) - 1
        index = self.selected if self.selected is not None else last
        if key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_space):
            self.on_day(self.days[index])
            return True
        if key == Gdk.KEY_Escape:
            self._clear()
            return True
        targets = {Gdk.KEY_Home: 0, Gdk.KEY_End: last, Gdk.KEY_Left: index - 7,
                   Gdk.KEY_Right: index + 7, Gdk.KEY_Up: index - 1, Gdk.KEY_Down: index + 1}
        if key not in targets:
            return False
        self.locked = True
        self._select(max(0, min(last, targets[key])))
        return True

    def _draw(self, cr, w, h):
        if not self.days:
            return
        text = Text(self, cr, 0.84)
        pitch, left, top = self._grid(w, h)
        maximum = max(self.values) or 1
        side = max(1, round(pitch) - 3)
        right = -1
        for i, day in enumerate(self.days):
            x = round(left + (i // 7) * pitch + 1)
            y = round(top + (i % 7) * pitch + 1)
            if day.day == 1 or (i == 0 and day.day <= 15):
                month = day.strftime('%b')
                width = text.width(month)
                if x > right and x + width <= w:
                    text(month, x, top - 12)
                    right = x + width + 8
            rect(cr, x, y, side, side, 2.5)
            color(cr, self.palette['empty'])
            cr.fill_preserve()
            if self.values[i]:
                intensity = 0.19 + 0.81 * math.sqrt(self.values[i] / maximum)
                color(cr, self.palette['plot'], intensity)
                cr.fill_preserve()
            if self.selected == i or self.current == day:
                color(cr, self.palette['ink'])
                cr.set_line_width(1.6)
                cr.stroke()
            cr.new_path()


def scale(maximum):
    """Three or four equal, legible tick intervals with headroom."""
    rough = max(maximum / 4, 1)
    unit = 10 ** math.floor(math.log10(rough))
    step = next(math.ceil(m * unit) for m in (1, 1.25, 1.5, 2, 2.5, 3, 4, 5, 6, 7.5, 8, 10)
                if m * unit >= rough)
    return step, max(1, math.ceil(maximum / step))


def axis_value(value):
    for unit, suffix in ((10**9, 'B'), (10**6, 'M'), (1000, 'k')):
        if value >= unit:
            return f'{value / unit:g}{suffix}'
    return str(value)


def point_label(key, full=False):
    if 'T' in key:
        hour = int(key[-2:])
        return f'{hour:02}:00 – {(hour + 1) % 24:02}:00' if full else f'{hour:02}:00'
    d = date.fromisoformat(key)
    return f'{d:%a, %b} {d.day}' if full else f'{d:%b} {d.day}'


class Timeline(InteractiveChart):
    """Daily/hourly totals or stacked agents, with an optional previous period."""
    def __init__(self, points, agents, palette, on_day, height=216, *, stacked=False, comparison=None):
        super().__init__(height)
        self.points = points
        self.agents = agents
        self.palette = palette
        self.on_day = on_day
        self.daily = 'T' not in points[0]['at']
        self.stacked = stacked
        self.comparison = comparison
        self.left, self.right = 8, 48
        if not self.daily:
            self.set_cursor_from_name('crosshair')
        self._describe()

    def change(self, stacked, comparison):
        self.stacked = stacked
        self.comparison = comparison
        self._describe()
        self.queue_draw()

    def _describe(self):
        if self.selected is not None:
            point = self.points[self.selected]
            desc = f"{point_label(point['at'], True)}, {point['total']:,} tokens"
            for agent, total in point['values'].items():
                desc += f', {name(agent)} {total:,}'
            if self.comparison:
                prior = self.comparison[self.selected]
                desc += f", previous {point_label(prior['at'], True)}, {prior['total']:,} tokens"
        else:
            desc = 'Token usage. Use the arrow keys to inspect values.'
            if self.daily:
                desc += ' Press Enter to view a day.'
        self.update_property([Gtk.AccessibleProperty.LABEL], [desc])

    def _index(self, x):
        width = max(1, self.get_width() - self.left - self.right)
        n = len(self.points)
        pos = (x - self.left) / width
        if x < self.left - 7 or x > self.left + width + 7:
            return None
        index = int(pos * n) if self.stacked else round(pos * (n - 1))
        return min(n - 1, max(0, index))

    def _motion(self, _controller, x, _y):
        if not self.locked:
            self._select(self._index(x))

    def _clicked(self, _controller, _press, x, _y):
        self.grab_focus()
        index = self._index(x)
        if index is None:
            return
        if self.daily:
            self.on_day(date.fromisoformat(self.points[index]['at']))
        else:
            self.locked = not (self.locked and self.selected == index)
            self._select(index if self.locked else None)

    def _key(self, _controller, key, _code, _state):
        last = len(self.points) - 1
        if key == Gdk.KEY_Escape:
            self._clear()
            return True
        if key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_space) and self.selected is not None:
            if self.daily:
                self.on_day(date.fromisoformat(self.points[self.selected]['at']))
            else:
                self.locked = not self.locked
            return True
        targets = {Gdk.KEY_Home: 0, Gdk.KEY_End: last,
                   Gdk.KEY_Left: max(0, self.selected - 1) if self.selected is not None else last,
                   Gdk.KEY_Right: min(last, self.selected + 1) if self.selected is not None else 0}
        if key not in targets:
            return False
        self.locked = True
        self._select(targets[key])
        return True

    def _draw(self, cr, width, height):
        p = self.palette
        text = Text(self, cr)
        n = len(self.points)
        high = max(point['total'] for point in self.points)
        if self.comparison:
            high = max(high, max(point['total'] for point in self.comparison))
        tick, ticks = scale(high)
        labels = [axis_value(i * tick) for i in range(ticks + 1)]
        self.right = max(42, max(map(text.width, labels)) + 14)
        plot_width = max(1, width - self.left - self.right)
        bottom, top = height - 32.5, 12.5
        unit = (bottom - top) / (tick * ticks)
        step = plot_width / (n if self.stacked else max(1, n - 1))
        centers = [self.left + step * (i + (0.5 if self.stacked or n == 1 else 0)) for i in range(n)]
        ys = [bottom - v['total'] * unit for v in self.points]
        cr.set_line_width(1)
        for i, value in enumerate(labels):
            y = int(bottom - i * tick * unit) + 0.5
            color(cr, p['line'])
            if i:
                cr.set_dash([3, 4])
            cr.move_to(self.left, y)
            cr.line_to(width - self.right, y)
            cr.stroke()
            text(value, width, y, align=1)
        cr.set_dash([])
        count = min(n, 8, max(2, int(plot_width / max(65, text.width('Nov 28') + 24))))
        for i in {round(j * (n - 1) / max(1, count - 1)) for j in range(count)}:
            value = point_label(self.points[i]['at'])
            x = max(text.width(value) / 2, centers[i])
            text(value, x, bottom + 21, 'ink' if self.selected == i else 'muted', 0.5)
        if self.stacked:
            self._bars(cr, centers, step, bottom, unit)
        elif n > 1:
            # Connect recorded bucket totals exactly. No smoothing or extrapolation.
            cr.move_to(centers[0], bottom)
            for x, y in zip(centers, ys):
                cr.line_to(x, y)
            cr.line_to(centers[-1], bottom)
            fill = cairo.LinearGradient(0, top, 0, bottom)
            fill.add_color_stop_rgba(0, *rgb(p['plot']), 0.28)
            fill.add_color_stop_rgba(1, *rgb(p['plot']), 0.018)
            cr.set_source(fill)
            cr.fill()
            cr.set_line_width(2.35)
            cr.set_line_join(cairo.LINE_JOIN_ROUND)
            cr.set_line_cap(cairo.LINE_CAP_ROUND)
            color(cr, p['plot'])
            for x, y in zip(centers, ys):
                cr.line_to(x, y)
            cr.stroke()
        if self.comparison:
            cr.set_line_width(1.6)
            cr.set_dash([4, 5])
            color(cr, p['prior'])
            for x, point in zip(centers, self.comparison):
                cr.line_to(x, bottom - point['total'] * unit)
            cr.stroke()
            cr.set_dash([])
        if self.selected is not None:
            x = centers[self.selected]
            cr.set_line_width(1)
            color(cr, p['muted'], 0.65)
            cr.move_to(int(x) + 0.5, top)
            cr.line_to(int(x) + 0.5, bottom)
            cr.stroke()
        if not self.stacked or self.selected is not None:
            i = self.selected if self.selected is not None else -1
            if self.comparison and (self.selected is not None or n == 1):
                self._point(cr, centers[i], bottom - self.comparison[i]['total'] * unit, 'prior')
            self._point(cr, centers[i], ys[i], 'ink' if self.stacked else 'plot')
        if self.selected is not None:
            self._tooltip(cr, text, centers[self.selected], width, height)

    def _bars(self, cr, centers, step, bottom, unit):
        w = max(2, round(min(56, step * (0.7 if len(centers) >= 10 else 0.55))))
        for i, (center, point) in enumerate(zip(centers, self.points)):
            if not point['total']:
                continue
            x = round(center - w / 2)
            h = max(1.5, point['total'] * unit)
            cr.save()
            rect(cr, x, bottom - h, w, h, 3, top=True)
            cr.clip()
            y = bottom
            for agent in self.agents:
                value = point['values'].get(agent, 0)
                if value:
                    part = h * value / point['total']
                    opacity = 1 if self.selected is None or i == self.selected else 0.56
                    color(cr, self.palette.get(agent, self.palette['accent']), opacity)
                    cr.rectangle(x, y - part, w, part + 0.25)
                    cr.fill()
                    y -= part
            cr.restore()

    def _point(self, cr, x, y, shade):
        color(cr, self.palette[shade], 0.18)
        cr.arc(x, y, 8, 0, math.tau)
        cr.fill()
        color(cr, self.palette[shade])
        cr.arc(x, y, 4.8, 0, math.tau)
        cr.fill_preserve()
        color(cr, self.palette['paper'])
        cr.set_line_width(1.8)
        cr.stroke()

    def _tooltip(self, cr, text, center, width, height):
        p = self.palette
        point = self.points[self.selected]
        title, total = point_label(point['at'], True), f"{point['total']:,}"
        values = [(a, name(a), f'{v:,}') for a, v in point['values'].items() if v]
        values.sort(key=lambda row: -point['values'][row[0]])
        if self.comparison:
            prior = self.comparison[self.selected]
            values.append(('prior', point_label(prior['at'][:10], True), f"{prior['total']:,}"))
        content = max([text.width(title, True) + text.width(total, True) + 52] +
                      [text.width(label) + text.width(value) + 56 for _, label, value in values])
        w = min(max(198, content), width - 12)
        pitch = min(24, (height - 49) / max(1, len(values)))
        h = 43 + len(values) * pitch
        x = center + 16 if center < width / 2 else center - w - 16
        x = max(6, min(width - w - 6, x))
        y = max(2, min(8, height - h - 2))
        color(cr, '#000000', 0.12)
        rect(cr, x - 1, y + 3, w + 2, h + 2, 10)
        cr.fill()
        color(cr, p['top'])
        rect(cr, x, y, w, h, 10)
        cr.fill_preserve()
        color(cr, p['line'])
        cr.set_line_width(1)
        cr.stroke()
        text(title, x + 14, y + 21, 'ink', bold=True)
        text(total, x + w - 14, y + 21, 'ink', 1, True)
        for i, (agent, label, value) in enumerate(values):
            cy = y + 34 + (i + 0.5) * pitch
            color(cr, p.get(agent, p['accent']))
            cr.arc(x + 18, cy, 3.5, 0, math.tau)
            cr.fill()
            text(label, x + 29, cy, 'secondary')
            text(value, x + w - 14, cy, 'secondary', 1)
