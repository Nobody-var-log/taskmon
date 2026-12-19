"""Curses user interface (standard library only)."""

from __future__ import annotations

import curses
import locale
import math
import time

import formatting as fmt
from collectors import (
    History,
    ProcessCollector,
    Sampler,
    Snapshot,
    core_counts,
    cpu_model,
    send_signal,
)
from procview import ProcessView, apply_view

INTERVALS = (0.5, 1.0, 2.0, 5.0)
MIN_WIDTH, MIN_HEIGHT = 60, 12
STATE_NAMES = {
    "R": "running",
    "S": "sleeping",
    "D": "disk-wait",
    "Z": "zombie",
    "T": "stopped",
    "t": "traced",
    "I": "idle",
    "X": "dead",
}

# colour name -> (256-colour index, fallback 8-colour constant)
_PALETTE = {
    "accent": (81, curses.COLOR_CYAN),
    "green": (114, curses.COLOR_GREEN),
    "yellow": (222, curses.COLOR_YELLOW),
    "red": (203, curses.COLOR_RED),
    "purple": (176, curses.COLOR_MAGENTA),
    "blue": (110, curses.COLOR_BLUE),
    "teal": (73, curses.COLOR_CYAN),
    "orange": (209, curses.COLOR_YELLOW),
    "dim": (243, curses.COLOR_WHITE),
    "grid": (238, curses.COLOR_WHITE),
    "border": (240, curses.COLOR_WHITE),
    "text": (253, -1),
}


def plural(count: int, word: str) -> str:
    return word if count == 1 else word + "s"


class Charset:
    """Unicode glyphs, with a plain-ASCII fallback for non-UTF-8 terminals."""

    def __init__(self, unicode_ok: bool) -> None:
        if unicode_ok:
            self.blocks = fmt.BLOCKS_UNICODE
            self.full, self.empty, self.grid = "█", "░", "╌"
            self.tl, self.tr, self.bl, self.br, self.h, self.v = "╭", "╮", "╰", "╯", "─", "│"
            self.down, self.up, self.dot = "▼", "▲", "·"
        else:
            self.blocks = fmt.BLOCKS_ASCII
            self.full, self.empty, self.grid = "#", ".", "-"
            self.tl = self.tr = self.bl = self.br = "+"
            self.h, self.v = "-", "|"
            self.down, self.up, self.dot = "v", "^", "-"


class App:
    def __init__(self, scr, interval: float = 1.0, history: int = 120) -> None:
        self.scr = scr
        self.interval = interval
        self.history = History(history)
        self.sampler = Sampler()
        self.collector = ProcessCollector()
        self.view = ProcessView()
        self.tab = 0  # 0 = processes, 1 = performance
        self.paused = False
        self.running = True
        self.snap: Snapshot | None = None
        self.procs: list = []
        self.rows: list = []
        self.sel_pid: int | None = None
        self.scroll = 0
        self.filter_mode = False
        self.confirm: tuple | None = None
        self.message = ("", "dim", 0.0)
        self.h = self.w = 0
        self.dirty = True
        self.next_sample = 0.0
        # Ask the C library (what ncurses uses), not Python, which may force UTF-8 mode.
        self.unicode_ok = "utf" in locale.nl_langinfo(locale.CODESET).lower()
        self.chars = Charset(self.unicode_ok)
        self.colors: dict = {}
        self.physical, self.logical = core_counts()
        self.model = cpu_model()
        self._init_curses()
        self.collector.collect(0, 1)  # prime per-process CPU counters

    # -- setup --------------------------------------------------------------

    def _init_curses(self) -> None:
        curses.curs_set(0)
        self.scr.keypad(True)
        self.scr.timeout(100)
        curses.start_color()
        try:
            curses.use_default_colors()
        except curses.error:
            pass
        wide = curses.COLORS >= 256
        for index, (name, (rich, basic)) in enumerate(_PALETTE.items(), start=1):
            curses.init_pair(index, rich if wide else basic, -1)
            attr = curses.color_pair(index)
            if not wide and name in ("dim", "grid", "border"):
                attr |= curses.A_DIM
            self.colors[name] = attr
        base = len(_PALETTE) + 1
        curses.init_pair(base, curses.COLOR_BLACK, 81 if wide else curses.COLOR_CYAN)
        curses.init_pair(base + 1, curses.COLOR_BLACK, 243 if wide else curses.COLOR_WHITE)
        self.colors["tab_on"] = curses.color_pair(base) | curses.A_BOLD
        self.colors["header"] = curses.color_pair(base + 1) | curses.A_BOLD

    # -- low-level drawing --------------------------------------------------

    def put(self, y: int, x: int, text: str, attr: int = 0) -> None:
        if y < 0 or y >= self.h or x >= self.w:
            return
        if not self.unicode_ok:  # non-UTF-8 terminal: never let addstr raise on '…' or '°'
            text = text.encode("ascii", "replace").decode("ascii")
        if x < 0:
            text, x = text[-x:], 0
        room = self.w - x - (1 if y == self.h - 1 else 0)  # bottom-right cell is unwritable
        if room <= 0:
            return
        try:
            self.scr.addstr(y, x, text[:room], attr)
        except curses.error:
            pass

    def box(self, y: int, x: int, h: int, w: int, title: str, right: str = "") -> None:
        if h < 2 or w < 6:
            return
        c, border = self.chars, self.colors["border"]
        self.put(y, x, c.tl + c.h * (w - 2) + c.tr, border)
        for row in range(1, h - 1):
            self.put(y + row, x, c.v, border)
            self.put(y + row, x + w - 1, c.v, border)
        self.put(y + h - 1, x, c.bl + c.h * (w - 2) + c.br, border)
        title = fmt.truncate(title, w - 6)
        self.put(y, x + 2, f" {title} ", self.colors["accent"] | curses.A_BOLD)
        room = w - len(title) - 10
        if right and room > 3:
            right = fmt.truncate(right, room)
            self.put(y, x + w - len(right) - 3, f" {right} ", self.colors["text"])

    def bar(self, y: int, x: int, width: int, percent: float) -> None:
        filled = int(round(fmt.clamp(percent, 0, 100) / 100 * width))
        color = "red" if percent >= 80 else "yellow" if percent >= 50 else "green"
        self.put(y, x, self.chars.full * filled, self.colors[color])
        self.put(y, x + filled, self.chars.empty * (width - filled), self.colors["grid"])

    def flash(self, text: str, kind: str = "green", seconds: float = 3.0) -> None:
        self.message = (text, kind, time.monotonic() + seconds)
        self.dirty = True

    # -- data ---------------------------------------------------------------

    def refresh_data(self) -> None:
        snap = self.sampler.sample()
        self.procs = self.collector.collect(snap.cpu_total_delta, snap.mem_total)
        self.snap = snap
        self.history.push(snap)
        self.rebuild_rows()

    def rebuild_rows(self) -> None:
        self.rows = apply_view(self.procs, self.view)
        if not self.rows:
            self.sel_pid = None
        elif self.sel_pid is None or all(p.pid != self.sel_pid for p in self.rows):
            index = min(self.selected_index(), len(self.rows) - 1)
            self.sel_pid = self.rows[index].pid

    def selected_index(self) -> int:
        for index, proc in enumerate(self.rows):
            if proc.pid == self.sel_pid:
                return index
        return 0

    # -- top-level draw -----------------------------------------------------

    def draw(self) -> None:
        self.scr.erase()
        self.h, self.w = self.scr.getmaxyx()
        if self.w < MIN_WIDTH or self.h < MIN_HEIGHT:
            self.put(0, 0, f"Terminal too small (need {MIN_WIDTH}x{MIN_HEIGHT})")
        elif self.snap is not None:
            self.draw_tabs()
            self.draw_summary()
            body_h = self.h - 3
            if self.tab == 0:
                self.draw_processes(2, body_h)
            else:
                self.draw_performance(2, body_h)
            self.draw_footer()
            if self.confirm:
                self.draw_confirm()
        self.scr.refresh()

    def draw_tabs(self) -> None:
        self.put(0, 0, " taskmon ", self.colors["header"])
        x = 10
        for index, label in enumerate(("1 Processes", "2 Performance")):
            text = f" {label} "
            attr = self.colors["tab_on"] if index == self.tab else self.colors["dim"]
            self.put(0, x, text, attr)
            x += len(text) + 1
        right = f"refresh {self.interval:g}s"
        self.put(0, self.w - len(right) - 1, right, self.colors["dim"])

    def draw_summary(self) -> None:
        s = self.snap
        assert s is not None
        x = 1
        self.put(1, x, "CPU", self.colors["accent"] | curses.A_BOLD)
        self.bar(1, x + 4, 12, s.cpu_percent)
        text = f" {s.cpu_percent:5.1f}%   "
        self.put(1, x + 16, text)
        x += 16 + len(text)
        self.put(1, x, "MEM", self.colors["purple"] | curses.A_BOLD)
        self.bar(1, x + 4, 12, s.mem_percent)
        text = f" {s.mem_percent:5.1f}%   "
        self.put(1, x + 16, text)
        x += 16 + len(text)
        self.put(1, x, "Procs", self.colors["yellow"] | curses.A_BOLD)
        text = f" {len(self.procs)}   "
        self.put(1, x + 6, text)
        x += 6 + len(text)
        self.put(1, x, "Up", self.colors["green"] | curses.A_BOLD)
        self.put(1, x + 3, fmt.human_duration(s.uptime_s))
        if self.paused:
            self.put(1, self.w - 9, " PAUSED ", self.colors["red"] | curses.A_REVERSE | curses.A_BOLD)

    def draw_footer(self) -> None:
        y = self.h - 1
        if self.filter_mode:
            prompt = f" Filter: {self.view.query}_"
            self.put(y, 0, prompt.ljust(self.w), self.colors["accent"] | curses.A_BOLD)
            return
        text, kind, until = self.message
        if text and time.monotonic() < until:
            self.put(y, 1, text, self.colors[kind] | curses.A_BOLD)
            return
        hints = [("q", "Quit"), ("1/2", "Tabs"), ("/", "Filter"), ("s", "Sort"), ("r", "Reverse"),
                 ("k", "Term"), ("K", "Kill"), ("p", "Pause"), ("i", "Interval")]
        x = 1
        for key, label in hints:
            if x + len(key) + len(label) + 3 >= self.w:
                break
            self.put(y, x, key, self.colors["accent"] | curses.A_BOLD)
            self.put(y, x + len(key) + 1, label, self.colors["dim"])
            x += len(key) + len(label) + 3

    def draw_confirm(self) -> None:
        pid, name, force = self.confirm  # type: ignore[misc]
        verb = "Force kill" if force else "Terminate"
        lines = [f"{verb} {fmt.truncate(name, 30)} (PID {pid})?", "", "[y] yes     [n] cancel"]
        width = max(len(line) for line in lines) + 6
        height = len(lines) + 2
        y, x = (self.h - height) // 2, (self.w - width) // 2
        for row in range(height):
            self.put(y + row, x, " " * width, curses.A_REVERSE)
        for index, line in enumerate(lines):
            self.put(y + 1 + index, x + (width - len(line)) // 2, line, curses.A_REVERSE | curses.A_BOLD)

    # -- processes tab ------------------------------------------------------

    def _columns(self) -> list:
        """``(title, width, align, sort key)`` for the columns that fit."""
        cols = [("PID", 7, "r", "pid"), ("Name", 22, "l", "name")]
        if self.w >= 90:
            cols.append(("User", 10, "l", None))
        cols += [("CPU", 7, "r", "cpu"), ("Memory", 10, "r", "memory"), ("Mem%", 6, "r", None)]
        if self.w >= 75:
            cols.append(("Thr", 5, "r", "threads"))
        if self.w >= 90:
            cols.append(("State", 9, "l", None))
        return cols

    def draw_processes(self, top: int, height: int) -> None:
        cols = self._columns()
        fixed = sum(width + 1 for _, width, _, _ in cols)
        cmd_w = self.w - fixed - 1
        info = f" {len(self.rows)} shown  {self.chars.dot}  {self.view.label}"
        if self.view.query:
            info += f"  {self.chars.dot}  filter: {self.view.query}"
        self.put(top, 0, info, self.colors["dim"])

        # header
        head_y = top + 1
        self.put(head_y, 0, " " * self.w, self.colors["header"])
        x = 1
        for title, width, align, key in cols:
            label = title
            if key == self.view.sort:
                label = (title + self.chars.down if self.view.descending else title + self.chars.up)
            cell = label.rjust(width) if align == "r" else label.ljust(width)
            self.put(head_y, x, cell[:width], self.colors["header"])
            x += width + 1
        if cmd_w >= 8:
            self.put(head_y, x, "Command", self.colors["header"])

        # rows
        page = max(1, height - 2)
        index = self.selected_index()
        if index < self.scroll:
            self.scroll = index
        elif index >= self.scroll + page:
            self.scroll = index - page + 1
        self.scroll = max(0, min(self.scroll, max(0, len(self.rows) - page)))

        for line, proc in enumerate(self.rows[self.scroll : self.scroll + page]):
            y = head_y + 1 + line
            selected = proc.pid == self.sel_pid
            base = curses.A_REVERSE if selected else 0
            if selected:
                self.put(y, 0, " " * self.w, base)
            heat = (
                "red" if proc.cpu_percent >= 60
                else "orange" if proc.cpu_percent >= 25
                else "yellow" if proc.cpu_percent >= 5
                else "green" if proc.cpu_percent > 0
                else "dim"
            )
            values = {
                "PID": str(proc.pid),
                "Name": fmt.truncate(proc.name, 22),
                "User": fmt.truncate(proc.user, 10),
                "CPU": f"{proc.cpu_percent:.1f}%",
                "Memory": fmt.human_bytes(proc.rss),
                "Mem%": f"{proc.mem_percent:.1f}%",
                "Thr": str(proc.threads),
                "State": STATE_NAMES.get(proc.state, proc.state),
            }
            x = 1
            for title, width, align, _ in cols:
                text = values[title]
                text = text.rjust(width) if align == "r" else text.ljust(width)
                attr = base
                if title == "CPU":
                    attr |= self.colors[heat]
                elif title in ("PID", "State", "User") and not selected:
                    attr |= self.colors["dim"]
                self.put(y, x, text[:width], attr)
                x += width + 1
            if cmd_w >= 8:
                self.put(y, x, fmt.truncate(proc.cmdline, cmd_w), base)

    # -- performance tab ----------------------------------------------------

    def _plan(self, avail: int, core_rows: int) -> list:
        """Pick which sections fit and distribute spare rows to the graphs."""
        sections = [  # name, minimum height, weight (0 = fixed height)
            ("cpu", 7, 3),
            ("cores", core_rows + 2, 0),
            ("mem", 6, 1),
            ("disk", 6, 1),
            ("net", 6, 1),
            ("details", 8, 0),
        ]
        chosen, used = [], 0
        for name, minimum, weight in sections:
            if used + minimum <= avail:
                chosen.append([name, minimum, weight])
                used += minimum
        spare = avail - used
        total_weight = sum(weight for _, _, weight in chosen)
        if total_weight:
            for section in chosen:
                section[1] += spare * section[2] // total_weight
            leftover = avail - sum(section[1] for section in chosen)
            for section in chosen:
                if section[2] and leftover > 0:
                    section[1] += 1
                    leftover -= 1
        return [(name, height) for name, height, _ in chosen]

    def draw_performance(self, top: int, height: int) -> None:
        s = self.snap
        assert s is not None
        cols_per_row = max(1, (self.w - 4) // 24)
        core_rows = min(8, math.ceil(max(1, len(s.per_core)) / cols_per_row))
        y = top
        for name, h in self._plan(height, core_rows):
            half = self.w // 2
            if name == "cpu":
                freq = self.history.get("cpu_freq")
                ceiling = s.freq_max_mhz or max(max(freq, default=0.0) * 1.1, 1.0)
                self.graph(y, 0, h, half, "CPU utilisation", self.history.get("cpu"), 100.0,
                           fmt.human_percent(s.cpu_percent), "100%", gradient=True)
                self.graph(y, half, h, self.w - half, "CPU frequency", freq, ceiling,
                           fmt.human_freq(s.freq_mhz), fmt.human_freq(ceiling), color="blue")
            elif name == "cores":
                self.draw_cores(y, h, cols_per_row)
            elif name == "mem":
                self.graph(y, 0, h, half, "Memory", self.history.get("memory"), 100.0,
                           f"{fmt.human_bytes(s.mem_used)} ({s.mem_percent:.0f}%)",
                           fmt.human_bytes(s.mem_total), gradient=True)
                self.graph(y, half, h, self.w - half, "Swap", self.history.get("swap"), 100.0,
                           f"{fmt.human_bytes(s.swap_used)} ({s.swap_percent:.0f}%)",
                           fmt.human_bytes(s.swap_total), gradient=True)
            elif name == "disk":
                self.rate_graph(y, 0, h, half, "Disk read", "disk_read", s.disk_read_bps, "green")
                self.rate_graph(y, half, h, self.w - half, "Disk write", "disk_write",
                                s.disk_write_bps, "yellow")
            elif name == "net":
                self.rate_graph(y, 0, h, half, "Network download", "net_down", s.net_down_bps, "teal")
                self.rate_graph(y, half, h, self.w - half, "Network upload", "net_up",
                                s.net_up_bps, "orange")
            elif name == "details":
                self.draw_details(y, h)
            y += h

    def rate_graph(self, y, x, h, w, title, series, current, color) -> None:
        values = self.history.get(series)
        ceiling = max(max(values, default=0.0) * 1.1, 1024.0)
        self.graph(y, x, h, w, title, values, ceiling, fmt.human_rate(current),
                   fmt.human_rate(ceiling), color=color)

    def graph(self, y, x, h, w, title, values, ceiling, current, ceiling_text,
              color="accent", gradient=False) -> None:
        self.box(y, x, h, w, title, f"{current} {self.chars.dot} max {ceiling_text}")
        inner_w, inner_h = w - 4, h - 2
        rows = fmt.render_area(values, inner_w, inner_h, ceiling, self.chars.blocks)
        grid_rows = {round(inner_h * i / 4) for i in (1, 2, 3)}
        for index, row in enumerate(rows):
            if gradient:
                frac = (inner_h - 1 - index + 0.5) / inner_h
                name = "red" if frac > 0.8 else "yellow" if frac > 0.5 else "green"
            else:
                name = color
            if index in grid_rows:
                for col, char in enumerate(row):
                    if char == " ":
                        self.put(y + 1 + index, x + 2 + col, self.chars.grid, self.colors["grid"])
                    else:
                        self.put(y + 1 + index, x + 2 + col, char, self.colors[name])
            else:
                self.put(y + 1 + index, x + 2, row, self.colors[name])

    def draw_cores(self, y: int, h: int, per_row: int) -> None:
        s = self.snap
        assert s is not None
        self.box(y, 0, h, self.w, "Logical processors")
        shown = (h - 2) * per_row
        for index, percent in enumerate(s.per_core[:shown]):
            row, col = divmod(index, per_row)
            x = 2 + col * 24
            self.put(y + 1 + row, x, f"{index:>2} ", self.colors["text"])
            self.bar(y + 1 + row, x + 3, 12, percent)
            self.put(y + 1 + row, x + 16, f"{percent:>5.1f}%", self.colors["text"])

    def draw_details(self, y: int, h: int) -> None:
        s = self.snap
        assert s is not None
        self.box(y, 0, h, self.w, "Details")
        cores = f"{self.logical} {plural(self.logical, 'thread')}"
        if self.physical:
            cores = f"{self.physical} {plural(self.physical, 'core')} / {cores}"
        load = " ".join(f"{v:.2f}" for v in s.load_avg) if s.load_avg else "n/a"
        temp = f"{s.temp_c:.0f} °C" if s.temp_c is not None else "n/a"
        threads = sum(p.threads for p in self.procs)
        left = [
            ("Model", fmt.truncate(self.model, max(10, self.w // 2 - 18))),
            ("Topology", cores),
            ("Frequency", f"{fmt.human_freq(s.freq_mhz)} / {fmt.human_freq(s.freq_max_mhz)}"),
            ("Temperature", temp),
            ("Load average", load),
            ("Processes", f"{len(self.procs)}  ({threads} threads)"),
        ]
        right = [
            ("Memory", f"{fmt.human_bytes(s.mem_used)} / {fmt.human_bytes(s.mem_total)}"),
            ("Available", fmt.human_bytes(s.mem_available)),
            ("Swap", f"{fmt.human_bytes(s.swap_used)} / {fmt.human_bytes(s.swap_total)}"),
            ("Disk read/write",
             f"{fmt.human_bytes(s.disk_read_total)} / {fmt.human_bytes(s.disk_write_total)}"),
            ("Net down/up",
             f"{fmt.human_bytes(s.net_recv_total)} / {fmt.human_bytes(s.net_sent_total)}"),
            ("Uptime", fmt.human_duration(s.uptime_s)),
        ]
        mid = self.w // 2
        for row, ((lk, lv), (rk, rv)) in enumerate(zip(left, right)):
            if row >= h - 2:
                break
            self.put(y + 1 + row, 2, f"{lk:<14}", self.colors["blue"])
            self.put(y + 1 + row, 16, lv)
            self.put(y + 1 + row, mid, f"{rk:<16}", self.colors["blue"])
            self.put(y + 1 + row, mid + 16, rv)

    # -- input --------------------------------------------------------------

    def read_key(self):
        try:
            return self.scr.get_wch()
        except curses.error:
            return None

    def handle_key(self, key) -> None:
        self.dirty = True
        if key == curses.KEY_RESIZE:
            self.scr.clear()
            return
        if self.confirm:
            pid, _, force = self.confirm
            self.confirm = None
            if key in ("y", "Y"):
                self.kill(pid, force)
            return
        if self.filter_mode:
            self.handle_filter_key(key)
            return
        moves = {curses.KEY_UP: -1, curses.KEY_DOWN: 1, curses.KEY_PPAGE: -10, curses.KEY_NPAGE: 10}
        if key in moves and self.tab == 0 and self.rows:
            self.sel_pid = self.rows[
                int(fmt.clamp(self.selected_index() + moves[key], 0, len(self.rows) - 1))
            ].pid
        elif key == curses.KEY_HOME and self.rows:
            self.sel_pid = self.rows[0].pid
        elif key == curses.KEY_END and self.rows:
            self.sel_pid = self.rows[-1].pid
        elif key in ("q", "Q"):
            self.running = False
        elif key == "1":
            self.tab = 0
        elif key == "2":
            self.tab = 1
        elif key == "\t":
            self.tab = 1 - self.tab
        elif key == "/":
            self.tab, self.filter_mode = 0, True
        elif key == "\x1b" and self.view.query:
            self.set_view(self.view.with_query(""))
        elif key == "s":
            self.set_view(self.view.cycle_sort())
        elif key == "r":
            self.set_view(self.view.reversed())
        elif key in ("k", "K"):
            self.ask_kill(force=key == "K")
        elif key in ("p", "P"):
            self.paused = not self.paused
            self.next_sample = 0.0
            self.flash("Paused" if self.paused else "Resumed", "yellow", 1.5)
        elif key in ("i", "I"):
            later = [v for v in INTERVALS if v > self.interval]
            self.interval = later[0] if later else INTERVALS[0]
            self.flash(f"Refresh every {self.interval:g} s", "accent", 1.5)

    def handle_filter_key(self, key) -> None:
        query = self.view.query
        if key in ("\n", "\r", curses.KEY_ENTER):
            self.filter_mode = False
        elif key == "\x1b":
            self.filter_mode = False
            self.set_view(self.view.with_query(""))
        elif key in (curses.KEY_BACKSPACE, "\x7f", "\b"):
            self.set_view(ProcessView(self.view.sort, self.view.descending, query[:-1]))
        elif isinstance(key, str) and key.isprintable():
            self.set_view(ProcessView(self.view.sort, self.view.descending, query + key))

    def set_view(self, view: ProcessView) -> None:
        self.view = view
        self.scroll = 0
        self.rebuild_rows()

    def ask_kill(self, force: bool) -> None:
        if self.tab != 0 or self.sel_pid is None:
            return
        proc = next((p for p in self.rows if p.pid == self.sel_pid), None)
        if proc:
            self.confirm = (proc.pid, proc.name, force)

    def kill(self, pid: int, force: bool) -> None:
        try:
            name = send_signal(pid, force=force)
        except ProcessLookupError:
            self.flash(f"PID {pid} no longer exists", "yellow")
        except PermissionError:
            self.flash(f"Permission denied for PID {pid} (try sudo)", "red")
        except OSError as exc:
            self.flash(f"Could not signal PID {pid}: {exc}", "red")
        else:
            self.flash(f"{'Killed' if force else 'Terminated'} {name} (PID {pid})")
            self.next_sample = 0.0

    # -- main loop ----------------------------------------------------------

    def run(self) -> None:
        self.refresh_data()
        self.next_sample = time.monotonic() + 0.3  # first real deltas arrive quickly
        while self.running:
            now = time.monotonic()
            if not self.paused and now >= self.next_sample:
                self.refresh_data()
                self.next_sample = now + self.interval
                self.dirty = True
            if self.message[0] and now >= self.message[2]:
                self.message = ("", "dim", 0.0)
                self.dirty = True
            if self.dirty:
                self.draw()
                self.dirty = False
            key = self.read_key()
            if key is not None:
                self.handle_key(key)
