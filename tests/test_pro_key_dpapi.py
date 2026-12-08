"""pro.json written by the hardened client (key encrypted with DPAPI, PR #15) must still turn Pro on here:
without reading key_dpapi, Pro showed "not active (no_key)" on a paid PC (live 2026-12-09)."""
import json
import os

import pytest

import pro_license as pl

pytestmark = pytest.mark.skipif(os.name != "nt", reason="DPAPI is Windows only")


def test_key_is_stored_encrypted_and_read_back(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    pl.save({"key": "SWPRO-TEST-KEY", "machine": pl.machine_hash()})
    raw = json.loads((tmp_path / "claude-solidworks" / "pro.json").read_text(encoding="utf-8"))
    assert "key" not in raw and raw["key_dpapi"] and "SWPRO-TEST-KEY" not in json.dumps(raw)
    assert pl.load()["key"] == "SWPRO-TEST-KEY"


def test_plain_key_from_an_old_file_still_loads(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    (tmp_path / "claude-solidworks").mkdir()
    (tmp_path / "claude-solidworks" / "pro.json").write_text(json.dumps({"key": "OLD", "machine": pl.machine_hash()}),
                                                              encoding="utf-8")
    assert pl.load()["key"] == "OLD"
