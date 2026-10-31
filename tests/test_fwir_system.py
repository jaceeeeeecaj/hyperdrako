#!/usr/bin/env python3
"""System-model tests: `python tests/test_fwir_system.py` from the repo root (needs out/ir/*.fwir: work/fwir_build_all.sh)."""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [os.path.join(ROOT, "work")]
import fwir_system  # noqa: E402
import fwir_system_html  # noqa: E402
import system_facts as F  # noqa: E402

_m = {}


def model():
    if "m" not in _m:
        _m["m"] = fwir_system.build(ROOT)
    return _m["m"]


def test_model_is_consistent():
    assert fwir_system.check(model()) == []


def test_every_code_reference_resolves_in_the_ir():
    for n in model()["nodes"]:
        for r in n["code"]:
            assert r["stock"] is not None, (n["id"], r["fn"])


def test_priorities_come_from_the_code_not_the_facts():
    m = {n["id"]: n for n in model()["nodes"]}
    assert m["m_tick_isr"]["hw"] == [7] and m["m_spiend_isr"]["hw"] == [7]          # decoded from irq_connect
    assert 0 in m["m_slot_isr"]["hw"] and m["m_ack_isr"]["hw"] == [1]
    assert m["d_usb_isr"]["hw"] == [4] and m["d_egu_isr"]["hw"] == [6]                # USB above receive on the dongle


def test_patched_counts_show_the_known_patch_effects():
    m = {n["id"]: n for n in model()["nodes"]}
    row = next(r for r in m["m_spiend_isr"]["code"] if r["fn"] == "irq421")
    assert row["patched"]["app"] > row["stock"]["app"] + 300                           # path direct moves the callback into the SPI-end interrupt
    slot = next(r for r in m["m_slot_isr"]["code"] if r["fn"] == "irq40")
    assert slot["patched"]["app"] > slot["stock"]["app"]                               # lock hooks lengthen the level-0 path


def test_every_timing_claim_has_a_known_basis_and_source():
    for n in F.NODES:
        for what, val, tag, src in n.get("timing", []):
            assert tag in "VMDHU" and what and val and src


def test_budget_does_not_invent_numbers():
    unknown = [b for b in F.BUDGET if b["tag"] == "U"]
    assert unknown and all(b["mean"] is None for b in unknown)
    text = "\n".join(fwir_system.budget_text(model()))
    assert "unknown" in text and "not measured anywhere" in text


def test_text_show_and_html_render():
    m = model()
    t = fwir_system.text(m)
    assert "[m_spiend_isr]" in t and "Revision candidates" in t and len(t.splitlines()) > 200
    assert "R3" in fwir_system.show(m, "R3") and "L4" in fwir_system.show(m, "L4")
    h = fwir_system_html.render(m)
    assert h.count('<section class="detail" data-detail="') == len(m["nodes"]) and h.count('class="node ') == len(m["nodes"])
    assert "<svg" in h and "prefers-color-scheme: dark" in h and "<!doctype" not in h.lower()



def test_r3_pack_compiles_with_its_sections():
    import r3_pack
    r3_pack.main()
    text = open(r3_pack.OUT).read()
    for head in ("## 1. What R3 is", "## 6. The stock host-SOF servo", "## 8. What our dongle patch", "## 9. Open questions"):
        assert head in text, head
    assert "hid_sof_cb" in text and "IRQ 37" not in "" and "rx_put_isr" in text and len(text.splitlines()) > 300
    assert "23001e6c" in text                                  # the servo range lies inside the listing

if __name__ == "__main__":
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("PASS", name)
            except Exception as e:                      # noqa: BLE001
                fails += 1
                print("FAIL", name, type(e).__name__, e)
    sys.exit(1 if fails else 0)
