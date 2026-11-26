"""Dock display engine (out/display_patch.py, AGENT_TASK_dongle_display.md stage A): a baked face on the dock screen, Cpuapp only."""
import os
import struct
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "out"), os.path.join(ROOT, "work")]
import display_patch as dp  # noqa: E402

pytest.importorskip("unicorn")
pytest.importorskip("keystone")

STOCK = os.path.join(ROOT, "official-firmware", "54H_dongle_Cpuapp_App_v01.09.02.05.hex")


def patched(img):
    edits, blob, _ = dp.make_edits(img)
    out = bytearray(img) + b"\xff" * (dp.TAIL - dp.STOCK_END) + blob
    for at, _o, n, _r in edits:
        out[at - dp.BASE:at - dp.BASE + 4] = n
    return bytes(out)


@pytest.fixture(scope="module")
def stock():
    return dp.load(STOCK)


def test_blob_matches_its_metadata_and_fits_the_page_tail():
    blob, syms = dp.load_blob()
    assert dp.TAIL + len(blob) <= dp.TAIL_END
    assert all(dp.TAIL < v < dp.TAIL + len(blob) for v in syms.values())


def test_behaviour_on_stock(stock):
    assert dp.behaviour(patched(stock), out=lambda _s: None) == []


def test_build_and_check_end_to_end(tmp_path):
    out = str(tmp_path / "face.hex")
    assert dp.build(STOCK, out) == 0
    assert dp.check(STOCK, out, out=lambda _s: None) == 0


def test_tampered_image_fails(tmp_path):
    import ko1_flash
    out = str(tmp_path / "face.hex")
    assert dp.build(STOCK, out) == 0
    base, img = ko1_flash.load_hex(out)
    img = bytearray(img)
    img[dp.TAIL + 0x40 - base] ^= 1
    bad = str(tmp_path / "bad.hex")
    ko1_flash.write_hex(bad, base, bytes(img))
    assert dp.check(STOCK, bad, out=lambda _s: None) == 1


def test_a_broken_engine_is_caught(stock):
    """An engine that writes outside its RAM (here: the hook makes engine_idle store into the stock redraw flags) must fail the behaviour check."""
    img = bytearray(patched(stock))
    from keystone import Ks, KS_ARCH_ARM, KS_MODE_THUMB
    idle = dp.load_blob()[1]["engine_idle"]
    stub_at = (dp.TAIL + len(dp.load_blob()[0]) + 3) & ~3                 # free end of the page tail
    stub = bytes(Ks(KS_ARCH_ARM, KS_MODE_THUMB).asm(f"movw r3, #0x1BB0; movt r3, #0x2F00; strb r3, [r3]; b.w #{idle:#x}", stub_at)[0])
    img += b"\xff" * (stub_at - dp.BASE - len(img))
    img += stub
    img[dp.SITE_SLEEP - dp.BASE:dp.SITE_SLEEP - dp.BASE + 4] = dp._bl(dp.SITE_SLEEP, stub_at)
    assert dp.behaviour(bytes(img), out=lambda _s: None) != []


def test_face_shows_the_battery(stock):
    img = patched(stock)
    full = dp.render_once(img, battery=100)[0].fb()
    low = dp.render_once(img, battery=5)[0].fb()
    bar = lambda fb: sum(dp.fb_rows(fb)[56][10:88])
    assert bar(full) == 78 and bar(low) == 3
    assert full != low
    assert sum(dp.fb_rows(full)[y][x] for y in range(64) for x in range(8)) == 0          # the dock's window hides the left columns


def test_probe_variant_builds_and_passes_its_check(tmp_path):
    """The hardware probe (probe.c): arena + mailbox watch in the page tail, and the inert 32 KiB tail behind the page (gate A1)."""
    out = str(tmp_path / "dprobe.hex")
    assert dp.build(STOCK, out, "probe") == 0
    assert dp.check(STOCK, out, out=lambda _s: None, variant="probe") == 0
    import ko1_flash
    base, img = ko1_flash.load_hex(out)
    assert base + len(img) == dp.PROBE_FILL + dp.PROBE_FILL_LEN and len(img) <= 2 * ko1_flash.RX_APP.size   # within ko1 fw's size guard


def test_bl_encoder_matches_keystone():
    ks = pytest.importorskip("keystone")
    import random
    asm = ks.Ks(ks.KS_ARCH_ARM, ks.KS_MODE_THUMB)
    rnd = random.Random(1)
    cases = [(dp.SITE_SLEEP, dp.K_SLEEP), (dp.SITE_SLEEP, dp.TAIL + 8)] + [(rnd.randrange(0x0E000000, 0x0E100000) & ~1, rnd.randrange(0x0E000000, 0x0E100000) & ~1)
                                                                          for _ in range(500)]
    assert all(dp._bl(at, t) == bytes(asm.asm(f"bl #{t:#x}", at)[0]) for at, t in cases)


@pytest.mark.parametrize("variant", ["face", "probe", "display"])
def test_engine_code_walk(variant):
    """The call check walks the code from the entries: every byte below the constants is accounted for, a planted call is seen, and data in the blob
    (the display engine's tables) is not read as instructions."""
    import keystone as ks
    v = dp.VARIANTS[variant]; at = v["at"]; b = bytearray(open(os.path.join(dp.SRC_DIR, v["bin"]), "rb").read())
    ent = dp.entries(b, at, v.get("boot", False)).values()
    ins, gaps = dp.code_walk(b, at, ent)
    assert ins and not gaps
    ext = lambda ins: {i.operands[0].imm for i in ins.values() if i.mnemonic.split(".")[0] in ("bl", "b") and i.operands and i.operands[0].type == 2 and not at <= i.operands[0].imm < at + len(b)}
    x = min(a for a, i in ins.items() if i.mnemonic == "bl" and i.operands[0].imm in ext(ins))
    b[x - at:x - at + 4] = bytes(ks.Ks(ks.KS_ARCH_ARM, ks.KS_MODE_THUMB).asm(f"bl #{0x0E040000:#x}", x)[0])
    assert 0x0E040000 in ext(dp.code_walk(b, at, ent)[0])
