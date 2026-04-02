"""
form.py — Tkinter input form launched as a subprocess when an event is detected.

Usage (internal):
    python -m activity_daemon.form --event-id <sha1>

The form reads the pending event from state.db, shows a pre-filled GUI with
all fields editable, validates required inputs, then writes to the CSV log and
marks the event as 'logged' (or 'skipped') in state.db.
"""

import argparse
import sys

try:
    import tkinter as tk
    from tkinter import ttk, messagebox
    TKINTER_OK = True
except ImportError:
    TKINTER_OK = False

from . import state, logger, config as cfg


# ── Colour / style constants ──────────────────────────────────────────────────

BG         = "#1e1e2e"
BG_CARD    = "#2a2a3e"
FG         = "#cdd6f4"
FG_DIM     = "#7f849c"
ACCENT     = "#89b4fa"
DANGER     = "#f38ba8"
SUCCESS    = "#a6e3a1"
FONT_MAIN  = ("Inter", 13)
FONT_LABEL = ("Inter", 11)
FONT_BADGE = ("Inter", 11, "bold")

BADGE_COLORS = {
    "Task":             "#f9e2af",
    "Meeting":          "#89dceb",
    "Reviews":          "#cba6f7",
    "Resolve comments": "#fab387",
}

SOURCE_LABELS = {
    "github_pr":      "GitHub — New PR",
    "github_comment": "GitHub — PR Comment",
    "slack_huddle":   "Slack — Huddle",
}


# ── Helpers ───────────────────────────────────────────────────────────────────

def _make_entry(parent, textvariable, readonly=False, width=46) -> ttk.Entry:
    style = "Readonly.TEntry" if readonly else "TEntry"
    e = ttk.Entry(parent, textvariable=textvariable,
                  style=style, width=width, font=FONT_MAIN)
    if readonly:
        e.configure(state="readonly")
    return e


def _label(parent, text, dim=False) -> ttk.Label:
    fg = FG_DIM if dim else FG
    return ttk.Label(parent, text=text, background=BG_CARD,
                     foreground=fg, font=FONT_LABEL)


# ── Main form class ───────────────────────────────────────────────────────────

class ActivityForm:
    def __init__(self, root: tk.Tk, event_id: str, event_data: dict):
        self.root       = root
        self.event_id   = event_id
        self.event_data = event_data
        self.submitted  = False

        entry_type = event_data.get("type", "Meeting")

        # ── Window setup ──────────────────────────────────────────────────────
        root.title("Log Activity")
        root.configure(bg=BG)
        root.resizable(False, False)
        root.lift()
        root.attributes("-topmost", True)

        self._apply_styles(root)
        self._build_ui(entry_type)

        # Centre on screen
        root.update_idletasks()
        sw = root.winfo_screenwidth()
        sh = root.winfo_screenheight()
        w  = root.winfo_reqwidth()
        h  = root.winfo_reqheight()
        root.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")

    # ── Styles ────────────────────────────────────────────────────────────────

    def _apply_styles(self, root: tk.Tk) -> None:
        style = ttk.Style(root)
        style.theme_use("clam")

        style.configure("TEntry",
                        fieldbackground="#313244", foreground=FG,
                        insertcolor=FG, bordercolor="#45475a",
                        lightcolor="#45475a", darkcolor="#45475a",
                        padding=6, font=FONT_MAIN)
        style.configure("Readonly.TEntry",
                        fieldbackground="#1e1e2e", foreground=FG_DIM,
                        bordercolor="#313244", padding=6, font=FONT_MAIN)
        style.configure("TCombobox",
                        fieldbackground="#313244", foreground=FG,
                        background="#313244", selectbackground="#45475a",
                        padding=6, font=FONT_MAIN)
        style.map("TCombobox", fieldbackground=[("readonly", "#313244")])
        style.configure("TButton",
                        background="#313244", foreground=FG,
                        bordercolor="#45475a", padding=(12, 6),
                        font=FONT_MAIN)
        style.map("TButton",
                  background=[("active", "#45475a")])
        style.configure("Log.TButton",
                        background=ACCENT, foreground="#1e1e2e",
                        font=("Inter", 13, "bold"), padding=(12, 7))
        style.map("Log.TButton",
                  background=[("active", "#74c7ec")])
        style.configure("Skip.TButton",
                        background="#313244", foreground=DANGER,
                        padding=(12, 7))

    # ── UI layout ─────────────────────────────────────────────────────────────

    def _build_ui(self, entry_type: str) -> None:
        ev   = self.event_data
        cats = logger.get_categories()

        card = tk.Frame(self.root, bg=BG_CARD, padx=24, pady=20)
        card.pack(padx=16, pady=16, fill="both", expand=True)

        # Header: source badge + title
        source_label = SOURCE_LABELS.get(ev.get("source", ""), "Activity Detected")
        badge_bg  = BADGE_COLORS.get(entry_type, "#585b70")
        badge_txt = entry_type

        hdr = tk.Frame(card, bg=BG_CARD)
        hdr.pack(fill="x", pady=(0, 16))

        tk.Label(hdr, text=f"  {badge_txt}  ",
                 bg=badge_bg, fg="#1e1e2e",
                 font=FONT_BADGE, padx=4, pady=2).pack(side="left")
        tk.Label(hdr, text=f"  {source_label}",
                 bg=BG_CARD, fg=FG_DIM, font=FONT_LABEL).pack(side="left")

        # ── Fields ────────────────────────────────────────────────────────────

        def row(label_text, required=False):
            f = tk.Frame(card, bg=BG_CARD)
            f.pack(fill="x", pady=4)
            suffix = " *" if required else ""
            _label(f, label_text + suffix).pack(anchor="w")
            return f

        # Title
        self.v_title = tk.StringVar(value=ev.get("title", ""))
        r = row("Title", required=True)
        _make_entry(r, self.v_title).pack(fill="x", pady=(2, 0))

        # Description
        is_task = (entry_type == "Task")
        self.v_desc = tk.StringVar(value=ev.get("description", ""))
        r = row("Description", required=is_task)
        _make_entry(r, self.v_desc).pack(fill="x", pady=(2, 0))

        # Ticket (Task + Reviews)
        if entry_type in ("Task", "Reviews", "Resolve comments"):
            self.v_ticket = tk.StringVar(value=ev.get("ticket", ""))
            r = row("Ticket / PR URL", required=is_task)
            _make_entry(r, self.v_ticket).pack(fill="x", pady=(2, 0))
        else:
            self.v_ticket = tk.StringVar(value="")

        # Category (Task only)
        if entry_type == "Task":
            self.v_category = tk.StringVar(value=ev.get("category", ""))
            r = row("Category", required=True)
            cb = ttk.Combobox(r, textvariable=self.v_category,
                              values=cats, width=44, font=FONT_MAIN)
            cb.pack(fill="x", pady=(2, 0))
        else:
            self.v_category = tk.StringVar(value="")

        # Status (Task only)
        if entry_type == "Task":
            self.v_status = tk.StringVar(value=ev.get("status", "IN_PROGRESS"))
            r = row("Status", required=True)
            sf = tk.Frame(r, bg=BG_CARD)
            sf.pack(anchor="w", pady=(2, 0))
            for val, label in [("IN_PROGRESS", "In Progress"), ("DONE", "Done")]:
                tk.Radiobutton(
                    sf, text=label, variable=self.v_status, value=val,
                    bg=BG_CARD, fg=FG, selectcolor="#313244",
                    activebackground=BG_CARD, activeforeground=FG,
                    font=FONT_MAIN, indicatoron=True,
                ).pack(side="left", padx=(0, 16))
        else:
            self.v_status = tk.StringVar(value="")

        # ── Buttons ───────────────────────────────────────────────────────────

        sep = tk.Frame(card, bg="#45475a", height=1)
        sep.pack(fill="x", pady=(16, 12))

        btn_row = tk.Frame(card, bg=BG_CARD)
        btn_row.pack(fill="x")

        ttk.Button(btn_row, text="Skip",
                   style="Skip.TButton",
                   command=self._on_skip).pack(side="right", padx=(8, 0))
        ttk.Button(btn_row, text="  Log It  ",
                   style="Log.TButton",
                   command=self._on_submit).pack(side="right")

        # Required fields hint
        _label(card, "* required fields", dim=True).pack(
            anchor="w", pady=(8, 0))

    # ── Actions ───────────────────────────────────────────────────────────────

    def _on_skip(self) -> None:
        state.update_event_status(self.event_id, "skipped")
        self.root.destroy()

    def _on_submit(self) -> None:
        entry_type = self.event_data.get("type", "Meeting")
        title      = self.v_title.get().strip()
        desc       = self.v_desc.get().strip()
        ticket     = self.v_ticket.get().strip()
        category   = self.v_category.get().strip()
        status     = self.v_status.get().strip()

        # Validate
        errors = []
        if not title:
            errors.append("Title is required.")
        if entry_type == "Task":
            if not desc:
                errors.append("Description is required for Task.")
            if not ticket:
                errors.append("Ticket is required for Task.")
            if not category:
                errors.append("Category is required for Task.")
            if status not in ("DONE", "IN_PROGRESS"):
                errors.append("Please select a status.")

        if errors:
            messagebox.showerror("Missing fields", "\n".join(errors),
                                 parent=self.root)
            return

        try:
            entry_id = logger.write_entry(
                entry_type=entry_type,
                title=title,
                description=desc,
                ticket=ticket,
                category=category,
                status=status,
            )
            state.update_event_status(self.event_id, "logged")
            self.submitted = True
            messagebox.showinfo(
                "Logged",
                f"✓ Activity saved (ID: {entry_id})",
                parent=self.root,
            )
            self.root.destroy()
        except ValueError as exc:
            messagebox.showerror("Validation error", str(exc), parent=self.root)
        except Exception as exc:
            messagebox.showerror("Error", f"Failed to save: {exc}", parent=self.root)


# ── Entry point ───────────────────────────────────────────────────────────────

def run_form(event_id: str) -> None:
    """Launch the tkinter form for a given event_id."""
    if not TKINTER_OK:
        print(
            "[form] tkinter is not available in this Python installation.\n"
            "       Use 'activity-daemon review' in your terminal instead.",
            file=sys.stderr,
        )
        sys.exit(1)

    state.init_db()
    event_data, status = state.get_event(event_id)

    if not event_data:
        print(f"[form] Event {event_id!r} not found in state DB.", file=sys.stderr)
        sys.exit(1)

    if status != "pending":
        print(f"[form] Event {event_id!r} is already '{status}'. Nothing to do.",
              file=sys.stderr)
        sys.exit(0)

    root = tk.Tk()
    form = ActivityForm(root, event_id, event_data)
    root.mainloop()


def main() -> None:
    parser = argparse.ArgumentParser(description="Activity log input form")
    parser.add_argument("--event-id", required=True, help="Event ID from state.db")
    args = parser.parse_args()
    run_form(args.event_id)


if __name__ == "__main__":
    main()
