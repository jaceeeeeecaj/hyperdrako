"""The read on the radio-domain timer (out/rlock_patch.py, module `rlock`; plan/16 section 2)."""
import os
import random
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "out"), os.path.join(ROOT, "work")]
STOCK = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")


@pytest.fixture(scope="module")
def built():
    import modbuild as mb
    stock = mb.sp.load_image(STOCK)
    img, _, addrs = mb.compose(stock, ("rlock",))
    return mb, stock, img, addrs


def test_every_check_passes(built):
    mb, stock, img, addrs = built
    fails = []
    assert mb.rl.check(img, addrs, fails.append, quick=True) > 500 and not fails, fails[:3]


def test_only_the_four_sites_and_the_caves_change(built):
    mb, stock, img, addrs = built
    rl = mb.rl
    sites = [(rl.ISR_TICK_SITE, 4), (rl.VECTOR, 4), (rl.STOP_FN, 4), (rl.GET_SITE, 6)]
    own = set()
    for a, n in sites:
        own |= set(range(a, a + n))
    for lo, n in addrs["_caves"].items():
        own |= set(range(lo, lo + n))
    retire = {int(e["address"], 16) + k for e in mb.pp.retire_edits() for k in range(len(e["new_bytes"]) // 2)}
    changed = {mb.IMAGE_BASE + k for k in range(len(stock)) if img[k] != stock[k]}
    assert changed <= own | retire, sorted(hex(x) for x in changed - own - retire)[:8]
    assert len(img) == len(stock)                                                # nothing behind the image: the code runs from start-up


def test_hot_path_slot_end_is_stock(built):
    mb, stock, img, addrs = built
    fails = []
    rows, base = mb.rl.check_ledger(img, fails.append, stock)
    assert not fails, fails
    for k in rows:
        if k.startswith("slot") or k.startswith("motion") or k.startswith("button"):
            assert rows[k]["total"] == base[k]["total"], k


@pytest.mark.parametrize("mut", ("nosent", "nofold", "nort", "wired", "nostop", "norate", "nohold", "noarm", "nolat", "nowrap", "late1", "noskip", "noclamp", "noundo", "nokeep"))
def test_mutations_are_caught(built, mut):
    mb, stock, _, _ = built
    mi, _, ma = mb.compose(stock, ("rlock",), {"rlock.diag": "on"}, ("rlock", mut))      # (the counter mutations need the diag build)
    f = []
    rng = random.Random(3)
    mb.rl.check_irq(mi, ma, f.append, rng, 200)
    mb.rl.check_handover(mi, ma, f.append, rng, 200)
    mb.rl.check_misc(mi, ma, f.append, rng)
    if not f:
        mb.rl.check_loop(mi, ma, f.append, rng, True)
    assert f, mut


def test_diag_build_checks_and_default_has_no_counter():
    import modbuild as mb
    stock = mb.sp.load_image(STOCK)
    img, _, addrs = mb.compose(stock, ("rlock",), {"rlock.diag": "on"})
    fails = []
    assert mb.rl.check(img, addrs, fails.append, quick=True, diag=True) > 500 and not fails, fails[:3]
    plain, _, paddrs = mb.compose(stock, ("rlock",))
    f = []
    mb.rl.check_irq(plain, paddrs, f.append, random.Random(3), 200, diag=True)    # the default build checked as if it counted: it must differ
    assert f


def test_fold_keeps_a_correction_applicable():
    import rlock_patch as rl
    for S in (125, 250, 500):
        for m in (0, 12, 28):
            for d in range(-2 * S, 3 * S):
                f = rl.fold(d, S, m)
                assert -m <= f < S - m and (f - d) % S == 0


def test_conflicts_and_host_status():
    import modbuild as mb
    import ko1_cfg
    import ko1_features as kf
    stock = mb.sp.load_image(STOCK)
    for other in ("plock", "probe"):
        with pytest.raises(ValueError):
            mb.compose(stock, ("rlock", other))
    with pytest.raises(kf.FeatureError):
        kf.resolve("mouse", "fix-a,fix-b,lod,sds,rlock,plock")
    blk = bytearray(32)
    for k, o, sz in ko1_cfg.Mouse.RLOCK_FIELDS:
        v = {"locked": 1, "period": 250, "slot": 125, "build_at": 40, "corrections": 190, "handovers": 1, "last_correction": 0xFFFF, "ticks_per_ms": 4,
             "late": 30, "max_entry": 97}.get(k, 0)
        blk[o:o + sz] = v.to_bytes(sz, "little")

    class L:
        def xfer(self, p, **kw):
            n = bytearray(p)
            n[3] = 16
            n[6:22] = blk[16 * (p[7] - 0xDE):16 * (p[7] - 0xDE) + 16]
            return bytes(n)
    m = ko1_cfg.Mouse(L(), 0, 1)
    st = m.rlock_status()
    assert st["locked"] and st["lead"] == 80 and st["last_correction"] == -1 and st["period"] == 250
    a = dict(st, corrections=0, late=10)
    text = "\n".join(ko1_cfg.rlockstat_text(a, 10, st))
    assert "LOCKED on TIMER021" in text and "corrections 19.0/s" in text and "read 80 us before the frame build" in text
    assert "after their frame build: 2.0/s" in text and "largest entry delay since power-up 97 us" in text


def test_status_fields_match_the_ram_layout():
    import ko1_cfg
    import rlock_patch as rl
    host = {o: sz for _, o, sz in ko1_cfg.Mouse.RLOCK_FIELDS}
    ram = {off - rl.BASE: sz for off, sz in rl.FIELDS.values() if off - rl.BASE < 32}             # (the scratch bytes behind the two pages are not reported)
    assert host == ram and max(o + sz for o, sz in ram.items()) <= 32           # every reported field in the two 16-byte pages, at the same place


@pytest.mark.parametrize("lead", (48, 64, 92))
def test_flash_time_lead(lead):
    import modbuild as mb
    stock = mb.sp.load_image(STOCK)
    img, _, addrs = mb.compose(stock, ("rlock",), {"rlock.lead": str(lead)})
    fails = []
    rng = random.Random(5)
    mb.rl.check_handover(img, addrs, fails.append, rng, 150, lead)
    mb.rl.check_misc(img, addrs, fails.append, rng, lead)
    mb.rl.check_loop(img, addrs, fails.append, rng, True, lead, diag=False)
    assert not fails, fails[:3]
    if lead != mb.rl.LEAD_DEFAULT:                                              # a build checked against the wrong default fails
        f = []
        mb.rl.check_misc(img, addrs, f.append, rng)
        assert f


@pytest.mark.parametrize("bad", ("24", "46", "94", "65", "x"))
def test_flash_time_lead_rejected(bad):
    import modbuild as mb
    with pytest.raises(ValueError):
        mb.compose(mb.sp.load_image(STOCK), ("rlock",), {"rlock.lead": bad})


@pytest.mark.parametrize("lead", (64, 80))
def test_late_reads_after_corrections_lose_no_read(lead):
    """The fixed defect: 25 % of reads 15..45 us late with 1 us stretches lost a read in 4 of 12 seeds at lead 80 before 2026-11-14."""
    import rlock_patch as rl
    stock = rl.sp.load_image(STOCK)
    assert rl.late_repro(stock, lead, range(6)) == 0
