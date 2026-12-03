"""release_channel: an optional release made mandatory, an earlier one offered again, and no version.json
without the barrier that stops the old installers (`test_old_installers.py` runs them against it). A
made-up release key and a made-up server: nothing here signs for real or leaves this PC."""

from __future__ import annotations

import hashlib
import json
import re

import launcher
import pytest
import release_channel as rc
import signing
from Crypto.PublicKey import ECC


@pytest.fixture(autouse=True)
def key(tmp_path, monkeypatch):
    k = ECC.generate(curve="ed25519")
    pem = tmp_path / "key.pem"
    pem.write_text(k.export_key(format="PEM"), "utf8")
    monkeypatch.setattr(signing, "PRIVATE", pem)
    monkeypatch.setattr(signing, "RELEASE_PUBKEY", k.public_key().export_key(format="raw").hex())


SETUP = {"setup_url": "app/setup-1.0.1.exe", "setup_sha256": "cd" * 32, "setup_size": 18_000_000}


def published(latest: str = "0.3.0", oldest: str = "0.2.23") -> bytes:
    package = {"url": f"app/holobuilder-{latest}.zip", "sha256": "ab" * 32, "size": 43_000_000}
    return rc.version_file(
        latest=latest, min_version=oldest, notes="Better teams.", package=package, setup=SETUP
    )


def before_the_barrier(latest: str = "0.2.23", oldest: str = "0.2.22", **more) -> bytes:
    meta = {
        "latest": latest,
        "min_version": oldest,
        "notes": "Better teams.",
        "url": f"app/holobuilder-{latest}.zip",
        "sha256": "ab" * 32,
        "size": 43_000_000,
        "setup_min": "1.0.0",
        "setup_url": "app/holobuilder-setup.exe",
        "setup_sha256": "ef" * 32,
        "setup_size": 17_000_000,
        **more,
    }
    meta["sig"] = signing.sign(signing.canonical(meta))
    return rc.encode(meta)


class Server:
    """The two commands release_channel sends, on a dictionary."""

    def __init__(self, raw: bytes) -> None:
        self.files = {"version.json": raw}
        self.temporaries: list[str] = []
        self.zips = {f"holobuilder-{v}.zip": ("ab" * 32, 43_000_000) for v in ("0.2.23", "0.3.0", "0.3.1")}

    def __call__(self, target: str, command: str, *, data: bytes | None = None) -> bytes:
        assert target == "test"
        if command == f"cat {rc.REMOTE}/version.json 2>/dev/null || true":
            return self.files.get("version.json", b"")
        if command == f"cat {rc.REMOTE}/version.json":
            return self.files["version.json"]
        if command.startswith(f"cat > {rc.REMOTE}/version-"):
            self.files[command.rsplit("/", 1)[1]] = data or b""
            return b""
        tmp = re.search(r"cat > (\.\S+\.[0-9a-f]{12}\.tmp) && ", command)
        if tmp is None:  # is this zip there, with this hash and this length
            asked = re.fullmatch(
                rf"cd {rc.REMOTE} && echo '(\w+)  (\S+)' \| sha256sum -c --quiet - && test \"\$\(wc -c < (\S+)\)\" -eq (\d+)",
                command,
            )
            assert asked and asked[2] == asked[3], command
            if self.zips.get(asked[2]) != (asked[1], int(asked[4])):
                raise RuntimeError("sha256sum: FAILED")
            return b""
        self.temporaries.append(tmp[1])
        if not command.endswith(" version.json"):
            name = command.rsplit(" ", 1)[1]  # an upload: checked under a temporary name, then renamed
            assert command == (
                f"cd {rc.REMOTE} && cat > {tmp[1]} && echo '{hashlib.sha256(data or b'').hexdigest()}  "
                f"{tmp[1]}' | sha256sum -c --quiet - && mv {tmp[1]} {name}"
            )
            self.files[name] = data or b""
            return b""
        assert command.endswith(f" && mv {tmp[1]} version.json")
        if "test ! -e version.json" in command:
            assert "version.json" not in self.files
        elif hashlib.sha256(self.files["version.json"]).hexdigest() not in command:
            raise RuntimeError("sha256sum: version.json: FAILED")
        self.files["version.json"] = data or b""
        return b""


def channel(server: Server, tmp_path) -> rc.Channel:
    return rc.Channel(server, "test", tmp_path / "backups")


def test_making_a_release_mandatory_changes_who_must_update_and_nothing_else(tmp_path):
    was = published()
    server = Server(was)
    assert launcher.update_state("0.2.23", json.loads(was)) == "available"
    assert rc.main(["require", "0.3.0"], channel(server, tmp_path)) == 0
    assert server.files == {"version.json": was}  # a dry run
    assert rc.main(["require", "0.3.0", "--go"], channel(server, tmp_path)) == 0
    now = rc.read(server.files["version.json"])  # signed by the release key
    before = json.loads(was)
    assert {k for k in now if now[k] != before[k]} == {"min_version", "sig"} and now.keys() == before.keys()
    assert launcher.update_state("0.2.23", now) == "required"
    assert launcher.update_state("0.3.0", now) == "none"
    # the file it replaced is kept on both sides, as it was
    assert [p.read_bytes() for p in (tmp_path / "backups").iterdir()] == [was]
    assert was in [raw for name, raw in server.files.items() if name != "version.json"]
    # and back to optional with the same command
    assert rc.main(["require", "0.2.23", "--go"], channel(server, tmp_path)) == 0
    assert launcher.update_state("0.2.23", rc.read(server.files["version.json"])) == "available"


@pytest.mark.parametrize("kept", [before_the_barrier, lambda: published("0.2.23", "0.2.22")])
def test_an_earlier_release_is_offered_again_with_the_barrier_and_the_safe_installer(tmp_path, kept):
    """Never the old bytes: they would let the old installers go on again."""
    file = tmp_path / "version-0.2.23.json"
    file.write_bytes(kept())
    server = Server(new := published())
    assert rc.main(["restore", str(file)], channel(server, tmp_path)) == 0
    assert server.files["version.json"] == new
    assert rc.main(["restore", str(file), "--go"], channel(server, tmp_path)) == 0
    now = rc.read(server.files["version.json"])
    assert (now["latest"], now["min_version"], now["package"]["url"]) == (
        "0.2.23",
        "0.2.22",
        "app/holobuilder-0.2.23.zip",
    )
    assert rc.barrier_problems(now) == [] and {k: now[k] for k in SETUP} == SETUP
    # an app that had updated is not sent back, and one that had not is offered nothing
    assert launcher.update_state("0.3.0", now) == "none"
    assert launcher.update_state("0.2.23", now) == "none"


@pytest.mark.parametrize(
    "change, why",
    [
        ({"size": 43_000_000}, "size is not null"),
        ({"size": ...}, "size is not null"),  # not there: the old ones take one of their own
        ({"url": "app/x.zip"}, "url is outside"),
        ({"sha256": "ab" * 32}, "sha256 is outside"),
        ({"setup_min": "1.0.0"}, "setup_min"),
        ({"setup_min": ...}, "setup_min"),
        ({"setup_sha256": ""}, "installer has no sha256"),
        ({"setup_url": None}, "installer has no url"),
        ({"package": ...}, "no package"),
        ({"package": {"url": "app/x.zip", "sha256": "ab" * 32, "size": None}}, "number of bytes"),
        ({"package": {"url": "app/x.zip", "sha256": "ab" * 32, "size": True}}, "number of bytes"),
        ({"package": {"url": "app/x.zip", "sha256": "", "size": 5}}, "package has no sha256"),
        ({"package": {"url": "", "sha256": "ab" * 32, "size": 5}}, "package has no url"),
    ],
)
def test_nothing_goes_out_without_the_barrier(tmp_path, change, why):
    meta = {k: v for k, v in (json.loads(published()) | change).items() if v is not ...}
    meta["sig"] = signing.sign(signing.canonical(meta))
    server = Server(was := published("0.2.23", "0.2.22"))
    with pytest.raises(SystemExit, match=why):
        channel(server, tmp_path).replace(was, rc.encode(meta))
    assert server.files == {"version.json": was}
    server.files["version.json"] = rc.encode(meta)  # and it is not signed again as it is, either
    for action in (["require", "0.2.23", "--go"], ["restore", str(tmp_path / "kept.json"), "--go"]):
        (tmp_path / "kept.json").write_bytes(published("0.2.23", "0.2.22"))
        with pytest.raises(SystemExit, match=why):
            rc.main(action, channel(server, tmp_path))
    assert list(server.files) == ["version.json"]


def test_a_release_published_without_it_is_protected(tmp_path, monkeypatch, capsys):
    import build_app
    import installer

    exe = tmp_path / "holobuilder-setup.exe"
    exe.write_bytes(b"MZ the safe one")
    monkeypatch.setattr(build_app, "setup_exe_for_release", lambda: exe)
    server = Server(was := before_the_barrier())
    assert rc.main(["protect"], channel(server, tmp_path)) == 0
    assert server.files == {"version.json": was} and "no barrier" in capsys.readouterr().out
    assert rc.main(["protect", "--go"], channel(server, tmp_path)) == 0
    now, before = rc.read(server.files["version.json"]), json.loads(was)
    assert all(now[k] == before[k] for k in ("latest", "min_version", "notes"))  # what an app is told
    assert now["package"] == {k: before[k] for k in ("url", "sha256", "size")}
    sha = hashlib.sha256(b"MZ the safe one").hexdigest()
    name = f"holobuilder-setup-{installer.SETUP_VERSION}-{sha[:12]}.exe"
    assert (now["setup_url"], now["setup_sha256"]) == (f"app/{name}", sha)
    assert server.files[name] == b"MZ the safe one" and rc.barrier_problems(now) == []
    files = dict(server.files)
    assert rc.main(["protect", "--go"], channel(server, tmp_path)) == 0
    assert server.files == files  # already so


@pytest.mark.parametrize("what", [None, ("cd" * 32, 43_000_000), ("ab" * 32, 42)])
def test_no_release_is_offered_whose_zip_is_not_there(tmp_path, monkeypatch, what):
    import build_app

    exe = tmp_path / "holobuilder-setup.exe"
    exe.write_bytes(b"MZ the safe one")
    monkeypatch.setattr(build_app, "setup_exe_for_release", lambda: exe)
    (tmp_path / "kept.json").write_bytes(before_the_barrier())
    for was, action in (
        (before_the_barrier(), ["protect", "--go"]),
        (published(), ["restore", str(tmp_path / "kept.json"), "--go"]),
    ):
        server = Server(was)
        server.zips["holobuilder-0.2.23.zip"] = what
        with pytest.raises(RuntimeError, match="sha256sum"):
            rc.main(action, channel(server, tmp_path))
        assert server.files == {"version.json": was}


def test_each_publication_has_a_temporary_of_its_own(tmp_path):
    server = Server(published())
    for oldest in ("0.3.0", "0.2.23", "0.3.0"):
        rc.main(["require", oldest, "--go"], channel(server, tmp_path))
    assert len(set(server.temporaries)) == 3


def test_the_first_safe_installer_is_this_one_or_an_earlier_one():
    import installer

    assert installer._vkey(rc.SAFE_SETUP) <= installer._vkey(installer.SETUP_VERSION)


def test_a_servers_first_release_goes_out_the_same_way(tmp_path):
    server = Server(b"")
    server.files.clear()
    channel(server, tmp_path).replace(b"", new := published())
    assert server.files == {"version.json": new}


@pytest.mark.parametrize("version", ["0.3.1", "latest", ""])
def test_no_app_is_asked_for_a_version_that_is_not_published(version, tmp_path):
    server = Server(published())
    with pytest.raises(SystemExit):
        rc.main(["require", version, "--go"], channel(server, tmp_path))
    assert list(server.files) == ["version.json"]


def test_a_file_the_release_key_did_not_sign_is_neither_read_nor_published(tmp_path):
    forged = published().replace(b"0.2.23", b"0.2.99")
    with pytest.raises(signing.BadSignature):
        rc.main(["show"], channel(Server(forged), tmp_path))
    bad = tmp_path / "bad.json"
    bad.write_bytes(forged)
    server = Server(published())
    with pytest.raises(signing.BadSignature):
        rc.main(["restore", str(bad), "--go"], channel(server, tmp_path))
    assert list(server.files) == ["version.json"]


def test_a_file_published_meanwhile_is_not_overwritten(tmp_path):
    server = Server(published())
    ch = channel(server, tmp_path)
    was = ch.live()
    server.files["version.json"] = newer = published("0.3.1", "0.3.0")
    with pytest.raises(RuntimeError):
        ch.replace(was, rc.with_min_version(was, "0.3.0"))
    assert server.files["version.json"] == newer


@pytest.mark.parametrize(
    "live, asked, comes_out",
    [
        (("0.2.23", "0.2.22"), None, "0.2.22"),  # whoever could go on, still can
        (("0.2.23", "0.2.23"), None, "0.2.23"),
        (("0.2.23", "0.2.22"), "0.2.20", "0.2.20"),  # fewer people asked, never more
        (("0.3.0", "0.2.23"), None, "0.2.23"),  # the same version again
        (None, "0.0.1", "0.0.1"),  # the first release of a server
    ],
)
def test_a_release_keeps_who_must_update(live, asked, comes_out):
    raw = published(*live) if live else b""
    assert rc.optional_min(raw, "0.3.0", asked) == comes_out


@pytest.mark.parametrize(
    "live, asked, why",
    [
        (("0.2.23", "0.2.22"), "0.2.23", "comes out optional"),  # it would ask a 0.2.22 to update
        (("0.2.23", "0.2.22"), "0.3.0", "comes out optional"),
        (("0.2.23", "0.2.22"), "latest", "not an earlier version"),
        (("0.3.1", "0.2.23"), None, "newer than 0.3.0"),
        (("0.3.0", "0.3.0"), None, "not an earlier version"),  # made mandatory already
        (None, None, "nothing is published yet"),
        (None, "0.3.0", "not an earlier version"),
    ],
)
def test_a_release_never_raises_it(live, asked, why):
    with pytest.raises(SystemExit, match=why):
        rc.optional_min(published(*live) if live else b"", "0.3.0", asked)


def test_a_server_with_nothing_published_and_one_that_does_not_answer_are_not_the_same(tmp_path):
    server = Server(b"")
    server.files.clear()
    assert channel(server, tmp_path).if_any() == b""

    def down(target, command, *, data=None):
        raise RuntimeError("ssh failed (255)")

    with pytest.raises(RuntimeError):
        rc.Channel(down, "test", tmp_path).if_any()
