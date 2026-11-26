"""The source build in `ko1 install --from-source`: the manifest in C read back, a broken reader seen, the install path end to end (dry run), the refusals."""
import contextlib, io, os, sys
import pytest
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, d) for d in ("src", "out", "work")] + [ROOT]


@pytest.mark.parametrize("dev", ["mouse", "dongle"])
def test_manifest_read_back(dev):
    import manifest_src_check as m
    assert (m.mouse if dev == "mouse" else m.dongle)(60) == []


@pytest.mark.parametrize("dev,old,new", [("mouse", "page >= (manifest_len + 13) / 14", "page > (manifest_len + 13) / 14"), ("mouse", "PKT[7] == 0x4D", "PKT[7] != 0x4C"),
                                         ("dongle", "manifest[32 * page + k]", "manifest[32 * page + k + 1]"), ("dongle", "q[6] = 0x4D;", "q[6] = 0x4E;")])
def test_a_broken_reader_is_seen(dev, old, new, monkeypatch):
    import manifest_src_check as m, relink
    rt, key = relink.ram_text, "settings_command" if dev == "mouse" else "manifest_cmd"
    def edit(d, text):                                     # (both readers' C goes through ram_text on its way to the compiler)
        text = rt(d, text)
        if "manifest_len" in text and key in text:
            assert old in text; text = text.replace(old, new)
        return text
    monkeypatch.setattr(relink, "ram_text", edit)
    assert (m.mouse if dev == "mouse" else m.dongle)(20) != []


def test_install_refuses_what_it_does_not_build():
    import ko1
    for argv in (["mouse", "--from-source", "--mouse-features=lock"], ["dongle", "--from-source", "--dongle-features=sof"], ["dongle", "--from-source", "--fine-setpoint", "20"],
                 ["--from-source"], ["mouse", "--from-source", "--build", "lat"]):
        with pytest.raises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            ko1.cmd_install(argv + ["--dry-run", "--yes"])


def test_install_mouse_from_source_dry_run(tmp_path, monkeypatch):
    import ko1
    monkeypatch.chdir(ROOT); seen = []
    monkeypatch.setattr(ko1, "_fw", lambda args: seen.append(args) or True)
    monkeypatch.setattr(ko1, "attach_manifest", lambda *a, **k: pytest.fail("the source build carries its own manifest"))
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert ko1.cmd_install(["mouse", "--from-source", "--dry-run", "--yes", "--irq-level", "4", "--clock", "128"]) == 0
    s = out.getvalue(); assert "[PASS] mouse source build" in s and "source_mouse_G128_Q4.hex" in seen[0], s[-2000:]
    os.remove(os.path.join(ROOT, "source_mouse_G128_Q4.hex"))
