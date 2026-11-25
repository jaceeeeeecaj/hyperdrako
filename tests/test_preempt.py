"""The replaced motion path under preemption (out/preempt.py): no state stock cannot reach; two planted ordering bugs must be seen."""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "out"), ROOT]
import cbuild  # noqa: E402

try:
    cbuild.gcc()
    cbuild.zig()
except cbuild.CBuildError as e:
    pytest.skip(str(e), allow_module_level=True)
import preempt as pe  # noqa: E402

COPY = "    copy(q + 10 + 12u * q[2], d, n);\n    PUBLISH();\n    q_adv(q, 2, 3, 0, 1);"
LATE = "    u32 hh = q[2];\n    q_adv(q, 2, 3, 0, 1);\n    PUBLISH();\n    copy(q + 10 + 12u * hh, d, n);"
FLAGS = "    q[from] = n;\n    if (q[other] == n)\n        q[set] = 1;\n    q[clr] = 0;"
EARLY = "    q[clr] = 0;\n    q[from] = n;\n    if (q[other] == n)\n        q[set] = 1;"


@pytest.mark.parametrize("dev,n", [(d, i) for d in pe.PAIRS for i in range(len(pe.PAIRS[d]))])
def test_no_new_state(dev, n):
    S, P = pe.machines(dev)
    r, ex = pe.test_pair(dev, pe.PAIRS[dev][n], 8, P, S, verbose=False)
    assert not r["new"] and not r["ser"] and not any(r["faults"]) and r["points"][0] + r["masked"][0] > 0, ex[:1]


@pytest.mark.parametrize("old,new", [(COPY, LATE), (FLAGS, EARLY)])
def test_planted_ordering_bug_is_seen(old, new):
    S, P = pe.machines("mouse", (old, new))
    r, _ = pe.test_pair("mouse", pe.PAIRS["mouse"][2], 12, P, S, verbose=False)
    assert r["new"]
