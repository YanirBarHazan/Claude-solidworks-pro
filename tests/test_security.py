"""Security pieces that run without Windows: Ed25519 check of the Pro bundle, company policy, the privacy card."""
import base64
import hashlib
import json

import pytest

import ed25519_verify
import policy
import pro_license

# RFC 8032 section 7.1, TEST 1 (empty message) and TEST 2 (one byte)
RFC = [
    ("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a", "",
     "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"),
    ("3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c", "72",
     "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"),
]


@pytest.mark.parametrize("pub,msg,sig", RFC)
def test_ed25519_rfc_vectors(pub, msg, sig):
    pub, msg, sig = bytes.fromhex(pub), bytes.fromhex(msg), bytes.fromhex(sig)
    assert ed25519_verify.verify(pub, msg, sig)
    assert not ed25519_verify.verify(pub, msg + b"x", sig)
    bad = bytearray(sig)
    bad[5] ^= 1
    assert not ed25519_verify.verify(pub, msg, bytes(bad))
    assert not ed25519_verify.verify(pub, msg, sig[:63])


def _signed_bundle():
    """A bundle signed the way the server signs it (src/bundle_sign.js), with the RFC TEST 1 key pair."""
    nacl = pytest.importorskip("nacl.signing")
    sk = nacl.SigningKey(bytes.fromhex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60"))
    files = {"PRO.md": "<!-- mark -->\n# Pro\n", "dfm/dfm_check.py": "# mark\nprint(1)\n"}
    manifest = json.dumps({"version": "7", "files": {k: hashlib.sha256(v.encode()).hexdigest() for k, v in files.items()}})
    sig = base64.b64encode(sk.sign(manifest.encode()).signature).decode()
    return {"version": "7", "files": files, "manifest": manifest, "sig": sig}, sk.verify_key.encode().hex()


def test_bundle_without_key_is_accepted_as_before():
    assert pro_license.bundle_problem({"version": "1", "files": {"a.py": "x"}}, pubkey="") is None


def test_bundle_unsigned_is_refused_once_a_key_is_set():
    pub = RFC[0][0]
    assert pro_license.bundle_problem({"version": "1", "files": {"a.py": "x"}}, pubkey=pub) == "bundle_unsigned"


def test_bundle_signature_and_hashes():
    r, pub = _signed_bundle()
    assert pro_license.bundle_problem(r, pubkey=pub) is None
    tampered = dict(r, files=dict(r["files"], **{"dfm/dfm_check.py": "import os; os.system('evil')"}))
    assert pro_license.bundle_problem(tampered, pubkey=pub) == "bundle_mismatch"
    extra = dict(r, files=dict(r["files"], **{"evil.py": "x"}))
    assert pro_license.bundle_problem(extra, pubkey=pub) == "bundle_mismatch"
    forged = dict(r, manifest=r["manifest"].replace('"7"', '"8"'), version="8")
    assert pro_license.bundle_problem(forged, pubkey=pub) == "bundle_bad_signature"


def test_policy_defaults_and_file(tmp_path, monkeypatch):
    f = tmp_path / "policy.json"
    monkeypatch.setenv("SWPOLICY_FILE", str(f))
    assert policy.load() == policy.DEFAULTS
    f.write_text(json.dumps({"pro": False, "update_check": "no", "unknown": True}), encoding="utf-8")
    p = policy.load()
    assert p["pro"] is False                      # honoured
    assert p["update_check"] is True              # wrong type: ignored, default stays
    assert "unknown" not in p
    f.write_text("{broken", encoding="utf-8")
    assert policy.load() == policy.DEFAULTS


def test_policy_turns_licence_server_off(tmp_path, monkeypatch):
    f = tmp_path / "policy.json"
    f.write_text(json.dumps({"pro": False, "send_device_name": False}), encoding="utf-8")
    monkeypatch.setenv("SWPOLICY_FILE", str(f))
    with pytest.raises(OSError):
        pro_license._post("/v1/check", {})
    assert pro_license.banner().startswith("PRO: off")
    assert pro_license.device_name() is None


def test_key_is_not_written_in_the_clear_on_windows(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.setattr(pro_license, "_dpapi", lambda data, protect: data[::-1])   # stand-in for DPAPI
    pro_license.save({"machine": pro_license.machine_hash(), "key": "SWP-AAAA-BBBB-CCCC-DDDD"})
    raw = (tmp_path / "claude-solidworks" / "pro.json").read_text(encoding="utf-8")
    assert "SWP-AAAA" not in raw and "key_dpapi" in raw
    assert pro_license.load()["key"] == "SWP-AAAA-BBBB-CCCC-DDDD"


def test_privacy_card_text_is_complete():
    import swpanel_taskpane as tp
    for lang in ("he", "en"):
        lines = tp.TXT[lang]["privacy_lines"]
        assert len(lines) == len(tp.TXT["he"]["privacy_lines"]) == 6
        joined = " ".join(lines)
        assert "Anthropic" in joined and "GitHub" in joined     # says plainly who receives what


def test_pro_update_waits_for_the_users_ok(tmp_path, monkeypatch):
    """First install is written at once; a newer bundle is set aside until apply_pending()."""
    monkeypatch.setattr(pro_license, "PRO_DIR", tmp_path / "pro")
    monkeypatch.setattr(pro_license, "PENDING_DIR", tmp_path / "pro.pending")
    monkeypatch.setattr(pro_license, "save", lambda cfg: None)
    monkeypatch.setattr(pro_license, "BUNDLE_PUBKEY", "")
    monkeypatch.setattr(pro_license, "_bundle_damaged", lambda: False, raising=False)
    served = {}
    monkeypatch.setattr(pro_license, "_post", lambda path, body, timeout=10: (200, served["r"]))
    cfg = {"key": "K"}
    served["r"] = {"version": "v1", "files": {"PRO.md": "# Pro 1\n", "dfm/a.py": "x = 1\n"}}
    assert pro_license.sync_bundle(cfg) == "updated"
    assert (tmp_path / "pro" / "dfm" / "a.py").read_text() == "x = 1\n"
    served["r"] = {"version": "v2", "files": {"PRO.md": "# Pro 1\n", "dfm/a.py": "x = 2\n", "new.py": "y = 1\n"}}
    assert pro_license.sync_bundle(cfg) == "pending"
    assert (tmp_path / "pro" / "dfm" / "a.py").read_text() == "x = 1\n"        # nothing changed yet
    up = pro_license.pending_update(cfg)
    assert up["version"] == "v2" and up["changed"] == ["dfm/a.py"] and up["added"] == ["new.py"]
    assert pro_license.apply_pending(cfg) == "updated"
    assert (tmp_path / "pro" / "dfm" / "a.py").read_text() == "x = 2\n" and cfg["bundle_version"] == "v2"
    assert pro_license.pending_update(cfg) is None and pro_license.apply_pending(cfg) == "none"
