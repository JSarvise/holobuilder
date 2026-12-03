# Your own server

This page is for building and serving **your own installer**: the official app downloads its
updates and the shared game data from a server, and you can run your own.

To simply use holobuilder on your PC without any server, you do not need this:
see [Run it from source](run-locally.md).

## The pieces

They are all in this repository:

| Piece | Where | Configure with |
|---|---|---|
| Sign-in and approval (Google ID tokens, per-PC access keys, admin routes) | `tools/app/server/hb_auth.py` | `HB_GOOGLE_CLIENT_IDS`, `HB_ADMIN_EMAILS`, `HB_API_TOKEN`, `HB_AUTH_DB`, `HB_AUTH_PORT` |
| Web front (TLS, `forward_auth` to hb_auth's `/check`, static `/app` and `/content`) | any reverse proxy, e.g. Caddy | see the routes `hb_auth.py` documents |
| Release signing (Ed25519) | `tools/app/signing.py` | `python tools/app/signing.py --new-key` once; the public key goes in `RELEASE_PUBKEY` |
| Publishing the shared game data | `tools/app/publish.py` | `HB_PUBLISH_SSH=user@host` (content-addressed store under `/srv/holobuilder/content`) |
| Building the app and the installer | `tools/app/build_app.py`, `tools/app/build_setup.py` (the installer needs `pip install -r requirements-build.txt`) | `HB_SERVER_URL=https://your.server` when building |
| Event borders tracker (optional) | `tools/refresh/event_tracker.py` | guest accounts and, if your host's IP is refused by the game, `HB_API_PROXY` |

## Typical order

1. Set up a clone on a PC with the game and refresh it, as in [Run it from source](run-locally.md):
   the shared data you publish is what that refresh builds.
2. Create a Google OAuth *desktop* client and put it in `state/google_oauth.json`.
3. Make your signing key (`signing.py --new-key`).
4. Start `hb_auth.py` behind your reverse proxy.
5. `publish.py` the shared data.
6. Build the installer (`build_setup.py`) and the app (`build_app.py X.Y.Z`), both with your
   `HB_SERVER_URL`, from a commit of your own with the game's constants in
   `tools/refresh/_game_keys.py` (left out of git on purpose): the app has no game install to find
   them in. Try the package on your own install (`update_install.py build\holobuilder-X.Y.Z.zip
   --go`), then publish that same file: `build_app.py --publish build\holobuilder-X.Y.Z.zip`,
   which runs the tests and starts it first. Your first one also says the oldest app that may go
   on without updating (`--min-version X.Y.Z`); later ones keep it, and `release_channel.py
   require` raises it.

If your server has releases from before installer 1.0.1, build the new installer and run
`release_channel.py protect --go`: the old ones your users have then stop before they touch anything, and the app
brings the new one (`release_channel.py` explains why). Give that exe to your users too.

Keep `state/` private: it holds your credentials, your signing key and your server's token.
