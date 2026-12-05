#!/usr/bin/env python3
"""input_quiet.py -- the KO-ONE's pointer events kept from the desktop while a measurement runs (2026-12-05).

Synthetic motion (the debug channel's 'Y', e2e_age.synth) streams up to 8000 reports a second through the kernel's input layer to X /
libinput: the cursor moves, and the stream holds up every other pointer (another mouse, a middle click). A zero coordinate matrix only
hides the motion; the events are still processed. Here the KO-ONE's pointer devices (the receiver's and the mouse's own: evdev nodes with
REL_X) are grabbed exclusively (EVIOCGRAB): the kernel hands their events to this process only, a thread reads and drops them. The
measuring tools read hidraw, a separate path: they see everything as before. The grab ends when released or when the process exits.

    with quiet():  ...            # or start() / stop(); e2e_age.synth does it for every tool that drives synthetic motion
    python3 work/input_quiet.py [SECONDS]     # grab for a while (default 10 s), e.g. around a manual test
"""
import fcntl, glob, os, select, sys, threading, time

EVIOCGRAB = 0x40044590                                     # _IOW('E', 0x90, int)
_state = {"fds": [], "thread": None, "stop": None}


def pointer_nodes(name="KO-ONE"):
    out = []
    for d in sorted(glob.glob("/sys/class/input/event*")):
        try:
            n = open(os.path.join(d, "device", "name")).read().strip()
            rel = int(open(os.path.join(d, "device", "capabilities", "rel")).read().split()[-1], 16)
        except (OSError, ValueError):
            continue
        if name in n and rel & 1:                          # (REL_X: a pointer, not the keyboard / consumer / system nodes)
            out.append(("/dev/input/" + os.path.basename(d), n))
    return out


def start(verbose=False):
    if _state["fds"]:
        return [p for p, _ in _state["fds"]]
    fds = []
    for path, n in pointer_nodes():
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            fcntl.ioctl(fd, EVIOCGRAB, 1)
            fds.append((path, fd))
            if verbose: print(f"input_quiet: grabbed {path} ({n})")
        except OSError as e:                               # (not root, or another program holds the grab: measured anyway, the desktop sees it)
            if verbose: print(f"input_quiet: {path} not grabbed ({e})")
    stop_ev = threading.Event()

    def drain():
        while not stop_ev.is_set():
            r, _, _ = select.select([fd for _, fd in fds], [], [], 0.2) if fds else ([], [], [])
            for fd in r:
                try:
                    while os.read(fd, 24 * 256):
                        pass
                except (BlockingIOError, OSError):
                    pass
    _state.update(fds=fds, stop=stop_ev, thread=threading.Thread(target=drain, daemon=True, name="input-quiet"))
    _state["thread"].start()
    return [p for p, _ in fds]


def stop():
    if _state["stop"]:
        _state["stop"].set()
    for _, fd in _state["fds"]:
        try:
            fcntl.ioctl(fd, EVIOCGRAB, 0)
        except OSError:
            pass
        os.close(fd)
    _state.update(fds=[], thread=None, stop=None)


class quiet:
    def __enter__(self): start(); return self
    def __exit__(self, *a): stop()


if __name__ == "__main__":
    secs = float(sys.argv[1]) if len(sys.argv) > 1 else 10
    print("grabbed:", start(verbose=True)); time.sleep(secs); stop(); print("released")
