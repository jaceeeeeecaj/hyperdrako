"""selections.py -- the mouse selection the source build makes (src/mouse_build.py); `ko1 install mouse`.
  a  the base (queue2's selection + motion-queue): checked by work/native_check.py, work/own_check.py against the patch composer's build of it
     (frozen: src/patched_ref.py). Selection b (eager-wake, click-irq, crashlog) was removed with the patch pipeline (plan/41)."""
SELECTIONS = {
    "a": (["fix-a", "fix-b", "lod", "sds", "ce-static", "debounce-fixed", "fps-fixed", "xtal", "path", "click-core", "anti-slam", "motion-queue"],
          {"anti-slam.window": "40", "debounce-fixed.plock": "0", "debounce-fixed.post": "2", "debounce-fixed.relock": "10", "fps-fixed": "13.3k-b"}),
}
DEFAULT = "a"
