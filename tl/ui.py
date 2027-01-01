"""Native TokenLens dashboard. All queries and manual scans run off the GTK thread."""
import base64
import os
import subprocess
import sys
import threading
import weakref
from datetime import date, timedelta
from functools import lru_cache
from pathlib import Path
from time import monotonic

import gi
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from . import __version__, dashboard, updates
from .dashboard import fmt, fmt_full
from .icons import AGENT_ICONS
from .plots import DARK, LIGHT, Activity, Timeline, composition, dot, glyph, point_label
from .report import AGENT_NAMES, model_sessions, name, pct, summarize

ASSETS = Path(__file__).resolve().parent
PAGES = ('Overview', 'Models', 'Sessions')
PAGE_SIZE = 50
THEMES = {'System': Adw.ColorScheme.DEFAULT, 'Light': Adw.ColorScheme.FORCE_LIGHT,
          'Dark': Adw.ColorScheme.FORCE_DARK}
SPLIT = {'input': 'Fresh input', 'cache_read': 'Cache reads',
         'cache_write': 'Cache writes', 'output': 'Output'}
DAY = timedelta(days=1)
CENTER = Gtk.Align.CENTER
START = Gtk.Align.START
END = Gtk.Align.END


def _theme_file():
    if sys.platform == 'win32':
        from .discover import windows_data_dir
        return Path(windows_data_dir()) / 'appearance'
    config = os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config'
    return Path(config) / 'tokenlens' / 'appearance'


def preferred_theme():
    try:
        return THEMES.get(_theme_file().read_text(encoding='utf-8').strip(), THEMES['System'])
    except (OSError, UnicodeError):
        return THEMES['System']


def box(*children, gap=0, vertical=False, classes=(), **props):
    row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL,
                  spacing=gap, css_classes=list(classes), **props)
    for child in children:
        row.append(child)
    return row


def column(*children, **kwargs):
    return box(*children, vertical=True, **kwargs)


def label(value, *classes, right=False, clip=False, **props):
    item = Gtk.Label(label=str(value), xalign=1 if right else 0, css_classes=list(classes),
                     **props)
    if clip:
        item.set_ellipsize(Pango.EllipsizeMode.END)
        item.set_tooltip_text(str(value))
    return item


def handler(method, *args, forward=False, **kwargs):
    """GTK owns signal handlers. Do not let one hold the entire window alive."""
    ref = weakref.WeakMethod(method)

    def invoke(*signal):
        if (fn := ref()) is not None:
            return fn(*(signal if forward else args), **kwargs)

    return invoke


def button(content, callback, tip=None, *classes, **props):
    item = Gtk.Button(css_classes=['flat', *classes], **props)
    if isinstance(content, str):
        item.set_label(content)
    else:
        item.set_child(content)
    if tip:
        item.set_tooltip_text(tip)
    item.connect('clicked', lambda *_: callback())
    return item


def icon(symbol, size=16):
    return Gtk.Image(icon_name=symbol + '-symbolic', pixel_size=size)


def action(symbol, tip, callback):
    return button(icon(symbol), callback, tip, 'small-button', valign=CENTER)


def spacer():
    return Gtk.Box(hexpand=True)


def rule(vertical=False, margin=0):
    orientation = Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL
    sep = Gtk.Separator(orientation=orientation, css_classes=['rule'])
    if vertical:
        sep.set_margin_top(margin)
        sep.set_margin_bottom(margin)
    else:
        sep.set_margin_start(margin)
        sep.set_margin_end(margin)
    return sep


def clear(container):
    while (child := container.get_first_child()) is not None:
        container.remove(child)


def discard_popover(popover, menu):
    # Drop buttons that refer back to this transient popover in their actions.
    popover.set_child(None)
    menu.set_popover(None)


@lru_cache(maxsize=12)
def _texture(agent):
    return Gdk.Texture.new_from_bytes(GLib.Bytes.new(base64.b64decode(AGENT_ICONS[agent])))


def logo(agent, size=24):
    if agent in AGENT_ICONS:
        return Gtk.Image(paintable=_texture(agent), pixel_size=size)
    return icon('application-x-executable', size)


def tooltip(widget, message):
    widget.set_tooltip_text(message)
    return widget


def when_scanned(data):
    age = data.get('last_scan_age_s')
    if age is None:
        return 'Not scanned'
    if any(s['state'] == 'missing' or s.get('scan_status') not in (None, 'ok') for s in data['sources']):
        return 'Scan incomplete'
    states = {s['state'] for s in data['sources']}
    if 'stale' in states and states.intersection(('fresh', 'changed')):
        return 'Scan incomplete'
    if age < 60:
        return 'Updated just now'
    if age < 3600:
        return f'Updated {int(age / 60)}m ago'
    if age < 86400:
        return f'Updated {int(age / 3600)}h ago'
    return f'Updated {int(age / 86400)}d ago'


def range_label(start, end):
    if start == end:
        return f'{end:%a, %b} {end.day}, {end.year}'
    a = f'{start:%b} {start.day}'
    if start.year != end.year:
        a += f', {start.year}'
    b = f'{end:%b} {end.day}' if start.month != end.month else str(end.day)
    return f'{a} – {b}, {end.year}'


def short_date(day):
    return point_label(day)


def generated(row):
    return row['output'] + (row['reasoning'] if row['agent'] == 'opencode' else 0)


def event_count(row):
    units = {'codex': ('request', 'requests'), 'zcode': ('request', 'requests'),
             'claude': ('request', 'requests'), 'deepseek': ('request', 'requests'),
             'gemini': ('request', 'requests'), 'qwen': ('request', 'requests'),
             'pi': ('request', 'requests'), 'goose': ('request', 'requests'),
             'continue': ('request', 'requests'), 'sdk': ('request', 'requests'),
             'cline': ('record', 'records'), 'roo': ('record', 'records'),
             'hermes': ('batch', 'batches'), 'opencode': ('update', 'updates')}
    singular, plural = units.get(row['agent'], ('event', 'events'))
    count = row['events']
    return f'{count:,} {singular if count == 1 else plural}'


def session_label(value):
    if len(value) <= 20:
        return value
    short = value.removeprefix('local-').removeprefix('sess_')
    return f'{short[:7]}…{short[-6:]}'


class DashboardWindow(Adw.ApplicationWindow):
    def __init__(self, app, db_path=None, *, days=30, agent=None):
        super().__init__(application=app, title='TokenLens', default_width=1152,
                         default_height=774, width_request=360, height_request=390)
        self.add_css_class('tokenlens')
        self.db_path = db_path
        self.data = self.view = self.view_agent = self.end = None
        self.agent = agent
        self.days = days
        self.chart_origin = None
        self.page = PAGES[0]
        self.query = ''
        self.model_filter = None
        self.descending = True
        self.sort = 'Tokens'
        self.offset = 0
        self.loading = self.switching_range = self.closed = False
        self.active_scan = None
        self.pending = None
        self.update_dialog = self.update_content = self.update_request = None
        self.retry_scan_at = 0
        self.narrow = self.small = self.tiny = False
        self.stacked = self.comparing = False
        self.timeline = self.legend = None
        self.style = Adw.StyleManager.get_default()
        self.style.set_color_scheme(preferred_theme())
        self.provider = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_display(self.get_display(), self.provider,
                                                 Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.css = (ASSETS / 'style.css').read_text(encoding='utf-8')
        self._theme()
        self.theme_id = self.style.connect('notify::dark', self._theme)
        self.toast = Adw.ToastOverlay()
        self.root = column()
        self.split = Adw.OverlaySplitView(content=self.root, sidebar=self._sidebar(),
                                          min_sidebar_width=224, max_sidebar_width=270,
                                          sidebar_width_fraction=0, sidebar_width_unit=Adw.LengthUnit.PX,
                                          show_sidebar=True)
        self.toast.set_child(self.split)
        self.set_content(self.toast)
        self.header = self._header()
        self.root.append(self.header)
        self.split.connect('notify::show-sidebar', handler(self._rail_visibility))
        self.controls = column()
        self.root.append(self.controls)
        self.banner = Adw.Banner(revealed=False, button_label='Data sources')
        self.banner.connect('button-clicked', handler(self._banner_action))
        self.root.append(self.banner)
        self.table_controls = column()
        self.root.append(self.table_controls)
        self.scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                                        vexpand=True, propagate_natural_height=False)
        self.body = column(margin_top=23, margin_bottom=24)
        self.clamp = Adw.Clamp(maximum_size=1380, tightening_threshold=1150, child=self.body)
        self.scroll.set_child(self.clamp)
        self.root.append(self.scroll)
        self.page_count = label('', 'subtle', hexpand=True)
        self.previous_page = action('go-previous', 'Previous results', handler(self._turn_page, -1))
        self.next_page = action('go-next', 'Next results', handler(self._turn_page, 1))
        self.paging_controls = box(self.page_count, self.previous_page, self.next_page,
                                   gap=8, margin_top=6, margin_bottom=6)
        self.pager = column(rule(), Adw.Clamp(maximum_size=1380, tightening_threshold=1150,
                                              child=self.paging_controls), visible=False)
        self.root.append(self.pager)
        self.search = Gtk.SearchEntry(hexpand=True, search_delay=120)
        self.search.connect('search-changed', handler(self._search, forward=True))
        self.search.connect('stop-search', lambda search: search.set_text(''))
        self._layout(0)
        for boundary, level in ((1040, 1), (850, 2), (590, 3)):
            # Keep the date and window controls reachable with GNOME Large Text.
            condition = f'max-width: {boundary}px or max-width: {boundary}sp'
            bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse(condition))
            bp.connect('apply', handler(self._layout, level))
            bp.connect('unapply', handler(self._layout, 0))
            self.add_breakpoint(bp)
        self._actions(app)
        self.connect('close-request', DashboardWindow._close)
        self.timer = GLib.timeout_add_seconds(dashboard.REFRESH_S, self._tick)
        self.body.append(Gtk.Spinner(spinning=True, width_request=32, height_request=32,
                                     halign=CENTER, margin_top=100))
        self.reload()

    def _theme(self, *_):
        self.p = DARK if self.style.get_dark() else LIGHT
        variables = ''.join(f'--{key}: {value};' for key, value in self.p.items())
        self.provider.load_from_string(':root {' + variables + '}\n' + self.css)
        if self.data:
            self._status()
            self._render()

    def _choose_theme(self, choice):
        self.style.set_color_scheme(THEMES[choice])
        try:
            path = _theme_file()
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            GLib.file_set_contents(str(path), choice.encode())
        except (GLib.Error, OSError):
            self.notify_user('Could not save the theme. It will apply for this session.')

    def _actions(self, app):
        actions = {
            'sidebar': (['<Control>b'], self._toggle_rail),
            'refresh': (['<Control>r', 'F5'], handler(self.reload, scan=True)),
            'copy-summary': (['<Control><Shift>c'], self._copy_summary),
            'sources': (['<Control>i'], self._sources),
            'check-updates': ([], self._check_updates),
            'close': (['<Control>w', '<Control>q'], self.close),
            'find': (['<Control>f'], self._find),
            'previous': (['<Alt>Left'], handler(self._move, -1)),
            'next': (['<Alt>Right'], handler(self._move, 1)),
            'back-to-chart': (['<Alt>Up'], self._return_to_chart),
            'today': (['<Control>t'], lambda: self.select_range(1)),
        }
        for i, page in enumerate(PAGES, 1):
            actions[page.lower()] = ([f'<Control>{i}'], lambda page=page: self.select_page(page))
        for key, (keys, callback) in actions.items():
            act = Gio.SimpleAction.new(key, None)
            act.connect('activate', lambda *_args, fn=callback: fn())
            self.add_action(act)
            app.set_accels_for_action(f'win.{key}', keys)

    def _sidebar(self):
        mark = Gtk.Image.new_from_file(str(ASSETS / 'tokenlens.svg'))
        mark.set_pixel_size(28)
        brand = box(mark, label('TokenLens', 'brand', hexpand=True), gap=9,
                    margin_start=19, margin_end=12, height_request=60)
        self.hide_rail = action('sidebar-show', 'Hide sidebar', handler(self._dismiss_rail))
        brand.append(self.hide_rail)
        nav = column(gap=3, margin_start=12, margin_end=12, margin_top=13)
        self.tab_buttons = {}
        self.nav_counts = {}
        for page in PAGES:
            content = box(glyph(page), label(page, hexpand=True), gap=12)
            if page != 'Overview':
                self.nav_counts[page] = label('', 'count')
                content.append(self.nav_counts[page])
            tab = Gtk.ToggleButton(child=content, css_classes=['flat', 'nav'])
            if self.tab_buttons:
                tab.set_group(self.tab_buttons['Overview'])
            tab.set_active(page == self.page)
            tab.connect('clicked', handler(self.select_page, page))
            nav.append(tab)
            self.tab_buttons[page] = tab
        nav.append(rule(margin=8))
        nav.get_last_child().set_margin_top(16)
        nav.get_last_child().set_margin_bottom(12)
        nav.append(box(label('Agents', 'rail-title', hexpand=True), label('Tokens', 'rail-note'),
                       margin_start=10, margin_end=10, margin_bottom=5))
        self.agent_list = column(gap=3)
        self.agent_buttons = {}
        self.agent_counts = {}
        nav.append(self.agent_list)
        self._fill_agents(AGENT_NAMES)
        self.activity = Activity(handler(self._open_calendar_day, forward=True))
        self.activity_count = label('', 'rail-note')
        self.activity_block = column(box(label('Activity', 'rail-title', hexpand=True), self.activity_count),
                                     self.activity, gap=10, margin_start=9, margin_end=9,
                                     margin_top=26, margin_bottom=18, valign=END, vexpand=True)
        nav.append(self.activity_block)
        self.status = button(label('Reading cache', 'muted'), handler(self._sources),
                             'Data sources  ·  Ctrl+I', 'status', valign=CENTER, hexpand=True)
        self.refresh = action('view-refresh', 'Scan for new usage  ·  Ctrl+R', handler(self.reload, scan=True))
        footer = box(self.status, self.refresh, gap=4, margin_start=12, margin_end=13,
                     height_request=58)
        scroller = Gtk.ScrolledWindow(child=nav, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        return column(Gtk.WindowHandle(child=brand), scroller, rule(margin=20), footer, classes=['rail'])

    def _fill_agents(self, agents):
        keys = [None, *sorted(agents)]
        if list(self.agent_buttons) == keys:
            return
        clear(self.agent_list)
        self.agent_buttons.clear()
        self.agent_counts.clear()
        for agent in keys:
            count = label('', 'count', right=True)
            visual = logo(agent, 19) if agent else glyph('all', 19)
            title = name(agent) if agent else 'All agents'
            line = box(visual, label(title, clip=agent not in AGENT_NAMES, hexpand=True), count, gap=10)
            item = Gtk.ToggleButton(child=line, css_classes=['flat', 'agent'])
            if agent:
                item.set_group(self.agent_buttons[None])
            item.set_active(agent == self.agent)
            item.connect('clicked', handler(self.select_agent, agent))
            self.agent_buttons[agent] = item
            self.agent_counts[agent] = count
            self.agent_list.append(item)

    def _update_sidebar(self):
        detail = self.data['detail']
        totals = {}
        for row in detail['rows']:
            key = row['agent']
            totals[key] = totals.get(key, 0) + row['total']
        self._fill_agents(set(AGENT_NAMES) | set(totals))
        totals[None] = sum(totals.values())
        for agent, item in self.agent_buttons.items():
            amount = totals.get(agent, 0)
            title = name(agent) if agent else 'All agents'
            portion = f' · {pct(amount, totals[None])}' if agent and totals[None] else ''
            item.set_tooltip_text(f'{title} · {amount:,} tokens{portion}')
            self.agent_counts[agent].set_text(fmt(amount))
            item.set_active(agent == self.agent)
        for page, count in self.nav_counts.items():
            count.set_text(fmt_full(len(self.view[page.lower()])))
        selected = date.fromisoformat(detail['end']) if detail['days'] == 1 else None
        self.activity.update(self.data['calendar'], self.agent, selected, self.p)
        active = sum(v > 0 for v in self.activity.values)
        self.activity_count.set_text(f'{active} active day' + ('' if active == 1 else 's'))
        self.activity_count.set_tooltip_text('Days with usage in the last 13 calendar weeks')
        self.activity_block.set_visible(bool(self.data['last_scan'] or active))

    def _rail_visibility(self):
        self.rail_button.set_visible(self.narrow or not self.split.get_show_sidebar())
        self._agent_title()

    def _dismiss_rail(self):
        if self.split.get_collapsed():
            self.split.set_show_sidebar(False)

    def _toggle_rail(self):
        self.split.set_show_sidebar(not self.split.get_show_sidebar())

    def _header(self):
        self.rail_button = action('sidebar-show', 'Toggle sidebar  ·  Ctrl+B', handler(self._toggle_rail))
        self.page_title = label(self.page, 'page-title', clip=True)
        self.agents = Gtk.MenuButton(css_classes=['flat', 'chooser'], valign=CENTER,
                                    tooltip_text='Filter by agent')
        self.agents.set_create_popup_func(self._agent_popup)
        self.menu = Gtk.MenuButton(icon_name='open-menu-symbolic', css_classes=['flat', 'main-menu'],
                                   tooltip_text='TokenLens menu', valign=CENTER, primary=True)
        self.menu.set_popover(self._menu())
        self.start_controls = Gtk.WindowControls(side=Gtk.PackType.START)
        self.end_controls = Gtk.WindowControls(side=Gtk.PackType.END)
        self.title_group = box(self.rail_button, self.page_title, self.agents, gap=10, valign=CENTER)
        self.filter_slot = box(valign=CENTER)
        self.head = box(self.start_controls, self.title_group, spacer(), self.filter_slot,
                        self.menu, self.end_controls, gap=10, classes=['bar'])
        return Gtk.WindowHandle(child=self.head)

    def _menu(self):
        pop = Gtk.Popover(has_arrow=False, halign=END)
        content = column(gap=2, width_request=245)
        pop.set_child(content)
        for text, sym, shortcut, fn in (
            ('Scan now', 'view-refresh', 'Ctrl+R', handler(self.reload, scan=True)),
            ('Data sources', 'drive-harddisk', 'Ctrl+I', self._sources),
            ('Copy summary', 'edit-copy', '⇧ Ctrl+C', self._copy_summary),
            ('Export CSV…', 'document-save-as', '', self._export),
            ('Check for updates…', 'software-update-available', '', self._check_updates),
        ):
            line = box(icon(sym), label(text, hexpand=True), label(shortcut, 'muted', 'caption'), gap=10)
            content.append(button(line, lambda fn=fn: (pop.popdown(), fn()), None, 'option'))
        if sys.platform == 'win32':
            line = box(icon('preferences-system-notifications'), label('Start system tray'), gap=10)
            content.append(button(line, lambda: (pop.popdown(), self._start_tray()), None, 'option'))
        content.append(rule())
        themes = box(gap=4, homogeneous=True, classes=['period'], margin_top=6)
        for text, mode in THEMES.items():
            option = Gtk.ToggleButton(label=text)
            if themes.get_first_child():
                option.set_group(themes.get_first_child())
            option.set_active(mode == self.style.get_color_scheme())
            option.connect('clicked', lambda _b, choice=text: self._choose_theme(choice))
            themes.append(option)
        content.append(themes)
        return pop

    def _start_tray(self):
        from .win32 import tray_running
        if tray_running(self.db_path):
            self.notify_user('TokenLens is already in the system tray.')
            return
        try:
            subprocess.Popen(dashboard.cli_command('tray'), cwd=dashboard.ROOT,
                             creationflags=subprocess.CREATE_NO_WINDOW)
        except OSError:
            self.notify_user('Could not start the system tray.')
        else:
            self.notify_user('Starting TokenLens in the system tray')

    def _layout(self, level):
        self.narrow, self.small, self.tiny = level >= 1, level >= 2, level >= 3
        for cls, enabled in (('tight', self.narrow), ('compact-layout', self.small),
                             ('tiny', self.tiny)):
            (self.root.add_css_class if enabled else self.root.remove_css_class)(cls)
        self.pad = 16 if self.tiny else (22 if self.small else 32)
        if self.split.get_collapsed() != self.narrow:
            self.split.set_collapsed(self.narrow)
            self.split.set_show_sidebar(not self.narrow)
        self.hide_rail.set_visible(self.narrow)
        self.rail_button.set_visible(self.narrow or not self.split.get_show_sidebar())
        self._agent_title()
        for controls in (self.start_controls, self.end_controls):
            controls.set_decoration_layout(':close' if self.tiny else None)
        self.head.set_size_request(-1, 50 if self.small else 60)
        self.head.set_spacing(4 if self.tiny else 7)
        self.title_group.set_spacing(5 if self.small else 9)
        for child in (self.body, self.paging_controls):
            child.set_margin_start(self.pad)
            child.set_margin_end(self.pad)
        self._filters()
        if self.data:
            self._render()

    def _filters(self):
        clear(self.controls)
        clear(self.filter_slot)
        previous = action('go-previous', 'Previous period  ·  Alt+Left', handler(self._move, -1))
        self.next = action('go-next', 'Next period  ·  Alt+Right', handler(self._move, 1))
        self.next.set_sensitive(bool(self.end))
        self.dates = Gtk.MenuButton(css_classes=['flat', 'date'], tooltip_text='Choose end date',
                                    valign=CENTER)
        self.dates.set_create_popup_func(self._calendar)
        self._date_title()
        dates = box(previous, self.dates, self.next, valign=CENTER)
        self.back_to_chart = action('go-up', 'Back to chart  ·  Alt+Up', handler(self._return_to_chart))
        self.back_to_chart.set_visible(self.chart_origin is not None)
        self.home_button = action('go-last', 'Return to current period', handler(self._current_period))
        self.home_button.set_visible(bool(self.end))
        self.period = box(classes=['period'], gap=2, valign=CENTER)
        self.ranges = {}
        for days, title in ((1, 'Day' if self.end else 'Today'), (7, '7 days'), (30, '30 days')):
            if self.tiny:
                title = f'{days}d'
            item = Gtk.ToggleButton(label=title)
            if self.period.get_first_child():
                item.set_group(self.period.get_first_child())
            item.set_active(self.days == days)
            item.connect('clicked', handler(self._period, days))
            self.ranges[days] = item
            self.period.append(item)
        if self.tiny:
            row = box(self.back_to_chart, dates, self.home_button, spacer(), self.period, gap=2)
        else:
            row = box(self.back_to_chart, dates, self.home_button, gap=6)
            if self.small:
                row.append(spacer())
            row.append(self.period)
        if self.small:
            row.set_margin_start(self.pad - 6)
            row.set_margin_end(self.pad)
            row.set_margin_top(10)
            row.set_margin_bottom(2)
            self.controls.append(row)
        else:
            self.filter_slot.append(row)

    def _current_period(self):
        self.select_range(self.days)

    def _period(self, days):
        self.select_range(days, self.end)

    def _calendar(self, menu):
        pop = Gtk.Popover(has_arrow=False)
        menu.set_popover(pop)
        end = self.end or date.today()
        picker = Gtk.Calendar()
        picker.select_day(GLib.DateTime.new_local(end.year, end.month, end.day, 12, 0, 0))
        def choose():
            selected = date.fromisoformat(picker.get_date().format('%Y-%m-%d'))
            if selected > date.today() or selected < date(1, 3, 2):
                self.notify_user('Choose today or a past date.')
                return
            pop.popdown()
            self.select_range(self.days, selected)
        pop.set_child(column(picker, box(button('Today', lambda: (pop.popdown(), self.select_range(self.days))),
                                         spacer(), button('Apply', choose, None, 'strong', 'accent')), gap=6))
        pop.connect('closed', discard_popover, menu)

    def _date_title(self):
        end = self.end or date.today()
        start = end - (self.days - 1) * DAY
        text = range_label(start, end)
        title = text
        if self.tiny:
            if start == end:
                title = short_date(str(end))
            else:
                last = str(end.day) if end.month == start.month else short_date(str(end))
                title = f'{start:%b} {start.day}–{last}'
        else:
            title = text.removesuffix(f', {end.year}') if start.year == end.year == date.today().year else text
        content = box(label(title, clip=True), gap=8)
        if not self.tiny:
            content.prepend(icon('x-office-calendar', 15))
        self.dates.set_child(content)
        self.dates.set_tooltip_text(f'{text} · Choose end date')

    def _agent_title(self):
        self.agents.set_visible(self.narrow or self.agent is not None or not self.split.get_show_sidebar())
        title = box(gap=6)
        if self.agent and not self.small:
            title.append(logo(self.agent, 18))
        title.append(label(name(self.agent) if self.agent else 'All agents', clip=True))
        title.append(icon('pan-down', 13))
        self.agents.set_child(title)

    def _agent_popup(self, menu):
        pop = Gtk.Popover(has_arrow=False, halign=END)
        menu.set_popover(pop)
        choices = column(width_request=168)
        pop.set_child(choices)
        agents = set(AGENT_NAMES)
        if self.data:
            agents.update(self.data['history'])
        for agent in [None, *sorted(agents)]:
            line = box(icon('view-grid', 20) if not agent else logo(agent, 20),
                       label(name(agent) if agent else 'All agents', hexpand=True), gap=10)
            if agent == self.agent:
                line.append(icon('object-select'))
            choices.append(button(line, lambda a=agent: (pop.popdown(), self.select_agent(a)), None, 'option'))
        pop.connect('closed', discard_popover, menu)

    def _move(self, direction):
        current = self.end or date.today()
        first = date(1, 3, 2)
        if direction < 0 and (current - first).days < self.days:
            self.notify_user('No earlier dates available.')
            return
        new_end = min(date.today(), current + self.days * DAY * direction)
        if new_end != (self.end or date.today()):
            self.select_range(self.days, new_end)

    def select_range(self, days, end=None):
        end = None if not end or end >= date.today() else end
        if (days, end) == (self.days, self.end):
            return
        if days != 1:
            self.chart_origin = None
            self.back_to_chart.set_visible(False)
        self.days, self.end = days, end
        self.ranges[days].set_active(True)
        if not self.tiny:
            self.ranges[1].set_label('Day' if end else 'Today')
        self.next.set_sensitive(bool(self.end))
        self.home_button.set_visible(bool(self.end))
        self._date_title()
        self.reload()

    def _open_calendar_day(self, day):
        self.select_page('Overview')
        self._inspect_day(day)

    def _inspect_day(self, day):
        if self.days != 1:
            self.chart_origin = (self.days, self.end)
        self.back_to_chart.set_visible(self.chart_origin is not None)
        self.select_range(1, day)

    def _return_to_chart(self):
        if self.chart_origin:
            self.select_page('Overview')
            self.select_range(*self.chart_origin)

    def select_agent(self, agent):
        self._dismiss_rail()
        if self.agent == agent:
            return
        self.agent = agent
        self.model_filter = None
        self._agent_title()
        self._back_to_top()
        if self.data:
            self._render()

    def select_page(self, page, *, model=None):
        self._dismiss_rail()
        if self.page == page and model is None:
            return
        self.page = page
        self.page_title.set_text(page)
        self.tab_buttons[page].set_active(True)
        self.query = ''
        self.search.set_text('')
        self.model_filter = model
        self.descending = True
        self.sort = 'Tokens'
        self._back_to_top()
        if self.data:
            self._render()

    def _back_to_top(self):
        self.offset = 0
        self.scroll.get_vadjustment().set_value(0)

    def _tick(self):
        if not self.loading:
            self.reload()
        return not self.closed

    def _set_switching_range(self, switching):
        if switching == self.switching_range:
            return
        self.switching_range = switching
        for widget in (self.body, self.table_controls, self.pager):
            widget.set_sensitive(not switching)
            widget.set_opacity(0.45 if switching else 1)

    def _close(self, *_):
        self.closed = True
        self.update_request = None
        if self.update_dialog is not None:
            self.update_dialog.force_close()
        self.update_dialog = self.update_content = None
        # Explicitly release the popover actions and lazy factories, which
        # otherwise keep their parent widgets and the usage snapshot alive.
        self.menu.get_popover().set_child(None)
        self.agents.set_create_popup_func(None)
        self.dates.set_create_popup_func(None)
        for key in self.list_actions():
            self.remove_action(key)
        self.data = self.view = None
        GLib.source_remove(self.timer)
        self.style.disconnect(self.theme_id)
        Gtk.StyleContext.remove_provider_for_display(self.get_display(), self.provider)
        return False

    def reload(self, scan=False, force=False, *, automatic=False):
        if self.closed:
            return
        days, end = self.days, self.end
        if self.data:
            detail = self.data['detail']
            self._set_switching_range(days != detail['days'] or str(end or date.today()) != detail['end'])
        if self.loading:
            # Repeated shortcuts are covered by the running scan. A full
            # rescan can still upgrade an incremental one, and cache reads
            # must still pick up new dates or a tray update.
            if scan and self.active_scan and (not force or self.active_scan == 'full'):
                return
            # Coalesce rapid period changes. A completed old query can never
            # paint numbers under a newer range label.
            self.pending = (scan or bool(self.pending and self.pending[0]),
                            force or bool(self.pending and self.pending[1]))
            return
        self.loading = True
        if scan:
            self.active_scan = 'full' if force else 'incremental'
            self.refresh.set_sensitive(False)
            self.refresh.set_child(Gtk.Spinner(spinning=True))
            self.status.set_child(label('Scanning…', 'status'))

        def read():
            error = data = None
            try:
                if scan:
                    error = dashboard.scan(self.db_path, force=force)
                data = dashboard.load_status(self.db_path, days=days, end=end, compact=True)
            except (OSError, subprocess.SubprocessError, RuntimeError, ValueError) as exc:
                print(f'TokenLens refresh failed: {exc}', file=sys.stderr)
                error = 'Could not load local usage. Try scanning again.'
            GLib.idle_add(self._loaded, data, error, scan, automatic)
        threading.Thread(target=read, daemon=True).start()

    def _scan_due(self, data):
        if monotonic() < self.retry_scan_at or not any(s['state'] != 'missing' for s in data['sources']):
            return False
        due = not data['last_scan'] or any(s['state'] in ('never scanned', 'stale') for s in data['sources'])
        if sys.platform != 'win32':
            # Allow a full refresh interval for the optional systemd timer.
            # A standalone dashboard still has to pick up new activity.
            return due or data['last_scan_age_s'] >= dashboard.SCAN_S + dashboard.REFRESH_S
        # Windows has no systemd timer. Only take over when the tray is off.
        from .win32 import tray_running
        return (due or data['last_scan_age_s'] >= dashboard.SCAN_S) and not tray_running(self.db_path)

    def _loaded(self, data, error, scanned, automatic=False):
        self.loading = False
        self.active_scan = None
        if scanned:
            # A failed scanner may leave the cache timestamp unchanged. Limit
            # automatic retries even if another range supersedes this report.
            self.retry_scan_at = monotonic() + dashboard.SCAN_S if error else 0
            if sys.platform == 'win32':
                from .win32 import refresh_tray
                refresh_tray(self.db_path)
        if self.closed:
            return False
        if self.pending:
            task, self.pending = self.pending, None
            self.reload(*task)
            return False
        if not self.refresh.get_sensitive():
            self.refresh.set_child(icon('view-refresh'))
            self.refresh.set_sensitive(True)
        # Commit the page change only with a successful report. A failed
        # request leaves both the visible rows and their offset intact.
        reset_page = self.switching_range and self.offset != 0
        if data and self.switching_range:
            self._back_to_top()
        self._set_switching_range(False)
        if data:
            new_detail = not self.data or self.data['detail'] != data['detail']
            new_calendar = not self.data or self.data['calendar'] != data['calendar']
            first_scan = not self.data or bool(self.data['last_scan']) != bool(data['last_scan'])
            # A new clock minute changes comparisons. Preserve table widgets
            # and focus if none of their underlying rows actually changed.
            if self.page == 'Overview':
                changed = new_detail or first_scan or self.data['generated_at'][:13] != data['generated_at'][:13]
            else:
                changed = reset_page or not self.data or self.data['detail']['rows'] != data['detail']['rows']
            if new_detail:
                self.view = None
            self.data = data
            self._date_title()
            self._status()
            if changed:
                self._render()
            elif new_detail or new_calendar or first_scan:
                self._summarize()
                self._update_sidebar()
            if not scanned and self._scan_due(data):
                self.reload(scan=True, automatic=True)
                return False
            if scanned and not error and not automatic:
                self.notify_user('Usage updated')
        elif self.data:
            # Restore the period of the last good report after a read failure.
            self.days = self.data['detail']['days']
            if self.days != 1:
                self.chart_origin = None
            last_end = date.fromisoformat(self.data['detail']['end'])
            self.end = last_end if last_end != date.today() else None
            self._filters()
            self._status()
        else:
            self.status.set_child(label('Unavailable', 'warning'))
            clear(self.body)
            self.body.append(self._empty('Could not read usage', 'Check your local cache and try again.'))
        if error:
            self.banner.set_button_label('Data sources')
            self.banner.set_title(error)
            self.banner.set_revealed(True)
        return False

    def _banner_action(self):
        if self.banner.get_button_label() == 'Scan now':
            self.reload(scan=True)
        else:
            self._sources()

    def _status(self):
        data = self.data
        stale = data['stale'] or any(s['scan_status'] not in ('ok', None) for s in data['sources'])
        self.status.set_child(box(dot(self.p['warning' if stale else 'accent'], 7),
                                  label(when_scanned(data), 'warning' if stale else 'secondary'), gap=8))
        warning = None
        can_scan = False
        if any(s['state'] == 'missing' for s in data['sources']):
            warning = 'A source is unavailable. Showing its last saved usage.'
        elif any(s['state'].startswith('scan ') for s in data['sources']):
            warning = 'The last scan was incomplete. Check the affected sources.'
        elif data['last_scan'] and stale:
            warning = 'Usage may be out of date.'
            can_scan = True
        elif data['last_scan'] and any(s['state'] == 'never scanned' for s in data['sources']):
            warning = 'A new source is ready to scan.'
            can_scan = True
        self.banner.set_button_label('Scan now' if can_scan else 'Data sources')
        self.banner.set_title(warning or '')
        self.banner.set_revealed(bool(warning))

    def notify_user(self, message):
        self.toast.add_toast(Adw.Toast(title=message, timeout=2))

    def _summarize(self):
        if self.view is None or self.view_agent != self.agent:
            self.view = summarize(self.data['detail'], self.agent)
            self.view_agent = self.agent

    def _render(self):
        self._summarize()
        self._update_sidebar()
        self.timeline = self.legend = self.total_button = None
        self.prior_key = self.change_caption = None
        self.compare_button = self.bars_button = None
        was_searching = self.search.get_focus_child() is not None
        if self.search.get_parent():
            self.search.get_parent().remove(self.search)
        clear(self.table_controls)
        clear(self.body)
        self.table_header = self.clear_model = self.sort_dropdown = self.reverse_sort = None
        self.sort_buttons = {}
        self.body.set_margin_top(19 if self.page == 'Overview' else 1)
        if self.page != 'Overview':
            self._table()
            if was_searching:
                self.search.grab_focus()
            return
        self.rows = self.table_title = self.table_count = None
        self.pager.set_visible(False)
        if not self.data['last_scan'] and not self.view['total']:
            self.body.append(self._empty('No usage scanned yet',
                                        'Scan local Codex, Hermes, OpenCode and ZCode activity to get started.'))
            return
        if not self.view['total']:
            self.body.append(self._empty('No usage in this period',
                                        'Select another date range or check your local data sources.'))
            return
        self._overview()

    def _empty(self, title, message):
        actions = box(gap=6 if self.small else 12, halign=CENTER, vertical=self.small)
        if self.agent:
            actions.append(button('All agents', handler(self.select_agent, None), None, 'strong'))
        if self.end or self.days != 30:
            actions.append(button('Last 30 days', handler(self.select_range, 30), None, 'strong'))
        else:
            actions.append(button('Data sources', handler(self._sources), None, 'strong'))
        actions.append(button('Scan now', handler(self.reload, scan=True), None, 'strong', 'accent'))
        return column(icon('x-office-calendar', 36), label(title, 'empty-title', halign=CENTER),
                      label(message, 'muted', wrap=True, justify=Gtk.Justification.CENTER,
                            max_width_chars=48, halign=CENTER), actions, gap=14,
                      margin_top=90, margin_bottom=32)

    def _headline(self):
        view, detail = self.view, self.data['detail']
        amount = fmt(view['total'])
        self.total_button = button(label(amount, 'main-value'),
                                   handler(self._copy, str(view['total']), 'Token count copied'),
                                   f"{view['total']:,} tokens · Click to copy", 'total', halign=START)
        title = box(self.total_button, label('tokens', 'unit', valign=END, margin_bottom=7),
                    gap=6 if self.tiny else 10)
        headline = column(title, gap=3, hexpand=True, valign=CENTER)
        previous = view['previous']
        if previous:
            delta = (view['total'] / previous - 1) * 100
            period = 'previous day' if self.days == 1 else f'previous {self.days} days'
            if detail['previous_until']:
                period = f"yesterday at {detail['previous_until'][11:]}"
            if delta >= 1000:
                change = f"{view['total'] / previous:,.1f}×"
            else:
                arrow = '↗' if delta > 0 else '↘' if delta < 0 else ''
                change = f'{arrow} {abs(delta):.1f}%'.strip()
            self.change_caption = label(f'vs {period}', 'muted', 'caption', clip=True)
            self.prior_key = box(glyph('prior', 19),
                                 label('Previous' if self.tiny else period.capitalize(),
                                       'muted', 'caption', clip=True),
                                 label(fmt(previous), 'change'), gap=6, classes=['prior-key'])
            comparison = box(label(change, 'change'), self.change_caption, self.prior_key, gap=6)
            headline.append(tooltip(comparison, f'{period.capitalize()} · {previous:,} tokens'))
        elif self.agent:
            total = sum(row['total'] for row in detail['rows'])
            headline.append(label(f"{pct(view['total'], total)} of all tokens", 'muted', 'caption', clip=True))
        else:
            headline.append(label('Hourly usage' if self.days == 1 else 'Daily usage', 'muted', 'caption'))
        self.compare_button = Gtk.ToggleButton(css_classes=['flat', 'compare'],
                                               tooltip_text='Compare with the previous period')
        content = box(glyph('compare', 17), gap=7)
        if not self.small:
            content.append(label('Compare'))
        self.compare_button.set_child(content)
        comparable = previous > 0 and previous == sum(p['total'] for p in view['previous_points'])
        self.compare_button.set_visible(comparable)
        self.compare_button.set_active(self.comparing and comparable)
        self.compare_button.connect('toggled', handler(self._change_chart, forward=True))
        modes = box(classes=['period', 'modes'], gap=2)
        line = Gtk.ToggleButton(child=glyph('trend', 16), tooltip_text='Total usage over time')
        self.bars_button = Gtk.ToggleButton(child=glyph('bars', 16), tooltip_text='Stacked bars by agent')
        self.bars_button.set_group(line)
        (self.bars_button if self.stacked else line).set_active(True)
        self.bars_button.connect('toggled', handler(self._change_chart, forward=True))
        modes.append(line)
        modes.append(self.bars_button)
        choices = box(self.compare_button, modes, gap=6 if self.small else 12, valign=CENTER)
        if self.tiny:
            # Give the comparison a full line even when the total is very long.
            title.set_hexpand(True)
            headline.remove(title)
            headline.prepend(box(title, choices, gap=5))
            return headline
        return box(headline, choices, gap=6)

    def _change_chart(self, source):
        if source is self.compare_button:
            self.comparing = source.get_active()
        elif source is self.bars_button:
            self.stacked = source.get_active()
        if self.timeline is not None:
            comparison = None
            if self.compare_button.get_active():
                comparison = self.view['previous_points'][:len(self.timeline.points)]
            if self.prior_key is not None:
                self.prior_key.set_visible(bool(comparison))
                self.change_caption.set_visible(not comparison)
            self.timeline.change(self.stacked, comparison)
            self.legend.set_visible(self.stacked and len(self.view['agents']) > 1)

    def _stats(self):
        view = self.view
        stats = []
        if not self.end:
            if self.days > 1:
                today = view['points'][-1]['total']
                stats.append(('Today', fmt(today), f'{today:,} tokens since local midnight',
                              handler(self._inspect_day, date.today())))
            stats.append(('Last 60 min', fmt(view['last60']),
                          f"{view['last60']:,} tokens in the last 60 minutes", None))
        if self.days > 1:
            avg = round(view['total'] / self.days)
            stats.append(('Daily average', fmt(avg), f'{avg:,} tokens including days with no usage', None))
        if self.days == 1 or self.end:
            best = max(view['points'], key=lambda row: row['total'])
            can_open = self.days > 1
            time = point_label(best['at'])
            stats.append((f'Peak · {time}', fmt(best['total']),
                          f"{point_label(best['at'], True)} · {best['total']:,} tokens",
                          handler(self._inspect_day, date.fromisoformat(best['at'])) if can_open else None))
        stats.append(('Sessions', fmt_full(len(view['sessions'])), 'Browse sessions in this period',
                      handler(self.select_page, 'Sessions')))
        items = []
        for title, value, tip, callback in stats:
            heading = box(label(title, 'stat-name', clip=True), gap=5)
            if callback:
                heading.append(icon('go-next', 10))
            block = column(heading, label(value, 'secondary-value'), gap=5)
            if callback:
                item = button(block, callback, tip, 'stat')
            else:
                item = tooltip(column(block, classes=['stat']), tip)
            items.append(item)
        if self.tiny and len(items) == 4:
            return column(box(*items[:2], homogeneous=True), box(*items[2:], homogeneous=True),
                          gap=3, classes=['stats'])
        return box(*items, homogeneous=True, classes=['stats'])

    def _overview(self):
        self.body.set_spacing(0)
        self.body.append(self._headline())
        points = self.view['points']
        if self.days == 1 and not self.end:
            hour = int(self.data['generated_at'][11:13])
            points = points[:hour + 1]
        agents = [a['agent'] for a in self.view['agents']]
        self.timeline = Timeline(points, agents, self.p, handler(self._inspect_day, forward=True),
                                 height=186 if self.small else 150)
        self.timeline.set_vexpand(not self.small)
        self.timeline.set_margin_top(16)
        self.body.append(self.timeline)
        self.legend = Adw.WrapBox(child_spacing=4 if self.small else 12, align=0.5, margin_top=6)
        for agent in agents:
            entry = box(dot(self.p.get(agent, self.p['accent'])), label(name(agent)), gap=6)
            self.legend.append(button(entry, handler(self.select_agent, agent),
                                      f'Show {name(agent)} only', 'legend'))
        self.body.append(self.legend)
        self._change_chart(None)
        stats = self._stats()
        stats.set_margin_top(15 if self.small else 18)
        self.body.append(stats)
        if self.small:
            below = column(self._ranking(), rule(), self._breakdown(), gap=20)
        else:
            below = box(self._ranking(), self._breakdown(), gap=44)
        below.set_margin_top(18)
        self.body.append(below)

    def _ranking(self):
        # When there is just one model, ranking it against itself conveys
        # nothing. Offer its sessions directly with the model in context.
        sessions = len(self.view['models']) == 1
        key = 'sessions' if sessions else 'models'
        title = 'Top sessions' if sessions else 'Top models'
        link = button(box(label('View all'), icon('go-next', 12), gap=3),
                      handler(self.select_page, key.capitalize()), f'View all {key}', 'link')
        header = box(label(title, 'section', hexpand=True), link, height_request=30)
        rows = column(header, gap=2, hexpand=True, valign=START)
        first = label('Model', 'head-label', hexpand=True)
        if sessions:
            model = self.view['models'][0]
            first = button(label(model['model'], 'head-label', clip=True), handler(self._detail, model),
                           'Model details', 'model-link', hexpand=True, halign=START)
        rows.append(box(first,
                        label('Share', 'head-label', right=True, width_request=54, visible=not self.tiny),
                        label('Tokens', 'head-label', right=True, width_request=71),
                        gap=12, margin_top=10, margin_bottom=4))
        for row in self.view[key][:4]:
            agent = row['agent']
            title = row['session_id'] if sessions else row['model']
            if sessions:
                # Request counts are more useful than a list of near-identical IDs.
                hint = short_date(row['end']) if self.days > 1 else title[-6:]
                lead = box(label(event_count(row), 'agent-name', clip=True),
                           label(hint, 'muted', 'caption', clip=True), vertical=self.tiny,
                           gap=2 if self.tiny else 10, hexpand=True)
            else:
                lead = label(title, 'agent-name', hexpand=True, clip=True)
            share = label(pct(row['total'], self.view['total']), 'muted', right=True, width_request=54)
            amount = label(fmt(row['total']), 'metric', right=True, width_request=71)
            if self.tiny:
                share.add_css_class('caption')
                metrics = column(amount, share, gap=2)
            else:
                metrics = box(share, amount, gap=12)
            line = box(logo(agent, 21), lead, metrics, gap=12)
            tip = f"{name(agent)} · {title}\n{row['total']:,} tokens"
            rows.append(button(line, handler(self._detail, row), tip, 'row', 'ranking'))

        return rows

    def _breakdown(self):
        split, total = self.view['split'], self.view['total']
        info = button(glyph('info', 16), handler(self._accounting), 'How tokens are counted', 'small-button')
        header = box(label('Token breakdown', 'section', hexpand=True), info, gap=6, height_request=30)
        order = ('cache_read', 'input', 'output', 'cache_write')
        strip = composition({k: split[k] for k in order}, self.p)
        strip.set_margin_top(14)
        strip.set_margin_bottom(9)
        block = column(header, strip, valign=START)
        if not self.small:
            block.set_size_request(305, -1)
        for key in order:
            val = split[key]
            row = box(dot(self.p[key], 9), label(SPLIT[key], 'subtle', hexpand=True),
                      label(pct(val, total), 'muted', right=True, width_request=58),
                      label(fmt(val), 'metric', right=True, width_request=70),
                      height_request=39, gap=10)
            block.append(tooltip(row, f'{val:,} tokens · {pct(val, total)} of usage'))
        return block

    def _find(self):
        if self.page == 'Overview':
            self.select_page('Models')
        self.search.grab_focus()

    def _table(self):
        """Keep controls and column headers fixed while the result list scrolls."""
        models = self.page == 'Models'
        placeholder = 'Search models' if models else 'Search sessions'
        self.search.set_placeholder_text('Search' if self.tiny else placeholder)
        self.search.set_tooltip_text('Search by model or agent' if models else 'Search by session ID, model or agent')
        self.table_title = label('', 'subtle', 'caption', hexpand=True, clip=True)
        self.table_count = label('', 'metric', right=True)
        toolbar = box(self.search, gap=6 if self.tiny else 12, margin_top=18, margin_bottom=12)
        self.columns = [('Model' if models else 'Session', 0)]
        if not self.small:
            self.columns += [('Sessions' if models else 'Last used', 90), ('Fresh input', 98),
                             ('Cache', 76), ('Output', 79)]
        self.columns += [('Tokens', 86), ('', 14)]
        self.sort_buttons = {}
        self.sort_dropdown = None
        if self.small:
            titles = ['Tokens', 'Sessions' if models else 'Last used', 'Model' if models else 'Session',
                      'Agent', 'Fresh input', 'Cache', 'Output']
            self.sort_dropdown = Gtk.DropDown.new_from_strings(titles)
            self.sort_dropdown.set_selected(titles.index(self.sort))
            self.sort_dropdown.set_tooltip_text('Sort by')
            self.sort_dropdown.connect('notify::selected', handler(self._choose_sort, forward=True))
            self.reverse_sort = action('view-sort-descending', 'Reverse order', handler(self._reverse_sort))
            toolbar.append(box(self.sort_dropdown, self.reverse_sort, gap=3))
        else:
            by_agent = button(box(icon('view-sort-ascending', 15), label('Agent'), gap=5),
                              handler(self._sort, 'Agent'), 'Sort by agent', 'sort-agent')
            toolbar.append(by_agent)
            self.sort_buttons['Agent'] = by_agent
        controls = column(toolbar)
        if self.model_filter:
            self.clear_model = button(box(label(self.model_filter, clip=True), icon('window-close', 12), gap=8),
                                      handler(self._clear_model), 'Remove model filter', 'filter', halign=START)
            controls.append(self.clear_model)
        else:
            self.clear_model = None
        controls.append(box(self.table_title, self.table_count, gap=10, margin_bottom=12))
        self.table_header = self._cells([self._sort_button(i, title) if title else Gtk.Box()
                                         for i, (title, _) in enumerate(self.columns)])
        self.table_header.add_css_class('table-head')
        controls.append(self.table_header)
        controls.append(rule())
        controls.set_margin_start(self.pad)
        controls.set_margin_end(self.pad)
        self.table_controls.append(Adw.Clamp(maximum_size=1380, tightening_threshold=1150, child=controls))
        self.rows = column()
        self.body.append(self.rows)
        self._rows()

    def _cells(self, widgets):
        line = box(gap=6 if self.small else 10)
        for widget, (_, width) in zip(widgets, self.columns, strict=True):
            if width:
                widget.set_size_request(width, -1)
            else:
                widget.set_hexpand(True)
            line.append(widget)
        return line

    def _sort_button(self, index, title):
        content = box(label(title, 'head-label', right=index != 0), gap=4,
                      halign=END if index else START)
        item = button(content, handler(self._sort, title), f'Sort by {title.lower()}', 'sort')
        self.sort_buttons[title] = item
        return item

    def _update_sort(self):
        if self.reverse_sort:
            order = 'descending' if self.descending else 'ascending'
            self.reverse_sort.get_child().set_from_icon_name(f'view-sort-{order}-symbolic')
            self.reverse_sort.set_tooltip_text(f'{self.sort}, {order} · Reverse order')
        for title, item in self.sort_buttons.items():
            selected = title == self.sort
            (item.add_css_class if selected else item.remove_css_class)('current')
            content = item.get_child()
            if title == 'Agent':
                content.get_first_child().set_from_icon_name(
                    'view-sort-descending-symbolic' if selected and self.descending else 'view-sort-ascending-symbolic')
                continue
            child = content.get_first_child()
            if isinstance(child, Gtk.Image):
                content.remove(child)
            if selected:
                content.prepend(icon('go-down' if self.descending else 'go-up', 12))
            item.update_property([Gtk.AccessibleProperty.LABEL],
                                 [f"{title}, {'descending' if self.descending else 'ascending'}" if selected else title])

    def _clear_search(self):
        self.search.set_text('')

    def _search(self, search):
        if self.page == 'Overview' or not self.data or self.closed:
            return
        query = search.get_text().strip().casefold()
        if self.query != query:
            self.query = query
            self._back_to_top()
            self._rows()

    def _choose_sort(self, combo, _prop):
        order = combo.get_selected_item().get_string()
        if order != self.sort:
            self._sort(order)

    def _reverse_sort(self):
        self._sort(self.sort)

    def _sort(self, order):
        if order == self.sort:
            self.descending = not self.descending
        else:
            self.descending = order not in ('Model', 'Session', 'Agent')
        self.sort = order
        if self.sort_dropdown:
            choices = self.sort_dropdown.get_model()
            position = next(i for i in range(choices.get_n_items()) if choices.get_string(i) == order)
            if self.sort_dropdown.get_selected() != position:
                self.sort_dropdown.set_selected(position)
        self._back_to_top()
        self._rows()

    def _turn_page(self, direction):
        self.offset += direction * PAGE_SIZE
        self.scroll.get_vadjustment().set_value(0)
        self._rows()

    def _filtered_rows(self):
        rows = (model_sessions(self.data['detail'], self.agent, self.model_filter)
                if self.model_filter else self.view[self.page.lower()])
        if self.query:
            rows = [r for r in rows if self.query in ' '.join(
                (r['agent'], r.get('session_id', ''), *r['models'])).casefold()]
        if self.sort == 'Tokens' and self.descending:
            return rows
        key = {'Sessions': 'sessions', 'Model': 'model', 'Session': 'session_id', 'Agent': 'agent',
               'Last used': 'end', 'Tokens': 'total', 'Fresh input': 'input'}.get(self.sort)

        def sort_key(row):
            if self.sort == 'Cache':
                return row['cache_read'] + row['cache_write']
            if self.sort == 'Output':
                return generated(row)
            value = row[key]
            return value.casefold() if isinstance(value, str) else value

        return sorted(rows, key=sort_key, reverse=self.descending)

    def _rows(self):
        clear(self.rows)
        self._update_sort()
        models = self.page == 'Models'
        rows = self._filtered_rows()
        title = 'model' if models else 'session'
        count = f'{len(rows):,} {title}' + ('' if len(rows) == 1 else 's')
        if self.model_filter:
            count += ' using this model'
        self.table_title.set_text(count)
        self.table_title.set_tooltip_text(count)
        total = sum(r['total'] for r in rows)
        self.table_count.set_text(f'{fmt(total) if self.tiny else fmt_full(total)} tokens')
        self.table_count.set_tooltip_text(f'{total:,} tokens in these results')
        # Search, sorting and subtotals cover the entire selection. Only
        # construct widgets for one page, including when browsing long logs.
        last = max(0, (len(rows) - 1) // PAGE_SIZE) * PAGE_SIZE
        self.offset = max(0, min(self.offset, last))
        stop = min(len(rows), self.offset + PAGE_SIZE)
        self.pager.set_visible(len(rows) > PAGE_SIZE)
        self.page_count.set_text(f'{self.offset + 1:,}–{stop:,} of {len(rows):,}' if rows else '')
        self.previous_page.set_sensitive(self.offset > 0)
        self.next_page.set_sensitive(stop < len(rows))
        if not rows:
            self.rows.append(label('No matches' if self.query else 'No usage in this period',
                                   'section', halign=CENTER, margin_top=55))
            if self.query:
                self.rows.append(button('Clear search', handler(self._clear_search), None,
                                        'accent', halign=CENTER, margin_top=10))
            return
        for row in rows[self.offset:stop]:
            agent = row['agent']
            title = row['model'] if models else row['session_id']
            primary = title if models else ', '.join(row['models'])
            lead = column(label(primary, 'agent-name', clip=True), gap=2, valign=CENTER)
            if models:
                sub = name(agent)
                if self.small:
                    sub += f"  ·  {row['sessions']:,} session" + ('' if row['sessions'] == 1 else 's')
                lead.append(label(sub, 'muted', 'caption', clip=True))
            else:
                context = short_date(row['end']) if self.small else name(agent)
                identifier = label(session_label(title), 'muted', 'code', clip=True)
                identifier.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
                lead.append(box(label(context, 'muted', 'caption'), label('·', 'muted'),
                                identifier, gap=6))
            parts = [box(logo(agent, 23), lead, gap=11)]
            if not self.small:
                parts.append(label(fmt_full(row['sessions']) if models else short_date(row['end']),
                                   'subtle', right=True))
                for value in (row['input'], row['cache_read'] + row['cache_write'], generated(row)):
                    parts.append(tooltip(label(fmt(value), 'subtle', right=True), fmt_full(value)))
            parts.extend([label(fmt(row['total']), 'metric', right=True), icon('go-next', 13)])
            self.rows.append(button(self._cells(parts), handler(self._detail, row),
                                    f"{title}\n{row['total']:,} tokens", 'row', 'table-row'))

    def _model_sessions(self, row):
        self.agent = row['agent']
        self._agent_title()
        self.select_page('Sessions', model=row['model'])

    def _clear_model(self):
        self.model_filter = None
        self._back_to_top()
        self._render()

    def _dialog(self, title, content):
        dialog = Adw.Dialog(title=title, content_width=468)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(Adw.HeaderBar())
        content.set_margin_start(16 if self.small else 24)
        content.set_margin_end(16 if self.small else 24)
        content.set_margin_top(12)
        content.set_margin_bottom(24)
        scroller = Gtk.ScrolledWindow(child=content, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                      propagate_natural_height=True, max_content_height=530)
        toolbar.set_content(scroller)
        dialog.set_child(toolbar)
        dialog.connect('closed', lambda closed: closed.set_child(None))
        dialog.set_focus(toolbar.get_first_child())
        dialog.present(self)
        return dialog

    def _check_updates(self):
        if self.closed:
            return
        if self.update_dialog is not None:
            self.update_dialog.present(self)
            return
        self.update_content = column(gap=12)
        content = column(
            label(f'Installed version: {__version__}', 'strong', selectable=True, wrap=True),
            label('This check contacts GitHub only when requested. No usage data is sent.',
                  'muted', wrap=True),
            rule(), self.update_content, gap=12)
        self.update_dialog = self._dialog('Check for updates', content)
        self.update_dialog.connect('closed', handler(self._updates_closed, forward=True))
        self._start_update_check()

    def _updates_closed(self, dialog):
        if dialog is self.update_dialog:
            self.update_dialog = self.update_content = None

    def _start_update_check(self):
        if self.closed or self.update_content is None:
            return
        clear(self.update_content)
        self.update_content.append(box(
            Gtk.Spinner(spinning=True, valign=CENTER),
            label('Checking latest stable release…', wrap=True), gap=10))
        # Closing and reopening the dialog shares an in-flight check rather
        # than creating another network request or retaining a hidden dialog.
        if self.update_request is not None:
            return
        request = self.update_request = object()
        ref = weakref.ref(self)
        service = updates

        def loaded(release, comparison, upgrade, error):
            if (window := ref()) is not None:
                window._updates_loaded(request, release, comparison, upgrade, error)
            return GLib.SOURCE_REMOVE

        def read():
            release = upgrade = error = None
            comparison = 0
            try:
                release = service.check()
                comparison = release.compare_installed()
                if comparison > 0:
                    upgrade = service.upgrade_for(release)
            except service.UpdateError as exc:
                error = str(exc)
            except Exception:
                error = 'Could not check for updates. Please try again.'
            GLib.idle_add(loaded, release, comparison, upgrade, error)

        threading.Thread(target=read, daemon=True).start()

    def _updates_loaded(self, request, release, comparison, upgrade, error):
        if self.closed or request is not self.update_request:
            return
        self.update_request = None
        content = self.update_content
        if content is None:
            return
        clear(content)
        if error:
            content.append(label('Could not check for updates', 'section', wrap=True))
            content.append(label(error, 'muted', wrap=True))
            content.append(button('Retry', handler(self._start_update_check), None, 'suggested-action'))
            content.append(button('Open Releases', handler(self._open_update_url, updates.RELEASES_URL)))
            return
        state = ('Update available' if comparison > 0 else 'TokenLens is up to date'
                 if comparison == 0 else 'Your installed version is newer')
        content.append(label(state, 'section', wrap=True))
        content.append(label(f'Latest stable version: {release.version}', selectable=True, wrap=True))
        if comparison < 0:
            content.append(label('This installation is ahead of the latest stable release.', 'muted', wrap=True))
        if upgrade is not None:
            content.append(label(upgrade.instructions, 'muted', wrap=True))
            content.append(button(label(upgrade.label, wrap=True),
                                  handler(self._open_update_url, upgrade.url), None, 'suggested-action'))
            if upgrade.command:
                content.append(label(upgrade.command, 'monospace', selectable=True, wrap=True,
                                     wrap_mode=Pango.WrapMode.CHAR, max_width_chars=45))
                content.append(button('Copy command', handler(
                    self._copy, upgrade.command, 'Update command copied')))
        content.append(button('Release notes and checksums',
                              handler(self._open_update_url, release.page_url)))

    def _open_update_url(self, url):
        if self.closed:
            return
        ref = weakref.ref(self)

        def failed():
            if (window := ref()) is not None and not window.closed:
                window.notify_user('Could not open your browser. Try again or open GitHub Releases manually.')

        def opened(launcher, result):
            try:
                launcher.launch_finish(result)
            except GLib.Error:
                failed()

        try:
            launcher = Gtk.UriLauncher.new(url)
            launcher.launch(self, None, opened)
        except GLib.Error:
            failed()

    def _detail(self, row):
        is_session = 'session_id' in row
        agent = row['agent']
        title = ', '.join(row['models']) if is_session else row['model']
        identity = label(title, 'section', selectable=True, wrap=True,
                         wrap_mode=Pango.WrapMode.CHAR, max_width_chars=35, hexpand=True)
        info = box(label(name(agent), 'subtle'), label('·', 'muted'), label(event_count(row), 'subtle'), gap=6)
        if not is_session:
            info.append(label('·', 'muted'))
            info.append(label(f"{row['sessions']:,} session{'s' if row['sessions'] != 1 else ''}",
                              'subtle', clip=True))
        top = box(logo(agent, 34), column(identity, info, gap=4), gap=12)
        period = range_label(date.fromisoformat(row['start']), date.fromisoformat(row['end']))
        data = column(top, label(period, 'muted', wrap=True), rule(), gap=13)
        for key, title_text in [*SPLIT.items(), ('reasoning', 'Reasoning' if agent == 'opencode' else 'Including reasoning')]:
            data.append(box(label(title_text, 'muted', hexpand=True, wrap=True),
                            label(fmt_full(row[key]), 'strong', selectable=True), gap=12))
        if agent == 'opencode':
            data.append(label('OpenCode records reasoning separately from output.', 'muted', 'caption', wrap=True))
        data.append(rule())
        data.append(box(label('Total tokens', 'strong', hexpand=True),
                        label(fmt_full(row['total']), 'section', selectable=True)))
        if is_session:
            data.append(label(row['session_id'], 'code', 'muted', selectable=True, wrap=True,
                              wrap_mode=Pango.WrapMode.CHAR, max_width_chars=42))
            data.append(button('Copy session ID', lambda: self._copy(row['session_id'], 'Session ID copied'), None, 'accent'))
        else:
            data.append(button('View sessions', lambda: (dialog.close(), self._model_sessions(row)),
                               'Show usage for this model only', 'accent'))
        dialog = self._dialog('Session details' if is_session else 'Model details', data)

    def _accounting(self):
        content = column(gap=10)
        for title, text in (
            ('Fresh input', 'Input tokens outside the cache, including new prompts and context.'),
            ('Cache reads and writes', 'Cache reads reuse earlier input. Cache writes store new input for later use.'),
            ('Output', 'All generated tokens, including reasoning. OpenCode reports reasoning separately, so it is added once.'),
            ('Timing', 'Codex and ZCode use request events. Hermes batches land when they finish. OpenCode uses session creation and subsequent updates.'),
        ):
            content.append(label(title, 'strong'))
            content.append(label(text, 'subtle', wrap=True, max_width_chars=48, margin_bottom=8))
        self._dialog('How tokens are counted', content)

    def _sources(self):
        sources = self.data['sources'] if self.data else []
        content = column(label('TokenLens reads usage records locally. Your data stays on this device.',
                               'subtle', wrap=True, max_width_chars=52), gap=10)
        for agent in AGENT_NAMES:
            rows = [s for s in sources if s['agent'] == agent]
            content.append(rule())
            group = column(gap=5, hexpand=True)
            group.append(label(name(agent), 'section'))
            if not rows:
                group.append(label('No local source found', 'muted'))
            for source in rows:
                path = source['path'].replace(os.path.expanduser('~') + os.sep, '~' + os.sep, 1)
                state = source['state']
                text = {'fresh': 'Scanned', 'stale': 'Overdue', 'changed': 'New activity since scan',
                        'never scanned': 'Ready to scan', 'missing': 'Missing'}.get(state, state.capitalize())
                count = source['rows_seen']
                if count is not None:
                    unit = 'usage event' if agent == 'codex' else 'row'
                    text += f' · {count:,} {unit}{"s" if count != 1 else ""}'
                warning = state in ('missing', 'stale') or state.startswith('scan ')
                group.append(label(text, 'warning' if warning else 'subtle', wrap=True))
                group.append(label(path, 'caption', 'muted', wrap=True, selectable=True, max_width_chars=55,
                                   wrap_mode=Pango.WrapMode.CHAR))
                if source.get('error'):
                    group.append(label(source['error'], 'warning', wrap=True, max_width_chars=42))
            content.append(box(logo(agent, 29), group, gap=13))
        content.append(rule())
        actions = box(gap=12, homogeneous=True)
        content.append(actions)
        for title, force in (('Full rescan', True), ('Scan now', False)):
            actions.append(button(title, lambda force=force: (dialog.close(), self.reload(scan=True, force=force)),
                                  None, 'strong', 'subtle' if force else 'accent'))
        dialog = self._dialog('Data sources', content)

    def _copy(self, text, confirmation):
        self.get_clipboard().set(text)
        self.notify_user(confirmation)

    def _copy_summary(self):
        if self.switching_range:
            self.notify_user('Wait for the selected dates to load.')
        elif self.view:
            summary = dashboard.summary_text(self.data['detail'], self.view, self.agent, self.model_filter)
            self._copy(summary, 'Summary copied')

    def _export(self):
        if self.switching_range:
            self.notify_user('Wait for the selected dates to load.')
            return
        if not self.view:
            return
        detail = self.data['detail']
        chosen = self.agent
        csv_bytes = dashboard.csv_data(detail, chosen, self.model_filter)
        file_dialog = Gtk.FileDialog(title='Export token usage',
                                     initial_name=f"tokenlens-{chosen or 'all'}-{detail['end']}.csv")
        def saved(file, result):
            try:
                file.replace_contents_finish(result)
                self.notify_user('Usage exported')
            except GLib.Error:
                self.notify_user('Could not save the export.')
        def save(dialog, result):
            try:
                file = dialog.save_finish(result)
            except GLib.Error:
                return
            file.replace_contents_bytes_async(GLib.Bytes.new(csv_bytes), None, False,
                                              Gio.FileCreateFlags.PRIVATE, None, saved)
        file_dialog.save(self, None, save)


def launch(db_path=None, *, days=None, agent=None):
    GLib.set_prgname('tokenlens')
    GLib.set_application_name('TokenLens')
    Gtk.Window.set_default_icon_name('tokenlens')
    flags = (Gio.ApplicationFlags.NON_UNIQUE if sys.platform == 'win32'
             else Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
    app = Adw.Application(application_id='io.github.sauucee.TokenLens', flags=flags)

    def present(period, selected):
        # A plain activation keeps the current page and its filters.
        window = app.get_active_window()
        if not window:
            window = DashboardWindow(app, db_path, days=period or 30, agent=selected)
        elif period or selected:
            if dialog := window.get_visible_dialog():
                dialog.close()
            window.select_page('Overview')
            window.select_agent(selected)
            if window.days == (period or 30) and not window.end:
                window.reload()
            else:
                window.select_range(period or 30)
        else:
            window.reload()
        window.present()
        return False

    if sys.platform == 'win32':
        from .win32 import dashboard_instance

        def readable_font(_):
            # GTK can inherit an 8 pt menu font on Windows. Preserve larger
            # accessibility settings and allow GTK to scale with monitor DPI.
            settings = Gtk.Settings.get_default()
            font = Pango.FontDescription.from_string(settings.props.gtk_font_name)
            if not font.get_size_is_absolute() and font.get_size() < 10.5 * Pango.SCALE:
                font.set_size(round(10.5 * Pango.SCALE))
                settings.props.gtk_font_name = font.to_string()

        def refresh():
            if window := app.get_active_window():
                window.reload()

        app.connect('startup', readable_font)
        app.connect('activate', lambda _: present(days, agent))
        # Win32 forwards only the selected range and agent. Defer work until
        # GTK can safely handle it outside the native window procedure.
        with dashboard_instance(lambda d, a: GLib.idle_add(present, d, a),
                                lambda: GLib.idle_add(refresh), db_path=db_path,
                                days=days, agent=agent) as primary:
            return app.run(['tokenlens']) if primary else 0

    def command_line(application, command):
        args = command.get_arguments()[1:]
        if len(args) != 2 or args[0] not in ('0', '1', '7', '30') or args[1] not in ('', *AGENT_NAMES):
            return 2
        present(int(args[0]), args[1] or None)
        return 0

    app.connect('command-line', command_line)
    return app.run(['tokenlens', str(days or 0), agent or ''])
