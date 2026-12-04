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
                 ["--from-source"], ["mouse", "--from-source", "--build", "lat"], ["mouse", "--source-selection", "b"]):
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


@pytest.mark.parametrize("sel", ["a"])
def test_source_images_start_up(sel):
    import mouse_build as sb, selections, relink_boot
    on, opts = selections.SELECTIONS[sel]
    relink_boot.image_check(sb.moved(on, opts, irq_level=4, clock=128))


def test_source_build_default_is_all_ours_from_ram():
    """plan/27: our motion_cb works from RAM (it broke wireless from flash): the default is all of fw/motion's C, the hot path in RAM."""
    import ko1
    assert ko1.SOURCE_MOTION is True


TOGGLED = (["fix-a", "lod", "ce-static", "debounce-fixed", "fps-fixed", "xtal", "path", "click-core", "anti-slam", "motion-queue"],
           {"click-core.left": "fast", "click-core.right": "stock"})


def test_toggles_build_and_check_against_their_own_reference():
    """`ko1 install --no-fix-b --no-sds --click-left fast --click-right stock`: a build-time switch each (values in our C, click-core's two
    defines); the source build equals the composer's build of the same configuration (frozen, src/patched_refs.json.gz) on every entry."""
    import mouse_build as sb, native_check as nc, selections
    on, extra = TOGGLED
    base = selections.SELECTIONS["a"][1]
    opts = dict({k: v for k, v in base.items() if k.split(".")[0] in on}, **extra, **{"motion-queue": "1"})
    N = sb.moved(on, opts)
    assert nc.check(60, True, N=N, sel=(on, opts)) == []
    A = sb.moved(*selections.SELECTIONS["a"])
    assert bytes(A.buf) != bytes(N.buf)                                  # (the switches change the image)


def test_a_toggle_the_build_does_not_have_is_seen():
    import mouse_build as sb, native_check as nc, selections
    on, extra = TOGGLED
    base = selections.SELECTIONS["a"][1]
    opts = dict({k: v for k, v in base.items() if k.split(".")[0] in on}, **extra, **{"motion-queue": "1"})
    N = sb.moved(on, dict(opts, **{"click-core.left": "safe"}))          # (built safe, checked as fast)
    assert nc.check(60, True, N=N, sel=(on, opts)) != []


def test_toggle_flags():
    import ko1
    for argv in (["dongle", "--no-sds"], ["mouse", "--click-left", "slow"], ["mouse", "--click-left", "stock", "--click-right", "stock"]):
        with pytest.raises(SystemExit), contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            ko1.cmd_install(argv + ["--dry-run", "--yes", "--skip-tests"])
