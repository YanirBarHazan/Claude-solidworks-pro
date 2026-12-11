"""swx.py: a script's output is cut to head + tail (whole text kept), and a script on stdin is saved and run."""
import io
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "skill", "solidworks-api", "scripts"))
import swx  # noqa: E402


def test_short_output_untouched(tmp_path):
    assert swx.trim_printed("a\nb\n", keep=str(tmp_path / "k.txt")) == "a\nb"


def test_long_output_cut_and_kept(tmp_path):
    text = "".join(f"line {i}\n" for i in range(2000))
    keep = tmp_path / "last_run.txt"
    out = swx.trim_printed(text, keep=str(keep))
    assert len(out) < 2300 and "line 0" in out and "line 1999" in out and "chars cut" in out
    assert keep.read_text(encoding="utf-8") == text.rstrip()
    assert swx.trim_printed(text, full=True, keep=str(keep)) == text.rstrip()


def test_script_from_stdin(tmp_path):
    argv = swx.script_from_stdin(["-", "--name", "cable fix!", "--timeout", "60"], io.StringIO("print(1)\n"),
                                 folder=str(tmp_path))
    path = tmp_path / "cablefix.py"
    assert argv == [str(path), "--timeout", "60"] and path.read_text() == "print(1)\n"
