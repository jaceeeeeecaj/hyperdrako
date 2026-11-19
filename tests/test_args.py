"""ko1_args: the per-feature flags translate into exactly the comma lists the rest of ko1 understands."""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "out")]
import ko1_args as ka  # noqa: E402


def t(s):
    return ka.translate(s.split())


def test_enables_options_space_and_equals():
    out = t("mouse --fix-a --lod --click-core --click-core.left fast --click-irq.fast-us=800 --irq-level 4 --clock=128 --yes")
    assert out[:5] == ["mouse", "--irq-level", "4", "--clock=128", "--yes"]
    assert "--mouse-features=fix-a,lod,click-core,click-irq" in out
    assert "--mouse-options=click-core.left=fast,click-irq.fast-us=800" in out


def test_module_named_option_takes_a_value_both_ways():
    for s in ("--fps-fixed 13.3k-b", "--fps-fixed=13.3k-b"):
        out = t(s)
        assert "--mouse-features=fps-fixed" in out and "--mouse-options=fps-fixed=13.3k-b" in out
    assert t("--fps-fixed --lod") == ["--mouse-features=fps-fixed,lod"]          # no value: just enabled (the module's default preset)


def test_no_flags_relative_and_with_an_exact_set():
    assert t("--no-eager-wake --no-sds") == ["--mouse-features=-eager-wake,-sds"]
    assert t("--lod --sds --no-sds") == ["--mouse-features=lod"]


def test_dongle_prefix_and_unknown_flags_pass_through():
    out = t("all --dongle.chanset --dongle.no-servo --abs --whatever 3")
    assert "--dongle-features=chanset" in out and "--mouse-features=abs" in out and "--whatever" in out and "3" in out


def test_errors():
    for s in ("--click-core.left", "--lod=yes", "--lod --mouse-features=lod", "--dongle.abs --dongle-features=abs", "--click-core.left fast --mouse-options=x=1"):
        with pytest.raises(ka.ArgError):
            t(s)
    assert t("--mouse-features=lod,sds --mouse-options fps-fixed=8k") == ["--mouse-features=lod,sds", "--mouse-options", "fps-fixed=8k"]   # legacy untouched


def test_clicklog_compare_pairs_by_time_not_position():
    import ko1_clicklog as kcl
    off = 5_000_000                                                        # the PC clock runs 5 s ahead of the mouse's
    st, holds = [], []
    for k in range(20):
        t = 100_000 * k
        if k % 4 == 1:
            st.append((t, t + 300, False))                                 # a top-contact flicker: no PC click, must not shift the pairing
        else:
            st.append((t, t + 60_000, True))
            holds.append((t + off + 500, 59_000))
    st.append((2_100_000, 2_160_000, True))                                # a real click the PC never saw
    pairs, o = kcl.align(st, holds)
    assert len(pairs) == len(holds) and abs(o - off - 500) <= 1000
    assert all(st[j][0] + off + 500 == holds[h][0] for j, h in pairs)
    rep = "\n".join(kcl.click_report("left", st, holds))
    assert "+5 top-contact flickers" in rep and "1 physical click(s) missing" in rep and "0 PC click(s)" in rep


def test_impl_sets_every_selected_module_with_a_c_version():
    import ko1_args
    out = ko1_args.translate(["mouse", "--xtal", "--path", "--click-core", "--click-core.impl", "asm", "--lod", "--impl", "c", "--yes"])
    opts = next(x for x in out if x.startswith("--mouse-options=")).split("=", 1)[1].split(",")
    assert "xtal.impl=c" in opts and "path.impl=c" in opts and "click-core.impl=asm" in opts and not any(o.startswith("lod.") for o in opts)
    with pytest.raises(ko1_args.ArgError):
        ko1_args.translate(["mouse", "--click-core", "--impl", "rust"])
