"""Unified cross-platform CLI for ZynqMP Vivado and Vitis board templates."""
from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys
import zipfile

from zynqmp_host import (
    REPO_ROOT,
    discover_boards,
    discover_toolchains,
    format_toolchains,
    get_board,
    run_jtag_download,
    run_matrix_check,
    run_template_config,
    run_vitis_action,
    run_vivado_action,
    uv_python,
)
from zynqmp_launcher import run_board_selector
from zynqmp_project import ProjectRequest, open_project, run_project, run_project_jtag
from zynqmp_serial import add_serial_args, capture_serial


def _add_toolchain_args(parser: argparse.ArgumentParser, *, vivado: bool = False, vitis: bool = False) -> None:
    parser.add_argument("--tool-version", help="Select installed Vivado/Vitis version (e.g. 2023.1, 2024.1)")
    if vivado:
        parser.add_argument("--vivado-dir", type=Path, help="Explicit Vivado installation directory")
        parser.add_argument("--strict-version", action="store_true", help="Require exact Vivado 2023.1")
    if vitis:
        parser.add_argument("--vitis-dir", type=Path, help="Explicit Vitis installation directory")


def _add_project_commands(parser: argparse.ArgumentParser, boards: list[str]) -> None:
    sub = parser.add_subparsers(dest="project_command", required=True)
    diagnostics = sub.add_parser("diagnostics", aliases=["build", "full"], help="Build the board diagnostics and BOOT.BIN")
    template = sub.add_parser("template", aliases=["init"], help="Initialize a Vivado and Vitis development project")
    for command in (diagnostics, template):
        command.add_argument("board", nargs="?", choices=boards, help="Board for a new project")
        command.add_argument("--dir", type=Path, required=True, help="Project directory")
        command.add_argument("--name", help="Vivado project name, derived from the directory by default")
        command.add_argument("--config", type=Path, help="Saved Kconfig file to snapshot for a new project")
        _add_toolchain_args(command, vivado=True, vitis=True)
    template.add_argument("--skip-vitis", action="store_true", help="Initialize the Vivado project and source scaffold only")
    sync = sub.add_parser("sync", help="Update the existing Vitis workspace from the latest XSA")
    sync.add_argument("--dir", type=Path, required=True, help="Project directory")
    sync.add_argument("--xsa", type=Path, help="Use this XSA instead of auto-discovering it")
    sync.add_argument("--no-boot", action="store_true", help="Refresh the ELF without packaging BOOT.BIN")
    _add_toolchain_args(sync, vitis=True)
    jtag = sub.add_parser("jtag", help="Program the project bitstream and run the project ELF")
    jtag.add_argument("--dir", type=Path, required=True, help="Project directory")
    jtag.add_argument("--server", default="tcp:127.0.0.1:3121")
    jtag.add_argument("--cable", default="*")
    _add_toolchain_args(jtag, vitis=True)
    serial = sub.add_parser("serial", help="Capture project UART output and optionally run JTAG")
    serial.add_argument("--dir", type=Path, required=True, help="Project directory")
    add_serial_args(serial, project=True)
    serial.set_defaults(serial_parser=serial)


def _dispatch_project(args: argparse.Namespace, repo_root: Path) -> int:
    if args.project_command == "jtag":
        out = run_project_jtag(
            args.dir, server=args.server, cable=args.cable, vitis_dir=args.vitis_dir, tool_version=args.tool_version,
            repo_root=repo_root,
        )
        print(f"JTAG download finished. Output directory: {out}")
    elif args.project_command == "serial":
        from serial import Serial

        project = open_project(args.dir, repo_root=repo_root).paths
        return capture_serial(
            project.board, args, parser=args.serial_parser, serial_factory=Serial,
            hw_dir=project.hardware, default_output=project.vitis, template_kind=project.template_kind, repo_root=repo_root,
            download=lambda: run_project_jtag(
                project.directory, server=args.server, cable=args.cable,
                vitis_dir=args.vitis_dir, tool_version=args.tool_version, repo_root=repo_root,
            ),
        )
    else:
        request = ProjectRequest(
            args.project_command, args.dir, board=getattr(args, "board", None), name=getattr(args, "name", None),
            config=getattr(args, "config", None), tool_version=args.tool_version,
            vivado_dir=getattr(args, "vivado_dir", None), vitis_dir=args.vitis_dir,
            strict_version=getattr(args, "strict_version", False), skip_vitis=getattr(args, "skip_vitis", False),
            xsa=getattr(args, "xsa", None), no_boot=getattr(args, "no_boot", False),
        )
        result = run_project(request, repo_root=repo_root)
        print(f"Vivado project: {result.paths.xpr}")
        print(f"Hardware handoff: {result.paths.hardware}")
        for label, key in (("Vitis workspace", "workspace_path"), ("ELF", "elf_path"), ("BOOT.BIN", "boot_path")):
            if result.manifest[key] is not None:
                print(f"{label}: {result.paths.directory / result.manifest[key]}")
        print(f"Manifest: {result.paths.manifest}")
        print(f"Sync after exporting hardware in Vivado: {result.sync_command()}")
    return 0


def build_parser(repo_root: Path = REPO_ROOT) -> argparse.ArgumentParser:
    boards = sorted(discover_boards(repo_root))
    p = argparse.ArgumentParser(prog="zynqmp", description="Cross-platform Vivado/Vitis workflow runner.")
    languages = ("auto", "zh", "en", "both")
    p.add_argument("--lang", choices=languages, help="Board selector and editor language")
    sub = p.add_subparsers(dest="command")

    _add_project_commands(sub.add_parser("project", help="Manage an exported Vivado and Vitis project"), boards)

    tc = sub.add_parser("toolchains", help="List detected Vivado and Vitis installations")
    tc.add_argument("--product", choices=["Vivado", "Vitis"], help="Filter by tool product")

    cfg = sub.add_parser("config", help="Open the board selector or run a board's configuration editor")
    cfg.add_argument("--lang", choices=languages, dest="config_lang", help="Board selector and editor language")
    cfg.add_argument("board", nargs="?", choices=boards)
    cfg.add_argument("args", nargs=argparse.REMAINDER, help="Arguments forwarded to <board>-config")

    viv = sub.add_parser("vivado", help="Build Vivado project or bitstream in batch mode")
    viv.add_argument("board", choices=boards)
    viv.add_argument("action", choices=["project", "bitstream"])
    viv.add_argument("--config-dir", type=Path, help="Custom generated config directory")
    _add_toolchain_args(viv, vivado=True)

    mat = sub.add_parser("matrix", help="Check multiple defconfig profiles in Vivado")
    mat.add_argument("board", choices=boards)
    mat.add_argument("--profiles", nargs="+", help="Profiles to validate")
    _add_toolchain_args(mat, vivado=True)

    vit = sub.add_parser("vitis", help="Build Vitis workspace/ELF or package BOOT.BIN")
    vit.add_argument("board", choices=boards)
    vit.add_argument("action", choices=["build", "boot"])
    vit.add_argument("--hardware", type=Path, help="Hardware export directory")
    vit.add_argument("--workspace", type=Path, help="Custom Vitis workspace path")
    _add_toolchain_args(vit, vitis=True)

    jtag = sub.add_parser("jtag", help="Download FSBL, PMUFW, bitstream, and ELF via JTAG")
    jtag.add_argument("board", choices=boards)
    jtag.add_argument("--hardware", type=Path, help="Hardware export directory")
    jtag.add_argument("--workspace", type=Path, help="Custom Vitis workspace path")
    jtag.add_argument("--server", default="tcp:127.0.0.1:3121")
    jtag.add_argument("--cable", default="*")
    _add_toolchain_args(jtag, vitis=True)

    ser = sub.add_parser("serial", help="Capture board UART diagnostics (and optionally run JTAG)")
    ser.add_argument("board", choices=boards)
    ser.add_argument("args", nargs=argparse.REMAINDER, help="Arguments forwarded to serial_test.py")

    return p


def main(argv: list[str] | None = None, *, repo_root: Path = REPO_ROOT) -> int:
    args = build_parser(repo_root).parse_args(argv)
    if args.command is None:
        return run_board_selector(args.lang, repo_root=repo_root)
    if args.command == "project":
        return _dispatch_project(args, repo_root)
    if args.command == "toolchains":
        print(format_toolchains(discover_toolchains(args.product)))
        return 0
    if args.command == "config":
        language = args.config_lang or args.lang
        if args.board is None:
            return run_board_selector(language, repo_root=repo_root)
        forwarded = args.args[1:] if args.args[:1] == ["--"] else args.args
        if language:
            forwarded = ["--lang", language, *forwarded]
        return run_template_config(args.board, forwarded, repo_root=repo_root)
    if args.command == "vivado":
        return run_vivado_action(
            args.board,
            args.action,
            config_dir=args.config_dir,
            vivado_dir=args.vivado_dir,
            tool_version=args.tool_version,
            strict_version=args.strict_version,
            repo_root=repo_root,
        )
    if args.command == "matrix":
        return run_matrix_check(
            args.board,
            args.profiles,
            vivado_dir=args.vivado_dir,
            tool_version=args.tool_version,
            strict_version=args.strict_version,
            repo_root=repo_root,
        )
    if args.command == "vitis":
        return run_vitis_action(
            args.board,
            args.action,
            hardware=args.hardware,
            workspace=args.workspace,
            vitis_dir=args.vitis_dir,
            tool_version=args.tool_version,
            repo_root=repo_root,
        )
    if args.command == "jtag":
        out_dir = run_jtag_download(
            args.board,
            hardware=args.hardware,
            workspace=args.workspace,
            server=args.server,
            cable=args.cable,
            vitis_dir=args.vitis_dir,
            tool_version=args.tool_version,
            repo_root=repo_root,
        )
        print(f"JTAG download finished. Output directory: {out_dir}")
        return 0
    if args.command == "serial":
        spec = get_board(args.board, repo_root)
        script = repo_root / spec["vitis_dir"] / "scripts" / "serial_test.py"
        forwarded = args.args[1:] if args.args[:1] == ["--"] else args.args
        return subprocess.run([*uv_python(repo_root), str(script), *forwarded]).returncode
    return 1


def entrypoint() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        return main()
    except (RuntimeError, OSError, ValueError, subprocess.CalledProcessError, zipfile.BadZipFile) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(entrypoint())
