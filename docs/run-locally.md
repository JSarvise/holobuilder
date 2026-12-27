# Run it from source

holobuilder can run entirely on your PC: the game data comes from your own install, your account
is read from the game's servers, and the pages are served on `127.0.0.1`. No holobuilder server,
no sign-in and no approval are involved.

Prefer an installer? See [Getting started with the app](getting-started.md) instead (Windows
only).

It runs on **Windows** and on **Linux**. Every step below has a script for each: `setup.cmd`,
`refresh.cmd`, `start.cmd` on Windows, `./setup.sh`, `./refresh.sh`, `./start.sh` on Linux, and
`update.cmd` / `./update.sh` for a new version ([Updating](#updating)). They
do the same thing and take the same options; [On Linux](#on-linux) lists what differs.

## What you need

- **Windows 10 or 11**, or **Linux** (see [On Linux](#on-linux) for its packages).
- **hololive Dreams**, installed from Steam on this PC and started at least once (that is when the
  game writes your account file). It does not need to be running.
- **Python 3.15 and Python 3.13** from [python.org](https://www.python.org/downloads/windows/),
  each with *Add python.exe to PATH* ticked. 3.15 runs holobuilder: its Windows build runs the
  searches about 7-17 % faster than 3.13, with the same answers (the desktop app runs it too).
  3.13 runs only the refresh steps that read the game's pictures, Live2D and chibi models and the
  version of the game's client: they use UnityPy, which has no Python 3.15 build yet, so `setup`
  gives them a second environment of their own, `.venv-assets`
  ([Two environments](#two-environments-venv-and-venv-assets)).
  **3.13 alone also works**, as before: one environment, a slower search. 3.12 and newer work;
  3.15 and 3.13 are the versions the project is tested on. `setup.cmd` names an older Python it
  finds and stops; a `.venv` made with one is made again.
- **No C compiler on Windows.** The team search runs a few small C kernels, and their Windows
  libraries come with the code (`tools/web/kernel/prebuilt`). Each is used only while its sources
  are the ones it was compiled from: if you change a `.c` file there you need gcc, for example
  `winget install BrechtSanders.WinLibs.POSIX.UCRT`. On Linux gcc is always needed
  ([On Linux](#on-linux)). No search starts without the kernels: it would take hours.
- **Git**, to clone and update (optional: the ZIP from the green *Code* button works too; not the
  *Source code* files on the Releases page, which are an old snapshot of the code).
- Time and disk: the first refresh takes about **20 minutes** (most of it downloading every
  song's charts at a polite pace), then the pictures keep downloading in the background for about
  an hour. The data takes a few GB.

## 1. Get the code

```
git clone https://github.com/JSarvise/holobuilder
cd holobuilder
```

Any folder works. The commands below are typed in that folder (in PowerShell, Windows Terminal or
the classic Command Prompt); each script can also be double-clicked in Explorer.

## 2. Set up: `setup.cmd` / `setup.sh`

```
.\setup.cmd        (Windows)
./setup.sh         (Linux)
```

It finds Python (3.15 first, then 3.13, 3.12, 3.14), creates a private environment in `.venv`,
installs the packages listed in `requirements.txt` (with 3.15, it makes `.venv-assets` too),
loads the search kernels (Linux: compiles them), and then checks the rest:

```
  [ok] Python          3.15.x (...\.venv\Scripts\python.exe)
  [ok] packages        installed
  [ok] asset reader    UnityPy in .venv-assets (Python 3.13)
  [ok] search kernels  ready: they came with holobuilder
  [ok] game install    C:\Program Files (x86)\Steam\steamapps\common\hololiveDreams
  [ok] account file    found in the game's own folder (read in place, never copied)
  [--] game constants  not yet: refresh.cmd finds them in your game install
  [--] region          not yet: the first refresh.cmd finds it
  [--] game data       not yet: run refresh.cmd
```

`[X]` lines block the local route and say what to do; `[--]` lines are done by the first refresh.
Run `setup.cmd` again whenever you like: it only installs what is missing.

### Two environments: `.venv` and `.venv-assets`

With Python 3.15, holobuilder (the web app, the search, most of the refresh) runs in `.venv`, and
the refresh steps that read the game's asset bundles run in `.venv-assets`, made with the newest
of 3.13, 3.12 or 3.14 that is installed: card art, song jackets, event and gacha banners, icons,
the Live2D figures, the chibis, the Park maps, and the version of the game's client the account
read sends. The refresh picks the right one by itself (its first lines name both); nothing else
changes. `requirements-assets.txt` holds UnityPy; `requirements.txt` includes it, and pip skips it
on 3.15.

- **Already set up with 3.13?** Nothing breaks: `update.cmd` keeps your `.venv` as it is, and says at its end whether Python 3.15 is installed. To move
  to 3.15, install it and run `setup.cmd` once: it makes `.venv-assets`, then makes `.venv` again
  with 3.15. The old `.venv` stays aside until the new one has every package, and comes back if
  anything fails. Close holobuilder first: setup will not move a `.venv` a program runs from, and says which.
  Packages you installed into `.venv` by hand go with the old one.
- **3.15 without 3.13 (or 3.12 / 3.14)**: setup warns and `check` shows
  `[X] asset reader`: the refresh could not read the game's pictures and models, nor the version
  of the game's client (after a game update the account read would be refused). Install 3.13 and
  run `setup.cmd` again. If `.venv` was on 3.13, setup keeps it there instead.

## 3. Read the game and your account: `refresh.cmd` / `refresh.sh`

```
.\refresh.cmd      (Windows)
./refresh.sh       (Linux)
```

In order, it:

1. **finds the game install** in your Steam libraries (or the folder `HOLODREAMS_DIR` names);
2. **finds your account file** in the game's own folder,
   `%USERPROFILE%\AppData\LocalLow\QualiArts, Inc_\hololive-Dreams` (on Linux, the same folder
   inside the game's Proton prefix: [On Linux](#on-linux)). The file *is* your account,
   so it is read in place at every refresh, never copied, and sent only to the game's own servers.
   If that folder has several, set `HB_CREDENTIAL_FILE` to yours;
3. **writes the client profile**: the headers the game's own client sends, from this PC's hardware
   and your Steam ID (`state\client_profile.json`);
4. **finds the game's build constants** in your game install, the first time and after a game
   update changes them: [what they are](dev/game-keys.md);
5. **finds your account's region** the first time: it logs in on the US, Asia and Japan servers in
   turn until one accepts, and keeps the answer in `state\local.json`. To set it yourself:
   `refresh.cmd --region as` (`us`, `as` or `jp`);
6. **runs the refresh** (`tools\refresh\refresh_all.py --merge-collection`): the game's master
   tables, the card catalogue, every song's charts, the Holomem Boards, the open event, and your
   cards, boards, items and pull history. It prints what changed, step by step.

The pictures (card art, song jackets, Live2D figures, chibis, Parkview maps) are fetched in the
background after everything else, so holobuilder is usable as soon as the window says *Done*. The
first time that takes about an hour; afterwards only what is new. Their progress goes to
`tools\recon\proxy\dumps\pictures_refresh.log` and the pages fill them in as they arrive; a refresh
started meanwhile leaves them to that run. Pictures the game has already shown on this PC are
copied from its own cache instead of downloaded.

**Open the game once a day before refreshing.** When the in-game day has changed (05:00 JST, the game's own `resetTimingHour`) and
the game has not been opened since, the server refuses part of the account read with
`DATE_CHANGED` until the game runs its daily reset. The refresh says so, keeps what it could read,
and the next refresh after opening the game completes it.

**A refresh signs in to your account once**, as the game does when it starts, and reads everything
of yours on that sign-in, one read after another. Signing in ends a game session open on this PC or
another device, so keep the game closed until the window says *the game can be opened again*; the
rest of the refresh does not use your account. If you open the game before that, the refresh does
not sign in again: it says what it could not read, and the next refresh reads it.

Downloads from the game's servers go at one request per second and are cached on disk.

Any other option goes to `refresh_all.py`, for example `refresh.cmd --skip chibi`;
`.venv\Scripts\python tools\refresh\refresh_all.py --help` lists them all.

## 4. Start it: `start.cmd` / `start.sh`

```
.\start.cmd        (Windows)
./start.sh         (Linux)
```

It starts holobuilder's local web server and opens <http://127.0.0.1:8731/optimizer> once it
answers. The window shows everything the server does; close it, or press Ctrl+C, to stop
holobuilder. The server listens on `127.0.0.1` only: nothing outside this PC can reach it.

- If port 8731 is still held by an earlier holobuilder of this folder, that one is stopped. Any
  other program keeps its port and the next free one is used. `start.cmd --port 8740` picks one.
- `start.cmd --no-browser` does not open the browser.
- The pages' **Refresh** button reads only your account (cards, boards, items, event rank, pull
  history), with one sign-in. New cards, songs and events come from `refresh.cmd`; when your
  account needs them, the page says so.
- `start.cmd --park-scan` turns on the Park page's **Scan all areas** (off otherwise). It logs into
  your account the way the game does, enters each Park area that has Free Chats (buildings too)
  and goes back to yours, so the page knows every chat you have heard. Your own area's chat sites
  are drawn again, as when you walk into it in the game; symbols, chests and quests are not
  touched. Close the game first; once per game day.

How to use the pages: [Using holobuilder](guide.md).

## Updating

- **After a game update, or when an event starts**: run `refresh.cmd`. New cards, songs and events
  are read in; the game's build constants are found again if the update changed them. An event's
  chapters and bonus cards are only known once it has started: refresh again after its start.
- **A new holobuilder version**: run `update.cmd` (`./update.sh` on Linux). It brings the newest
  version from GitHub (`git pull`), runs `setup.cmd` when the packages changed, then refreshes;
  `update.cmd --no-refresh` updates the code only. Close holobuilder first (an update that brings new kernels stops while it is open), or start it again
  afterwards: a running one keeps the old version.

  A refresh adds the game's new cards to `data/cards.json`, a file the repository also carries,
  and a plain `git pull` refuses to run over it (*Your local changes to the following files would
  be overwritten by merge*). `update.cmd` handles that: when those added cards are the only
  change, it sets them aside (a copy goes to `tools\recon\proxy\dumps\cards_before_update.json`),
  pulls, and the refresh adds back whatever the new version lacks. A change of your own to any
  tracked file stops it, named, and is never touched. Without git (a ZIP), download the new ZIP,
  unpack it over this folder, then run `setup.cmd` and `refresh.cmd`.

### `git pull` says "Your local changes ... would be overwritten by merge: data/cards.json"

A folder cloned before `update.cmd` existed has no `update.cmd` yet, so its first update is by
hand. In the holobuilder folder (Linux: the same with `./setup.sh` and `./refresh.sh`):

```
git checkout -- data/cards.json
git pull
.\setup.cmd
.\refresh.cmd
```

`git checkout -- data/cards.json` drops only the cards your refreshes added to the catalogue (your
collection, account and settings live elsewhere and are not touched), `git pull` brings the new
version, and `refresh.cmd` adds back the cards the new version lacks. From then on, `update.cmd`
does all of it.

## What is where

| Folder | What it holds | In git? |
|---|---|---|
| `.venv\` | the Python environment `setup.cmd` made | no |
| `.venv-assets\` | with Python 3.15: the second environment, for the refresh steps that read the game's asset bundles | no |
| `state\` | this PC's own: your collection, client profile, the game's constants, the region | no, private |
| `data\owned.json`, `data\gacha\` | your cards and your pull history | no, private |
| `tools\recon\proxy\dumps\` | everything the refresh builds from the game | no |
| `tools\explorer\cards_explorer_art\` | the card pictures | no |

None of these are ever uploaded anywhere. Never share the `state` folder: it holds what the
refresh needs to read your account.

## On Linux

The game runs on Linux through Steam's Proton, and holobuilder reads it the same way it does on
Windows. What differs:

- **Packages.** Python 3.12 or newer with `venv` (3.15 and 3.13 where your distribution has
  them, as on Windows; `setup.sh` looks for `python3.15` first, and for `.venv-assets` for
  `python3.13`, `python3.12` or `python3.14`), gcc and SQLCipher. On Debian or Ubuntu:

  ```
  sudo apt install python3 python3-venv gcc libsqlcipher1 git
  ```

  (Fedora: `python3 gcc sqlcipher git`; Arch: `python gcc sqlcipher git`.) SQLCipher is the
  library that opens the game's master tables; on Windows the game ships its own, on Linux the
  system's is used (`HOLODREAMS_SQLCIPHER` names another file).
- **Steam.** Steam is looked for in `~/.steam/steam`, `~/.local/share/Steam`, the Flatpak
  (`~/.var/app/com.valvesoftware.Steam/.local/share/Steam`) and the Snap folders, and the game in
  every library Steam lists. `HOLODREAMS_DIR` names the install if it is elsewhere.
- **The account file** is inside the game's Proton prefix, in the library that holds the game:
  `steamapps/compatdata/4282500/pfx/drive_c/users/steamuser/AppData/LocalLow/QualiArts, Inc_/hololive-Dreams`.
  Start the game once through Steam so it writes it; `HB_CREDENTIAL_FILE` names another file.
- **The client profile** (the headers the game's client sends) is what the client sends under
  Proton: read from the game's Proton prefix and its `Player.log`, and from the same Linux files
  Wine reads. So start the game once through Steam before the first refresh. A
  `state/client_profile.json` you put there yourself (for example, copied from a Windows PC) is
  used as it is.
- **Stopping it:** `./start.sh` runs in the terminal; Ctrl+C stops it.
- The desktop app and its installer are Windows only.

## Optional: the other regions' event borders

`refresh.cmd` reads the event borders of **your own** region with your account. Each region (US,
Asia, JP) is a separate world, and a US account is refused by the JP and Asia servers, so the
other regions' borders need **one spare account per region**. Without them those regions are
skipped with a message; nothing else is affected.

How the game picks a region: the worldwide client measures the ping to the US and Asia servers
the first time it creates an account and keeps the faster one; the Japanese client always uses
JP. So a spare account is made in the game itself, from a client that lands on that region.

1. **Keep your own account safe first.** Starting a new account replaces the one the client is
   signed in to. Set a link ID and password on your main account in the game (account transfer)
   so you can get it back, or use a second PC or an emulator for the spare.
2. Start a fresh account on a client that lands on the region you want, and get past the
   opening screens.
3. Copy that account's credential file (the same kind of file `HB_CREDENTIAL_FILE` points at)
   and add it to `state\ranking_accounts.json`:

```json
{
  "jp": {"host": "jp.game-hololive-dreams.com", "credential_b64": "<base64 of the file>"},
  "as": {"host": "as.game-hololive-dreams.com", "credential_b64": "<base64 of the file>"}
}
```

   (`[Convert]::ToBase64String([IO.File]::ReadAllBytes("<file>"))` in PowerShell prints it.)
4. Switch the client back to your main account.

**Alternative: create the spare account without the client.** The game has no username or
password: an account *is* one opaque credential. `rpc.api.Auth/Create` (an empty request, no
session needed) returns a new credential, and **the host you call decides the region**, so a
`Create` sent to `jp.game-hololive-dreams.com` makes a JP account. `Auth/Login` with that
credential then gives the session token, as for your own account. The transport, headers and
message encoding are the ones `tools/refresh/account_snapshot.py` uses for `Auth/Login`
(the schemas are in `tools/recon/protobufs/`); put the returned credential, base64-encoded, in
`state\ranking_accounts.json` as above. This repository deliberately ships no tool that sends
`Create`.

> **Your responsibility.** Creating accounts outside the official client is against the game's
> terms of service, and the server limits it per IP address
> (`ERROR_CODE_AUTH_CREATE_IP_RATE_LIMIT_EXCEEDED`). One account per region is all this needs;
> do not create more.

The spare accounts are only ever used to **read** the rankings: the tools refuse to send them
anything but the reads, plus the daily home login the server requires before it answers. Like
everything in `state\`, the file is ignored by git: never commit it.

## Without the scripts

The scripts only gather what the tools below need; everything can be run by hand:

On Windows:

```
py -3.15 -m venv .venv
.venv\Scripts\python -m pip install -e . -r requirements.txt
py -3.13 -m venv .venv-assets
.venv-assets\Scripts\python -m pip install -e . -r requirements.txt
.venv\Scripts\python tools\app\client_profile.py --write
.venv\Scripts\python tools\refresh\game_keys.py --find
set HB_CREDENTIAL_FILE=C:\path\to\the\game\account\file
set HB_ACCOUNT_HOST=us.game-hololive-dreams.com
.venv\Scripts\python tools\refresh\refresh_all.py --merge-collection --pictures-later
.venv\Scripts\python tools\web\server.py --port 8731
```

(`set` is the Command Prompt's; in PowerShell it is `$env:HB_CREDENTIAL_FILE = "..."`.) On Linux
the same with `python3.15` / `python3.13`, `.venv/bin/python`, forward slashes and
`export HB_CREDENTIAL_FILE=...`. With 3.13 alone, make only `.venv`, with 3.13: `.venv-assets` is
needed only when `.venv` cannot import UnityPy, and the refresh uses it by itself when it is there.

## Tests

`.venv\Scripts\python -m pytest` (Linux: `.venv/bin/python -m pytest`) runs the test suite. Without the game data the tests that need
it are skipped, with the reason; after a refresh they run too.

Something not working? [Troubleshooting](troubleshooting.md#running-from-source).
