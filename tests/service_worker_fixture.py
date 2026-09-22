"""Offline systemd smoke fixture, never used by the production unit."""
import signal
import sys
import time

sys.path.insert(0, "/opt/crypto-scanner/current")
from ops.runtime import RuntimeSession, record_cycle

stopping = False


def stop(*_args):
    global stopping
    stopping = True


signal.signal(signal.SIGTERM, stop)
with RuntimeSession("/run/crypto-scanner", "ci-fixture"):
    while not stopping:
        record_cycle("scanning")
        record_cycle("waiting", True)
        time.sleep(0.2)
