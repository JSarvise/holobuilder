# Troubleshooting

Find the message you see, then the fix.

- [The app](#the-app) (installed with `holobuilder-setup.exe`)
- [Running from source](#running-from-source) (`setup`, `refresh`, `start`: `.cmd` on Windows, `.sh` on Linux)

## The app

The app's log is `app\state\server.log` inside the install folder; attach it (or its last lines)
when you report a problem.

| Message | What it means | What to do |
|---|---|---|
| **Failed to fetch** | The page could not reach the app's local engine: it stopped, or the app was restarting (often right after an update). | Close the app and open it again. If it keeps happening, check `server.log`. |
| **The event search could not start** | Same as above, when starting a search. | Reopen the app and run the search again. |
| **account could not be read** | The game refused the login, or the account file could not be used. | In **Settings** check the **Account file** and the **Region**. Open the game once on this PC (that refreshes the credential), then press **Refresh**. |
| **access is waiting for an admin's approval** | Your sign-in is registered but not approved yet. | Wait for approval, then open the app again. |
| **this PC's access key is not known to the server** | The app's access key was removed or revoked. | Run `holobuilder-setup.exe` again and sign in. |
| **Update required** / update failed | A newer version is needed and could not be installed. | [An update that stopped half-way](#an-update-that-stopped-half-way): with the new installer, not with the one you have. |
| **TypeError: unsupported operand type(s) for \*: 'NoneType' and 'int'** / **This installer is out of date** (setup) | Not a fault of your PC: it is how an installer from before 1.0.1 stops now, before it changes anything. *Try again* gives the same. | Close it and download the new one: [An update that stopped half-way](#an-update-that-stopped-half-way). |
| **Windows did not let holobuilder's folder be changed** (setup) | Something has a file or a folder of holobuilder open: a File Explorer window (also one with the folder unfolded in its left pane), an antivirus or a backup. Everything was put back. | Close holobuilder and every File Explorer window, let the scan or the backup finish and press *Try again*. If it happens again, restart the PC. |
| **... is a link to another place** (setup) | A folder with your data is a link (a junction) to another one, and an update could leave what it leads to behind. Nothing was changed. | Put the real folder in place of the link and try again. |
| **The engine did not answer in 90 s** | The local optimizer did not start. | Check that no antivirus blocked `runtime\python.exe` in the install folder; reopen the app. |
| The leader is shown as a card instead of an animated figure | The Live2D engine could not be downloaded from Live2D's site. | Check the internet connection; it is downloaded once and kept. |
| Scores look out of date | Results use your account as of the last refresh. | Press **Refresh**. |

### An update that stopped half-way

A file in use, a PC that turns off or a full disk can stop an update. From installer 1.0.1 on, your data is
safe whenever it happens. **The installers before it can lose it if you try again with them**, so use the new
one, whatever version you have:

1. Close holobuilder and every setup window. Don't press *Try again* in an old one, and don't uninstall or delete anything.
2. Download [holobuilder-setup.exe](../../../releases/latest/download/holobuilder-setup.exe) (*Installer 1.0.1* or later) and run that file.
3. If it says that an update stopped half-way, press **Put my data back**. It needs no sign-in and no connection. It asks whether the data it
   found is from this install: if you have more than one, say yes only in the one that was being updated. It reads every copy, puts the fullest
   one in the app, compares it with the original and says how many files there were. If it cannot read something, it changes nothing and says what.
4. Press **Update** (or **Install**).
5. Open holobuilder and look at *My cards*, *Pulls* and *Settings*. If something is not as you had it, the other copies are in
   `rescued-data`, in the install folder (`%LOCALAPPDATA%\Programs\holobuilder`): close holobuilder, rename the folder that is in `app` and copy the one
   you want in its place. Nothing deletes `rescued-data`; do it yourself once all is well.

## Running from source

Everything prints to the script's own window; copy the last lines from there when you report a
problem. `setup.cmd` can be run again at any time to see what is missing.

| Message | What it means | What to do |
|---|---|---|
| **Python 3.12 or newer was not found** (`setup.cmd`) | No usable Python on this PC. The `python` that opens the Microsoft Store does not count. | Install Python 3.15 and 3.13 from python.org with *Add python.exe to PATH* ticked, open a new window, run `setup.cmd` again. |
| **Python 3.x is too old: holobuilder needs Python 3.12 or newer** (`setup.cmd`, `setup.sh`) | Only an older Python is on this PC. | Install Python 3.15 and 3.13 (python.org on Windows, your distribution's packages on Linux), open a new window, run `setup` again. |
| **This folder's .venv runs Python 3.x: holobuilder needs 3.12 or newer** (`start`, `refresh`) | The folder was set up with an older Python. | Install Python 3.15 and 3.13 and run `setup` again: it makes `.venv` again with 3.15. |
| **The packages did not install** | `pip` failed: no internet, or a package has no ready-made build for this Python version. | Check the connection; use Python 3.15 or 3.13; run `setup.cmd` again. |
| **No Python 3.13, 3.12, 3.14 on this PC** (`setup`) / **[X] asset reader: UnityPy is missing** (`check`) | `.venv` runs Python 3.15, and UnityPy, which the refresh reads the game's pictures, models and client version with, has no 3.15 build yet: it needs a second environment, `.venv-assets`, made with an older Python. | Install Python 3.13 and run `setup` again. [Two environments](run-locally.md#two-environments-venv-and-venv-assets). |
| **Programs are running from .venv (PID ...)** (`setup`) | `setup` moves `.venv` to another Python (3.13 to 3.15) and will not while a program runs from it. Nothing was changed. | Close holobuilder's window (and wait for a background picture refresh to end, `dumps\pictures_refresh.log`), run `setup` again. |
| **ModuleNotFoundError: No module named 'UnityPy'** (a refresh step) | The step that reads the game's asset bundles ran on a Python without UnityPy, and there is no `.venv-assets`. | Run `setup` again: on 3.15 it makes `.venv-assets`, on 3.13 it installs UnityPy into `.venv`. |
| **Searches are off** (a page) / **[X] search kernels missing** (`setup`) / **no gcc on PATH; the ... kernel cannot be built** | The compiled part of the search is not there, and without it a search would take hours. | The app: close it, then run `holobuilder-setup.exe` from its folder; your data stays. From source on Windows: close holobuilder and run `update.cmd` (it puts the missing files back), or, if you changed a file in `tools/web/kernel`, `winget install BrechtSanders.WinLibs.POSIX.UCRT`, a new window and `setup.cmd`. Linux: `sudo apt install gcc` (or your distribution's), run `./setup.sh` again. |
| **.venv could not be created** (Linux) | Python's `venv` module is a separate package on Debian and Ubuntu. | `sudo apt install python3-venv`, delete the `.venv` folder, run `./setup.sh` again. |
| **libsqlcipher not found** (Linux) | The SQLCipher library that opens the game's master tables is missing. | `sudo apt install libsqlcipher1` (Fedora, Arch: `sqlcipher`), or set `HOLODREAMS_SQLCIPHER` to the library file. |
| **hololive Dreams is not installed where Steam keeps games** / **hololiveDreams install not found** | The game is in none of this PC's Steam libraries. | Install it from Steam, or set `HOLODREAMS_DIR` to the folder that holds `hololive-Dreams_Data`. |
| **no account file in ...** | The game has not written its account file on this PC yet. | Start the game once and get past its title screen, then run `refresh.cmd` again. |
| **N files ... look like an account file** | More than one account has played on this PC. | Set `HB_CREDENTIAL_FILE` to the file of the account you play (the most recently changed one, usually) and run `refresh.cmd` again. |
| **no literal opens the server's answer** | The game's build constants could not be found: the installed client is older than the one the server expects. | Update the game in Steam, start it once, run `refresh.cmd` again. |
| **THE GAME CLIENT'S BUILD CONSTANTS ARE NOT ON THIS PC** | `refresh_all.py` was run directly, before the constants were found. | Run `refresh.cmd` once, or `.venv\Scripts\python tools\refresh\game_keys.py --find`. See [game-keys.md](dev/game-keys.md). |
| **no region accepted this account** / **login rejected** | The account's server refused the login. | Start the game once (that refreshes the account file) and try again; set the region yourself with `refresh.cmd --region us` (or `as`, `jp`). |
| **GAME IN MAINTENANCE** | The game's servers refuse every call during maintenance. Nothing was written. | Refresh again when it ends. |
| **... refused: DATE_CHANGED** / **The game's day has changed** | The in-game day rolled over (05:00 JST, the game's own `resetTimingHour`) and the game has not been opened since; the server wants the client's daily reset first. Your cards, boards and collection were still read. | Open the game once, then refresh again. |
| **port 8731 is in use by another program** | Another program holds the port. | Nothing: `start` uses the next free port and says which. To choose one: `start.cmd --port 8740` (`./start.sh --port 8740`). |
| The pages are empty, or say there is no data (**No game data on this PC yet**) | No refresh has run in this folder yet. | Run `refresh.cmd`, then reload the page. |
| Card art, jackets or figures missing after the first refresh | The pictures are still being fetched in the background. | Wait; progress is in `tools\recon\proxy\dumps\pictures_refresh.log`. |
| Scores look out of date | Results use your account as of the last refresh. | Press **Refresh**. |
| **New cards: run refresh.cmd** / **New event: run refresh.cmd** (after Refresh) | Refresh reads only your account; the game's new data comes from the full refresh. | Run `refresh.cmd`. |
| **Your local changes to the following files would be overwritten by merge: data/cards.json** (`git pull`) | A refresh added the game's new cards to `data/cards.json`, and the new version changes that file too. | Run `update.cmd` (`./update.sh`) instead of `git pull`: it sets those cards aside, pulls, and the refresh adds back what the new version lacks. No `update.cmd` in the folder yet: `git checkout -- data/cards.json`, `git pull`, `setup.cmd`, `refresh.cmd` ([Updating](run-locally.md#updating)). |
| **These files have changes of your own** (`update`) | A tracked file was edited by hand, not by a refresh; an update never touches it. | `git stash`, run `update.cmd`, then `git stash pop`; or undo the change with `git checkout -- <file>`. |
| **This folder was not cloned with git** (`update`) | The folder came from a ZIP, or Git is not installed. | Download the newest ZIP, unpack it over this folder, then run `setup.cmd` and `refresh.cmd`. |
| **git could not update this folder** (`update`) | The folder has commits of its own that GitHub's version does not have. | Bring them in line with GitHub's version yourself (for example `git pull --rebase`), then run `update.cmd` again. |

## Reporting a problem

Open an issue on this repository with:

- what you did and what you expected,
- the message, word for word,
- the app version (Settings) and the last lines of `server.log`, or, when you run from source,
  the last lines of the script's window and the commit (`git log -1 --oneline`).

Never post your account file, access key or anything from the `state` folder: they are private.
