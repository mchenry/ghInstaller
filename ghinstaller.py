#!/usr/bin/env python3
"""ghInstaller — install and update apps from GitHub repositories.

Keeps a list of repositories, shows which have a newer version on GitHub, and
downloads them as zips into a local Applications folder.

Run:  python ghinstaller.py   (or double-click ghInstaller.bat / ghInstaller.command)
Needs only Python 3.8+ with tkinter (included in the python.org installers).
"""
import json
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import filedialog, font, messagebox, simpledialog, ttk

import ghcore

HERE = Path(__file__).resolve().parent
CONFIG = HERE / "ghinstaller.json"
DEFAULT_APPS = HERE / "Applications"
MAX_RECENT = 15
AUTO_CHECK_SECONDS = 30 * 60      # check GitHub on startup at most this often

# The GitHub repo ghInstaller itself is published from, used for self-update.
# Fill this in before publishing (e.g. "your-org/ghInstaller"); users can also
# set it from the app, which saves it as "self_repo" in ghinstaller.json.
SELF_REPO = "mchenry/ghInstaller"
SELF_KEY = "__self__"             # key for ghInstaller's own row and check results
SELF_IID = "self"

MODE_LABELS = {"default": "default branch", "release": "latest release"}


def load_config():
    try:
        cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    cfg.setdefault("repos", [])       # [{repo, mode, ref}]
    cfg.setdefault("latest", {})      # repo key -> {ref, sha, date} or {error}
    cfg.setdefault("recent", [])
    cfg.setdefault("params", {})      # app key -> launch parameters string
    return cfg


def save_config(cfg):
    try:
        CONFIG.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    except OSError:
        pass   # read-only folder: just don't remember settings


def short_version(ref, sha=None, date=None):
    text = ref or ""
    if sha:
        text += f" @ {sha[:7]}"
    if date:
        text += f" ({date})"
    return text


class LaunchDialog:
    """Confirm a launch and let the user give parameters for the app's script.

    With edit_only=True it just edits the app's saved parameters (no launch).
    """

    def __init__(self, parent, script_name, source, args, edit_only=False):
        self.result = None
        self.edit_only = edit_only
        win = self.win = tk.Toplevel(parent)
        win.title("Parameters" if edit_only else "Launch")
        win.transient(parent)
        win.resizable(True, False)
        body = ttk.Frame(win, padding=12)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        if edit_only:
            ttk.Label(body, text=f"Parameters for {source}").grid(row=0, column=0, sticky="w")
            ttk.Label(body, text=f"Passed to {script_name or 'its start script'} each time "
                      "you launch it. Leave empty for none.",
                      foreground="gray").grid(row=1, column=0, sticky="w", pady=(0, 10))
        else:
            ttk.Label(body, text=f"Run {script_name} from {source}?").grid(
                row=0, column=0, sticky="w")
            ttk.Label(body, text="Only run software from sources you trust.",
                      foreground="gray").grid(row=1, column=0, sticky="w", pady=(0, 10))
        ttk.Label(body, text="Parameters (optional):").grid(row=2, column=0, sticky="w")
        self.args_var = tk.StringVar(value=args)
        entry = ttk.Entry(body, textvariable=self.args_var, width=56)
        entry.grid(row=3, column=0, sticky="we", pady=(2, 2))
        hint = ('e.g.  --port 8080 "C:\\My Files\\data.csv"' if sys.platform == "win32"
                else 'e.g.  --port 8080 "My Files/data.csv"')
        ttk.Label(body, text=hint, foreground="gray").grid(row=4, column=0, sticky="w")
        self.remember_var = tk.BooleanVar(value=True)
        if not edit_only:
            ttk.Checkbutton(body, text="Remember these parameters for this app",
                            variable=self.remember_var).grid(row=5, column=0, sticky="w",
                                                             pady=(8, 0))
        buttons = ttk.Frame(body)
        buttons.grid(row=6, column=0, sticky="e", pady=(12, 0))
        ttk.Button(buttons, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(buttons, text="Save" if edit_only else "Launch", command=self._ok,
                   default="active").pack(
            side="right", padx=(0, 6))
        win.bind("<Return>", lambda _e: self._ok())
        win.bind("<Escape>", lambda _e: win.destroy())
        entry.focus_set()
        entry.icursor("end")
        win.update_idletasks()
        x = parent.winfo_rootx() + (parent.winfo_width() - win.winfo_width()) // 2
        y = parent.winfo_rooty() + (parent.winfo_height() - win.winfo_height()) // 3
        win.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        win.grab_set()
        parent.wait_window(win)

    def _ok(self):
        args = self.args_var.get().strip()
        try:
            ghcore.split_args(args)
        except ghcore.InstallError as e:
            messagebox.showerror("Parameters", str(e), parent=self.win)
            return
        self.result = (args, self.remember_var.get())
        self.win.destroy()


class App:
    def __init__(self, root):
        self.root = root
        self.cfg = load_config()
        self.apps_dir = Path(self.cfg.get("apps_dir") or DEFAULT_APPS)
        self.events = queue.Queue()      # worker thread -> UI thread
        self.cancel = threading.Event()
        self.busy = False
        self.checking = set()            # repo keys being checked right now
        self.rows = {}                   # tree iid -> row info

        root.title("ghInstaller")
        root.minsize(940, 540)
        self._build()
        self.refresh()
        root.after(100, self._poll)
        stale = time.time() - self.cfg.get("last_check", 0) > AUTO_CHECK_SECONDS
        if (self.cfg["repos"] or self._self_entry()) and stale:
            root.after(400, self.on_check)

    # ================= layout =================

    def _build(self):
        pad = {"padx": 8, "pady": 4}
        outer = ttk.Frame(self.root, padding=10)
        outer.pack(fill="both", expand=True)

        # --- add a repository ---
        box = ttk.LabelFrame(outer, text="Add a repository", padding=8)
        box.pack(fill="x")
        box.columnconfigure(1, weight=1)
        ttk.Label(box, text="Repository:").grid(row=0, column=0, sticky="w", **pad)
        self.repo_var = tk.StringVar()
        self.repo_entry = ttk.Combobox(box, textvariable=self.repo_var, values=self.cfg["recent"])
        self.repo_entry.grid(row=0, column=1, sticky="ew", **pad)
        self.repo_entry.bind("<Return>", lambda _e: self.on_add(install=True))
        self.add_btn = ttk.Button(box, text="Add", command=lambda: self.on_add(install=False))
        self.add_btn.grid(row=0, column=2, **pad)
        self.add_install_btn = ttk.Button(box, text="Add & install",
                                          command=lambda: self.on_add(install=True))
        self.add_install_btn.grid(row=0, column=3, **pad)
        ttk.Label(box, text="owner/repo or a github.com link, e.g. ggml-org/llama.cpp",
                  foreground="gray").grid(row=1, column=1, columnspan=3, sticky="w", padx=8)

        ttk.Label(box, text="Track:").grid(row=2, column=0, sticky="w", **pad)
        self.mode_var = tk.StringVar(value="default")
        modes = ttk.Frame(box)
        modes.grid(row=2, column=1, columnspan=3, sticky="w", **pad)
        for text, value in (("Default branch", "default"), ("Latest release", "release"),
                            ("Branch, tag or commit:", "ref")):
            ttk.Radiobutton(modes, text=text, value=value, variable=self.mode_var,
                            command=self._mode_changed).pack(side="left", padx=(0, 12))
        self.ref_var = tk.StringVar()
        self.ref_entry = ttk.Entry(modes, textvariable=self.ref_var, width=18, state="disabled")
        self.ref_entry.pack(side="left")

        # --- applications folder ---
        loc = ttk.Frame(outer)
        loc.pack(fill="x", pady=(10, 4))
        ttk.Label(loc, text="Applications folder:").pack(side="left")
        self.dir_var = tk.StringVar(value=str(self.apps_dir))
        ttk.Label(loc, textvariable=self.dir_var, foreground="gray").pack(side="left", padx=6)
        ttk.Button(loc, text="Open", command=self.on_open_apps_dir).pack(side="right")
        ttk.Button(loc, text="Change…", command=self.on_change_dir).pack(side="right", padx=4)

        # --- repository list ---
        frame = ttk.LabelFrame(outer, text="Repositories", padding=8)
        frame.pack(fill="both", expand=True)
        cols = ("tracking", "installed", "latest", "status")
        self.tree = ttk.Treeview(frame, columns=cols, selectmode="browse", height=12)
        for col, text, width in (("#0", "Repository", 210), ("tracking", "Tracking", 110),
                                 ("installed", "Installed", 200), ("latest", "On GitHub", 200),
                                 ("status", "Status", 150)):
            self.tree.heading(col, text=text)
            self.tree.column(col, width=width, minwidth=60)
        bold = font.nametofont("TkDefaultFont").copy()
        bold.configure(weight="bold")
        self.tree.tag_configure("update", foreground="#1a7f37", font=bold)
        self.tree.tag_configure("problem", foreground="#b35900")
        self.tree.tag_configure("idle", foreground="gray")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self._on_select())
        self.tree.bind("<Double-1>", lambda _e: self.on_launch())
        sb = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        sb.pack(side="left", fill="y")
        self.tree.configure(yscrollcommand=sb.set)

        side = ttk.Frame(frame)
        side.pack(side="left", fill="y", padx=(8, 0))
        self.primary_btn = ttk.Button(side, text="Install", command=self.on_primary, width=18)
        self.launch_btn = ttk.Button(side, text="Launch", command=self.on_launch, width=18)
        self.params_btn = ttk.Button(side, text="Parameters…", command=self.on_params, width=18)
        self.folder_btn = ttk.Button(side, text="Open folder", command=self.on_open_app, width=18)
        self.clean_btn = ttk.Button(side, text="Clean reinstall", command=self.on_clean, width=18)
        self.remove_btn = ttk.Button(side, text="Remove…", command=self.on_remove, width=18)
        for b in (self.primary_btn, self.launch_btn, self.params_btn, self.folder_btn,
                  self.clean_btn, self.remove_btn):
            b.pack(fill="x", pady=2)
        ttk.Separator(side).pack(fill="x", pady=8)
        self.check_btn = ttk.Button(side, text="Check for updates", command=self.on_check, width=18)
        self.check_btn.pack(fill="x", pady=2)
        self.update_all_btn = ttk.Button(side, text="Update all", command=self.on_update_all,
                                         width=18)
        self.update_all_btn.pack(fill="x", pady=2)

        # --- status bar ---
        bar = ttk.Frame(outer)
        bar.pack(fill="x", pady=(8, 0))
        bar.columnconfigure(0, weight=1)
        self.status_var = tk.StringVar(value=self._token_note())
        ttk.Label(bar, textvariable=self.status_var).grid(row=0, column=0, sticky="w")
        self.progress = ttk.Progressbar(bar, mode="determinate", maximum=100, length=220)
        self.progress.grid(row=0, column=1, padx=6)
        self.cancel_btn = ttk.Button(bar, text="Cancel", command=self.cancel.set, state="disabled")
        self.cancel_btn.grid(row=0, column=2)

    def _token_note(self):
        if ghcore.get_token():
            return "Using your GITHUB_TOKEN (private repos allowed)."
        return "Public repositories only (set GITHUB_TOKEN for private ones)."

    def _mode_changed(self):
        self.ref_entry.configure(state="normal" if self.mode_var.get() == "ref" else "disabled")

    # ================= model =================

    def _tracked(self):
        return {r["repo"].lower(): r for r in self.cfg["repos"]}

    def _self_entry(self):
        """ghInstaller's own source as a tracked entry, or None if not set."""
        repo = self.cfg.get("self_repo") or SELF_REPO
        if not repo:
            return None
        return {"repo": repo, "mode": self.cfg.get("self_mode", "default"), "ref": None}

    def _scan(self):
        """Installed apps by repo key, plus folders not made by ghInstaller.
        Installed apps that aren't in the list yet are added to it."""
        installed, unmanaged = {}, []
        for path, meta in ghcore.installed_apps(self.apps_dir):
            if path.resolve() == HERE:
                continue        # ghInstaller itself has its own row
            if meta and meta.get("repo"):
                installed[meta["repo"].lower()] = (path, meta)
            else:
                unmanaged.append(path)
        tracked = self._tracked()
        added = False
        for key, (_path, meta) in installed.items():
            if key not in tracked:
                mode = meta.get("mode", "default")
                self.cfg["repos"].append({"repo": meta["repo"], "mode": mode,
                                          "ref": meta.get("ref") if mode == "ref" else None})
                added = True
        if added:
            save_config(self.cfg)
        return installed, unmanaged

    def _status(self, entry, meta, key):
        """(status text, tag) for a tracked repo."""
        if key in self.checking:
            return "checking…", "idle"
        latest = self.cfg["latest"].get(key)
        if latest and latest.get("error"):
            return ("⚠ Couldn't check" if meta else "⚠ Problem"), "problem"
        if not meta:
            if key == SELF_KEY:   # e.g. first run after downloading the zip by hand
                return ("Version unknown" if latest else "Not checked yet"), "idle"
            return "Not installed", "idle"
        outdated = ghcore.is_outdated(meta, latest, entry["mode"], entry.get("ref"))
        if outdated:
            return "⬆ Update available", "update"
        if outdated is False:
            return "✓ Up to date", ""
        return "Not checked yet", "idle"

    def refresh(self):
        selected = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        self.rows = {}
        installed, unmanaged = self._scan()
        updates = 0

        # ghInstaller's own row, pinned at the top
        entry = self._self_entry()
        meta = ghcore.read_meta(HERE)
        have = short_version(meta.get("ref"), meta.get("sha"), meta.get("date")) if meta else "unknown"
        if entry:
            latest = self.cfg["latest"].get(SELF_KEY) or {}
            remote = "?" if latest.get("error") else short_version(
                latest.get("ref"), latest.get("sha"), latest.get("date"))
            status, tag = self._status(entry, meta, SELF_KEY)
            tracking = f"{entry['repo']} ({MODE_LABELS.get(entry['mode'], entry['mode'])})"
        else:
            remote, status, tag, tracking = "", "Source not set", "idle", "not set"
        self.tree.insert("", "end", iid=SELF_IID, text="ghInstaller (this app)",
                         values=(tracking, have, remote, status), tags=(tag,) if tag else ())
        self.rows[SELF_IID] = {"key": SELF_KEY, "entry": entry, "path": HERE, "meta": meta,
                               "self": True}
        self._self_update = tag == "update"

        for entry in sorted(self.cfg["repos"], key=lambda r: r["repo"].lower()):
            key = entry["repo"].lower()
            path, meta = installed.get(key, (None, None))
            tracking = entry.get("ref") or MODE_LABELS.get(entry["mode"], entry["mode"])
            have = short_version(meta.get("ref"), meta.get("sha"), meta.get("date")) if meta else "—"
            latest = self.cfg["latest"].get(key) or {}
            if latest.get("error"):
                remote = "?"
            else:
                remote = short_version(latest.get("ref"), latest.get("sha"), latest.get("date"))
            status, tag = self._status(entry, meta, key)
            updates += tag == "update"
            iid = "repo:" + key
            self.tree.insert("", "end", iid=iid, text=entry["repo"],
                             values=(tracking, have, remote, status), tags=(tag,) if tag else ())
            self.rows[iid] = {"key": key, "entry": entry, "path": path, "meta": meta}
        for path in unmanaged:
            iid = "dir:" + str(path)
            self.tree.insert("", "end", iid=iid, text=path.name,
                             values=("", "—", "", "Not from ghInstaller"), tags=("idle",))
            self.rows[iid] = {"key": None, "entry": None, "path": path, "meta": None}
        self.update_all_btn.configure(text=f"Update all ({updates})" if updates else "Update all")
        self._updates = updates
        for iid in selected:
            if self.tree.exists(iid):
                self.tree.selection_set(iid)
        self._selection_changed()

    def _row(self, quiet=False):
        sel = self.tree.selection()
        if not sel:
            if not quiet:
                messagebox.showinfo("ghInstaller", "Select a repository in the list first.")
            return None
        return self.rows.get(sel[0])

    def _selection_changed(self):
        row = self._row(quiet=True)
        busy = self.busy
        def state(ok):
            return "normal" if ok and not busy else "disabled"
        installed = bool(row and row["path"])
        managed = bool(row and row["entry"])
        is_self = bool(row and row.get("self"))
        if is_self:
            self.primary_btn.configure(text="Update ghInstaller" if managed else "Set source…",
                                       state=state(True))
        else:
            self.primary_btn.configure(text="Update" if installed and managed else "Install",
                                       state=state(managed))
        self.launch_btn.configure(state=state(installed and not is_self))
        self.params_btn.configure(state=state((installed or managed) and not is_self))
        self.folder_btn.configure(state=state(installed))
        self.clean_btn.configure(state=state(installed and managed and not is_self))
        self.remove_btn.configure(state=state(row is not None and not is_self))
        self.check_btn.configure(state=state(bool(self.cfg["repos"] or self._self_entry())))
        self.update_all_btn.configure(state=state(getattr(self, "_updates", 0) > 0))
        for b in (self.add_btn, self.add_install_btn):
            b.configure(state=state(True))

    def _on_select(self):
        """When the user picks a different row, show why it couldn't be checked."""
        self._selection_changed()
        sel = self.tree.selection()
        current = sel[0] if sel else None
        if current == getattr(self, "_last_selected", None):
            return            # same row re-selected by a list refresh
        self._last_selected = current
        row = self.rows.get(current) if current else None
        if row and row["key"] and not self.busy:
            err = (self.cfg["latest"].get(row["key"]) or {}).get("error")
            if err:
                self.status_var.set(err)
                return
        if row and not row.get("self") and not self.busy:
            args = self.cfg["params"].get(self._params_key(row))
            if args:
                self.status_var.set(f"Launch parameters: {args}")

    # ================= actions =================

    def on_add(self, install):
        if self.busy:
            return
        try:
            owner, repo, ref_in_text = ghcore.parse_repo(self.repo_var.get())
        except ghcore.InstallError as e:
            messagebox.showerror("ghInstaller", str(e))
            return
        mode, ref = self.mode_var.get(), self.ref_var.get().strip() or None
        if ref_in_text:          # a URL like .../tree/dev or owner/repo@v1.2 wins
            mode, ref = "ref", ref_in_text
        if mode == "ref" and not ref:
            messagebox.showerror("ghInstaller", "Enter a branch, tag or commit to track.")
            return
        name = f"{owner}/{repo}"
        key = name.lower()
        clash = [r for r in self.cfg["repos"]
                 if r["repo"].lower() != key and r["repo"].split("/")[1].lower() == repo.lower()]
        if clash:
            messagebox.showerror("ghInstaller", f"{clash[0]['repo']} is already in the list and "
                                 f"would use the same '{repo}' folder. Remove it first.")
            return
        tracked = self._tracked()
        entry = {"repo": name, "mode": mode, "ref": ref if mode == "ref" else None}
        if key in tracked:
            tracked[key].update(mode=entry["mode"], ref=entry["ref"])
            entry = tracked[key]
        else:
            self.cfg["repos"].append(entry)
        self.cfg["latest"].pop(key, None)
        self._remember(name)
        save_config(self.cfg)
        self.repo_var.set("")
        self.refresh()
        self.tree.selection_set("repo:" + key)
        self.tree.see("repo:" + key)
        if install:
            how = "update" if (self.apps_dir / repo).exists() else "fresh"
            self._start_install([(entry, how)])
        else:
            self._start_check([(key, entry)])

    def on_primary(self):
        row = self._row()
        if not row or self.busy:
            return
        if row.get("self"):
            self._update_self(row)
            return
        if not row["entry"]:
            return
        self._start_install([(row["entry"], "update" if row["path"] else "fresh")])

    def on_clean(self):
        row = self._row()
        if not row or row.get("self") or not row["entry"] or not row["path"] or self.busy:
            return
        if messagebox.askyesno("Clean reinstall",
                               f"Delete everything in '{row['path'].name}', including files you "
                               "added, and reinstall?\n\nThis can't be undone.", icon="warning"):
            self._start_install([(row["entry"], "clean")])

    def on_update_all(self):
        if self.busy:
            return
        jobs = []
        installed, _ = self._scan()
        for entry in self.cfg["repos"]:
            key = entry["repo"].lower()
            meta = installed.get(key, (None, None))[1]
            if meta and self._status(entry, meta, key)[1] == "update":
                jobs.append((entry, "update"))
        if jobs:
            self._start_install(jobs)

    def on_check(self):
        if self.busy:
            return
        items = [(r["repo"].lower(), r) for r in self.cfg["repos"]]
        if self._self_entry():
            items.insert(0, (SELF_KEY, self._self_entry()))
        if items:
            self._start_check(items)

    # ----- ghInstaller itself -----

    def on_set_self_source(self):
        current = self.cfg.get("self_repo") or SELF_REPO
        text = simpledialog.askstring(
            "ghInstaller source",
            "Which GitHub repository is ghInstaller published from?\n"
            "(owner/repo or a github.com link)", initialvalue=current, parent=self.root)
        if not text:
            return
        try:
            owner, repo, _ref = ghcore.parse_repo(text)
        except ghcore.InstallError as e:
            messagebox.showerror("ghInstaller", str(e))
            return
        self.cfg["self_repo"] = f"{owner}/{repo}"
        self.cfg["latest"].pop(SELF_KEY, None)
        save_config(self.cfg)
        self.refresh()
        self._start_check([(SELF_KEY, self._self_entry())])

    def _update_self(self, row):
        entry = row["entry"]
        if not entry:
            self.on_set_self_source()
            return
        if not messagebox.askyesno(
                "Update ghInstaller",
                f"Download the latest ghInstaller from {entry['repo']} and update this copy?\n\n"
                "Your repository list, settings and Applications folder are kept."):
            return
        self._begin(cancellable=True)

        def work():
            owner, repo = entry["repo"].split("/", 1)
            try:
                ghcore.install(owner, repo, None, mode=entry["mode"], how="update", target=HERE,
                               progress=lambda d, t: self.events.put(("progress", "", d, t)),
                               status=lambda m: self.events.put(("status", m)),
                               cancel=self.cancel)
                meta = ghcore.read_meta(HERE) or {}
                self.events.put(("latest", SELF_KEY, {"ref": meta.get("ref"),
                                                      "sha": meta.get("sha"),
                                                      "date": meta.get("date")}))
                self.events.put(("self_updated",))
            except ghcore.Cancelled:
                self.events.put(("installed", [], [], True))
            except ghcore.InstallError as e:
                self.events.put(("installed", [], [f"ghInstaller: {e}"], False))
            except Exception as e:
                self.events.put(("installed", [], [f"ghInstaller: {type(e).__name__}: {e}"], False))

        threading.Thread(target=work, daemon=True).start()

    def _restart(self):
        save_config(self.cfg)
        subprocess.Popen([sys.executable, str(HERE / "ghinstaller.py")], cwd=str(HERE))
        self.root.destroy()

    def on_remove(self):
        row = self._row()
        if not row or row.get("self") or self.busy:
            return
        name = row["entry"]["repo"] if row["entry"] else row["path"].name
        if row["path"]:
            ok = messagebox.askyesno(
                "Remove", f"Remove {name} and delete its folder?\n\n{row['path']}\n\n"
                "This deletes everything in it, including files you added, and can't be undone.",
                icon="warning")
            if not ok:
                return
            try:
                ghcore.remove(row["path"])
            except OSError as e:
                messagebox.showerror("ghInstaller", f"Couldn't delete the folder: {e}\n\n"
                                     "Close the app if it's running and try again.")
                self.refresh()
                return
        if row["key"]:
            self.cfg["repos"] = [r for r in self.cfg["repos"] if r["repo"].lower() != row["key"]]
            self.cfg["latest"].pop(row["key"], None)
            self.cfg["params"].pop(row["key"], None)
            save_config(self.cfg)
        self.status_var.set(f"Removed {name}.")
        self.refresh()

    def on_launch(self):
        row = self._row()
        if row and row.get("self"):
            if not self.busy:
                self.on_set_self_source()   # double-click ghInstaller's row to change its source
            return
        if not row or not row["path"]:
            return
        path = row["path"]
        script = ghcore.find_launcher(path)
        if script is None:
            if messagebox.askyesno("ghInstaller", "No launcher script was found in this app.\n\n"
                                   "Open its folder instead?"):
                ghcore.open_folder(path)
            return
        source = row["entry"]["repo"] if row["entry"] else path.name
        pkey = self._params_key(row)
        saved = self.cfg["params"].get(pkey, "")
        result = LaunchDialog(self.root, script.name, source, saved).result
        if result is None:
            return
        args, remember = result
        if remember and args != saved:
            if args:
                self.cfg["params"][pkey] = args
            else:
                self.cfg["params"].pop(pkey, None)
            save_config(self.cfg)
        try:
            ghcore.launch(path, args)
        except (ghcore.InstallError, OSError) as e:
            messagebox.showerror("ghInstaller", str(e))
            return
        shown = f" {args}" if args else ""
        self.status_var.set(f"Started {script.name}{shown}")

    @staticmethod
    def _params_key(row):
        return row["key"] or "dir:" + row["path"].name.lower()

    def on_params(self):
        row = self._row()
        if not row or row.get("self") or not (row["path"] or row["entry"]):
            return
        pkey = self._params_key(row)
        saved = self.cfg["params"].get(pkey, "")
        script = ghcore.find_launcher(row["path"]) if row["path"] else None
        source = row["entry"]["repo"] if row["entry"] else row["path"].name
        result = LaunchDialog(self.root, script.name if script else None, source, saved,
                              edit_only=True).result
        if result is None:
            return
        args = result[0]
        if args:
            self.cfg["params"][pkey] = args
            self.status_var.set(f"Saved launch parameters for {source}: {args}")
        else:
            self.cfg["params"].pop(pkey, None)
            self.status_var.set(f"Cleared launch parameters for {source}.")
        save_config(self.cfg)

    def on_open_app(self):
        row = self._row()
        if row and row["path"]:
            ghcore.open_folder(row["path"])

    def on_open_apps_dir(self):
        self.apps_dir.mkdir(parents=True, exist_ok=True)
        ghcore.open_folder(self.apps_dir)

    def on_change_dir(self):
        chosen = filedialog.askdirectory(initialdir=str(self.apps_dir.parent),
                                         title="Choose the Applications folder")
        if chosen:
            self.apps_dir = Path(chosen)
            self.dir_var.set(chosen)
            self.cfg["apps_dir"] = chosen
            save_config(self.cfg)
            self.refresh()

    def _remember(self, repo):
        recent = [r for r in self.cfg["recent"] if r.lower() != repo.lower()]
        self.cfg["recent"] = ([repo] + recent)[:MAX_RECENT]
        self.repo_entry.configure(values=self.cfg["recent"])

    # ================= background work =================

    def _begin(self, cancellable):
        self.busy = True
        self.cancel.clear()
        self.cancel_btn.configure(state="normal" if cancellable else "disabled")
        self.progress.configure(mode="indeterminate")
        self.progress.start(12)
        self._selection_changed()

    def _start_check(self, items):
        """items: [(key, entry)] — key is the repo key, or SELF_KEY for ghInstaller."""
        self.checking = {key for key, _ in items}
        self.refresh()
        self._begin(cancellable=False)
        self.status_var.set("Checking GitHub for new versions…")
        installed, _ = self._scan()
        jobs = []
        for key, e in items:
            meta = (ghcore.read_meta(HERE) if key == SELF_KEY
                    else installed.get(key, (None, None))[1])
            branch = meta.get("ref") if (meta and e["mode"] == "default"
                                         and meta.get("mode", "default") == "default") else None
            jobs.append((key, e, branch))
        token = ghcore.get_token()

        def work():
            for key, entry, branch in jobs:
                owner, repo = entry["repo"].split("/", 1)
                try:
                    latest = ghcore.latest_version(owner, repo, entry["mode"], entry.get("ref"),
                                                   branch=branch, token=token)
                except ghcore.InstallError as e:
                    latest = {"error": str(e)}
                except Exception as e:
                    latest = {"error": f"{type(e).__name__}: {e}"}
                self.events.put(("latest", key, latest))
                if "rate limit" in latest.get("error", ""):
                    break           # every further call would fail the same way
            self.events.put(("checked", None))

        threading.Thread(target=work, daemon=True).start()

    def _start_install(self, jobs):
        """jobs: [(entry, how)] run one after another."""
        self._begin(cancellable=True)

        def work():
            done, failed = [], []
            for i, (entry, how) in enumerate(jobs, 1):
                if self.cancel.is_set():
                    break
                owner, repo = entry["repo"].split("/", 1)
                prefix = f"[{i}/{len(jobs)}] " if len(jobs) > 1 else ""
                try:
                    target = ghcore.install(
                        owner, repo, self.apps_dir, mode=entry["mode"], ref=entry.get("ref"),
                        how=how,
                        progress=lambda d, t, p=prefix: self.events.put(("progress", p, d, t)),
                        status=lambda m, p=prefix: self.events.put(("status", p + m)),
                        cancel=self.cancel)
                    meta = ghcore.read_meta(target) or {}
                    self.events.put(("latest", entry["repo"].lower(),
                                     {"ref": meta.get("ref"), "sha": meta.get("sha"),
                                      "date": meta.get("date")}))
                    done.append(entry["repo"])
                except ghcore.Cancelled:
                    break
                except ghcore.InstallError as e:
                    failed.append(f"{entry['repo']}: {e}")
                except Exception as e:      # keep the UI alive on anything unexpected
                    failed.append(f"{entry['repo']}: {type(e).__name__}: {e}")
            self.events.put(("installed", done, failed, self.cancel.is_set()))

        threading.Thread(target=work, daemon=True).start()

    def _poll(self):
        try:
            while True:
                ev = self.events.get_nowait()
                kind = ev[0]
                if kind == "status":
                    self.status_var.set(ev[1])
                elif kind == "progress":
                    prefix, done, total = ev[1], ev[2], ev[3]
                    if total:
                        if str(self.progress.cget("mode")) != "determinate":
                            self.progress.stop()
                            self.progress.configure(mode="determinate")
                        self.progress["value"] = done * 100 / total
                        self.status_var.set(f"{prefix}Downloading… {done / 1e6:.1f} of "
                                            f"{total / 1e6:.1f} MB")
                    else:
                        self.status_var.set(f"{prefix}Downloading… {done / 1e6:.1f} MB")
                elif kind == "latest":
                    self.cfg["latest"][ev[1]] = ev[2]
                    self.checking.discard(ev[1])
                    self.refresh()          # show each result as it arrives
                elif kind == "checked":
                    self.checking = set()
                    self.cfg["last_check"] = time.time()
                    save_config(self.cfg)
                    self._end()
                    errors = sum(1 for v in self.cfg["latest"].values() if v.get("error"))
                    note = f" ({errors} couldn't be checked)" if errors else ""
                    msg = (f"{self._updates} update(s) available{note}." if self._updates
                           else f"Your apps are up to date{note}.")
                    if self._self_update:
                        msg = "A new version of ghInstaller is available. " + msg
                    self.status_var.set(msg)
                elif kind == "self_updated":
                    save_config(self.cfg)
                    self._end()
                    self.status_var.set("ghInstaller was updated.")
                    if messagebox.askyesno("ghInstaller updated",
                                           "ghInstaller was updated. Restart it now to use "
                                           "the new version?"):
                        self._restart()
                        return
                elif kind == "installed":
                    done, failed, cancelled = ev[1], ev[2], ev[3]
                    save_config(self.cfg)
                    self._end()
                    if cancelled:
                        self.status_var.set("Cancelled.")
                    elif done:
                        self.status_var.set("Installed/updated: " + ", ".join(done))
                    if failed:
                        self.status_var.set("Failed: " + "; ".join(failed))
                        messagebox.showerror("ghInstaller", "\n\n".join(failed))
        except queue.Empty:
            pass
        self.root.after(100, self._poll)

    def _end(self):
        self.busy = False
        self.progress.stop()
        self.progress.configure(mode="determinate")
        self.progress["value"] = 0
        self.cancel_btn.configure(state="disabled")
        self.refresh()


LOG = HERE / "ghinstaller.log"


def _report_error(exc_type, exc, tb, root=None):
    """Log an unexpected error and show it in a dialog.

    When started windowless (pythonw on Windows) there is no console, so
    without this an error would vanish silently.
    """
    text = "".join(traceback.format_exception(exc_type, exc, tb))
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")
    except OSError:
        pass
    if sys.stderr is not None:
        sys.stderr.write(text)
    try:
        messagebox.showerror(
            "ghInstaller error",
            f"Something went wrong:\n\n{exc}\n\nDetails were saved to {LOG}",
            parent=root)
    except Exception:
        pass


def main():
    if sys.version_info < (3, 8):
        print("ghInstaller needs Python 3.8 or newer.")
        return 1
    root = tk.Tk()
    root.report_callback_exception = (
        lambda et, e, tb: _report_error(et, e, tb, root))
    try:
        ttk.Style().theme_use("vista" if sys.platform == "win32" else "clam")
    except tk.TclError:
        pass
    try:
        App(root)
    except Exception:
        _report_error(*sys.exc_info(), root)
        root.destroy()
        return 1
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
