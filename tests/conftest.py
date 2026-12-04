"""Test session defaults: the suite runs at low CPU priority (nice 15, inherited by its child processes), so a long run never starves the
machine it shares."""
import os


def pytest_configure(config):
    try:
        os.nice(15 - os.nice(0))
    except OSError:
        pass
