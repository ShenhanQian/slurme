"""Curses terminal UI for Slurm: jobs, GPUs and history; the hovered job's log below, full logs in less."""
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

# Two themes. Each element: (fg, bg) in the 256-colour palette, (fg, bg) for 8-colour terminals, and
# attributes. "dark" is Slurman's look (Textual's dark theme: background #121212, primary #0178D4,
# accent #ffa62b): a bold header strip with a second row in its colour, two-row tabs (as in slurm-pilot:
# the active one in the page's background, opening onto the table, the others in the header strip's, so
# only the cell cursor is blue), a bold header band, a blue cell cursor, selected jobs bold on orange3, a
# white "Info" box and keys in orange on #303030. "light" mirrors it: the greys inverted, the same accents.
B, R = curses.A_BOLD, curses.A_REVERSE
K8, R8, G8, Y8, BL8, M8, C8, W8 = range(8)
THEMES = {
    "dark": {
        "base": ((253, 233), (W8, K8), 0), "title": ((253, 236), (W8, K8), B),
        "tab": ((246, 236), (W8, K8), 0), "tab_active": ((253, 233), (W8, K8), B),
        "header": ((253, 233), (W8, K8), B),
        "cursor": ((253, 236), (W8, K8), 0), "cell": ((231, 32), (W8, BL8), B),
        "selected": ((16, 221), (K8, Y8), B), "selected_cursor": ((16, 215), (K8, Y8), B),
        "key": ((221, 236), (Y8, K8), B), "label": ((253, 236), (W8, K8), 0),
        "border": ((255, 233), (W8, K8), 0), "box_title": ((255, 233), (W8, K8), B),
        "error": ((167, 233), (R8, K8), B),
        "running": ((114, 233), (G8, K8), B), "pending": ((222, 233), (Y8, K8), 0),
        "failed": ((203, 233), (R8, K8), B), "stopped": ((176, 233), (M8, K8), 0),
        "done": ((244, 233), (W8, K8), 0),
    },
    "light": {
        "base": ((234, 231), (K8, W8), 0), "title": ((234, 254), (K8, W8), B),
        "tab": ((244, 254), (K8, W8), 0), "tab_active": ((234, 231), (K8, W8), B),
        "header": ((234, 231), (K8, W8), B),
        "cursor": ((234, 254), (K8, W8), 0), "cell": ((234, 153), (K8, C8), B),
        "selected": ((16, 221), (K8, Y8), B), "selected_cursor": ((16, 215), (K8, Y8), B),
        "key": ((32, 255), (BL8, W8), B), "label": ((234, 255), (K8, W8), 0),
        "border": ((234, 231), (K8, W8), 0), "box_title": ((234, 231), (K8, W8), B),
        "error": ((124, 231), (R8, W8), B),
        "running": ((28, 231), (G8, W8), B), "pending": ((130, 231), (Y8, W8), 0),
        "failed": ((160, 231), (R8, W8), B), "stopped": ((90, 231), (M8, W8), 0),
        "done": ((246, 231), (K8, W8), 0),
    },
}
DEFAULT_THEME = "dark"
ELEMENTS = list(THEMES["dark"])
# without colour support: attributes only, so the tabs, cursor and selection stay visible
MONO = {"base": 0, "title": R | B, "tab": R, "tab_active": B, "header": B,
        "cursor": R, "cell": R | B, "selected": B, "selected_cursor": R | B, "key": R | B, "label": 0,
        "border": 0, "box_title": B, "error": B,
        "running": B, "pending": 0, "failed": B, "stopped": 0, "done": curses.A_DIM}
# job states (squeue and sacct) to the state colours above, the same as slurm-pilot's task states
STATE_STYLES = {
    "running": ("RUNNING", "COMPLETING", "CONFIGURING", "STAGE_OUT", "SIGNALING"),
    "pending": ("PENDING", "REQUEUED", "REQUEUE_HOLD", "REQUEUE_FED", "RESIZING", "SUSPENDED", "RESV_DEL_HOLD"),
    "failed": ("FAILED", "TIMEOUT", "OUT_OF_MEMORY", "NODE_FAIL", "BOOT_FAIL", "DEADLINE", "SPECIAL_EXIT"),
    "stopped": ("CANCELLED", "PREEMPTED", "STOPPED", "REVOKED"),
    "done": ("COMPLETED",),
}
STATE_STYLE = {state: name for name, states in STATE_STYLES.items() for state in states}


def state_style(text):
    """The style name for a job state such as "CANCELLED by 123" or "OUT_OF_ME+" (sacct cuts long ones)."""
    word = text.split()[0].rstrip("+") if text.strip() else ""
    if word in STATE_STYLE:
        return STATE_STYLE[word]
    matches = {STATE_STYLE[s] for s in STATE_STYLE if word and s.startswith(word)}
    return matches.pop() if len(matches) == 1 else None

# stages in which each action is allowed (actions not listed are always allowed)
ACTION_STAGES = {
    "display_nodes": TABLES,
    "display_history_jobs": TABLES,
    "display_jobs": TABLES,
    "next_tab": TABLES,
    "prev_tab": TABLES,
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
    ("tab", "next_tab", "Switch"),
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
KEYS = {{"space": " ", "enter": "\n", "tab": "\t"}.get(key, key): action for key, action, _ in BINDINGS}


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
        self.logs, self.logs_pending = {}, set()  # job -> its StdOut path, or an Exception; jobs being looked up
        self.pinned = None  # (job, title, lines): output (gpustat) shown in the box until the cursor leaves the job
        self.lock, self.busy, self.again, self.incoming = threading.Lock(), set(), set(), {}
        self.last_auto = time.time()
        self.theme = theme if theme in THEMES else DEFAULT_THEME
        self.style = {}
        # box-drawing characters need a UTF-8 terminal; otherwise plain ASCII
        self.unicode = locale.getpreferredencoding(False).lower().replace("-", "") == "utf8"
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
        """Run a command; its error output goes to the message line, never onto the screen."""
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

    # ------------------------------------------------------------------ the hovered job's log
    def hovered_log(self):
        """The hovered job of the Jobs or History tab and its log path (None while it is looked up, or an
        Exception). History rows carry their StdOut; for the queue it is looked up with scontrol, once."""
        table = self.active
        job = self.current_key(table)
        if job is None:
            return None, None
        if table == "history":
            columns, _ = self.data["history"]
            row = self.view["history"][self.cursor["history"][0]]
            if "StdOut" not in columns or not row[columns.index("StdOut")]:
                return job, RuntimeError("sacct gives no StdOut for this job")
            name = row[columns.index("JobName")] if "JobName" in columns else ""
            base, _, task = job.partition("_")  # array jobs: 1234_5
            path = row[columns.index("StdOut")]
            for k, v in (("%j", job), ("%x", name), ("%A", base), ("%a", task)):
                path = path.replace(k, v)
            return job, path
        with self.lock:
            known, pending = job in self.logs, job in self.logs_pending
            if not known and not pending:
                self.logs_pending.add(job)
                threading.Thread(target=self._find_log, args=(job,), daemon=True).start()
            return job, self.logs.get(job)

    def _find_log(self, job):
        try:
            path = data.log_path(job, False, run=self.run_quiet)
        except Exception as e:  # shown in the box, not as an error message
            path = e
        with self.lock:
            self.logs[job] = path
            self.logs_pending.discard(job)

    @staticmethod
    def run_quiet(cmd, timeout=10):
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if p.returncode:
            raise RuntimeError((p.stderr.strip().splitlines() or [f"exit code {p.returncode}"])[-1])
        return p.stdout

    @staticmethod
    def tail(path, n):
        """The last n lines of a file, as a terminal shows them (a carriage return overwrites the line)."""
        try:
            with open(path, "rb") as f:
                f.seek(0, os.SEEK_END)
                f.seek(max(0, f.tell() - 65536))
                text = f.read().decode("utf-8", "replace")
        except OSError as e:
            return [f"(cannot read the log: {e.strerror})"]
        # split on newlines only (splitlines would also split on the \r of progress bars)
        lines = [line.rstrip("\r").rsplit("\r", 1)[-1].expandtabs() for line in text.split("\n")]
        if lines and lines[-1] == "":
            lines.pop()
        return lines[-n:] if n > 0 else []

    def box_content(self, n):
        """(title, path or "", lines) for the bottom box: the hovered job's log on the Jobs and History tabs."""
        if self.active in ("job", "history"):
            job, path = self.hovered_log()
            if self.pinned and self.pinned[0] == job:
                return self.pinned[1], "", self.pinned[2][-n:]
            self.pinned = None
            if job is None:
                return "Log", "", ["(no job)"]
            if path is None:  # looked up in the background; the box stays empty meanwhile
                return f"Log of {job}", "", []
            if isinstance(path, Exception):
                return f"Log of {job}", "", [f"(no log: {path})"]
            if not os.path.exists(path):  # a queued job has not written it yet; a past one's was moved or deleted
                return f"Log of {job}", path, ["(no log file yet)" if self.active == "job" else "(log file not found)"]
            return f"Log of {job}", path, self.tail(path, n) or ["(empty)"]
        return "", "", []

    # ------------------------------------------------------------------ drawing
    def setup_colors(self):
        theme = THEMES[self.theme]
        colors = curses.has_colors()
        if colors:
            curses.start_color()
            try:
                curses.use_default_colors()
                default = -1
            except curses.error:
                default = curses.COLOR_BLACK
            rich = curses.COLORS >= 256
        entries = [(name, *theme[name]) for name in ELEMENTS]
        # the state colours on the cursor row's background, so the cursor row keeps its state's colour
        cur256, cur8, _ = theme["cursor"]
        for name in STATE_STYLES:
            (fg256, _), (fg8, _), extra = theme[name]
            entries.append((name + "_cursor", (fg256, cur256[1]), (fg8, cur8[1]), extra))
        for i, (name, c256, c8, extra) in enumerate(entries, 1):
            if colors:
                fg, bg = c256 if rich else c8
                curses.init_pair(i, default if fg == -1 else fg, default if bg == -1 else bg)
                self.style[name] = curses.color_pair(i) | extra
            else:
                self.style[name] = MONO[name.removesuffix("_cursor")] | (R if name.endswith("_cursor") else 0)
        self.scr.bkgd(" ", self.style["base"])  # the whole screen's background (Slurman paints #121212)
        self.box = "┌┐└┘─│" if self.unicode else "++++-|"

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
        tl, tr, bl, br, hz, vt = self.box
        # header strip: "Slurme v0.2.4" centred, the version faint; host and clock on the right
        self.bar(0, st["title"])
        name, ver = "Slurme", f" v{self.version}"
        title = name + ver
        x = max(0, (W - len(title)) // 2)
        self.put(0, x, name, st["title"])
        self.put(0, x + len(name), ver, st["tab"])  # the inactive tabs' grey on the strip's colour
        if self.unicode:
            self.put(0, 1, "⭘", st["title"])  # Textual's header icon
        clock = f"{HOSTNAME} | {datetime.now():%H:%M:%S} "
        if len(clock) + len(title) + 4 < W:
            self.put(0, W - len(clock), clock, st["title"])
        # the header strip's second row, then two-row tabs: equal widths, label centred; the active one in the
        # page's background, opening onto the table, the others in the header strip's colour
        s = self.stats
        labels = {"node": f"GPUs: {s.get('ngpus_avail', 0)}/{s.get('ngpus', 0)}",
                  "history": f"History: {s.get('nhistory_completed', 0)}/{s.get('nhistory', 0)}",
                  "job": f"Jobs: {s.get('njobs_running', 0)}/{s.get('njobs', 0)}"}
        self.bar(1, st["title"])
        width = W // len(TAB_ORDER)
        for i, tab in enumerate(TAB_ORDER):  # the last tab takes the remainder
            w = width if i < len(TAB_ORDER) - 1 else W - i * width
            style = st["tab_active"] if tab == self.active else st["tab"]
            for row, text in ((2, labels[tab][:w]), (3, "")):
                self.put(row, i * width, text.center(w), style)
        # table, the hovered job's log in a box (Jobs and History tabs), the message bar, the footer
        footer_y = H - 1
        message_y = H - 2
        if self.active == "node":  # no box: the table reaches the message bar, its position on the right of it
            position = self.draw_table(self.active, 4, message_y - 1) or ""
            self.draw_message(message_y, position)
            self.draw_footer(footer_y)
            scr.refresh()
            return
        info_h = max(3, H // 5)
        top = message_y - info_h - 2  # the box: top border, info_h lines, bottom border
        rows = len(self.view[self.active]) if self.active in self.loaded else 0
        if self.active in self.loaded and 4 + 1 + rows + 1 < top:  # a short table: the log takes the space below it
            top = 4 + 1 + rows + 1  # header, rows, one blank line
            info_h = message_y - top - 2
        position = self.draw_table(self.active, 4, top - 1) or ""  # below the title strip and the tabs
        box_title, path, lines = self.box_content(info_h)
        self.put(top, 0, tl + hz * (W - 2) + tr, st["border"])
        if path:  # "Log of 1234: /path/to/out", the path clipped from the left (its end tells logs apart)
            room = max(8, W - 8 - len(box_title) - 2 - (len(position) + 2 if position else 0))
            box_title += ": " + (path if len(path) <= room else "..." + path[len(path) - room + 3:])
        self.put(top, 2, f" {box_title} ", st["box_title"])
        if position:
            self.put(top, max(9, W - len(position) - 2), position, st["border"])
        for i in range(info_h):
            y = top + 1 + i
            self.put(y, 0, vt, st["border"])
            self.put(y, W - 1, vt, st["border"])
            if i < len(lines):
                line = lines[i][:W - 4]
                self.put(y, 2, line, st["error"] if "Error (" in line else 0)
        self.put(top + info_h + 1, 0, bl + hz * (W - 2) + br, st["border"])
        self.draw_message(message_y)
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
        row_cur, col_cur = self.cursor[table]
        # columns are capped at MAX_COL_WIDTH, except the cursor column, which widens to show its full text
        widths = [min(MAX_COL_WIDTH if i != col_cur else max(MAX_COL_WIDTH, W - 3),
                      max([len(c)] + [len(r[i]) for r in rows])) for i, c in enumerate(columns)]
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

        self.bar(y0, st["header"])  # the header row is a band across the screen, as in Slurman's table
        x = 1
        for j in range(left, len(columns)):
            self.put(y0, x - 1, " " + cell(columns[j], widths[j]) + " ", st["header"])
            x += widths[j] + 2
        selected = set(self.selected) if table == "job" else set()
        state_col = next((j for j, c in enumerate(columns) if c in ("STATE", "State")), None) if table != "node" else None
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
                if is_cur and j == col_cur:  # the cell cursor, as in Slurman: the cell that s sorts by
                    self.put(y, x - 1, " " + cell(row[j], widths[j]) + " ", st["cell"])
                else:
                    attr = style
                    if j == state_col and not is_sel:  # the state in its colour, on plain and cursor rows
                        name = state_style(row[j])
                        if name:
                            attr = st[name + "_cursor"] if is_cur else st[name]
                    self.put(y, x, cell(row[j], widths[j]), attr)
                x += widths[j] + 2
        if not rows:
            self.put(y0 + 1, 2, "(nothing to show)", curses.A_DIM)
        return f" row {row_cur + 1}/{len(rows)} " if rows else ""

    def draw_message(self, y, right=""):
        """The latest message (key hints, prompts, results, errors); `right` goes at the right end."""
        W = self.scr.getmaxyx()[1]
        with self.info_lock:
            message = self.info[-1] if self.info else ""
        room = W - 2 - (len(right) + 2 if right else 0)
        self.put(y, 1, message[:room], self.style["error"] if "Error (" in message else B)
        if right:
            self.put(y, W - len(right) - 1, right, self.style["border"])

    def draw_footer(self, y):
        st = self.style
        W = self.scr.getmaxyx()[1]
        self.bar(y, st["label"])
        x = 0
        for key, action, label in BINDINGS:  # Textual's footer: " key label " with the key in the accent colour
            if not self.allowed(action):
                continue
            if x + len(key) + len(label) + 4 >= W:
                break
            self.put(y, x, f" {key}", st["key"])
            self.put(y, x + len(key) + 1, f" {label} ", st["label"])
            x += len(key) + len(label) + 3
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

    def switch_tab(self, step):
        """Tab / Shift-Tab: the next or previous tab, left to right, without toggling any filter."""
        tab = TAB_ORDER[(TAB_ORDER.index(self.active) + step) % len(TAB_ORDER)]
        self.action = self.active = tab
        self.fetch(tab)
        self.tab_prompt(tab)

    def action_next_tab(self):
        self.switch_tab(1)

    def action_prev_tab(self):
        self.switch_tab(-1)

    def action_display_nodes(self):
        self.show_tab("node", "only_available_nodes")

    def action_display_history_jobs(self):
        self.show_tab("history", "only_completed_history")

    def action_display_jobs(self):
        self.show_tab("job", "only_running_jobs")

    def action_abort(self):
        a = self.action
        if self.pinned and self.active == "job" and a in ("job", "select"):  # back from gpustat to the job's log
            self.pinned = None
            self.write("Back to the log")
            return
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
        self.tab_prompt(self.action)  # clears the messages (unless verbose), leaving the tab's hint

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
                out = self.run(["srun", "--jobid", job, "--overlap", "gpustat"], timeout=3).rstrip()
                self.pinned = (job, f"gpustat on {job}", out.splitlines())  # in the box until the cursor moves on
                self.write(f"gpustat on job {job}: shown below; q returns to the log")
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
        page = max(1, H - H // 5 - 11)  # the table's visible rows, less one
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
        action = "prev_tab" if k == curses.KEY_BTAB else KEYS.get(key)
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
