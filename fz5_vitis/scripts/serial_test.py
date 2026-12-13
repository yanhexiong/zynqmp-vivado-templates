"""Capture FZ5 diagnostics over UART; optionally launch JTAG or echo RS485/UART1.

Run from the repository: uv run zynqmp serial fz5 --console COM7
Linux ports such as /dev/ttyUSB0 are supported. Pass --jtag to download over JTAG first.
"""
from __future__ import annotations

import serial
from zynqmp_serial import run_serial_capture


def main(argv: list[str] | None = None) -> int:
    return run_serial_capture("fz5", argv, serial_factory=serial.Serial, description=__doc__ or "")


if __name__ == "__main__":
    raise SystemExit(main())
