#!/usr/bin/env python3
"""input_quiet.py -- the KO-ONE's pointer events kept from the desktop while a measurement runs (2026-12-05).

Synthetic motion (the debug channel's 'Y', e2e_age.synth) streams up to 8000 reports a second through the kernel's input layer to X /
libinput: the cursor moves, and the stream holds up every other pointer (another mouse, a middle click). A zero coordinate matrix only
hides the motion; the events are still processed. Here the KO-ONE's pointer devices (the receiver's and the mouse's own: evdev nodes with
REL_X) are grabbed exclusively (EVIOCGRAB): the kernel hands their events to this process only, a thread reads and drops them. The
measuring tools read hidraw, a separate path: they see everything as before. The grab ends when released or when the process exits.

    with quiet():  ...            # or start() / stop(); e2e_age.synth does it for every tool that drives synthetic motion
    sudo python3 work/input_quiet.py           # hold it until Ctrl-C (or kill), re-grabbing after a reset or replug
    sudo python3 work/input_quiet.py SECONDS   # hold it for a while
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


def _grab(path, verbose):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError as e:
        if verbose: print(f"input_quiet: {path} not opened ({e})", flush=True)
        return None
    try:
        fcntl.ioctl(fd, EVIOCGRAB, 1)
    except OSError as e:                                   # (another program holds the grab, e.g. a measurement while this runs by hand)
        os.close(fd)
        if verbose: print(f"input_quiet: {path} not grabbed ({e})", flush=True)
        return None
    return fd


def start(verbose=False, rescan=0.5):
    """grab the KO-ONE's pointer nodes and keep them grabbed: every `rescan` s the nodes are looked up again, so a node that comes back
    (the mouse resets on a link-mode change or a flash, the receiver on a replug) is grabbed again, and a gone one is dropped"""
    if _state["stop"]:
        return [p for p in _state["fds"]]
    fds = {}                                               # (path -> fd)
    stop_ev = threading.Event()

    def scan():
        now = dict(pointer_nodes())
        for path in [p for p in fds if p not in now]:
            os.close(fds.pop(path))
            if verbose: print(f"input_quiet: {path} gone", flush=True)
        for path, n in now.items():
            if path not in fds:
                fd = _grab(path, verbose)
                if fd is not None:
                    fds[path] = fd
                    if verbose: print(f"input_quiet: grabbed {path} ({n})", flush=True)

    def run():
        t_scan = 0.0
        while not stop_ev.is_set():
            if time.monotonic() >= t_scan:
                scan(); t_scan = time.monotonic() + rescan
            ready, _, _ = select.select(list(fds.values()), [], [], 0.2) if fds else ([], [], [])
            if not fds: time.sleep(0.2)
            for fd in ready:
                try:
                    while os.read(fd, 24 * 256):
                        pass
                except BlockingIOError:
                    pass
                except OSError:                            # (ENODEV: the device went: the next scan drops it)
                    t_scan = 0.0
        for fd in fds.values():
            try:
                fcntl.ioctl(fd, EVIOCGRAB, 0)
            except OSError:
                pass
            os.close(fd)
        fds.clear()
    scan()
    _state.update(fds=fds, stop=stop_ev, thread=threading.Thread(target=run, daemon=True, name="input-quiet"))
    _state["thread"].start()
    return list(fds)


def stop():
    if _state["stop"]:
        _state["stop"].set()
        _state["thread"].join(2)
    _state.update(fds=[], thread=None, stop=None)


class quiet:
    def __enter__(self): start(); return self
    def __exit__(self, *a): stop()


if __name__ == "__main__":
    import signal
    secs = float(sys.argv[1]) if len(sys.argv) > 1 else None
    signal.signal(signal.SIGINT, signal.default_int_handler)    # (a background job inherits SIGINT ignored: Ctrl-C and kill -INT work anyway)
    signal.signal(signal.SIGTERM, lambda *a: (_ for _ in ()).throw(KeyboardInterrupt()))   # (kill: released the same way)
    start(verbose=True)
    print(f"input_quiet: holding the KO-ONE's pointer {'for %g s' % secs if secs else 'until Ctrl-C'} (re-grabbed after a reset or a replug)", flush=True)
    try:
        time.sleep(secs) if secs else threading.Event().wait()
    except KeyboardInterrupt:
        pass
    stop(); print("input_quiet: released")
