"""Shared cross-platform UART diagnostic capture and optional JTAG launch."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
import time
from typing import Callable

from zynqmp_host import REPO_ROOT, get_board, run_jtag_download


def add_serial_args(p: argparse.ArgumentParser, *, board: str | None = None, project: bool = False) -> None:
    spec = get_board(board) if board is not None else None
    prof = spec.get("serial", {}) if spec is not None else {}
    p.add_argument("--console", required=True, help="Console serial port (e.g. COM4 or /dev/ttyUSB0)")
    p.add_argument("--pl-echo", help=prof.get("echo_help", "Separate port for the diagnostic UART echo test"))
    p.add_argument(
        "--echo-delay-ms",
        type=float,
        help="Delay in milliseconds before echoing received bytes (useful for RS485 turnaround)",
    )
    if not project:
        p.add_argument("--hardware", type=Path, default=REPO_ROOT / spec["template_dir"] / "export")
        p.add_argument("--workspace", type=Path, help="Custom Vitis workspace path for --jtag")
    p.add_argument("--timeout", type=float, default=120)
    p.add_argument("--output", type=Path, help="Output report JSON path (also writes .uart.log alongside)")
    p.add_argument("--jtag", action="store_true", help="Download FSBL/PMUFW/bitstream/ELF over JTAG after opening UART")
    p.add_argument("--server", default="tcp:127.0.0.1:3121", help="hw_server URL for --jtag")
    p.add_argument("--cable", default="*", help="JTAG cable filter pattern for --jtag")
    p.add_argument("--vitis-dir", type=Path, help="Explicit Vitis installation directory for --jtag")
    p.add_argument("--tool-version", help="Vitis version to select for --jtag")


def build_serial_parser(board: str, description: str) -> argparse.ArgumentParser:
    """Create a uniform cross-platform serial/JTAG parser for a board."""
    parser = argparse.ArgumentParser(description=description)
    add_serial_args(parser, board=board)
    return parser


def run_serial_capture(
    board: str,
    argv: list[str] | None,
    *,
    serial_factory: Callable[..., object],
    description: str,
) -> int:
    """Run UART capture (and optional JTAG boot) and write JSON + uart.log reports."""
    parser = build_serial_parser(board, description)
    args = parser.parse_args(argv)
    return capture_serial(
        board, args, parser=parser, serial_factory=serial_factory, hw_dir=args.hardware,
        download=lambda: run_jtag_download(
            board, hardware=args.hardware, workspace=args.workspace, server=args.server, cable=args.cable,
            vitis_dir=args.vitis_dir, tool_version=args.tool_version,
        ),
    )


def capture_serial(
    board: str, args: argparse.Namespace, *, parser: argparse.ArgumentParser,
    serial_factory: Callable[..., object], hw_dir: Path, download: Callable[[], Path],
    default_output: Path | None = None, template_kind: str = "diagnostics", repo_root: Path = REPO_ROOT,
) -> int:
    spec = get_board(board, repo_root)
    diagnostics = template_kind == "diagnostics"
    prof = spec.get("serial", {})
    if diagnostics and not prof:
        parser.error(f"The {board} manifest does not define a serial diagnostic protocol")
    if args.pl_echo and not diagnostics:
        parser.error("--pl-echo requires the diagnostics template")
    if args.pl_echo and args.pl_echo == args.console:
        parser.error("--pl-echo must be different from the PS console port")

    cfg = json.loads((hw_dir / "config.json").read_text(encoding="utf-8-sig"))
    if diagnostics and cfg["BOARD_NAME"] not in prof["board_names"]:
        parser.error(f"Configuration is not for a supported {board} board")
    if args.pl_echo and not cfg.get(prof["echo_flag"]):
        parser.error(f"Enable {prof['echo_flag']} in the hardware configuration before testing its echo")

    if args.output:
        output_path = Path(args.output)
        log_path = output_path.with_suffix(".uart.log")
    else:
        build_dir = default_output or repo_root / spec["vitis_dir"] / "build" / cfg["CONFIG_ID"][:12]
        build_dir.mkdir(parents=True, exist_ok=True)
        output_path = build_dir / "hardware-result.json"
        log_path = build_dir / "uart.log"

    text = ""
    peer = None
    echo_delay = args.echo_delay_ms if args.echo_delay_ms is not None else prof.get("default_echo_delay_ms", 0)
    marker = prof["end_prefix"] if diagnostics else "ZYNQMP_APP_READY"
    pattern = rf"{re.escape(marker)} config=([0-9a-f]{{64}})"
    if diagnostics:
        pattern += r" pass=(\d+) fail=(\d+) skip=(\d+) manual=(\d+)"
    result_marker = re.compile(pattern)
    try:
        if args.pl_echo:
            peer = serial_factory(args.pl_echo, 115200, timeout=0, write_timeout=1)
        with serial_factory(args.console, 115200, timeout=0.1) as console:
            if args.jtag:
                download()
            else:
                print("UART capture ready. Boot or reset the application now.", flush=True)
            deadline = time.monotonic() + args.timeout
            while time.monotonic() < deadline:
                if peer:
                    data = peer.read(64)
                    if data:
                        if echo_delay > 0:
                            time.sleep(echo_delay / 1000.0)
                        peer.write(data)
                chunk = console.read(4096).decode("utf-8", errors="replace")
                if chunk:
                    text += chunk
                    print(chunk, end="", flush=True)
                match = result_marker.search(text)
                if match:
                    counts = dict(zip(("pass", "fail", "skip", "manual"), map(int, match.groups()[1:])))
                    report = {
                        "config_id": match[1],
                        "expected_config_id": cfg["CONFIG_ID"],
                        "port": args.console,
                        **counts,
                        "config_matches": match[1] == cfg["CONFIG_ID"],
                        "captured_at": datetime.now(timezone.utc).isoformat(),
                    }
                    echo_failed = False
                    if args.pl_echo:
                        report["pl_echo_verified"] = prof["echo_pass_marker"] in text
                        echo_failed = not report["pl_echo_verified"]
                        if echo_failed:
                            print(prof["echo_fail_msg"], file=sys.stderr)
                    output_path.parent.mkdir(parents=True, exist_ok=True)
                    output_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
                    print(f"\nReport: {output_path}")
                    return int(not report["config_matches"] or report.get("fail", 0) > 0 or echo_failed)
            raise TimeoutError(f"No {marker}; check boot mode, console, DDR training and power")
    finally:
        if peer:
            peer.close()
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(text, encoding="utf-8")
