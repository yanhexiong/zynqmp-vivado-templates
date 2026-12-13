"""Capture AXU4EV-F diagnostics; optionally launch JTAG or echo the separate PL virtual COM.

Run from the repository: uv run zynqmp serial axu4ev --console COM4
Linux ports such as /dev/ttyUSB0 are supported. Pass --jtag to download over JTAG first.
"""
from __future__ import annotations

import serial
from zynqmp_serial import run_serial_capture


def main(argv: list[str] | None = None) -> int:
    return run_serial_capture("axu4ev", argv, serial_factory=serial.Serial, description=__doc__ or "")


if __name__ == "__main__":
    raise SystemExit(main())
