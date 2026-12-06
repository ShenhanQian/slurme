"""Curses terminal UI for Slurm: jobs, GPUs and history; logs open in less."""
import curses
import importlib.metadata
import locale
import os
import signal
import socket
import subprocess
import threading
import time
import traceback
from datetime import datetime

from . import data

ERROR_LOG_PATH = os.path.expanduser("~/.slurme_error.log")
HOSTNAME = socket.gethostname()
TABLES = ("job", "node", "history")
TAB_ORDER = ("node", "history", "job")
MAX_COL_WIDTH = 60

# Colour themes. Each element: (fg, bg) in the 256-colour palette, (fg, bg) for 8-colour terminals,
# and extra attributes. -1 is the terminal's default colour.
B, U, R = curses.A_BOLD, curses.A_UNDERLINE, curses.A_REVERSE
K8, R8, G8, Y8, BL8, M8, C8, W8 = range(8)
THEMES = {
    "slate": {
        "title": ((255, 24), (W8, BL8), B), "tab": ((250, -1), (-1, -1), 0), "tab_active": ((16, 110), (K8, C8), B),
        "header": ((110, -1), (C8, -1), B | U), "header_cursor": ((16, 110), (K8, C8), B),
        "cursor": ((255, 238), (-1, -1), R), "selected": ((16, 179), (K8, Y8), 0),
        "selected_cursor": ((16, 214), (K8, Y8), B | U), "key": ((16, 110), (K8, C8), B),
        "label": ((250, 236), (-1, -1), 0), "border": ((240, -1), (BL8, -1), 0), "error": ((203, -1), (R8, -1), B),
    },
    "frost": {
        "title": ((236, 152), (K8, C8), B), "tab": ((250, -1), (-1, -1), 0), "tab_active": ((236, 109), (K8, C8), B),
        "header": ((109, -1), (C8, -1), B | U), "header_cursor": ((236, 109), (K8, C8), B),
        "cursor": ((255, 60), (W8, BL8), 0), "selected": ((236, 151), (K8, G8), 0),
        "selected_cursor": ((236, 115), (K8, G8), B | U), "key": ((236, 109), (K8, C8), B),
        "label": ((250, 237), (-1, -1), 0), "border": ((60, -1), (BL8, -1), 0), "error": ((174, -1), (R8, -1), B),
    },
    "classic": {
        "title": ((231, 238), (W8, K8), B), "tab": ((248, -1), (-1, -1), 0), "tab_active": ((231, 25), (W8, BL8), B | U),
        "header": ((222, -1), (Y8, -1), B), "header_cursor": ((16, 222), (K8, Y8), B),
        "cursor": ((231, 25), (W8, BL8), 0), "selected": ((16, 172), (K8, Y8), B),
        "selected_cursor": ((16, 208), (K8, Y8), B | U), "key": ((16, 222), (K8, Y8), B),
        "label": ((252, 236), (-1, -1), 0), "border": ((242, -1), (-1, -1), 0), "error": ((196, -1), (R8, -1), B),
    },
    "light": {
        "title": ((255, 25), (W8, BL8), B), "tab": ((240, -1), (-1, -1), 0), "tab_active": ((255, 25), (W8, BL8), B),
        "header": ((25, -1), (BL8, -1), B | U), "header_cursor": ((255, 25), (W8, BL8), B),
        "cursor": ((16, 153), (K8, C8), 0), "selected": ((16, 222), (K8, Y8), 0),
        "selected_cursor": ((16, 214), (K8, Y8), B | U), "key": ((255, 25), (W8, BL8), B),
        "label": ((238, 254), (-1, -1), 0), "border": ((245, -1), (-1, -1), 0), "error": ((160, -1), (R8, -1), B),
    },
    "mono": {
        "title": (None, None, R | B), "tab": (None, None, 0), "tab_active": (None, None, R | B),
        "header": (None, None, B | U), "header_cursor": (None, None, R | B), "cursor": (None, None, R),
        "selected": (None, None, B | U), "selected_cursor": (None, None, R | B | U), "key": (None, None, R | B),
        "label": (None, None, 0), "border": (None, None, curses.A_DIM), "error": (None, None, B),
    },
}
DEFAULT_THEME = "classic"

# stages in which each action is allowed (actions not listed are always allowed)
ACTION_STAGES = {
    "display_nodes": TABLES,
    "display_history_jobs": TABLES,
    "display_jobs": TABLES,
    "select": ("job", "select"),
    "select_inverse": ("job", "select"),
    "refresh": TABLES,
    "confirm": ("delete",),
    "sort": TABLES,
    "delete": ("job", "select"),
    "print_gpustat": ("job",),
    "open_shell": ("job",),
    "open_log": ("job", "history"),
    "toggle_user_range": ("job",),
    "toggle_history_range": ("history",),
}

# (key, action, label) as shown in the footer
BINDINGS = [
    ("g", "display_nodes", "GPUs"),
    ("h", "display_history_jobs", "History"),
    ("j", "display_jobs", "Jobs"),
    ("q", "abort", "Back/Quit"),
    ("space", "select", "Select"),
    ("v", "select_inverse", "Inverse"),
    ("r", "refresh", "Refresh"),
    ("enter", "confirm", "Confirm"),
    ("s", "sort", "Sort"),
    ("d", "delete", "Delete"),
    ("l", "open_log", "Log"),
    ("G", "print_gpustat", "GPU"),
    ("S", "open_shell", "Shell"),
    ("J", "toggle_user_range", "Users"),
    ("H", "toggle_history_range", "Range"),
    ("T", "cycle_theme", "Theme"),
]
KEYS = {(" " if key == "space" else "\n" if key == "enter" else key): action for key, action, _ in BINDINGS}


def version():
    try:
        return importlib.metadata.version("slurme")
    except importlib.metadata.PackageNotFoundError:
        return "dev"


class Slurme:
    def __init__(self, scr, verbose=False, interval=10, history_range="1 week", theme=None):
        self.scr, self.verbose, self.interval = scr, verbose, interval
        self.options = {"only_my_jobs": True, "only_running_jobs": False, "only_available_nodes": True,
                        "only_completed_history": False, "history_range": history_range}
        self.action, self.active = "job", "job"  # current stage, and the tab on screen
        self.sort = {"job": None, "node": None, "history": (0, False)}  # (column, ascending)
        self.data = {t: ([], []) for t in TABLES}  # columns, rows as lists of strings (unsorted)
        self.view = {t: [] for t in TABLES}  # rows in display order
        self.loaded = set()
        self.cursor = {t: [0, 0] for t in TABLES}  # row, column
        self.top = {t: 0 for t in TABLES}
        self.left = {t: 0 for t in TABLES}
        self.stats = {}
        self.selected, self.delete_ids = [], ""
        self.info, self.info_lock = [], threading.Lock()
        self.lock, self.busy, self.again, self.incoming = threading.Lock(), set(), set(), {}
        self.last_auto = time.time()
        self.theme = theme if theme in THEMES else DEFAULT_THEME
        self.style = {}
        self.version = version()

    # ------------------------------------------------------------------ messages and errors
    def write(self, message):
        with self.info_lock:
            self.info.extend(str(message).splitlines() or [""])
            del self.info[:-500]

    def error(self, where, exc):
        message = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] Error ({where}): {exc}"
        self.write(message)
        try:
            with open(ERROR_LOG_PATH, "a", encoding="utf-8") as f:
                f.write(message + "\n" + traceback.format_exc() + "\n")
        except OSError:
            pass

    def run(self, cmd, timeout=None):
        """Run a command; its error output goes to the info panel, never onto the screen."""
        if self.verbose:
            self.write(" ".join(cmd))
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if p.returncode:
            detail = p.stderr.strip().splitlines()[-1] if p.stderr.strip() else f"exit code {p.returncode}"
            raise RuntimeError(f"{' '.join(cmd[:3])} ...: {detail}")
        return p.stdout

    # ------------------------------------------------------------------ data
    def fetch(self, table):
        """Query a table in a background thread; the main loop applies the result."""
        with self.lock:
            if table in self.busy:
                self.again.add(table)  # filters changed while a query runs: query once more after it
                return
            self.busy.add(table)
        threading.Thread(target=self._fetch, args=(table,), daemon=True).start()

    def _fetch(self, table):
        try:
            columns, rows, stats = data.query(table, dict(self.options), run=self.run)
            cells = [[str(row[c]) for c in columns] for row in rows]
            with self.lock:
                self.incoming[table] = (columns, cells)
                self.stats.update(stats)
        except Exception as e:  # keep the UI alive
            self.error(f"query {table}", e)
        finally:
            with self.lock:
                self.busy.discard(table)
                again = table in self.again
                self.again.discard(table)
            if again:
                self.fetch(table)

    def apply_incoming(self):
        with self.lock:
            incoming, self.incoming = self.incoming, {}
        for table, (columns, cells) in incoming.items():
            key = self.current_key(table)
            self.data[table] = (columns, cells)
            self.loaded.add(table)
            self.resort(table, keep=key)
        return bool(incoming)

    def resort(self, table, keep=None):
        columns, cells = self.data[table]
        order = self.sort[table]
        if order and columns:
            cells = data.sort_rows(cells, min(order[0], len(columns) - 1), order[1])
        self.view[table] = cells
        cur = self.cursor[table]
        if keep is not None:  # stay on the same job/node when rows move
            for i, row in enumerate(cells):
                if row and row[0] == keep:
                    cur[0] = i
                    break
        cur[0] = max(0, min(cur[0], len(cells) - 1))
        cur[1] = max(0, min(cur[1], len(columns) - 1))

    def current_key(self, table):
        rows = self.view[table]
        row = self.cursor[table][0]
        return rows[row][0] if 0 <= row < len(rows) and rows[row] else None

    def current_job(self):
        job = self.current_key(self.active)
        if job is None:
            raise RuntimeError("no job under the cursor")
        return job

    # ------------------------------------------------------------------ drawing
    def setup_colors(self):
        theme = THEMES[self.theme]
        colors = curses.has_colors() and self.theme != "mono"
        if colors:
            curses.start_color()
            try:
                curses.use_default_colors()
                default = -1
            except curses.error:
                default = curses.COLOR_BLACK
            rich = curses.COLORS >= 256
        for i, (name, (c256, c8, extra)) in enumerate(theme.items(), 1):
            if colors and c256 is not None:
                fg, bg = c256 if rich else c8
                curses.init_pair(i, default if fg == -1 else fg, default if bg == -1 else bg)
                self.style[name] = curses.color_pair(i) | extra
            else:  # no colours: every theme looks like mono, so cursor and selection stay visible
                self.style[name] = THEMES["mono"][name][2]

    def put(self, y, x, text, attr=0):
        H, W = self.scr.getmaxyx()
        if 0 <= y < H and 0 <= x < W:
            try:
                self.scr.addnstr(y, x, text, W - x - (1 if y == H - 1 else 0), attr)
            except curses.error:
                pass

    def bar(self, y, attr):
        """Paint a full-width background line."""
        W = self.scr.getmaxyx()[1]
        self.put(y, 0, " " * W, attr)

    def draw(self):
        scr = self.scr
        scr.erase()
        H, W = scr.getmaxyx()
        st = self.style
        # title bar: name centred, host and clock on the right
        self.bar(0, st["title"])
        title = f"Slurme v{self.version}"
        self.put(0, max(0, (W - len(title)) // 2), title, st["title"])
        clock = f"{HOSTNAME} | {datetime.now():%H:%M:%S} "
        if len(clock) + len(title) + 4 < W:
            self.put(0, W - len(clock), clock, st["title"])
        # tabs, centred
        s = self.stats
        labels = {"node": f"GPUs: {s.get('ngpus_avail', 0)}/{s.get('ngpus', 0)}",
                  "history": f"History: {s.get('nhistory_completed', 0)}/{s.get('nhistory', 0)}",
                  "job": f"Jobs: {s.get('njobs_running', 0)}/{s.get('njobs', 0)}"}
        parts = [f"  {labels[tab]}  " for tab in TAB_ORDER]
        x = max(0, (W - sum(len(p) for p in parts) - 2 * (len(parts) - 1)) // 2)
        for tab, part in zip(TAB_ORDER, parts):
            self.put(1, x, part, st["tab_active"] if tab == self.active else st["tab"])
            x += len(part) + 2
        # table, info panel, footer
        footer_y = H - 1
        info_h = max(3, H // 5)
        info_y = footer_y - info_h - 1
        position = self.draw_table(self.active, 3, info_y - 1) or ""
        border = "-- Info " + "-" * max(0, W - 9 - len(position) - 2) + position + "--"
        self.put(info_y, 0, border, st["border"])
        with self.info_lock:
            lines = self.info[-info_h:]
        for i, line in enumerate(lines):
            self.put(info_y + 1 + i, 1, line, st["error"] if "Error (" in line else 0)
        self.draw_footer(footer_y)
        scr.refresh()

    def draw_table(self, table, y0, y1):
        """Header at y0, rows from y0+1 to y1 (inclusive). Returns a 'row n/N' label."""
        H, W = self.scr.getmaxyx()
        st = self.style
        columns, _ = self.data[table]
        rows = self.view[table]
        if not columns:
            self.put(y0 + 1, 2, "loading..." if table not in self.loaded else "(nothing to show)", curses.A_DIM)
            return ""
        widths = [min(MAX_COL_WIDTH, max([len(c)] + [len(r[i]) for r in rows])) for i, c in enumerate(columns)]
        row_cur, col_cur = self.cursor[table]
        # horizontal scroll: keep the cursor column on screen
        left = min(self.left[table], col_cur)
        while left < col_cur and sum(w + 2 for w in widths[left:col_cur + 1]) > W - 1:
            left += 1
        self.left[table] = left
        # vertical scroll
        n = max(1, y1 - y0)
        self.top[table] = max(0, min(max(self.top[table], row_cur - n + 1), row_cur))

        def cell(text, width):
            return text[:width - 1] + "~" if len(text) > width else text.ljust(width)

        x = 1
        for j in range(left, len(columns)):
            self.put(y0, x, cell(columns[j], widths[j]), st["header_cursor"] if j == col_cur else st["header"])
            x += widths[j] + 2
        selected = set(self.selected) if table == "job" else set()
        for i in range(self.top[table], min(len(rows), self.top[table] + n)):
            y = y0 + 1 + i - self.top[table]
            row = rows[i]
            is_cur, is_sel = i == row_cur, row[0] in selected
            style = (st["selected_cursor"] if is_sel and is_cur else st["selected"] if is_sel
                     else st["cursor"] if is_cur else 0)
            if style:
                self.bar(y, style)  # the whole row, edge to edge
            x = 1
            for j in range(left, len(columns)):
                self.put(y, x, cell(row[j], widths[j]), style | (curses.A_BOLD if is_cur and j == col_cur else 0))
                x += widths[j] + 2
        if not rows:
            self.put(y0 + 1, 2, "(nothing to show)", curses.A_DIM)
        return f" row {row_cur + 1}/{len(rows)} " if rows else ""

    def draw_footer(self, y):
        st = self.style
        W = self.scr.getmaxyx()[1]
        self.bar(y, st["label"])
        x = 0
        for key, action, label in BINDINGS:
            if not self.allowed(action):
                continue
            if x + len(key) + len(label) + 4 >= W:
                break
            self.put(y, x, f" {key} ", st["key"])
            self.put(y, x + len(key) + 2, f" {label} ", st["label"])
            x += len(key) + len(label) + 4
        theme = f" theme: {self.theme} "
        if x + len(theme) < W - 1:
            self.put(y, W - len(theme) - 1, theme, st["label"])

    # ------------------------------------------------------------------ actions
    def allowed(self, action):
        stages = ACTION_STAGES.get(action)
        return stages is None or self.action in stages

    def tab_prompt(self, tab):
        if not self.verbose:
            with self.info_lock:
                self.info.clear()
        o = self.options
        if tab == "node":
            info = f"Press 'g' to toggle nodes: {'Available' if o['only_available_nodes'] else 'All'}"
        elif tab == "history":
            info = (f"Press 'h' to toggle job states: {'Completed' if o['only_completed_history'] else 'All'}  | "
                    f"Press 'H' to toggle history range: {o['history_range']}")
        else:
            info = (f"Press 'j' to toggle job states: {'Running' if o['only_running_jobs'] else 'All'}  | "
                    f"Press 'J' to toggle user range: {'Me' if o['only_my_jobs'] else 'All'}")
        self.write(info)

    def show_tab(self, tab, option):
        if self.action == tab:
            self.options[option] = not self.options[option]
        self.action = self.active = tab
        self.fetch(tab)
        self.tab_prompt(tab)

    def action_display_nodes(self):
        self.show_tab("node", "only_available_nodes")

    def action_display_history_jobs(self):
        self.show_tab("history", "only_completed_history")

    def action_display_jobs(self):
        self.show_tab("job", "only_running_jobs")

    def action_abort(self):
        a = self.action
        if a == "delete":
            self.write("Delete: aborted")
            self.selected, self.delete_ids = [], ""
        elif a == "select":
            self.write("Select: none")
            self.selected = []
        elif a in ("node", "history"):
            self.active = "job"
            self.tab_prompt("job")
        elif a == "job":
            raise SystemExit
        self.action = self.active
        self.fetch(self.active)

    def report_selection(self):
        if self.selected:
            self.action = "select"
            self.write(f"Select: {' '.join(self.selected)}")
        else:
            self.action = "job"
            self.write("Select: none")

    def toggle(self, job):
        if job in self.selected:
            self.selected.remove(job)
            return False
        self.selected.append(job)
        return True

    def action_select(self):
        self.toggle(self.current_job())
        self.report_selection()
        self.move(1, 0)

    def action_select_inverse(self):
        for i, row in enumerate(self.view["job"]):
            if self.toggle(row[0]):
                self.cursor["job"][0] = i
        self.report_selection()

    def action_refresh(self):
        self.fetch(self.action)

    def action_confirm(self):
        result = subprocess.run(["scancel", *self.delete_ids.split()], capture_output=True, text=True)
        self.write(f"Delete: {self.delete_ids}? {'succeeded' if result.returncode == 0 else 'failed'}")
        if result.stderr.strip():
            self.write(result.stderr.strip())
        self.selected, self.delete_ids = [], ""
        self.action = "job"
        self.fetch("job")

    def action_sort(self):
        table = self.action
        column = self.cursor[table][1]
        order = self.sort[table]
        ascending = False if not order or order[0] != column else not order[1]
        self.sort[table] = (column, ascending)
        self.resort(table)
        self.cursor[table][0] = 0
        columns = self.data[table][0]
        if columns:
            self.write(f"Sort: {columns[column]} {'ascending' if ascending else 'descending'}")

    def action_delete(self):
        self.delete_ids = self.current_job() if self.action == "job" else " ".join(self.selected)
        self.write(f"Delete: {self.delete_ids}? press <<ENTER>> to confirm, q to abort")
        self.action = "delete"

    def action_print_gpustat(self):
        job = self.current_job()

        def work():
            try:
                self.write(self.run(["srun", "--jobid", job, "--overlap", "gpustat"], timeout=3).rstrip())
            except Exception as e:
                self.error("gpustat", e)
        threading.Thread(target=work, daemon=True).start()
        self.write(f"gpustat on job {job} ...")

    def outside(self, cmd):
        """Run an interactive command on the terminal, then return to the UI."""
        curses.def_prog_mode()
        curses.endwin()
        original = signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl-C goes to the command
        try:
            subprocess.run(cmd, preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
        finally:
            signal.signal(signal.SIGINT, original)
            curses.reset_prog_mode()
            curses.curs_set(0)
            self.scr.clear()

    def action_open_shell(self):
        self.outside(["srun", "--jobid", self.current_job(), "--overlap", "--pty", os.environ.get("SHELL", "bash")])

    def action_open_log(self):
        path = data.log_path(self.current_job(), self.action == "history", run=self.run)
        if not os.path.exists(path):
            raise FileNotFoundError(f"Log file not found: {path}")
        self.outside(["less", "+G", path])  # in less: F follows new output, q returns
        self.write(f"Log: {path}")

    def action_toggle_user_range(self):
        self.options["only_my_jobs"] = not self.options["only_my_jobs"]
        self.fetch("job")
        self.tab_prompt("job")

    def action_toggle_history_range(self):
        ranges = list(data.HISTORY_RANGES)
        r = self.options["history_range"]
        self.options["history_range"] = ranges[(ranges.index(r) + 1) % len(ranges) if r in ranges else 0]
        self.fetch("history")
        self.tab_prompt("history")

    def action_cycle_theme(self):
        names = list(THEMES)
        self.theme = names[(names.index(self.theme) + 1) % len(names)]
        self.setup_colors()
        self.write(f"Theme: {self.theme}  (start with it: slurme --theme {self.theme})")

    # ------------------------------------------------------------------ input
    def move(self, drow, dcol, absolute_row=None):
        table = self.active
        rows = self.view[table]
        cur = self.cursor[table]
        if absolute_row is not None:
            cur[0] = absolute_row
        cur[0] = max(0, min(cur[0] + drow, len(rows) - 1))
        cur[1] = max(0, min(cur[1] + dcol, len(self.data[table][0]) - 1))

    def navigate(self, k):
        H, _ = self.scr.getmaxyx()
        page = max(1, H - H // 5 - 8)
        moves = {curses.KEY_UP: (-1, 0), curses.KEY_DOWN: (1, 0), curses.KEY_LEFT: (0, -1), curses.KEY_RIGHT: (0, 1),
                 curses.KEY_PPAGE: (-page, 0), curses.KEY_NPAGE: (page, 0)}
        if k in moves:
            self.move(*moves[k])
        elif k == curses.KEY_HOME:
            self.move(0, 0, absolute_row=0)
        elif k == curses.KEY_END:
            self.move(0, 0, absolute_row=len(self.view[self.active]) - 1)
        else:
            return False
        return True

    def handle(self, k):
        if k in (3, 17):  # Ctrl-C, Ctrl-Q
            raise SystemExit
        if k == curses.KEY_RESIZE or self.navigate(k):
            return
        key = "\n" if k in (curses.KEY_ENTER, 10, 13) else chr(k) if 0 <= k < 256 else None
        action = KEYS.get(key)
        if action and self.allowed(action):
            try:
                getattr(self, f"action_{action}")()
            except SystemExit:
                raise
            except Exception as e:
                self.error(action, e)

    def loop(self):
        curses.curs_set(0)
        self.scr.keypad(True)
        self.scr.timeout(100)
        self.setup_colors()
        for table in TABLES:
            self.fetch(table)
        self.tab_prompt("job")
        last_draw = 0
        while True:
            changed = self.apply_incoming()
            if changed or time.time() - last_draw > 1:
                self.draw()
                last_draw = time.time()
            k = self.scr.getch()
            if self.interval > 0 and time.time() - self.last_auto >= self.interval:
                self.last_auto = time.time()
                if self.action in ("job", "node"):
                    self.fetch(self.action)
            if k == -1:
                continue
            try:
                self.handle(k)
            except SystemExit:
                return
            self.apply_incoming()
            self.draw()
            last_draw = time.time()


def run_ui(verbose=False, interval=10, history_range="1 week", theme=None):
    try:
        locale.setlocale(locale.LC_ALL, "")
    except locale.Error:
        pass
    os.environ.setdefault("ESCDELAY", "25")
    theme = theme or os.environ.get("SLURME_THEME")
    try:
        curses.wrapper(lambda scr: Slurme(scr, verbose, interval, history_range, theme).loop())
    except KeyboardInterrupt:
        pass
