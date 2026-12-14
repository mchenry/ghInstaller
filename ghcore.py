"""ghInstaller core: download GitHub repos as zips and unpack them as apps.

Standard library only, so the installer runs on any Python 3.8+ with nothing
to pip install. The UI lives in ghinstaller.py.

Set GITHUB_TOKEN (or GH_TOKEN) to install private repos or to avoid GitHub's
anonymous rate limit (60 API calls per hour).
"""
import filecmp
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

API = "https://api.github.com"
USER_AGENT = "ghInstaller"
META_FILE = ".ghinstaller.json"
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


class InstallError(Exception):
    """A problem worth showing to the user as-is."""


class Cancelled(Exception):
    pass


# ---------- parsing ----------

def parse_repo(text):
    """'owner/repo', 'owner/repo@ref', a GitHub URL (optionally /tree/<ref>),
    or git@github.com:owner/repo.git  ->  (owner, repo, ref or None)."""
    s = (text or "").strip()
    ref = None
    m = re.match(r"^(?:https?://)?(?:www\.)?github\.com/([^/\s]+)/([^/\s?#]+)"
                 r"(?:/(?:tree|releases/tag)/([^\s?#]+))?", s, re.IGNORECASE)
    if not m:
        m = re.match(r"^git@github\.com:([^/\s]+)/([^/\s]+?)(?:\.git)?$", s)
    if not m:
        m = re.match(r"^([^/\s@]+)/([^/\s@]+)(?:@(\S+))?$", s)
    if not m:
        raise InstallError("Enter a repository as owner/repo or a github.com URL.")
    owner, repo = m.group(1), m.group(2)
    if m.lastindex and m.lastindex >= 3:
        ref = m.group(3)
    if repo.lower().endswith(".git"):
        repo = repo[:-4]
    if not (NAME_RE.match(owner) and NAME_RE.match(repo)):
        raise InstallError(f"'{owner}/{repo}' doesn't look like a GitHub repository name.")
    return owner, repo, (ref.rstrip("/") if ref else None)


# ---------- GitHub API ----------

def get_token():
    return os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or None


def _request(url, token, accept="application/vnd.github+json"):
    headers = {"User-Agent": USER_AGENT, "Accept": accept}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return urllib.request.Request(url, headers=headers)


def _api_json(path, token):
    try:
        with urllib.request.urlopen(_request(API + path, token), timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        raise _http_problem(e, path) from None
    except urllib.error.URLError as e:
        raise InstallError(f"Couldn't reach GitHub: {e.reason}") from None


def _http_problem(e, what):
    if e.code == 404:
        hint = "" if get_token() else " If it's private, set a GITHUB_TOKEN environment variable."
        return InstallError(f"Not found on GitHub ({what}).{hint}")
    if e.code in (401, 403):
        if e.headers.get("X-RateLimit-Remaining") == "0":
            return InstallError("GitHub's rate limit was reached. Wait an hour, or set a "
                                "GITHUB_TOKEN environment variable.")
        return InstallError(f"GitHub refused access ({e.code}). Check your GITHUB_TOKEN.")
    return InstallError(f"GitHub error {e.code} for {what}.")


def _commit(base, ref, token):
    c = _api_json(f"{base}/commits/{urllib.request.quote(ref, safe='')}", token)
    return c["sha"], ((c.get("commit") or {}).get("committer") or {}).get("date", "")[:10]


def latest_version(owner, repo, mode, ref=None, branch=None, token=None):
    """What's current on GitHub, using as few API calls as possible (usually 1).

    mode: 'default' (default branch; pass `branch` if already known),
    'release' (latest release) or 'ref' (the branch, tag or commit in `ref`).
    Returns {'ref', 'sha' (None for releases), 'date'}.
    """
    base = f"/repos/{owner}/{repo}"
    if mode == "release":
        try:
            rel = _api_json(f"{base}/releases/latest", token)
        except InstallError as e:
            if "Not found" in str(e):
                _api_json(base, token)    # distinguishes "no repo" from "no releases"
                raise InstallError(f"{owner}/{repo} has no published releases. "
                                   "Use the default branch instead.") from None
            raise
        return {"ref": rel["tag_name"], "sha": None,
                "date": (rel.get("published_at") or "")[:10]}
    if mode == "ref":
        if not ref:
            raise InstallError("Enter a branch, tag or commit.")
    else:
        ref = branch or _api_json(base, token)["default_branch"]
    try:
        sha, date = _commit(base, ref, token)
    except InstallError as e:
        if mode == "ref" and "Not found" in str(e):
            raise InstallError(f"'{ref}' isn't a branch, tag or commit in {owner}/{repo}.") from None
        raise
    return {"ref": ref, "sha": sha, "date": date}


def is_outdated(meta, latest, mode, ref=None):
    """True / False, or None when it can't be told. `mode`/`ref` are what the
    repo is tracked as; switching e.g. from a branch to releases counts as an update."""
    if not meta or not latest:
        return None
    if meta.get("mode", "default") != mode or (mode == "ref" and meta.get("ref") != ref):
        return True
    if mode == "release":
        return latest["ref"] != meta.get("ref")
    if latest.get("sha") and meta.get("sha"):
        return latest["sha"] != meta["sha"]
    return None


def resolve(owner, repo, mode, ref=None, token=None):
    """Work out exactly what to download: dict with ref, kind, sha, date, zip_url."""
    base = f"/repos/{owner}/{repo}"
    v = latest_version(owner, repo, mode, ref, token=token)
    sha, date = v["sha"], v["date"]
    if sha is None:                       # release: pin the tag's commit too
        try:
            sha, _ = _commit(base, v["ref"], token)
        except InstallError:
            pass
    kind = {"release": "release", "ref": "ref"}.get(mode, "branch")
    return {"ref": v["ref"], "kind": kind, "sha": sha, "date": date,
            "zip_url": f"{API}{base}/zipball/{urllib.request.quote(sha or v['ref'], safe='')}"}


# ---------- download & unpack ----------

def download(url, dest, token=None, progress=None, cancel=None):
    """Stream url to dest. progress(done_bytes, total_bytes_or_0)."""
    try:
        with urllib.request.urlopen(_request(url, token, accept="*/*"), timeout=60) as r, \
                open(dest, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            while True:
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                chunk = r.read(256 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
    except urllib.error.HTTPError as e:
        raise _http_problem(e, "download") from None
    except urllib.error.URLError as e:
        raise InstallError(f"Download failed: {e.reason}") from None


def extract_zip(zip_path, dest):
    """Unpack a GitHub zipball into dest, dropping its 'owner-repo-sha/' top
    folder. Refuses entries that would land outside dest."""
    dest = Path(dest).resolve()
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            parts = Path(info.filename.replace("\\", "/")).parts[1:]
            if not parts:
                continue
            target = dest.joinpath(*parts).resolve()
            if target != dest and dest not in target.parents:
                raise InstallError(f"Unsafe path in zip: {info.filename}")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
            mode = (info.external_attr >> 16) & 0o777
            if mode & 0o111 and os.name != "nt":   # keep scripts executable
                target.chmod(target.stat().st_mode | 0o755)


def _rmtree(path):
    def fix(func, p, *_):
        os.chmod(p, 0o700)
        func(p)
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=fix)
    else:
        shutil.rmtree(path, onerror=fix)


def read_meta(app_dir):
    try:
        return json.loads((Path(app_dir) / META_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def merge_copy(src, dst):
    """Copy the tree src over dst, writing only files whose content changed.
    Files in dst that aren't in src are left alone. Returns the number written."""
    src, dst = Path(src), Path(dst)
    written = 0
    for path in src.rglob("*"):
        out = dst / path.relative_to(src)
        if path.is_dir():
            out.mkdir(parents=True, exist_ok=True)
            continue
        if out.is_file() and filecmp.cmp(path, out, shallow=False):
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, out)
        written += 1
    return written


def install(owner, repo, apps_dir, mode="default", ref=None, how="fresh",
            progress=None, status=None, cancel=None, target=None):
    """Install owner/repo into apps_dir/<repo> (or into `target` if given).

    how: 'fresh' (folder must not exist), 'update' (overwrite the app's files,
    keep anything else in the folder, e.g. downloaded models or a .venv) or
    'clean' (replace the folder entirely).
    """
    token = get_token()
    say = status or (lambda _msg: None)
    target = Path(target) if target else Path(apps_dir) / repo
    work_root = target.parent
    work_root.mkdir(parents=True, exist_ok=True)

    if target.exists():
        meta = read_meta(target)
        if how == "fresh":
            raise InstallError(f"'{repo}' is already installed.")
        if meta and meta.get("repo", "").lower() != f"{owner}/{repo}".lower():
            raise InstallError(f"The folder '{repo}' holds {meta.get('repo')}, not "
                               f"{owner}/{repo}. Remove it first.")

    say(f"Looking up {owner}/{repo} on GitHub…")
    src = resolve(owner, repo, mode, ref, token)

    work = Path(tempfile.mkdtemp(prefix=".ghinstaller-", dir=work_root))
    try:
        say(f"Downloading {owner}/{repo} @ {src['ref']}…")
        zip_path = work / "download.zip"
        download(src["zip_url"], zip_path, token, progress, cancel)
        say("Unpacking…")
        staged = work / repo
        staged.mkdir()
        try:
            extract_zip(zip_path, staged)
        except zipfile.BadZipFile:
            raise InstallError("GitHub didn't return a valid zip file.") from None
        if cancel is not None and cancel.is_set():
            raise Cancelled()

        meta = {"repo": f"{owner}/{repo}", "mode": mode, "ref": src["ref"],
                "kind": src["kind"], "sha": src["sha"], "date": src["date"],
                "installed": time.strftime("%Y-%m-%d %H:%M")}
        (staged / META_FILE).write_text(json.dumps(meta, indent=2), encoding="utf-8")

        if not target.exists():
            staged.rename(target)
        elif how == "update":
            merge_copy(staged, target)
        else:   # clean: swap folders so a failure can be rolled back
            old = work / "previous"
            target.rename(old)
            try:
                staged.rename(target)
            except OSError:
                old.rename(target)
                raise
        say(f"Installed {owner}/{repo} @ {src['ref']}")
        return target
    finally:
        _rmtree(work)


def installed_apps(apps_dir):
    """[(folder Path, meta dict or None)] for each app folder."""
    apps_dir = Path(apps_dir)
    if not apps_dir.is_dir():
        return []
    return [(p, read_meta(p)) for p in sorted(apps_dir.iterdir(), key=lambda p: p.name.lower())
            if p.is_dir() and not p.name.startswith(".")]


def remove(app_dir):
    _rmtree(app_dir)


# ---------- launching ----------

def find_launcher(app_dir):
    """The script that starts an app: <AppName>.bat/.command/.sh, else start/run/launch."""
    app_dir = Path(app_dir)
    files = {p.name.lower(): p for p in app_dir.iterdir() if p.is_file()}
    exts = [".bat", ".cmd"] if os.name == "nt" else [".command", ".sh"]
    for stem in (app_dir.name.lower(), "start", "run", "launch"):
        for ext in exts:
            if stem + ext in files:
                return files[stem + ext]
    return None


def split_args(args):
    """Check a parameter string the way it will be used; returns a list (POSIX) or
    the string itself (Windows, where cmd parses it). Raises InstallError."""
    args = (args or "").strip()
    if os.name == "nt":
        if "\n" in args or "\r" in args:
            raise InstallError("Parameters must be on one line.")
        return args
    try:
        return shlex.split(args)
    except ValueError as e:
        raise InstallError(f"Couldn't read the parameters: {e} (check the quotes).")


def launch(app_dir, args=""):
    """Run the app's launcher script in a new terminal window.

    args is one string of parameters, written as you would type them after the
    script's name: cmd syntax on Windows, shell-style quoting on macOS/Linux.
    """
    script = find_launcher(app_dir)
    if script is None:
        raise InstallError("No launcher found (looked for <AppName>, start, run or launch "
                           "scripts). Open the folder instead.")
    cwd = str(Path(app_dir))
    parsed = split_args(args)
    if os.name == "nt":
        # /s: strip only the outer quotes, so a quoted script path and quoted
        # parameters both survive.
        line = f'cmd /s /c ""{script}"{" " + parsed if parsed else ""}"'
        subprocess.Popen(line, cwd=cwd, creationflags=subprocess.CREATE_NEW_CONSOLE)
        return script
    script.chmod(script.stat().st_mode | 0o755)
    target = script
    if parsed:
        # Terminal can't pass parameters to a script it opens, so open a small
        # one-off wrapper that runs the real script with them (and deletes itself).
        fd, wrapper = tempfile.mkstemp(prefix="ghinstaller-launch-",
                                       suffix=".command" if sys.platform == "darwin" else ".sh")
        with os.fdopen(fd, "w") as f:
            f.write("#!/bin/bash\n"
                    'rm -f "$0"\n'
                    f"cd {shlex.quote(cwd)} || exit 1\n"
                    f"exec {shlex.quote(str(script))} "
                    + " ".join(shlex.quote(a) for a in parsed) + "\n")
        os.chmod(wrapper, 0o700)
        target = Path(wrapper)
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-a", "Terminal", str(target)], cwd=cwd)
    else:
        term = shutil.which("x-terminal-emulator") or shutil.which("gnome-terminal")
        cmd = [term, "-e", str(target)] if term else ["bash", str(target)]
        subprocess.Popen(cmd, cwd=cwd)
    return script


def open_folder(path):
    path = str(path)
    if os.name == "nt":
        os.startfile(path)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])
