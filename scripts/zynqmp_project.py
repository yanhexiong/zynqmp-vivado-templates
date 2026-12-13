"""Lifecycle of a project with its own Vivado, hardware handoff and Vitis files."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass
from functools import cached_property
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import tempfile
from xml.etree import ElementTree
import zipfile

from zynqmp_host import (
    REPO_ROOT, LogSink, ToolchainInstall, VitisComponents,
    build_vitis_workspace, diagnostic_components, file_sha256, get_board, load_config_model, package_boot, platform_boot_files,
    program_jtag, run_vivado_action, select_toolchain,
)

SCHEMA_VERSION = 1
TEMPLATE_KINDS = ("diagnostics", "template")
EXPORT_MODES = (*TEMPLATE_KINDS, "sync")


@dataclass(frozen=True)
class ProjectRequest:
    mode: str
    directory: Path
    board: str | None = None
    name: str | None = None
    config: Path | None = None
    tool_version: str | None = None
    vivado_dir: Path | None = None
    vitis_dir: Path | None = None
    strict_version: bool = False
    skip_vitis: bool = False
    xsa: Path | None = None
    no_boot: bool = False


@dataclass(frozen=True)
class ProjectPaths:
    directory: Path
    board: str
    name: str
    repo_root: Path = REPO_ROOT
    template_kind: str = "diagnostics"
    saved_components: VitisComponents | None = None

    @cached_property
    def spec(self) -> dict:
        return get_board(self.board, self.repo_root)

    @cached_property
    def components(self) -> VitisComponents:
        if self.saved_components is not None:
            return self.saved_components
        if self.template_kind == "diagnostics":
            return diagnostic_components(self.spec)
        base = re.sub(r"[^A-Za-z0-9_]+", "_", self.name).strip("_")
        base = re.sub(r"_diagnostics", "_dev", base, flags=re.IGNORECASE)
        if not base or not base[0].isalpha():
            base = f"project_{base}".rstrip("_")
        return VitisComponents(f"{base}_platform", f"{base}_app", f"{base}_app.elf")

    @property
    def manifest(self) -> Path:
        return self.directory / "project.json"

    @property
    def config(self) -> Path:
        return self.directory / "config"

    @property
    def vivado(self) -> Path:
        return self.directory / "vivado"

    @property
    def hardware(self) -> Path:
        return self.directory / "hw"

    @property
    def vitis(self) -> Path:
        return self.directory / "vitis"

    @property
    def xpr(self) -> Path:
        return self.vivado / f"{self.name}.xpr"

    @property
    def pre_synth(self) -> Path:
        return self.hardware / f"{self.board}_pre_synth.xsa"

    @property
    def xsa(self) -> Path:
        return self.hardware / self.spec["xsa_name"]

    @property
    def bit(self) -> Path:
        return self.hardware / self.spec["bit_name"]

    @property
    def workspace(self) -> Path:
        return self.vitis / "workspace"

    @property
    def elf(self) -> Path:
        return self.vitis / self.components.elf_name

    @property
    def boot(self) -> Path:
        return self.vitis / "BOOT.BIN"

    @property
    def build_record(self) -> Path:
        return self.vitis / "build-record.json"

    def relative(self, path: Path) -> str:
        return path.relative_to(self.directory).as_posix()


@dataclass(frozen=True)
class ProjectResult:
    paths: ProjectPaths
    manifest: dict

    def sync_command(self) -> str:
        directory = str(self.paths.directory)
        quoted = "'" + directory.replace("'", "''") + "'" if os.name == "nt" else shlex.quote(directory)
        return f"uv run zynqmp project sync --dir {quoted}"


def project_name(directory: Path, explicit: str | None = None) -> str:
    name = explicit or re.sub(r"[^A-Za-z0-9_.-]+", "_", directory.name).strip(".-")
    if (
        not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", name)
        or name.endswith(".")
        or re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", name.split(".")[0])
    ):
        raise ValueError(f"Invalid Vivado project name: {name!r}. Use letters, digits, _, -, or dots.")
    return name


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _write_json(path: Path, data: dict) -> None:
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


@contextmanager
def _project_lock(directory: Path):
    # An OS file lock is released when the process dies, so an interrupted run can be retried.
    with (directory / ".zynqmp.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise RuntimeError(f"Another project command is using {directory}") from error
        yield


def open_project(directory: Path, *, repo_root: Path = REPO_ROOT) -> ProjectResult:
    directory = directory.expanduser().resolve()
    path = directory / "project.json"
    if not path.is_file():
        raise FileNotFoundError(f"Missing project manifest: {path}. Run project template or project diagnostics first.")
    manifest = _read_json(path)
    if not isinstance(manifest, dict) or manifest.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"Unsupported project manifest: {path}")
    board = manifest.get("board")
    if not isinstance(board, str):
        raise ValueError(f"Missing board ID in {path}")
    get_board(board, repo_root)
    if not isinstance(manifest.get("project_name"), str) or not manifest["project_name"]:
        raise ValueError(f"Missing project name in {path}")
    name = project_name(directory, manifest["project_name"])
    kind = manifest.setdefault("template_kind", "diagnostics")
    if kind not in TEMPLATE_KINDS:
        raise ValueError(f"Unknown template kind in {path}: {kind!r}")
    defaults = ProjectPaths(directory, board, name, repo_root, kind).components
    components = VitisComponents(**{
        key: manifest.setdefault(key, value) for key, value in asdict(defaults).items()
    })
    if kind == "template" and any("_diagnostics" in name.casefold() for name in components.arguments()):
        raise ValueError(f"Development project in {path} uses a diagnostic Vitis component name.")
    return ProjectResult(ProjectPaths(directory, board, name, repo_root, kind, components), manifest)


def _scaffold(project: ProjectPaths, request: ProjectRequest, repo_root: Path) -> ProjectResult:
    for managed in (project.config, project.vivado, project.hardware, project.vitis):
        if managed.exists() or managed.is_symlink():
            raise FileExistsError(f"{managed} already exists without a project.json. Choose another project directory.")
    root = repo_root / project.spec["template_dir"]
    model = load_config_model(project.board, repo_root)
    config = request.config.expanduser().resolve() if request.config is not None else None
    kconfig = model.load_config(config)
    source = repo_root / project.spec["vitis_dir"] / "src"
    with tempfile.TemporaryDirectory(dir=project.directory) as staging:
        staged_config = Path(staging) / "config"
        cfg = model.generate(
            kconfig, staged_config, config_path=staged_config / ".config", quiet=True, project_snapshot=True,
        )
        staged_vitis = Path(staging) / "vitis"
        staged_source = staged_vitis / "src"
        header = f"{project.board}_config.h"
        if project.template_kind == "diagnostics":
            shutil.copytree(source, staged_source)
        else:
            staged_source.mkdir(parents=True)
            shutil.copy2(source / "lscript.ld", staged_source / "lscript.ld")
            starter = Path(__file__).with_name("vitis_starter.c.in").read_text(encoding="utf-8")
            starter = (starter.replace("@CONFIG_HEADER@", header)
                       .replace("@CONFIG_PREFIX@", project.board.upper())
                       .replace("@PROJECT_NAME@", project.name))
            (staged_source / "main.c").write_text(starter, encoding="utf-8")
        shutil.copy2(staged_config / header, staged_source / header)
        staged_config.replace(project.config)
        staged_vitis.replace(project.vitis)
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "board": project.board,
        "project_name": project.name,
        "template_kind": project.template_kind,
        **asdict(project.components),
        "template_root": str(root),
        "config_id": cfg["CONFIG_ID"],
        "config_dir": project.relative(project.config),
        "vivado_dir": project.relative(project.vivado),
        "hw_dir": project.relative(project.hardware),
        "vitis_dir": project.relative(project.vitis),
        "xpr_path": project.relative(project.xpr),
        "xsa_path": None,
        "bit_path": None,
        "bitstream_included": False,
        "xsa_sha256": None,
        "bit_sha256": None,
        "vivado_version": None,
        "vitis_version": None,
        "vitis_status": "pending",
        "workspace_path": None,
        "elf_path": None,
        "boot_path": None,
    }
    _write_json(project.manifest, manifest)
    return ProjectResult(project, manifest)


def bitstream_member(archive: zipfile.ZipFile) -> zipfile.ZipInfo | None:
    members = [entry for entry in archive.infolist() if not entry.is_dir() and entry.filename.lower().endswith(".bit")]
    if len(members) > 1:
        raise ValueError("The XSA contains multiple bitstreams. Export a fixed XSA with one full bitstream.")
    if members and members[0].file_size == 0:
        raise ValueError("The XSA contains an empty bitstream.")
    return members[0] if members else None


def discover_xsa(project: ProjectPaths, explicit: Path | None = None) -> Path:
    if explicit is not None:
        path = explicit.expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"XSA not found: {path}")
        return path
    candidates = {
        path for folder in (project.hardware, project.vivado, project.directory)
        for path in folder.glob("*.xsa") if path.is_file()
    }
    candidates.update(path for path in project.vivado.glob("*.runs/impl_1/*.xsa") if path.is_file())
    candidates.update(path for path in project.vivado.glob("impl_1/*.xsa") if path.is_file())
    ordered = sorted(
        candidates, key=lambda path: (path.stat().st_mtime_ns, path == project.xsa, path.as_posix()), reverse=True,
    )
    for path in ordered:
        with zipfile.ZipFile(path) as archive:
            if bitstream_member(archive) is not None:
                return path
    if ordered:
        return ordered[0]
    raise FileNotFoundError(f"No XSA found in {project.directory}. Export hardware from Vivado first.")


def _invalidate_software(project: ProjectPaths, manifest: dict) -> None:
    manifest.update(vitis_status="pending", vitis_version=None, workspace_path=None, elf_path=None, boot_path=None)
    _write_json(project.manifest, manifest)
    for output in (project.build_record, project.elf, project.boot, project.vitis / "boot.bif"):
        output.unlink(missing_ok=True)


def _read_project_config(project: ProjectPaths, manifest: dict) -> dict:
    cfg = _read_json(project.config / "config.json")
    data = {key: value for key, value in cfg.items() if key != "CONFIG_ID"}
    digest = hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if cfg.get("CONFIG_ID") != digest or manifest["config_id"] != digest:
        raise ValueError(f"Configuration does not match {project.manifest}")
    return cfg


def _check_xsa_config(archive: zipfile.ZipFile, cfg: dict, source: Path) -> str | None:
    try:
        part = json.loads(archive.read("xsa.json"))["devices"][0]["part"]["name"]
        metadata = ElementTree.fromstring(archive.read("xsa.xml"))
        ps_modules = [
            ps
            for name in archive.namelist() if name.lower().endswith(".hwh")
            for ps in ElementTree.fromstring(archive.read(name)).iterfind(".//MODULE[@MODTYPE='zynq_ultra_ps_e']")
        ]
    except (IndexError, KeyError, TypeError, ElementTree.ParseError) as error:
        raise ValueError(f"Invalid XSA metadata: {source}") from error
    if part != cfg["PART"]:
        raise ValueError(f"XSA part {part} differs from this project's {cfg['PART']}: {source}")
    if len(ps_modules) != 1:
        raise ValueError(f"Expected one Zynq UltraScale+ processing system in {source}")
    params = {param.get("NAME"): param.get("VALUE") for param in ps_modules[0].findall("PARAMETERS/PARAMETER")}
    # Different DDR capacities can share a part number. Preserve the saved board geometry.
    row_count = "17" if cfg["DDR_TOTAL_BYTES"] == 8 * 2**30 else "16"
    if params.get("PSU__DDRC__ROW_ADDR_COUNT") != row_count or params.get("PSU__DDRC__BUS_WIDTH") != "64 Bit":
        raise ValueError(f"XSA DDR geometry differs from the saved board configuration: {source}")
    info = metadata.find("./GenAppInfo[@Name='Vivado']")
    return info.get("Version") if info is not None else None


def _publish_handoff(project: ProjectPaths, manifest: dict, source: Path, *, need_bit: bool) -> None:
    cfg = _read_project_config(project, manifest)
    project.hardware.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=project.hardware) as staging:
        xsa, bit = Path(staging) / project.xsa.name, Path(staging) / project.bit.name
        shutil.copy2(source, xsa)
        with zipfile.ZipFile(xsa) as archive:
            damaged = archive.testzip()
            if damaged is not None:
                raise ValueError(f"Invalid XSA {source}: damaged member {damaged}")
            member = bitstream_member(archive)
            if need_bit and member is None:
                raise ValueError(f"Vivado did not include a bitstream in {source}")
            vivado_version = _check_xsa_config(archive, cfg, source)
            if member is not None:
                with archive.open(member) as embedded, bit.open("wb") as out:
                    shutil.copyfileobj(embedded, out)

        _invalidate_software(project, manifest)
        xsa_sha = file_sha256(xsa)
        bit_sha = file_sha256(bit) if member is not None else None
        xsa.replace(project.xsa)
        if member is None:
            project.bit.unlink(missing_ok=True)
        else:
            bit.replace(project.bit)
        for name in ("config.json", "config.tcl", f"{project.board}_config.h", f"{project.board}-memory.dtsi"):
            shutil.copy2(project.config / name, project.hardware / name)
        (project.hardware / "config_id.txt").write_text(cfg["CONFIG_ID"] + "\n", encoding="utf-8")
        manifest.update(
            xsa_path=project.relative(project.xsa), xsa_sha256=xsa_sha,
            bit_path=project.relative(project.bit) if member is not None else None,
            bit_sha256=bit_sha, bitstream_included=member is not None,
            vivado_version=vivado_version or manifest["vivado_version"],
        )
        _write_json(project.manifest, manifest)


def _build_software(
    project: ProjectPaths, manifest: dict, install: ToolchainInstall, repo_root: Path,
    *, no_boot: bool, emit: LogSink,
) -> None:
    elf = build_vitis_workspace(
        project.board, install, repo_root / project.spec["vitis_dir"], project.hardware, project.workspace,
        source=project.vitis / "src", components=project.components, repo_root=repo_root, emit=emit,
    )
    platform = project.workspace / project.components.platform_name
    workspace_xsa = platform / "hw" / project.xsa.name
    if not workspace_xsa.is_file() or file_sha256(workspace_xsa) != manifest["xsa_sha256"]:
        raise RuntimeError(f"Vitis did not load the current XSA into {platform}")
    fsbl, pmufw = platform_boot_files(project.board, project.workspace, components=project.components)
    temporary = project.elf.with_suffix(".elf.tmp")
    shutil.copy2(elf, temporary)
    temporary.replace(project.elf)
    boot = None
    if manifest["bitstream_included"] and not no_boot:
        boot = package_boot(
            project.board, install, project.hardware, project.workspace, project.elf,
            components=project.components, repo_root=repo_root, emit=emit,
        )
    if file_sha256(project.xsa) != manifest["xsa_sha256"] or (
        manifest["bitstream_included"] and file_sha256(project.bit) != manifest["bit_sha256"]
    ):
        raise RuntimeError("Vivado hardware changed during the software build. Run project sync again.")
    record = {
        "config_id": manifest["config_id"],
        "xsa_sha256": manifest["xsa_sha256"],
        "bit_sha256": manifest["bit_sha256"],
        "elf_sha256": file_sha256(project.elf),
        "fsbl_sha256": file_sha256(fsbl),
        "pmufw_sha256": file_sha256(pmufw),
        "boot_sha256": file_sha256(boot) if boot is not None else None,
        "workspace": project.relative(project.workspace),
        "vitis_version": install.version,
    }
    _write_json(project.build_record, record)
    manifest.update(
        vitis_status="ready",
        vitis_version=install.version,
        workspace_path=project.relative(project.workspace),
        elf_path=project.relative(project.elf),
        boot_path=project.relative(boot) if boot is not None else None,
    )
    _write_json(project.manifest, manifest)


def run_project(
    request: ProjectRequest, emit: LogSink = print, *, repo_root: Path = REPO_ROOT,
) -> ProjectResult:
    mode = request.mode
    if mode not in (*EXPORT_MODES, "init", "build", "full"):
        raise ValueError(f"Unsupported project mode: {mode}")
    full_build = mode in ("diagnostics", "build", "full")
    initialize = mode in ("template", "init")
    directory = request.directory.expanduser().resolve()
    if mode == "sync":
        open_project(directory, repo_root=repo_root)
    else:
        created_dir = not directory.exists()
        directory.mkdir(parents=True, exist_ok=True)
        if created_dir:
            emit(f"Created target directory: {directory}")

    with _project_lock(directory):
        if (directory / "project.json").exists() or mode == "sync":
            result = open_project(directory, repo_root=repo_root)
            project, manifest = result.paths, result.manifest
            if request.board is not None and request.board != project.board:
                raise ValueError(f"{directory} is a {project.board} project.")
            if request.name and request.name != project.name:
                raise ValueError(f"{directory} already uses project name {project.name}.")
            if mode in TEMPLATE_KINDS and project.template_kind != mode:
                raise ValueError(
                    f"{directory} already uses the {project.template_kind} template. Choose a new directory for {mode}."
                )
            if request.config is not None and mode != "sync":
                model = load_config_model(project.board, repo_root)
                cfg = model.values(model.load_config(request.config.expanduser().resolve()))
                if cfg["CONFIG_ID"] != manifest["config_id"]:
                    raise ValueError(f"{directory} has a different configuration. Choose a new directory.")
        else:
            if request.board is None:
                raise ValueError("Select the board for the new project.")
            project = ProjectPaths(
                directory, request.board, project_name(directory, request.name), repo_root,
                "diagnostics" if full_build else "template",
            )
            result = _scaffold(project, request, repo_root)
            manifest = result.manifest

        vitis = None
        if not initialize or not request.skip_vitis:
            version = request.tool_version
            if mode == "sync" and version is None and not os.environ.get("ZYNQMP_VITIS_VERSION"):
                version = manifest["vitis_version"]
            try:
                vitis = select_toolchain(
                    "Vitis", tool_dir=request.vitis_dir, tool_version=version, require_xsct=True,
                )
            except FileNotFoundError as error:
                if not initialize or request.vitis_dir is not None:
                    raise
                emit(f"{error} Vitis initialization skipped. Run project sync after installing Vitis Classic.")
        if full_build and vitis is not None and not vitis.has_bootgen and not request.no_boot:
            raise FileNotFoundError(f"bootgen not found in {vitis.root / 'bin'}")

        if full_build or (initialize and not (
            project.xpr.is_file() and (project.vivado / "export_hw.tcl").is_file() and project.pre_synth.is_file()
        )):
            vivado = select_toolchain("Vivado", tool_dir=request.vivado_dir, tool_version=request.tool_version)
            if full_build:
                _invalidate_software(project, manifest)
            emit(f"Starting Vivado {vivado.version} for {project.name} ({mode})")
            run_vivado_action(
                project.board, "bitstream" if full_build else "project",
                config_dir=project.config, project_dir=directory, project_name=project.name,
                strict_version=request.strict_version, install=vivado, repo_root=repo_root, emit=emit,
            )
            manifest["vivado_version"] = vivado.version
        if not project.xpr.is_file() or not (project.vivado / "export_hw.tcl").is_file():
            raise FileNotFoundError(f"Vivado project is incomplete in {project.vivado}. Run project template first.")

        if initialize and vitis is None and manifest["vitis_status"] == "ready":
            return result
        xsa = project.xsa if full_build else discover_xsa(project, request.xsa)
        emit(f"Using hardware specification: {xsa}")
        _publish_handoff(project, manifest, xsa, need_bit=full_build)
        if vitis is not None:
            emit(f"Starting Vitis {vitis.version} in {project.workspace}")
            try:
                _build_software(project, manifest, vitis, repo_root, no_boot=request.no_boot, emit=emit)
            except (OSError, RuntimeError):
                _invalidate_software(project, manifest)
                raise
        else:
            manifest["vitis_status"] = "skipped" if request.skip_vitis else "unavailable"
            _write_json(project.manifest, manifest)
        if not manifest["bitstream_included"]:
            emit("The XSA has no bitstream. Generate the Vivado bitstream and sync to enable PL programming and BOOT.BIN.")
        return result


def run_project_jtag(
    directory: Path, *, server: str, cable: str, vitis_dir: Path | None = None, tool_version: str | None = None,
    repo_root: Path = REPO_ROOT,
) -> Path:
    project = open_project(directory, repo_root=repo_root).paths
    with _project_lock(project.directory):
        result = open_project(directory, repo_root=repo_root)
        project, manifest = result.paths, result.manifest
        if not manifest["bitstream_included"]:
            raise RuntimeError("This project has no bitstream. Generate it in Vivado and run project sync before JTAG.")
        if manifest["vitis_status"] != "ready" or not project.build_record.is_file():
            raise RuntimeError("This project's Vitis build is incomplete. Run project sync before JTAG.")
        record = _read_json(project.build_record)
        fsbl, pmufw = platform_boot_files(project.board, project.workspace, components=project.components)
        hashes = {
            "xsa_sha256": project.xsa, "bit_sha256": project.bit, "elf_sha256": project.elf,
            "fsbl_sha256": fsbl, "pmufw_sha256": pmufw,
        }
        if (
            manifest["config_id"] != record["config_id"]
            or any(manifest[key] != record[key] for key in ("xsa_sha256", "bit_sha256"))
            or any(not path.is_file() or file_sha256(path) != record.get(key) for key, path in hashes.items())
        ):
            raise RuntimeError("Project hardware or Vitis files have changed. Run project sync before JTAG.")
        version = tool_version or (None if os.environ.get("ZYNQMP_VITIS_VERSION") else record["vitis_version"])
        install = select_toolchain("Vitis", tool_dir=vitis_dir, tool_version=version, require_xsct=True)
        return program_jtag(
            install, repo_root / project.spec["vitis_dir"], project.hardware, project.workspace, server, cable,
            components=project.components, xsa_name=project.spec["xsa_name"], bit_name=project.spec["bit_name"],
        )
