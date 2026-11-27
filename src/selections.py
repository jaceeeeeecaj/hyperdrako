"""selections.py -- the mouse selections the source build makes (src/mouse_build.py), by name; `ko1 install --from-source --source-selection NAME`.
  a  the base (queue2's selection: work/queue_build.py YOURS + motion-queue): checked by work/native_check.py, work/own_check.py
  b  archived: the build B of 2026-11-20 (eager-wake, click-irq, crashlog; patched_ABLODSDSCESDBFFPSFXTLPATHEWCLKASLAMCIRQCRSH, G128, IRQ level 4),
     kept as a check that the modules build from source (work/buildb_check.py); not a current design: eager-wake works against the phase lock,
     crashlog was a debugging aid, click-irq predates the timing work"""
SELECTIONS = {
    "a": (["fix-a", "fix-b", "lod", "sds", "ce-static", "debounce-fixed", "fps-fixed", "xtal", "path", "click-core", "anti-slam", "motion-queue"],
          {"anti-slam.window": "40", "debounce-fixed.plock": "0", "debounce-fixed.post": "2", "debounce-fixed.relock": "10", "fps-fixed": "13.3k-b"}),
    "b": (["fix-a", "fix-b", "lod", "sds", "ce-static", "debounce-fixed", "fps-fixed", "xtal", "path", "eager-wake", "click-core", "anti-slam", "click-irq", "crashlog"],
          {"fps-fixed": "13.3k-b", "click-core.left": "fast", "click-core.right": "fast", "click-core.fastguard": "on", "click-core.relfbf": "3", "click-irq.fast-us": "500",
           "anti-slam.window": "40", "eager-wake.idle-ms": "10", "crashlog.hang": "3000", "debounce-fixed.plock": "0", "debounce-fixed.post": "2", "debounce-fixed.relock": "10"}),
}
DEFAULT = "a"
