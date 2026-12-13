"""Cross-platform toolchain discovery, build dispatch, and JTAG/boot helpers."""
from __future__ import annotations

from contextlib import nullcontext
from ctypes.util import find_library
from dataclasses import dataclass
import hashlib
from importlib import import_module
import json
import os
from pathlib import Path
import re
import shutil
import string
import subprocess
import sys
from typing import Callable, Iterable

REPO_ROOT = Path(__file__).resolve().parents[1]
VALIDATED_VERSION = "2023.1"
LogSink = Callable[[str], None]

def discover_boards(repo_root: Path = REPO_ROOT) -> dict[str, dict]:
    """Discover board configuration packages from the checkout's manifest files."""
    boards = {}
    required = (
        "id", "name_zh", "name_en", "summary_zh", "summary_en", "chip", "vitis_dir", "config_package",
        "config_cli", "design_name", "platform_name", "diagnostics_app_name", "diagnostics_elf_name",
        "xsa_name", "bit_name", "default_profile",
    )
    for path in sorted(repo_root.glob("*/board.json")):
        spec = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(spec, dict):
            raise ValueError(f"{path} must contain a board manifest object")
        missing = [key for key in required if not isinstance(spec.get(key), str) or not spec[key].strip()]
        if missing:
            raise ValueError(f"{path} is missing board metadata: {', '.join(missing)}")
        board = spec["id"]
        if not re.fullmatch(r"[a-z][a-z0-9_]*", board) or board in boards:
            raise ValueError(f"Invalid or duplicate board ID {board!r} in {path}")
        for key in ("vitis_dir", "xsa_name", "bit_name"):
            if spec[key] in (".", "..") or re.search(r"[/\\:]", spec[key]):
                raise ValueError(f"{key} in {path} must be a name within the checkout")
        profiles = spec.get("matrix_profiles", [])
        if not isinstance(profiles, list) or not all(isinstance(profile, str) for profile in profiles):
            raise ValueError(f"matrix_profiles in {path} must be a list of profile names")
        boards[board] = {**spec, "template_dir": path.parent.name, "matrix_profiles": profiles}
    return boards


def get_board(board: str, repo_root: Path = REPO_ROOT) -> dict:
    boards = discover_boards(repo_root)
    if board not in boards:
        raise ValueError(f"Unknown board {board!r}. Available boards: {', '.join(boards) or 'none'}")
    return boards[board]


@dataclass(frozen=True)
class VitisComponents:
    platform_name: str
    app_name: str
    elf_name: str

    def __post_init__(self) -> None:
        for name in (self.platform_name, self.app_name):
            if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name):
                raise ValueError(f"Invalid Vitis component name: {name!r}")
        if self.app_name.casefold() == self.platform_name.casefold():
            raise ValueError("The Vitis platform and application must have distinct names.")
        if not isinstance(self.elf_name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*\.elf", self.elf_name):
            raise ValueError(f"Invalid Vitis ELF name: {self.elf_name!r}")

    def arguments(self) -> tuple[str, str, str]:
        return self.platform_name, self.app_name, self.elf_name


def diagnostic_components(spec: dict) -> VitisComponents:
    return VitisComponents(spec["platform_name"], spec["diagnostics_app_name"], spec["diagnostics_elf_name"])


@dataclass(frozen=True)
class ToolchainInstall:
    """Represents one discovered Vivado or Vitis installation."""

    product: str
    version: str
    root: Path
    source: str
    has_xsct: bool = False
    has_bootgen: bool = False

    @property
    def is_validated(self) -> bool:
        return self.version == VALIDATED_VERSION

    def tool_path(self, tool_name: str, *, is_windows: bool | None = None) -> Path:
        """Return the OS-appropriate wrapper path under <root>/bin."""
        win = (os.name == "nt") if is_windows is None else is_windows
        suffix = ".bat" if win else ""
        return self.root / "bin" / f"{tool_name}{suffix}"


def _version_sort_key(version: str) -> tuple[int, tuple[tuple[int, int | str], ...], str]:
    """Order semantic/year versions cleanly when sorting descending."""
    parts: list[tuple[int, int | str]] = []
    for token in re.findall(r"\d+|[a-zA-Z]+", version):
        parts.append((1, int(token)) if token.isdigit() else (0, token.lower()))
    parsed = 1 if parts else 0
    return (parsed, tuple(parts), version)


def _extract_version(root: Path, product: str) -> str:
    """Infer Vivado/Vitis version from standard install directory layout."""
    name = root.name
    parent = root.parent.name
    if re.match(r"^\d{4}\.\d+", name):
        return name
    if name.lower() == product.lower() and re.match(r"^\d{4}\.\d+", parent):
        return parent
    version_file = root / ".xinstall" / f"{product}_{name}" / "data" / "installed.xml"
    if not version_file.is_file():
        return name if re.search(r"\d", name) else "unknown"
    return name


def _check_install(root: Path, product: str, source: str, *, is_windows: bool | None = None) -> ToolchainInstall | None:
    """Validate whether root looks like a runnable Vivado or Vitis install."""
    win = (os.name == "nt") if is_windows is None else is_windows
    suffix = ".bat" if win else ""
    bin_dir = root / "bin"
    if not bin_dir.is_dir():
        return None
    if product == "Vivado":
        if not (bin_dir / f"vivado{suffix}").is_file():
            return None
        return ToolchainInstall(
            product="Vivado",
            version=_extract_version(root, "Vivado"),
            root=root,
            source=source,
            has_bootgen=(bin_dir / f"bootgen{suffix}").is_file(),
        )
    has_xsct = (bin_dir / f"xsct{suffix}").is_file()
    has_vitis = (bin_dir / f"vitis{suffix}").is_file()
    if not (has_xsct or has_vitis):
        return None
    return ToolchainInstall(
        product="Vitis",
        version=_extract_version(root, "Vitis"),
        root=root,
        source=source,
        has_xsct=has_xsct,
        has_bootgen=(bin_dir / f"bootgen{suffix}").is_file(),
    )


def default_search_bases(*, is_windows: bool | None = None) -> list[Path]:
    """Return standard Xilinx/AMD installation base directories for the host OS."""
    win = (os.name == "nt") if is_windows is None else is_windows
    bases: list[Path] = []
    if win:
        drives = [f"{d}:/" for d in string.ascii_uppercase if Path(f"{d}:/").exists()]
        for drive in drives:
            for vendor in ("Xilinx", "xilinx", "AMD", "Program Files/Xilinx", "Program Files/AMD"):
                candidate = Path(drive) / vendor
                if candidate.is_dir():
                    bases.append(candidate)
    else:
        home = Path.home()
        for candidate in (
            Path("/tools/Xilinx"),
            Path("/tools/AMD"),
            Path("/opt/Xilinx"),
            Path("/opt/AMD"),
            Path("/usr/local/Xilinx"),
            Path("/usr/local/AMD"),
            home / "Xilinx",
            home / "AMD",
        ):
            if candidate.is_dir():
                bases.append(candidate)
    return bases


def _candidate_roots_from_base(base: Path, product: str) -> Iterable[Path]:
    """Yield candidate installs under <base>/<Product>/<ver> and <base>/<ver>/<Product>."""
    for prod_name in (product, product.lower()):
        product_dir = base / prod_name
        if product_dir.is_dir():
            for child in sorted(product_dir.iterdir()):
                if child.is_dir():
                    yield child
    for child in sorted(base.iterdir()):
        if not child.is_dir():
            continue
        if re.match(r"^\d{4}\.\d+", child.name):
            for prod_name in (product, product.lower()):
                nested = child / prod_name
                if nested.is_dir():
                    yield nested


def discover_toolchains(
    product: str | None = None,
    *,
    env: dict[str, str] | None = None,
    search_bases: Iterable[Path] | None = None,
    is_windows: bool | None = None,
) -> list[ToolchainInstall]:
    """Discover all installed Vivado/Vitis toolchains without hardcoding paths."""
    env_map = os.environ if env is None else env
    win = (os.name == "nt") if is_windows is None else is_windows
    products = [product] if product else ["Vivado", "Vitis"]
    found: dict[tuple[str, str], ToolchainInstall] = {}

    def record(item: ToolchainInstall | None) -> None:
        if item is None:
            return
        key = (item.product, str(item.root.resolve()) if item.root.exists() else str(item.root))
        found.setdefault(key, item)

    env_keys = {
        "Vivado": ("XILINX_VIVADO", "AMD_VIVADO"),
        "Vitis": ("XILINX_VITIS", "AMD_VITIS"),
    }
    path_bins = {
        "Vivado": ("vivado.bat" if win else "vivado",),
        "Vitis": ("xsct.bat" if win else "xsct", "vitis.bat" if win else "vitis"),
    }

    for prod in products:
        for var in env_keys[prod]:
            raw = env_map.get(var, "").strip()
            if raw:
                record(_check_install(Path(raw), prod, f"env:{var}", is_windows=win))

        if env is None:
            for binary in path_bins[prod]:
                located = shutil.which(binary)
                if located:
                    exe_path = Path(located).resolve()
                    for parent in exe_path.parents:
                        inst = _check_install(parent, prod, "PATH", is_windows=win)
                        if inst is not None:
                            record(inst)
                            break

        bases = list(default_search_bases(is_windows=win) if search_bases is None else search_bases)
        for base in bases:
            if not base.is_dir():
                continue
            for cand in _candidate_roots_from_base(base, prod):
                record(_check_install(cand, prod, "scan", is_windows=win))

    items = list(found.values())
    items.sort(key=lambda x: (x.product, not x.is_validated, _version_sort_key(x.version)), reverse=False)
    # Sort descending within each product while keeping validated 2023.1 listed clearly.
    ordered: list[ToolchainInstall] = []
    for prod in products:
        group = [i for i in items if i.product == prod]
        group.sort(key=lambda x: (x.is_validated, _version_sort_key(x.version)), reverse=True)
        ordered.extend(group)
    return ordered


def select_toolchain(
    product: str,
    *,
    tool_dir: Path | str | None = None,
    tool_version: str | None = None,
    env: dict[str, str] | None = None,
    search_bases: Iterable[Path] | None = None,
    is_windows: bool | None = None,
    require_xsct: bool = False,
) -> ToolchainInstall:
    """Select an installation by explicit path, requested version, env, or discovered default."""
    env_map = os.environ if env is None else env
    win = (os.name == "nt") if is_windows is None else is_windows

    if tool_dir:
        candidate = Path(tool_dir).expanduser().resolve()
        inst = _check_install(candidate, product, "explicit-dir", is_windows=win)
        if inst is None:
            raise FileNotFoundError(f"Invalid {product} directory: {candidate}")
        if require_xsct and not inst.has_xsct:
            raise FileNotFoundError(f"Vitis at {candidate} does not include classic xsct.")
        return inst

    requested_ver = tool_version or env_map.get(f"ZYNQMP_{product.upper()}_VERSION", "").strip() or None
    installs = discover_toolchains(product, env=env, search_bases=search_bases, is_windows=win)
    if require_xsct:
        installs = [install for install in installs if install.has_xsct]
    if not installs:
        raise FileNotFoundError(
            f"No {product}{' with classic xsct' if require_xsct else ''} installation found. "
            f"Set XILINX_{product.upper()} or pass --{product.lower()}-dir / --tool-version."
        )

    if requested_ver:
        matches = [i for i in installs if i.version == requested_ver]
        if not matches:
            available = ", ".join(f"{i.version} ({i.root})" for i in installs)
            raise FileNotFoundError(f"{product} {requested_ver} not found. Installed: {available}")
        return matches[0]

    env_matches = [i for i in installs if i.source.startswith("env:") or i.source == "PATH"]
    if env_matches:
        return env_matches[0]

    validated = [i for i in installs if i.is_validated]
    if validated:
        return validated[0]

    return installs[0]


def format_toolchains(installs: list[ToolchainInstall]) -> str:
    """Format discovered installations for console listing."""
    if not installs:
        return "No Vivado or Vitis installations detected. Set XILINX_VIVADO / XILINX_VITIS or pass --vivado-dir / --vitis-dir."
    lines = ["Detected toolchains:"]
    for item in installs:
        tags = []
        if item.is_validated:
            tags.append("validated")
        if item.product == "Vitis":
            tags.append("xsct" if item.has_xsct else "no-xsct")
            if item.has_bootgen:
                tags.append("bootgen")
        if item.source != "scan":
            tags.append(item.source)
        tag_str = f" [{' | '.join(tags)}]" if tags else ""
        lines.append(f"  {item.product:<6} {item.version:<10} {item.root}{tag_str}")
    return "\n".join(lines)


def uv_python(repo_root: Path = REPO_ROOT) -> list[str]:
    """Reuse the interpreter launched by uv, or start a uv-managed child."""
    if os.environ.get("UV_RUN_RECURSION_DEPTH"):
        return [sys.executable]
    uv = shutil.which("uv")
    if uv is None:
        raise FileNotFoundError("uv is required. Run this command with uv run.")
    return [uv, "run", "--project", str(repo_root), "python"]


def uv_interpreter(repo_root: Path) -> str:
    command = uv_python(repo_root)
    if len(command) == 1:
        return command[0]
    return subprocess.check_output(
        [*command, "-c", "import sys; print(sys.executable)"],
        cwd=repo_root, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"},
    ).strip()


def _clean_tool_env(install: ToolchainInstall) -> dict[str, str]:
    """Prepare a clean child environment for launching Vivado/Vitis wrappers."""
    env = os.environ.copy()
    if install.product == "Vivado":
        env["XILINX_VIVADO"] = str(install.root)
    else:
        env["XILINX_VITIS"] = str(install.root)
        env["XILINX_SDK"] = str(install.root)
    bin_dir = str(install.root / "bin")
    path_parts = env.get("PATH", "").split(os.pathsep) if env.get("PATH") else []
    if bin_dir not in path_parts:
        env["PATH"] = os.pathsep.join([bin_dir, *path_parts]) if path_parts else bin_dir
    return env


def run_command_tee(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    log_path: Path | None = None,
    emit: LogSink | None = None,
) -> int:
    """Run a command, streaming stdout/stderr live and optionally writing a UTF-8 log."""
    if log_path is None and emit is None:
        return subprocess.run(cmd, cwd=cwd, env=env).returncode
    log = nullcontext()
    if log_path is not None:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log = log_path.open("w", encoding="utf-8", buffering=1)
    with log as log_file, subprocess.Popen(
        cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace",
    ) as proc:
        assert proc.stdout is not None
        for line in proc.stdout:
            if log_file is not None:
                log_file.write(line)
            if emit is None:
                print(line, end="", flush=True)
            else:
                emit(line.rstrip("\r\n"))
        return proc.wait()


def file_sha256(path: Path) -> str:
    """Compute uppercase SHA256 hex digest matching build-record conventions."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest().upper()


def run_template_config(
    board: str,
    args: list[str],
    *,
    repo_root: Path = REPO_ROOT,
) -> int:
    """Run the configuration CLI declared by the board manifest."""
    spec = get_board(board, repo_root)
    template_root = (repo_root / spec["template_dir"]).resolve()
    env = os.environ.copy()
    python_path = [str(template_root)]
    if env.get("PYTHONPATH"):
        python_path.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(python_path)
    cmd = [*uv_python(repo_root), "-m", spec["config_package"], *args]
    return subprocess.run(cmd, cwd=template_root, env=env).returncode


def load_config_model(board: str, repo_root: Path = REPO_ROOT):
    spec = get_board(board, repo_root)
    template_root = (repo_root / spec["template_dir"]).resolve()
    if str(template_root) not in sys.path:
        sys.path.insert(0, str(template_root))
    return import_module(f"{spec['config_package']}.cli").load_model(template_root)


def run_vivado_action(
    board: str,
    action: str,
    *,
    config_dir: Path | None = None,
    vivado_dir: Path | str | None = None,
    tool_version: str | None = None,
    strict_version: bool = False,
    repo_root: Path = REPO_ROOT,
    log_name: str | None = None,
    project_dir: Path | None = None,
    project_name: str | None = None,
    install: ToolchainInstall | None = None,
    emit: LogSink | None = None,
) -> int:
    """Invoke Vivado in batch mode to build project or bitstream cross-platform."""
    if action not in ("project", "bitstream"):
        raise ValueError(f"Unsupported Vivado action: {action}")
    spec = get_board(board, repo_root)
    template_root = repo_root / spec["template_dir"]
    install = install or select_toolchain("Vivado", tool_dir=vivado_dir, tool_version=tool_version)
    if not install.is_validated:
        message = f"Validated Vivado version is {VALIDATED_VERSION}. Using {install.version} at {install.root}."
        emit(message) if emit else print(message, file=sys.stderr)
    env = _clean_tool_env(install)
    if sys.platform == "linux" and action == "bitstream" and install.version == "2023.1":
        # Loading the system libudev early avoids a Vivado WebTalk allocator crash in launch_runs.
        libudev = find_library("udev")
        preload = env.get("LD_PRELOAD", "")
        if libudev and all(Path(entry).name != libudev for entry in re.split(r"[:\s]+", preload)):
            env["LD_PRELOAD"] = f"{libudev} {preload}".strip()
    if strict_version:
        env["ZYNQMP_STRICT_VERSION"] = "1"
    env[f"{board.upper()}_PYTHON"] = uv_interpreter(repo_root)

    build_dir = project_dir / "vivado" if project_dir is not None else template_root / "build"
    build_dir.mkdir(parents=True, exist_ok=True)
    log_path = build_dir / (log_name or f"{action}.log")
    tcl_args = [action]
    if project_dir is not None:
        # Tcl's environment arguments also work with paths containing spaces.
        env["ZYNQMP_PROJECT_DIR"] = str(project_dir)
        env["ZYNQMP_PROJECT_NAME"] = project_name or ""
    if config_dir is not None:
        if project_dir is None and not config_dir.is_absolute() and not config_dir.exists():
            config_dir = template_root / config_dir
        tcl_args.append(str(config_dir.resolve()))
    cmd = [
        str(install.tool_path("vivado")),
        "-mode",
        "batch",
        "-notrace",
        "-nojournal",
        "-log",
        str(log_path),
        "-source",
        str(template_root / "tcl" / "build.tcl"),
        "-tclargs",
        *tcl_args,
    ]
    rc = run_command_tee(cmd, cwd=project_dir or template_root, env=env, emit=emit)
    if rc != 0:
        raise RuntimeError(f"Vivado {action} failed (exit {rc}). See {log_path}")
    return rc


def run_matrix_check(
    board: str,
    profiles: list[str] | None = None,
    *,
    vivado_dir: Path | str | None = None,
    tool_version: str | None = None,
    strict_version: bool = False,
    repo_root: Path = REPO_ROOT,
) -> int:
    """Generate and build Vivado projects for multiple board defconfig profiles."""
    spec = get_board(board, repo_root)
    template_root = repo_root / spec["template_dir"]
    chosen = profiles or list(spec["matrix_profiles"])
    for prof in chosen:
        if not (template_root / "configs" / f"{prof}_defconfig").is_file():
            raise FileNotFoundError(f"Unknown profile: {prof}")

    model = load_config_model(board, repo_root)
    for prof in chosen:
        config_dir = template_root / ".work" / "matrix" / prof
        model.generate(model.load_config(template_root / "configs" / f"{prof}_defconfig"), config_dir, save=False)
    for prof in chosen:
        run_vivado_action(
            board,
            "project",
            config_dir=template_root / ".work" / "matrix" / prof,
            vivado_dir=vivado_dir,
            tool_version=tool_version,
            strict_version=strict_version,
            repo_root=repo_root,
            log_name=f"matrix-{prof}.log",
        )
    return 0


def resolve_vitis_paths(
    board: str,
    *,
    hardware: Path | str | None = None,
    workspace: Path | str | None = None,
    repo_root: Path = REPO_ROOT,
) -> tuple[Path, Path, Path, Path, Path, dict]:
    """Verify hardware bundle and compute resolved Vitis workspace/output paths."""
    spec = get_board(board, repo_root)
    template_root = repo_root / spec["template_dir"]
    vitis_root = repo_root / spec["vitis_dir"]
    hw_dir = Path(hardware).resolve() if hardware else (template_root / "export").resolve()

    rc = subprocess.run(
        [*uv_python(repo_root), str(vitis_root / "scripts" / "verify_bundle.py"), str(hw_dir)], cwd=vitis_root
    ).returncode
    if rc != 0:
        raise RuntimeError(f"Hardware bundle verification failed for {hw_dir}")

    cfg = json.loads((hw_dir / "config.json").read_text(encoding="utf-8-sig"))
    ws_path = (
        Path(workspace).resolve()
        if workspace
        else (vitis_root / "build" / cfg["CONFIG_ID"][:12] / "workspace").resolve()
    )
    out_dir = ws_path.parent
    out_dir.mkdir(parents=True, exist_ok=True)
    return template_root, vitis_root, hw_dir, ws_path, out_dir, cfg


def run_vitis_action(
    board: str,
    action: str,
    *,
    hardware: Path | str | None = None,
    workspace: Path | str | None = None,
    vitis_dir: Path | str | None = None,
    tool_version: str | None = None,
    repo_root: Path = REPO_ROOT,
) -> int:
    """Build Vitis workspace/ELF or package BOOT.BIN cross-platform."""
    if action not in ("build", "boot"):
        raise ValueError(f"Unsupported Vitis action: {action}")
    spec = get_board(board, repo_root)
    components = diagnostic_components(spec)
    _, vitis_root, hw_dir, ws_path, out_dir, cfg = resolve_vitis_paths(
        board, hardware=hardware, workspace=workspace, repo_root=repo_root
    )
    install = select_toolchain("Vitis", tool_dir=vitis_dir, tool_version=tool_version)
    if not install.is_validated:
        print(
            f"Note: validated Vitis version is {VALIDATED_VERSION}; using {install.version} at {install.root}.",
            file=sys.stderr,
        )
    if action == "build":
        elf_src = build_vitis_workspace(board, install, vitis_root, hw_dir, ws_path, repo_root=repo_root)
        elf_dst = out_dir / components.elf_name
        shutil.copy2(elf_src, elf_dst)
        shutil.copy2(hw_dir / "config.json", out_dir / "config.json")
        record = {
            "config_id": cfg["CONFIG_ID"],
            "xsa_sha256": file_sha256(hw_dir / spec["xsa_name"]),
            "elf_sha256": file_sha256(elf_dst),
            "workspace": str(ws_path),
            "vitis_version": install.version,
        }
        (out_dir / "build-record.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
        print(f"Vitis workspace: {ws_path}")
        return 0

    record_path = out_dir / "build-record.json"
    if not record_path.is_file():
        raise FileNotFoundError(f"Missing build record {record_path}. Run build first.")
    record = json.loads(record_path.read_text(encoding="utf-8-sig"))
    elf_dst = out_dir / components.elf_name
    if (
        record["config_id"] != cfg["CONFIG_ID"]
        or record["xsa_sha256"].lower() != file_sha256(hw_dir / spec["xsa_name"]).lower()
    ):
        raise RuntimeError("Stale Vitis build; rebuild from this XSA.")
    if record["elf_sha256"].lower() != file_sha256(elf_dst).lower():
        raise RuntimeError("Diagnostic ELF differs from build record.")
    if not workspace and record.get("workspace"):
        recorded = Path(record["workspace"])
        candidate_ws = out_dir / recorded.name
        if candidate_ws.is_dir():
            ws_path = candidate_ws

    boot_bin = package_boot(board, install, hw_dir, ws_path, elf_dst, components=components, repo_root=repo_root)
    print(f"SD boot image: {boot_bin}")
    return 0


def build_vitis_workspace(
    board: str,
    install: ToolchainInstall,
    vitis_root: Path,
    hardware: Path,
    workspace: Path,
    *,
    source: Path | None = None,
    components: VitisComponents | None = None,
    repo_root: Path = REPO_ROOT,
    emit: LogSink | None = None,
) -> Path:
    spec = get_board(board, repo_root)
    names = components or diagnostic_components(spec)
    cmd = [
        str(install.tool_path("xsct")),
        str(vitis_root / "scripts" / "create_workspace.tcl"),
        str(hardware), str(workspace),
    ]
    if source is not None or components is not None:
        cmd.extend([str(source) if source is not None else "", *names.arguments(), spec["xsa_name"]])
    run_xsct(install, cmd, workspace.parent / "vitis-build.log", "build", needs_display=True, emit=emit)
    elf = workspace / names.app_name / "Debug" / names.elf_name
    if not elf.is_file():
        raise FileNotFoundError(f"No application ELF produced at {elf}")
    return elf


def platform_boot_files(
    board: str, workspace: Path, *, components: VitisComponents | None = None, repo_root: Path = REPO_ROOT,
) -> tuple[Path, Path]:
    platform = (components or diagnostic_components(get_board(board, repo_root))).platform_name
    export_root = workspace / platform / "export"
    boot_dir = export_root / platform / "sw" / platform / "boot"
    fsbl, pmufw = boot_dir / "fsbl.elf", boot_dir / "pmufw.elf"
    if not (fsbl.is_file() and pmufw.is_file()):
        fsbl = next(export_root.rglob("fsbl.elf"), None)
        pmufw = next(export_root.rglob("pmufw.elf"), None)
        if fsbl is None or pmufw is None:
            raise FileNotFoundError(f"Missing fsbl.elf or pmufw.elf under {export_root}")
    return fsbl, pmufw


def package_boot(
    board: str,
    install: ToolchainInstall,
    hardware: Path,
    workspace: Path,
    elf: Path,
    *,
    components: VitisComponents | None = None,
    repo_root: Path = REPO_ROOT,
    emit: LogSink | None = None,
) -> Path:
    if not install.has_bootgen:
        raise RuntimeError(f"bootgen not found in {install.root / 'bin'}")
    fsbl, pmufw = platform_boot_files(board, workspace, components=components, repo_root=repo_root)
    out_dir = elf.parent
    bitstream = hardware / get_board(board, repo_root)["bit_name"]

    def bif_path_for(path: Path) -> str:
        try:
            return Path(os.path.relpath(path, out_dir)).as_posix()
        except ValueError:  # Absolute path for an external hardware bundle on another drive.
            return path.as_posix()

    bif_text = "\n".join([
        "the_ROM_image:",
        "{",
        f'  [bootloader, destination_cpu=a53-0] "{bif_path_for(fsbl)}"',
        f'  [pmufw_image] "{bif_path_for(pmufw)}"',
        f'  [destination_device=pl] "{bif_path_for(bitstream)}"',
        f'  [destination_cpu=a53-0, exception_level=el-3] "{bif_path_for(elf)}"',
        "}",
        "",
    ])
    bif_path = out_dir / "boot.bif"
    bif_path.write_text(bif_text, encoding="utf-8")
    boot_bin = out_dir / "BOOT.BIN"
    temporary = out_dir / ".bootgen.BIN"
    log_path = out_dir / "bootgen.log"
    try:
        rc = run_command_tee(
            [str(install.tool_path("bootgen")), "-arch", "zynqmp", "-image", bif_path.name, "-o",
             temporary.name, "-w", "on"],
            cwd=out_dir, env=_clean_tool_env(install), log_path=log_path, emit=emit,
        )
        if rc != 0 or not temporary.is_file() or temporary.stat().st_size == 0:
            raise RuntimeError(f"bootgen failed (exit {rc}). See {log_path}")
        temporary.replace(boot_bin)
    finally:
        temporary.unlink(missing_ok=True)
    return boot_bin


def run_xsct(
    install: ToolchainInstall, cmd: list[str], log_path: Path, action: str,
    *, needs_display: bool = False, emit: LogSink | None = None,
) -> None:
    if not install.has_xsct:
        raise RuntimeError(f"Vitis at {install.root} does not include classic xsct.")
    env = _clean_tool_env(install)
    if sys.platform == "linux":
        if not needs_display:
            cmd = [cmd[0], "-nodisp", *cmd[1:]]
        elif not env.get("DISPLAY") and shutil.which("Xvfb", path=env.get("PATH")) is None:
            raise FileNotFoundError("Vitis Classic builds on Linux require a working X display or Xvfb on PATH.")
    rc = run_command_tee(cmd, cwd=log_path.parent, env=env, log_path=log_path, emit=emit)
    if rc != 0:
        raise RuntimeError(f"XSCT {action} failed (exit {rc}). See {log_path}")


def program_jtag(
    install: ToolchainInstall, vitis_root: Path, hardware: Path, workspace: Path, server: str, cable: str,
    *, components: VitisComponents | None = None, xsa_name: str | None = None, bit_name: str | None = None,
) -> Path:
    out_dir = workspace.parent
    cmd = [
        str(install.tool_path("xsct")), str(vitis_root / "scripts" / "run_jtag.tcl"), str(hardware),
        str(workspace), server, cable,
    ]
    if components is not None:
        cmd.extend(components.arguments())
        if xsa_name is not None and bit_name is not None:
            cmd.extend([xsa_name, bit_name])
    run_xsct(
        install, cmd, out_dir / "jtag.log", "JTAG download",
    )
    return out_dir


def run_jtag_download(
    board: str,
    *,
    hardware: Path | str | None = None,
    workspace: Path | str | None = None,
    server: str = "tcp:127.0.0.1:3121",
    cable: str = "*",
    vitis_dir: Path | str | None = None,
    tool_version: str | None = None,
    repo_root: Path = REPO_ROOT,
) -> Path:
    """Verify build artifacts and download FSBL/PMUFW/bitstream/ELF over JTAG via XSCT."""
    spec = get_board(board, repo_root)
    components = diagnostic_components(spec)
    _, vitis_root, hw_dir, ws_path, out_dir, cfg = resolve_vitis_paths(
        board, hardware=hardware, workspace=workspace, repo_root=repo_root
    )
    record = json.loads((out_dir / "build-record.json").read_text(encoding="utf-8-sig"))
    elf_dst = out_dir / components.elf_name
    if (
        record["config_id"] != cfg["CONFIG_ID"]
        or record["xsa_sha256"].lower() != file_sha256(hw_dir / spec["xsa_name"]).lower()
        or record["elf_sha256"].lower() != file_sha256(elf_dst).lower()
    ):
        raise RuntimeError("ELF/XSA/config hash mismatch. Rebuild Vitis first.")
    if not workspace and record.get("workspace"):
        candidate_ws = out_dir / Path(record["workspace"]).name
        if candidate_ws.is_dir():
            ws_path = candidate_ws

    install = select_toolchain("Vitis", tool_dir=vitis_dir, tool_version=tool_version, require_xsct=True)
    return program_jtag(install, vitis_root, hw_dir, ws_path, server, cable)
