# ghInstaller

A small desktop app for installing other apps straight from GitHub. Type a
repository, click **Install**, and it downloads the repo as a zip and unpacks it
into a local **Applications** folder, ready to launch.

It needs only Python (3.8+ with tkinter, which the python.org installers
include). There is nothing to `pip install`.

## Getting started

1. On GitHub, click **Code → Download ZIP** for this repository and unzip it.
2. Start it:
   - **Windows:** double-click `ghInstaller.bat`. A console window flashes
     briefly and closes; the app runs without one. To keep the console for
     troubleshooting, run `ghInstaller.bat --console` from a command prompt.
   - **macOS/Linux:** double-click `ghInstaller.command`, or run
     `python3 ghinstaller.py`.

Windows may show a SmartScreen warning the first time, because the file came
from the internet. Choose **More info → Run anyway** if you trust the source.

On macOS, Gatekeeper may block the first double-click of `ghInstaller.command`.
Right-click it and choose **Open**, or allow it under System Settings → Privacy
& Security. If it says it lacks permission to run, use
`chmod +x ghInstaller.command` or start it with `python3 ghinstaller.py`.
The launcher works with python.org's Python or Apple's built-in
`/usr/bin/python3`; Homebrew's Python needs `brew install python-tk` first.

## Using it

**Adding repositories.** Type `owner/repo`, `owner/repo@v1.2`, or any
github.com link (a `/tree/<branch>` link tracks that branch), choose what to
track, and click **Add** (just list it) or **Add & install**. Track options:

- **Default branch:** follow the latest commit on the repo's main branch.
- **Latest release:** follow published releases only (more stable).
- **Branch, tag or commit:** follow a specific branch, or pin a tag/commit.

Adding a repo that's already listed changes what it tracks. Apps already in the
Applications folder are added to the list automatically.

**The list** shows, for every repository, what it tracks, the version you have
installed, the newest version on GitHub, and a status:

| Status | Meaning |
|---|---|
| ⬆ Update available | GitHub has a newer commit (or release) than the one installed |
| ✓ Up to date | You have the newest version |
| Not installed | Listed but not downloaded yet |
| ⚠ Couldn't check | GitHub couldn't be reached, or the repo/branch/release wasn't found; select the row to see why |

ghInstaller checks GitHub when it starts (at most every 30 minutes) and when you
click **Check for updates**. Each check uses one GitHub API call per repo.

**Buttons** (for the selected repository):

| Button | What it does |
|---|---|
| Install / Update | Downloads the tracked version. Update overwrites the app's files but **keeps anything you added** (downloaded models, settings, `.venv`). Files deleted upstream stay until a clean reinstall |
| Launch (or double-click) | Runs the app's start script in a new window: `<AppName>.bat`, then `start`, `run` or `launch` (`.command`/`.sh` on macOS/Linux). You can type parameters to pass to it; they're remembered per app |
| Parameters… | Sets the parameters saved for the selected app, without launching it. They're filled in when you Launch, and shown in the status bar when you select the app |
| Open folder | Opens the app's folder |
| Clean reinstall | Deletes the folder and installs from scratch |
| Remove… | Takes the repo off the list and deletes its folder |
| Check for updates | Checks every listed repo on GitHub |
| Update all (n) | Updates every app that has an update available |

Each app folder gets a `.ghinstaller.json` recording where it came from (repo,
version, commit, date). The list, last check results and settings are saved in
`ghinstaller.json` next to the program.

The Applications folder defaults to `Applications/` next to `ghinstaller.py`;
use **Change…** to pick another location.

## Launch parameters

**Launch** asks before running anything, and has a **Parameters** box. Whatever
you type there is added after the start script's name, as if you had typed
`start.bat --port 8080` yourself. Leave **Remember these parameters** ticked
to have them filled in next time for that app; clear the box (with Remember
ticked) to forget them. You can also set them ahead of time with the
**Parameters…** button, even before the app is installed.

- **Windows:** written the way you would in a command prompt. Put paths with
  spaces in double quotes: `--input "C:\My Files\data.csv"`.
- **macOS/Linux:** shell-style quoting, `"..."` or `'...'`, but nothing is
  expanded: `~`, `$HOME` and `*` are passed as typed, so give full paths.

## Updating ghInstaller itself

The top row, **ghInstaller (this app)**, works like any other: it is checked for
updates along with your apps and shows ⬆ when a newer version is on GitHub.
Select it and click **Update ghInstaller**. The new version is written over
the program's own folder, but only files that changed; your repository list,
settings and Applications folder are kept. You're then offered a restart.

ghInstaller needs to know which repository it's published from:

- **Publishers:** set `SELF_REPO = "owner/ghInstaller"` near the top of
  `ghinstaller.py` before publishing, so every copy knows its source.
- **Users:** if it isn't set, select the row and click **Set source…**.
  Double-click the row to change it later.

A copy downloaded by hand shows "Version unknown" until its first
self-update, since a GitHub zip doesn't record which commit it came from.

## Private repositories and rate limits

Without a token, ghInstaller can install public repos and is limited by GitHub
to 60 API requests an hour (an install uses 2–3, an update check 1 per repo). To install private repos or
lift the limit, create a fine-grained personal access token on GitHub with
read-only **Contents** access, and set it as an environment variable before
starting ghInstaller:

```bat
setx GITHUB_TOKEN "your-token"
```

(Open a new window afterwards.) `GH_TOKEN` also works. The token is never
written to disk by ghInstaller.

## Safety

ghInstaller downloads code and can run its start script. Only install and
launch software from sources you trust; it asks for confirmation before
launching anything. Zip entries that would unpack outside the app's folder are
refused.

## Files

| File | Role |
|---|---|
| `ghinstaller.py` | The tkinter window |
| `ghcore.py` | GitHub lookup, download, safe unzip, install/update/remove, launching (no UI; usable from other scripts) |
| `ghInstaller.bat` / `ghInstaller.command` | Launchers that find a suitable Python |
| `ghinstaller.log` | Created only if something goes wrong: details of unexpected errors (also shown in a dialog) |
