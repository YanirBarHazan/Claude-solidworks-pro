"""The Pro bundle is written byte-exact: CRLF from the server must not become CR CR LF on Windows (that broke every
backslash line continuation, 2026-12-08), and a bundle damaged that way is downloaded again."""
import ast

import pro_license as pl


def test_bundle_written_with_plain_line_ends(tmp_path, monkeypatch):
    monkeypatch.setattr(pl, "PRO_DIR", tmp_path / "pro")
    monkeypatch.setattr(pl, "save", lambda cfg: None)
    src = 'x = 1 if True \\\r\n    else 2\r\n'
    sent = {}

    def post(path, body, timeout):
        sent.update(body)
        return 200, {"version": "9", "files": {"PRO.md": "pro\r\n", "mod.py": src}}
    monkeypatch.setattr(pl, "_post", post)
    assert pl.sync_bundle({"key": "k", "device_id": "d"}) == "updated"
    raw = (tmp_path / "pro" / "mod.py").read_bytes()
    assert b"\r" not in raw
    ast.parse(raw.decode())
    assert not pl._bundle_damaged()


def test_damaged_bundle_is_fetched_again(tmp_path, monkeypatch):
    d = tmp_path / "pro"
    d.mkdir()
    (d / "PRO.md").write_text("pro")
    (d / "mod.py").write_bytes(b"x = 1\r\r\n")
    monkeypatch.setattr(pl, "PRO_DIR", d)
    sent = {}
    monkeypatch.setattr(pl, "_post", lambda path, body, timeout: (sent.update(body) or (200, {"current": True})))
    pl.sync_bundle({"key": "k", "device_id": "d", "bundle_version": "9"})
    assert sent["have"] is None
