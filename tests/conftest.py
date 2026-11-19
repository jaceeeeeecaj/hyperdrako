"""Test session defaults: the suite runs at low CPU priority (nice 15, inherited by the mutation workers), so a long run never starves the
machine it shares; HYPERDRAKO_JOBS sets the number of mutation workers (default: modbuild.default_jobs, a quarter of the CPUs, at most 4)."""
import os


def pytest_configure(config):
    try:
        os.nice(15 - os.nice(0))
    except OSError:
        pass
