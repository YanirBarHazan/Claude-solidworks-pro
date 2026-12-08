"""install_panel.copy_app: an update never leaves the tab folder half-deleted (Windows: a held folder cannot be
deleted or renamed - WinError 5 seen on a real update)."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "skill", "solidworks-api", "scripts"))
import install_panel as ip  # noqa: E402


def setup(tmp_path, monkeypatch):
    skill = tmp_path / "skill"
    (skill / "scripts").mkdir(parents=True)
    (skill / "VERSION").write_text("new")
    (skill / "scripts" / "a.py").write_text("new a")
    app = tmp_path / "home" / "app"
    (app / "scripts").mkdir(parents=True)
    (app / "VERSION").write_text("old")
    (app / "scripts" / "a.py").write_text("old a")
    (app / "scripts" / "user.log").write_text("keep")
    monkeypatch.setattr(ip, "SKILL", str(skill))
    monkeypatch.setattr(ip, "APP", str(app))
    monkeypatch.setattr(ip.time, "sleep", lambda s: None)
    return app


def test_normal_update_replaces(tmp_path, monkeypatch):
    app = setup(tmp_path, monkeypatch)
    assert ip.copy_app() == []
    assert (app / "VERSION").read_text() == "new"
    assert not (app / "scripts" / "user.log").exists()
    assert not list(tmp_path.glob("home/app.*"))


def test_first_install(tmp_path, monkeypatch):
    app = setup(tmp_path, monkeypatch)
    import shutil
    shutil.rmtree(app)
    assert ip.copy_app() == []
    assert (app / "scripts" / "a.py").read_text() == "new a"


def test_held_folder_is_overwritten_in_place(tmp_path, monkeypatch):
    app = setup(tmp_path, monkeypatch)
    real = os.replace

    def replace(a, b):
        if os.path.abspath(a) == str(app):
            raise PermissionError(5, "Access is denied")
        return real(a, b)
    monkeypatch.setattr(ip.os, "replace", replace)
    assert ip.copy_app() == []
    assert (app / "VERSION").read_text() == "new"
    assert (app / "scripts" / "a.py").read_text() == "new a"
    assert (app / "scripts" / "user.log").read_text() == "keep"     # nothing deleted
    assert not (tmp_path / "home" / "app.new").exists()


def test_locked_file_is_named(tmp_path, monkeypatch):
    app = setup(tmp_path, monkeypatch)
    real_replace, real_copy = os.replace, ip.shutil.copy2

    def replace(a, b):
        if os.path.abspath(a) == str(app):
            raise PermissionError(5, "Access is denied")
        return real_replace(a, b)

    def copy2(a, b, **k):
        if b.endswith("a.py"):
            raise PermissionError(32, "in use")
        return real_copy(a, b, **k)
    monkeypatch.setattr(ip.os, "replace", replace)
    monkeypatch.setattr(ip.shutil, "copy2", copy2)
    assert ip.copy_app() == [os.path.join("scripts", "a.py")]
    assert (app / "VERSION").read_text() == "new"
