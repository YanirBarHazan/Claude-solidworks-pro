"""The tab's update check: versions, what counts as newer, once a day, "not now", and the installer line."""
import json

import pytest

import updater as u


def fake(release=None, main=None):
    def fetch(url):
        if url == u.RELEASES:
            if release is None:
                raise OSError("404")
            return json.dumps(release)
        if main is None:
            raise OSError("offline")
        return main
    return fetch


def test_newer():
    assert u.newer("2.10.0", "2.9.1") and u.newer("v2.5", "2.4.9") and not u.newer("2.4.0", "2.4.0")
    assert not u.newer("garbage", "2.4.0") and not u.newer("2.3.9", "2.4")


def test_latest_prefers_a_published_release():
    info = u.latest(fake({"tag_name": "v2.5.0", "html_url": "https://x/r", "body": "notes"}, "2.5.0"))
    assert info == {"version": "2.5.0", "ref": "v2.5.0", "url": "https://x/r", "notes": "notes"}


def test_main_newer_than_the_last_release_is_offered():
    # 2026-12-09: main had moved on (new panel) while the last release stayed v2.7.0 - nothing was offered
    info = u.latest(fake({"tag_name": "v2.7.0"}, "2.8.0"))
    assert info["version"] == "2.8.0" and info["ref"] == "main"


def commits_fake(head, status, main="2.7.0"):
    def fetch(url):
        if url == u.SKILL_COMMITS:
            return json.dumps([{"sha": head, "commit": {"committer": {"date": "2026-12-09T10:00:00Z"},
                                                        "message": "Panel redesign"}}])
        if url.startswith(u.COMPARE.split("{")[0]):
            return json.dumps({"status": status})
        if url == u.RELEASES:
            return json.dumps({"tag_name": "v2.7.0"})
        return main
    return fetch


def test_install_from_main_sees_a_merge_without_a_version_bump(tmp_path):
    st = str(tmp_path / "update.json")
    inst = {"ref": "main", "sha": "aaaaaaa1111"}
    info = u.check("2.7.0", st, commits_fake("bbbbbbb2222", "ahead"), now=1, installed=inst)
    assert info["ref"] == "main" and info["commit"] == "bbbbbbb" and "2026-12-09" in info["version"]
    assert u.check("2.7.0", st, commits_fake("aaaaaaa1111", "identical"), now=2 * u.DAY, installed=inst) is None
    assert u.check("2.7.0", st, commits_fake("ccccccc", "behind"), now=4 * u.DAY, installed=inst) is None
    pinned = {"ref": "v2.7.0", "sha": "aaaaaaa1111"}                # a pinned release follows releases only
    assert u.check("2.7.0", st, commits_fake("bbbbbbb2222", "ahead"), now=6 * u.DAY, installed=pinned) is None
    assert u.check("2.7.0", st, commits_fake("bbbbbbb2222", "ahead"), now=8 * u.DAY, installed={}) is None


def test_latest_skips_drafts_and_falls_back_to_main():
    assert u.latest(fake({"tag_name": "v9.0.0", "prerelease": True}, "2.5.0\n"))["ref"] == "main"
    assert u.latest(fake(None, "2.5.0"))["version"] == "2.5.0"
    assert u.latest(fake(None, None)) is None                     # offline: no nag, no error


def test_check_once_a_day_and_snooze(tmp_path):
    st = str(tmp_path / "update.json")
    f = fake({"tag_name": "v2.5.0"})
    assert u.check("2.4.0", st, f, now=1000)["version"] == "2.5.0"
    assert u.check("2.4.0", st, f, now=1000 + 3600) is None       # checked an hour ago: not again
    assert u.check("2.4.0", st, f, now=1000 + u.DAY + 1)["version"] == "2.5.0"
    u.snooze(st, now=1000 + u.DAY + 2)
    assert u.check("2.4.0", st, f, now=1000 + 2 * u.DAY) is None  # "not now" holds for a day
    assert u.check("2.5.0", st, f, now=1000 + 5 * u.DAY) is None  # up to date


def test_update_command_is_pinned_and_safe():
    c = u.update_command("v2.5.0")
    assert "SW_INSTALL_REF='v2.5.0'" in c and "/v2.5.0/install.ps1" in c
    for bad in ("v2.5'; rm -rf /", "main; calc", "$(x)"):
        with pytest.raises(ValueError):
            u.update_command(bad)


def test_summary_takes_the_first_points_as_plain_lines():
    notes = ("# What's new\n\nIntro line.\n- **Faster tab.** Replies start sooner.\n"
             "- See [the guide](https://x/y) for `setup`.\n* third\n- fourth\n- fifth\n")
    assert u.summary(notes) == ["Faster tab. Replies start sooner.", "See the guide for setup.", "third", "fourth"]
    assert u.summary("") == [] and u.summary(None) == []
    assert u.summary("- " + "x" * 300, width=50)[0].endswith("…")


def test_compare_url_shows_the_code_between_versions():
    assert u.compare_url("2.7.0", "v2.8.0").endswith("/compare/v2.7.0...v2.8.0")


def test_notes_in_one_step(tmp_path):
    import json as _j
    vf = tmp_path / "VERSION"
    vf.write_text("2.9.0")
    pages = {u.RELEASES: _j.dumps({"tag_name": "v2.9.1", "body": "newer things"}),
             u.MAIN_VERSION: "2.9.1",
             f"https://api.github.com/repos/{u.REPO}/releases/tags/v2.9.0": _j.dumps({"body": "- travel check"})}
    out = u.notes(lambda u: pages[u], str(vf))
    assert "installed: 2.9.0" in out and "newest: 2.9.1 (newer" in out and "travel check" in out
