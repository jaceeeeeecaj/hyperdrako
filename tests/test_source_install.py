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
    for argv in (["mouse", "--from-source", "--mouse-features=lock"], ["dongle", "--from-source", "--dongle-features=sof"], ["dongle", "--from-source", "--fine-setpoint", "20"], ["dongle", "--from-source", "--servo", "off"],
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
        assert ko1.cmd_install(["mouse", "--from-source", "--source-selection", "a", "--dry-run", "--yes", "--irq-level", "4", "--clock", "128"]) == 0
    s = out.getvalue(); assert "[PASS] mouse source build" in s and any(x.startswith("source_mouse_") for x in seen[0]), s[-2000:]
    import glob
    for f in glob.glob(os.path.join(ROOT, "source_mouse_*.hex")): os.remove(f)


def test_build_b_from_source_equals_the_installed_build():
    import buildb_check as bc
    assert bc.check(40, True) == []


@pytest.mark.parametrize("k", range(7))
def test_build_b_planted_errors_are_seen(k, monkeypatch):
    import buildb_check as bc
    monkeypatch.setattr(bc, "MUTANTS", [bc.MUTANTS[k]])
    (f, old, n), = bc.mutants(40)
    assert n, (f, old)


@pytest.mark.parametrize("sel", ["a", "b"])
def test_source_images_start_up(sel):
    import mouse_build as sb, selections, relink_boot
    on, opts = selections.SELECTIONS[sel]
    relink_boot.image_check(sb.moved(on, opts, irq_level=4, clock=128))


@pytest.mark.parametrize("mut", ["noesf", "hdump", "hcombo", "hirq", "hdrv"])
def test_crashlog_c_mutations_caught(mut):
    import modbuild as mb, selections
    on, opts = selections.SELECTIONS["b"]; opts = dict(opts, **{"crashlog.impl": "c"}); st = mb.sp.load_image(mb.STOCK_PATH)
    assert mb.mutation_caught(st, on, opts, "crashlog", mut, mb.compose(st, on, opts)[0])[0] == "caught"


def test_install_build_b_from_source_dry_run(monkeypatch):
    import ko1
    monkeypatch.chdir(ROOT); seen = []
    monkeypatch.setattr(ko1, "_fw", lambda args: seen.append(args) or True)
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert ko1.cmd_install(["mouse", "--from-source", "--dry-run", "--yes", "--irq-level", "4", "--clock", "128"]) == 0
    assert "[PASS] mouse source build" in out.getvalue()
    with pytest.raises(SystemExit), contextlib.redirect_stdout(io.StringIO()):
        ko1.cmd_install(["mouse", "--from-source", "--dry-run", "--yes", "--clock", "128"])      # (build B is checked at IRQ level 4 only)
    import glob
    for f in glob.glob(os.path.join(ROOT, "source_mouse_*.hex")): os.remove(f)


def test_source_build_default_keeps_stock_motion_cb():
    """fw/motion's motion_cb broke wireless on the mouse (plan/26): the source build links the other 16, motion_cb stays stock's unit."""
    import ko1
    assert "motion_cb" not in ko1.SOURCE_MOTION and set(ko1.SOURCE_MOTION) >= {"queue", "radio"}
