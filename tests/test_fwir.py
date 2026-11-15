#!/usr/bin/env python3
"""FWIR tests: lift the stock mouse image once and check the IR against facts established independently (code read by hand, notes in
out/analysis/mouse_flow.md): `python tests/test_fwir.py` or pytest, from the repo root."""
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [os.path.join(ROOT, "work")]
import fwir  # noqa: E402

STOCK = os.path.join(ROOT, "official-firmware", "54H_mouse_Cpurad_App_v01.09.02.05.hex")
SYMS = os.path.join(ROOT, "work", "fwir_symbols_mouse.txt")
_cache = {}


def lifted():
    if "lf" not in _cache:
        lf = fwir.Lifter(fwir.Image(STOCK, fwir.MOUSE_BLOCK), fwir.Symbols(SYMS)).build()
        tmp = tempfile.NamedTemporaryFile(suffix=".fwir", delete=False)
        tmp.close()
        fwir.write_ir(lf, tmp.name)
        _cache["lf"], _cache["ir"] = lf, fwir.IR(tmp.name)
        _cache["path"] = tmp.name
    return _cache["lf"], _cache["ir"]


def has_cycle(fn):
    succ = {b[0]: b[3] for b in fn["b"]}
    state = {}

    def dfs(a):
        state[a] = 1
        for t in succ.get(a, ()):
            if state.get(t) == 1 or (t in succ and t not in state and dfs(t)):
                return True
        state[a] = 2
        return False
    return any(a not in state and dfs(a) for a in succ)


def ops(ir, name):
    return [o for b in ir.f[ir.byname[name]]["b"] for o in b[4]]


def test_coverage_and_roundtrip():
    lf, ir = lifted()
    assert len(ir.f) > 1000
    assert sum(len(r["b"]) for r in ir.f.values()) > 8000
    head = json.loads(open(_cache["path"]).readline())
    assert head["fwir"] == 1 and head["ram_block"] == list(fwir.MOUSE_BLOCK)


def test_ram_block_function_is_lifted_at_its_run_address():
    lf, ir = lifted()
    send = ir.byname["send"]                 # the symbol was given at the flash veneer 0x0E084EA0; the function is the RAM-block code
    assert 0x23000C58 <= send < 0x23000C58 + 0x2BCC


def test_read_tick_chain():
    lf, ir = lifted()
    assert any(o.startswith("tail paw_tick_op") for o in ops(ir, "rdtimer_tick"))     # resolved through the `vtable` fact, not by a literal
    assert any(o.startswith("call spi_burst(0x16,0x6)") for o in ops(ir, "paw_tick_op"))
    assert "isr:rdtimer_isr" in ir.f[ir.byname["paw_tick_op"]]["c"]


def test_spi_is_started_not_awaited():
    """spi_burst programs EasyDMA and starts the transfer with basepri raised, and does not wait (no loop after the start)."""
    lf, ir = lifted()
    o = ops(ir, "spi_burst")
    assert "x msr basepri_max" in " ".join(o) and "x msr basepri" in " ".join(o)
    assert any(x.startswith("w [@23003b4c]+0x73c") or x.startswith("w [@23003b4c]+0x740") for x in o)
    assert not has_cycle(ir.f[ir.byname["spi_burst"]]), "a cycle in the blocks would mean a wait loop"


def test_decode_op_runs_in_the_vector_table_interrupt():
    lf, ir = lifted()
    dec = ir.byname["paw_decode_op"]
    assert ir.f[dec]["c"] == ["isr:irq421"]
    assert ("call", ir.byname["irq421"]) in ir.callers[dec]
    assert any(o.startswith("tail k_sem_give(sem_poll_done") for o in ops(ir, "paw_decode_op"))


def test_poll_thread_to_send():
    lf, ir = lifted()
    assert any(o.startswith("call k_sem_take(sem_poll_done") for o in ops(ir, "paw_poll_done"))
    assert any(o.startswith("call motion_cb(motion_sample") for o in ops(ir, "paw_poll_done"))     # pointer registered by the driver: user `link`
    assert ("call", ir.byname["send"]) in ir.callees[ir.byname["motion_cb"]]
    assert "thread:paw_poll_done" in ir.f[ir.byname["send"]]["c"]


def test_auto_links_from_stack_structs():
    lf, ir = lifted()
    assert "[0x2300a864]" in lf.sym.auto and lf.sym.auto["[0x2300a864]"] == (ir.byname["spi_abort"],)
    assert any(o.startswith("call spi_abort(") for o in ops(ir, "paw_tick_op"))


def test_vector_roots_skip_the_default_handler():
    lf, ir = lifted()
    names = {n for _k, _a, n, _x in ir.head["roots"]}
    assert {"irq421", "reset", "hardfault"} <= names
    assert lf.vector_default not in {a for _k, a, _n, _x in lf.sym.roots}


def test_mmio_naming_and_queries(capsys=None):
    lf, ir = lifted()
    assert any(o.startswith("w RDTIMER+0x140") for o in ops(ir, "rdtimer_isr"))
    r = subprocess.run([sys.executable, os.path.join(ROOT, "work", "fwir.py"), "touch", "sem_poll_done", "--ir", _cache["path"]],
                       capture_output=True, text=True)
    assert "paw_poll_done" in r.stdout and "paw_decode_op" in r.stdout
    r = subprocess.run([sys.executable, os.path.join(ROOT, "work", "fwir.py"), "path", "paw_poll_done", "send", "--ir", _cache["path"]],
                       capture_output=True, text=True)
    assert r.stdout.strip() == "paw_poll_done -> motion_cb -> send"


def test_asm_annotates_instructions():
    lf, ir = lifted()
    r = subprocess.run([sys.executable, os.path.join(ROOT, "work", "fwir.py"), "asm", "irq421", "--image", STOCK, "--symbols", SYMS],
                       capture_output=True, text=True)
    assert "; r [@23003b4c]+0x108" in r.stdout
    assert "call paw_decode_op" in r.stdout


def model():
    import fwir_analyze
    if "m" not in _cache:
        lifted()
        _cache["m"] = fwir_analyze.Model(_cache["ir"])
    return _cache["m"]


def test_irq_priorities_decoded_from_irq_connect():
    """irq_connect (0x0E073814) adds 0xB to the priority unless flags bit0 (zero latency) and keeps the low 3 bits."""
    m = model()
    hw = lambda irq: sorted({s["hw"] for s in m.irqs[irq]})
    assert hw(418) == [7] and hw(421) == [7]             # priority -4 and 4 with flags 0: the lowest level
    assert hw(44) == [1] and 0 in hw(40)                  # zero-latency flags: the priority as given
    assert m.irqs[418][0]["prio"] == -4 and m.irqs[418][0]["flags"] == 0


def test_blob_alias_roots_are_lifted_at_run_addresses():
    m = model()
    assert m.root_info["slot_end"]["addr"] >= 0x23000000 and m.root_info["radio_ack"]["addr"] >= 0x23000000
    assert m.cost(m.root_info["radio_ack"]["addr"]).n > 0


def test_groups_and_interference():
    m = model()
    gs = m.groups()
    assert {"slot_end", "slot_timer_isr"} <= set(gs["irq40"]["parts"])
    inter = {g["key"] for g in m.interference("irq418")}
    assert {"irq40", "irq44"} <= inter and "irq421" not in inter     # equal hardware priority cannot preempt
    assert "irq418" not in {g["key"] for g in m.interference("irq40")}


def test_can_preempt_rules():
    m = model()
    assert m.can_preempt("isr:slot_timer_isr", "isr:rdtimer_isr") and not m.can_preempt("isr:rdtimer_isr", "isr:irq421")
    assert not m.can_preempt("isr:irq421", "isr:rdtimer_isr")            # equal hardware priority 7
    assert m.can_preempt("isr:irq421", "thread:paw_poll_done") and not m.can_preempt("thread:paw_poll_done", "isr:irq421")
    assert m.can_preempt("thread:button_main", "thread:paw_poll_done") and not m.can_preempt("thread:paw_poll_done", "thread:button_main")


def test_services_are_costed_apart_from_application_code():
    m = model()
    c = m.cost(m.root_info["rdtimer_isr"]["addr"])
    assert c.svc_n > c.n and c.n < 3000 and sum(c.svc.values()) > 0
    assert m.ir.byname["k_sem_give"] in m.services or m.ir.byname["k_pend"] in m.services


def test_findings_name_the_known_sore_points():
    m = model()
    F = m.findings()
    loops = [f for f in F if f["kind"] == "loop" and "spi_abort" in f["title"]]
    assert loops and any("call f0e0822a2(0x1" in e for e in loops[0]["evidence"])          # the bounded busy-wait with its 1 us delay call
    assert not [f for f in F if f["kind"] == "blocking"]          # every path to k_pend from the mouse's interrupts passes K_NO_WAIT (noblock facts)
    import fwir_analyze
    m2 = fwir_analyze.Model(_cache["ir"])
    m2.noblock = {}                                                # without the facts the same path is reported, hop by hop with its arguments
    blk = [f for f in m2.findings() if f["kind"] == "blocking" and "rdtimer_isr" in f["title"]]
    assert blk and any("k_msgq_put" in e for e in blk[0]["evidence"]) and any("0x0,0x0" in e for e in blk[0]["evidence"])
    assert any(f["kind"] == "irq" and "irq418" in f["title"] for f in F)


def test_shared_pass_hides_equal_priority_only_variables():
    m = model()
    shared = [f for f in m.findings() if f["kind"] == "shared"]
    assert shared
    for f in shared:                                     # every reported variable has a writer and another context that can preempt it or be preempted
        ctx = {c for e in f["evidence"][:2] for c in e.split(": ", 1)[1].split() if ":" in c}
        assert len(ctx) >= 2


def test_brief_json_roundtrip():
    import fwir_analyze
    m = model()
    d = fwir_analyze.brief_data(m)
    json.dumps(d, default=str)
    assert {r["key"] for r in d["roots"]} >= {"irq418", "irq421", "paw_poll_done"}
    assert "irq" in d["findings"] and d["blind_spots"]["unresolved_indirect"] > 0
    assert len(fwir_analyze.brief(m).splitlines()) < 140         # fits a context window: the point of the brief


DONGLE = os.path.join(ROOT, "official-firmware", "54H_dongle_Cpurad_App_v01.09.02.05.hex")
DSYMS = os.path.join(ROOT, "work", "fwir_symbols_dongle_rad.txt")
DBLOCK = (0x0E0C44BC, 0x230007A0, 0x3B48)


def dongle():
    import fwir_analyze
    if "d" not in _cache:
        lf = fwir.Lifter(fwir.Image(DONGLE, DBLOCK), fwir.Symbols(DSYMS)).build()
        tmp = tempfile.NamedTemporaryFile(suffix=".fwir", delete=False)
        tmp.close()
        fwir.write_ir(lf, tmp.name)
        _cache["d"], _cache["dpath"] = fwir_analyze.Model(fwir.IR(tmp.name)), tmp.name
    return _cache["d"]


def test_dongle_priorities_and_callback_link():
    m = dongle()
    hw = lambda irq: sorted({s["hw"] for s in m.irqs[irq]})
    assert hw(37) == [6] and hw(134) == [4] and hw(44) == [1] and 0 in hw(40)       # EGU receive below USB below radio below the slot timer
    assert any(o.startswith("tail rx_dispatcher") for o in ops(m.ir, "rx_put_isr"))   # [rf_cb_table+0x30] linked
    assert {"irq134", "irq40", "irq44"} <= {g["key"] for g in m.interference("irq37")}
    assert "thread:hid_msg_consumer" in m.ir.f[m.ir.byname["push_msg"]]["c"] or any(
        c.startswith("isr:") for c in m.ir.f[m.ir.byname["push_msg"]]["c"])


def test_stack_arguments_and_noblock_reasoning():
    """The USB interrupt reaches a k_event_wait_all whose timeout is a stack argument: 0 at one call site, 3125 ticks at the other; the second is guarded
    by an argument the interrupt passes as 0 (reviewed): the finding must be triaged benign, and visible with its hops when the review is ignored."""
    m = dongle()
    o = [x for x in ops(m.ir, "f0e0c1124") if x.startswith("call k_event_wait_all")]
    assert any(x.endswith(",0x0,0x0)") for x in o) and any("0xc35,0x0)" in x for x in o)
    F = [f for f in m.findings() if f["kind"] == "blocking"]
    assert F and F[0]["triage"]["verdict"] == "benign" and F[0]["score"] < 5
    assert any("0xc35" in e for e in F[0]["evidence"])


def test_twins_across_images():
    import io
    import contextlib
    lf_m, ir_m = lifted()
    dongle()
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        fwir.cmd_twins(_cache["path"], STOCK, _cache["dpath"], DONGLE)
    out = buf.getvalue()
    for want in ("usbd ", "usbhs_isr ", "k_pend ", "k_sem_take ", "irq_connect "):           # confirmed independently by the notes
        assert any(line.startswith("fn ") and f" {want}" in line for line in out.splitlines()), want


def test_tail_stub_into_shared_body_is_a_tail_call():
    m = dongle()
    f = m.ir.f[m.ir.byname["k_event_wait_all"]]
    assert f["sz"] <= 8 and len(f["b"]) == 1 and f["b"][0][2] == "tail"


PATCHED_MOUSE = os.path.join(ROOT, "patched_ABLODLOCKDBTRACKCLICKRX.hex")


def test_patched_image_diff_and_hook_jump_back():
    """A hook that jumps back into the middle of an original function must not make that function's cost vanish (it did, before pending targets
    became function starts): the read-timer ISR cost barely changes, the direct path moves the motion callback into the SPI-end interrupt."""
    if not os.path.exists(PATCHED_MOUSE):
        return
    import fwir_analyze
    lf = fwir.Lifter(fwir.Image(PATCHED_MOUSE, fwir.MOUSE_BLOCK), fwir.Symbols(SYMS)).build()
    tmp = tempfile.NamedTemporaryFile(suffix=".fwir", delete=False)
    tmp.close()
    fwir.write_ir(lf, tmp.name)
    mp = fwir_analyze.Model(fwir.IR(tmp.name))
    os.unlink(tmp.name)
    d = fwir_analyze.diff(model(), mp)
    roots = {r["key"]: r for r in d["roots"]}
    a, b = roots["irq418"]["app"]
    assert abs(a - b) < 0.2 * a
    assert roots["irq421"]["app"][1] > roots["irq421"]["app"][0] + 300
    assert any(x["name"].startswith("f0e0840") or x["name"].startswith("f0e0841") for x in d["added"])


def test_irq_level_variant_is_read_back_from_the_built_image():
    """R2: the analyzer decodes the patched priorities (including IRQ 421's, which goes through the 6-byte stub) and the interference list shrinks accordingly."""
    if not os.path.exists(PATCHED_MOUSE):
        return
    import fwir_analyze
    d = tempfile.mkdtemp()
    spec, out = os.path.join(d, "q.json"), os.path.join(d, "q.hex")
    tool = os.path.join(ROOT, "out", "irq_level_patch.py")
    assert subprocess.run([sys.executable, tool, "spec", PATCHED_MOUSE, "--level", "3", "-o", spec], capture_output=True).returncode == 0
    assert subprocess.run([sys.executable, os.path.join(ROOT, "out", "apply_patch.py"), PATCHED_MOUSE, spec, out], capture_output=True).returncode == 0
    lf = fwir.Lifter(fwir.Image(out, fwir.MOUSE_BLOCK), fwir.Symbols(SYMS)).build()
    tmp = os.path.join(d, "q.fwir")
    fwir.write_ir(lf, tmp)
    mq = fwir_analyze.Model(fwir.IR(tmp))
    assert {s["hw"] for s in mq.irqs[418]} == {3} and {s["hw"] for s in mq.irqs[421]} == {3} and {s["hw"] for s in mq.irqs[308]} == {3}      # the button interrupt moves with them
    names = {g["key"] for g in mq.interference("irq418")}
    assert "irq40" in names and "irq44" in names and "irq434" not in names and "irq37" not in names
    base = fwir.Lifter(fwir.Image(PATCHED_MOUSE, fwir.MOUSE_BLOCK), fwir.Symbols(SYMS)).build()
    tmp2 = os.path.join(d, "b.fwir")
    fwir.write_ir(base, tmp2)
    mb = fwir_analyze.Model(fwir.IR(tmp2))
    assert {"irq434", "irq37"} <= {g["key"] for g in mb.interference("irq418")}


def test_software_isr_table_roots_are_lifted():
    """The software ISR table (swisr line) makes the handlers of IRQ 96/109/386/420/454 analysed roots with real code and hardware level 4."""
    m = model()
    for irq in (96, 109, 386, 420, 454):
        i = m.root_info[f"irq{irq}_isr"]
        assert i["kind"] == "isr" and i["hw"] == 4 and i["irq"] == irq
    assert m.cost(m.root_info["irq454_isr"]["addr"]).n > 0 and m.cost(m.root_info["irq386_isr"]["addr"]).n > 100


def test_build_is_deterministic():
    lf, ir = lifted()
    lf2 = fwir.Lifter(fwir.Image(STOCK, fwir.MOUSE_BLOCK), fwir.Symbols(SYMS)).build()
    t2 = tempfile.NamedTemporaryFile(suffix=".fwir", delete=False)
    t2.close()
    fwir.write_ir(lf2, t2.name)
    assert open(t2.name).read() == open(_cache["path"]).read()
    os.unlink(t2.name)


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
    for k in ("path", "dpath"):
        if k in _cache:
            os.unlink(_cache[k])
    sys.exit(1 if fails else 0)
