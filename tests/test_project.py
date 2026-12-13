"""Exercise the project CLI and hardware handoff without vendor tools."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import zynqmp
from zynqmp_host import REPO_ROOT, ToolchainInstall, discover_boards, file_sha256, get_board
from zynqmp_project import (
    ProjectPaths, ProjectRequest, ProjectResult, bitstream_member, discover_xsa, open_project,
    run_project, run_project_jtag,
)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


class ProjectCLI(unittest.TestCase):
    def test_uv_entrypoints_from_root_and_board_projects(self):
        uv = os.environ.get("UV") or shutil.which("uv")
        self.assertIsNotNone(uv)
        invocations = [
            (["zynqmp", "toolchains"], "Vivado"),
            (["zynqmp", "project", "--help"], "{diagnostics,build,full,template,init,sync,jtag,serial}"),
        ]
        for board in discover_boards():
            invocations.extend((
                ([f"{board}-config", "--lang", "en", "--help"], f"usage: {board}-config"),
                (["--project", f"{board}_template", f"{board}-config", "--lang", "en", "--help"],
                 f"usage: {board}-config"),
            ))
        for args, expected in invocations:
            with self.subTest(args=args):
                result = subprocess.run([uv, "run", *args], cwd=REPO_ROOT, capture_output=True, text=True, encoding="utf-8")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(expected, result.stdout)

    def test_project_dispatch_for_both_boards_and_build_aliases(self):
        directory = Path("a project")
        for board in discover_boards():
            paths = ProjectPaths(directory, board, "demo")
            result = ProjectResult(paths, dict(workspace_path=None, elf_path=None, boot_path=None))
            for mode in ("template", "init", "diagnostics", "build", "full", "sync"):
                with self.subTest(board=board, mode=mode), redirect_stdout(StringIO()), patch(
                    "zynqmp.run_project", return_value=result,
                ) as run:
                    if mode == "sync":
                        args = ["--xsa", "another.xsa", "--no-boot"]
                    else:
                        args = [board, "--name", "demo", "--config", "saved.config"]
                        if mode in ("template", "init"):
                            args.append("--skip-vitis")
                    self.assertEqual(zynqmp.main([
                        "project", mode, *args, "--dir", str(directory), "--tool-version", "2023.1",
                    ]), 0)
                    request = run.call_args.args[0]
                    self.assertEqual((request.mode, request.directory, request.tool_version), (mode, directory, "2023.1"))
                    if mode == "sync":
                        self.assertEqual(request.xsa, Path("another.xsa"))
                        self.assertTrue(request.no_boot)
                    else:
                        self.assertEqual((request.board, request.name, request.config), (board, "demo", Path("saved.config")))
                        self.assertEqual(request.skip_vitis, mode in ("template", "init"))

    def test_jtag_and_serial_dispatch_use_the_project(self):
        directory = Path("board project")
        for board in discover_boards():
            with self.subTest(board=board), redirect_stdout(StringIO()), patch(
                "zynqmp.run_project_jtag", return_value=directory / "vitis",
            ) as jtag:
                self.assertEqual(zynqmp.main(["project", "jtag", "--dir", str(directory), "--cable", "*board*"]), 0)
                jtag.assert_called_once_with(directory, server="tcp:127.0.0.1:3121", cable="*board*",
                                             vitis_dir=None, tool_version=None, repo_root=REPO_ROOT)
                jtag.reset_mock()
                project = ProjectPaths(directory, board, "demo")
                with patch("zynqmp.open_project", return_value=ProjectResult(project, {})), patch(
                    "zynqmp.capture_serial", return_value=0,
                ) as serial:
                    self.assertEqual(zynqmp.main([
                        "project", "serial", "--dir", str(directory), "--console", "/dev/ttyUSB0", "--jtag",
                    ]), 0)
                self.assertEqual(serial.call_args.args[0], board)
                self.assertEqual(serial.call_args.args[1].console, "/dev/ttyUSB0")
                self.assertEqual(serial.call_args.kwargs["hw_dir"], project.hardware)
                self.assertEqual(serial.call_args.kwargs["default_output"], project.vitis)
                serial.call_args.kwargs["download"]()
                self.assertEqual(jtag.call_args.args, (directory,))


class ProjectLifecycle(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="zynqmp test 项目 ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.log = []
        self.vivado = ToolchainInstall("Vivado", "2023.1", self.root / "Vivado", "test")
        self.vitis = ToolchainInstall("Vitis", "2023.1", self.root / "Vitis", "test", has_xsct=True, has_bootgen=True)
        self.select = self.start_patch(
            "select_toolchain", side_effect=lambda product, **_: self.vivado if product == "Vivado" else self.vitis,
        )
        self.build_hw = self.start_patch("run_vivado_action", side_effect=self.fake_vivado)
        self.build_sw = self.start_patch("build_vitis_workspace", side_effect=self.fake_vitis)
        self.bootgen = self.start_patch("package_boot", side_effect=self.fake_bootgen)
        self.jtag = self.start_patch("program_jtag", side_effect=lambda install, root, hw, ws, server, cable, **kw: ws.parent)

    def start_patch(self, name, **kwargs):
        mock = patch(f"zynqmp_project.{name}", **kwargs)
        self.addCleanup(mock.stop)
        return mock.start()

    def xsa(self, board, path, *, bit=None, fz5c=False, version="2023.1"):
        parts = {"fz5": "xczu5ev-sfvc784-1-i", "axu4ev": "xczu4ev-sfvc784-2-i"}
        rows = "17" if board == "fz5" and not fz5c else "16"
        path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("xsa.json", json.dumps({"devices": [{"part": {"name": parts[board]}}]}))
            archive.writestr("xsa.xml", f'<Root><GenAppInfo Name="Vivado" Version="{version}"/></Root>')
            archive.writestr("interconnect.hwh", "<ROOT/>")
            archive.writestr("system.hwh", (
                '<ROOT><MODULE MODTYPE="zynq_ultra_ps_e"><PARAMETERS>'
                f'<PARAMETER NAME="PSU__DDRC__ROW_ADDR_COUNT" VALUE="{rows}"/>'
                '<PARAMETER NAME="PSU__DDRC__BUS_WIDTH" VALUE="64 Bit"/>'
                '</PARAMETERS></MODULE></ROOT>'
            ))
            if bit is not None:
                archive.writestr("../nested/router.bit", bit)
        return path

    def fake_vivado(self, board, action, *, config_dir, project_dir, project_name, emit, **_):
        project = ProjectPaths(project_dir, board, project_name)
        project.vivado.mkdir(parents=True, exist_ok=True)
        project.hardware.mkdir(exist_ok=True)
        project.xpr.touch()
        (project.vivado / "export_hw.tcl").touch()
        for file in config_dir.iterdir():
            if file.name != ".config":
                shutil.copy2(file, project.hardware / file.name)
        cfg = read_json(config_dir / "config.json")
        (project.hardware / "config_id.txt").write_text(cfg["CONFIG_ID"], encoding="utf-8")
        self.xsa(board, project.pre_synth, fz5c=cfg.get("BOARD_NAME") == "FZ5C")
        if action == "bitstream":
            self.xsa(board, project.xsa, bit=b"route result", fz5c=cfg.get("BOARD_NAME") == "FZ5C")
            project.bit.write_bytes(b"separate file can never override the embedded bitstream")
        emit("Vivado live output")

    def fake_vitis(self, board, install, vitis_root, hw, ws, *, source, components, repo_root, emit):
        spec = get_board(board, repo_root)
        platform = ws / components.platform_name
        platform_xsa = platform / "hw" / spec["xsa_name"]
        platform_xsa.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(hw / spec["xsa_name"], platform_xsa)
        boot_dir = platform / "export" / platform.name / "sw" / platform.name / "boot"
        boot_dir.mkdir(parents=True, exist_ok=True)
        (boot_dir / "fsbl.elf").write_bytes(b"fsbl")
        (boot_dir / "pmufw.elf").write_bytes(b"pmufw")
        elf = ws / components.app_name / "Debug" / components.elf_name
        elf.parent.mkdir(parents=True, exist_ok=True)
        elf.write_bytes((source / "main.c").read_bytes())
        emit("Vitis live output")
        return elf

    def fake_bootgen(self, board, install, hw, workspace, elf, *, components, repo_root, emit):
        boot = elf.parent / "BOOT.BIN"
        boot.write_bytes((hw / get_board(board, repo_root)["bit_name"]).read_bytes())
        emit("bootgen live output")
        return boot

    def test_init_and_sync_extract_exact_bit_and_keep_sources_for_both_boards(self):
        for board in discover_boards():
            with self.subTest(board=board):
                result = run_project(ProjectRequest("template", self.root / board, board, "demo"), self.log.append)
                project, manifest = result.paths, result.manifest
                self.assertEqual(manifest["template_kind"], "template")
                self.assertEqual(project.components.arguments(), ("demo_platform", "demo_app", "demo_app.elf"))
                self.assertEqual(manifest["config_id"], read_json(project.config / "config.json")["CONFIG_ID"])
                self.assertTrue((project.config / ".config").exists())
                self.assertTrue(project.xpr.exists() and (project.vivado / "export_hw.tcl").exists())
                self.assertEqual(project.xsa.read_bytes(), project.pre_synth.read_bytes())
                self.assertEqual(manifest["xsa_path"], f"hw/{board}_system.xsa")
                self.assertFalse(manifest["bitstream_included"])
                self.assertTrue(project.elf.exists() and project.workspace.exists())
                self.assertFalse(project.bit.exists() or project.boot.exists())
                self.assertIn("Vivado live output", self.log)
                self.assertIn("Vitis live output", self.log)

                marker = project.workspace / "keep_me"
                marker.touch()
                src = project.vitis / "src" / "main.c"
                self.assertEqual({path.name for path in src.parent.iterdir()}, {"main.c", "lscript.ld", f"{board}_config.h"})
                self.assertIn("run_application", src.read_text(encoding="utf-8"))
                self.assertNotIn("test_options.h", src.read_text(encoding="utf-8"))
                src.write_bytes(b"/* user edit */")
                external = self.xsa(board, self.root / f"{board} latest.xsa", bit=b"new embedded data", version="2024.1")
                (project.hardware / "stale.bit").write_bytes(b"stale")
                synced = run_project(ProjectRequest("sync", project.directory, xsa=external), self.log.append)
                self.assertEqual(synced.manifest["vivado_version"], "2024.1")
                self.assertTrue(synced.manifest["bitstream_included"])
                self.assertEqual(project.xsa.read_bytes(), external.read_bytes())
                self.assertEqual(project.bit.read_bytes(), b"new embedded data")
                self.assertEqual(project.boot.read_bytes(), project.bit.read_bytes())
                self.assertTrue(marker.exists())
                self.assertEqual(src.read_bytes(), b"/* user edit */")
                self.assertEqual(project.elf.read_bytes(), src.read_bytes())
                record = read_json(project.build_record)
                for key, path in (("xsa_sha256", project.xsa), ("bit_sha256", project.bit), ("elf_sha256", project.elf)):
                    self.assertEqual(record[key], file_sha256(path))
                self.assertEqual(synced.manifest["bit_sha256"], record["bit_sha256"])
                self.assertEqual(synced.manifest["xsa_sha256"], record["xsa_sha256"])
                self.assertEqual(run_project_jtag(project.directory, server="tcp:somewhere:3121", cable="*"), project.vitis)
                self.assertEqual(self.jtag.call_args.args[2:4], (project.hardware, project.workspace))
                self.assertEqual(self.jtag.call_args.kwargs["components"], project.components)
                self.assertEqual(self.bootgen.call_args.kwargs["components"], project.components)
                project.bit.write_bytes(b"wrong")
                with self.assertRaisesRegex(RuntimeError, "changed"):
                    run_project_jtag(project.directory, server="tcp:somewhere:3121", cable="*")

    def test_full_uses_vivado_output_and_no_boot_sync_removes_old_image(self):
        for board in discover_boards():
            with self.subTest(board=board):
                result = run_project(ProjectRequest("diagnostics", self.root / board, board), self.log.append)
                project = result.paths
                self.assertEqual(result.manifest["template_kind"], "diagnostics")
                self.assertEqual(project.components.app_name, f"{board}_diagnostics")
                self.assertTrue((project.vitis / "src/test_options.h").is_file())
                expected = b"route result"
                self.assertEqual(self.build_hw.call_args.args, (board, "bitstream"))
                self.assertEqual(project.boot.read_bytes(), expected)
                self.assertEqual(project.bit.read_bytes(), expected)
                run_project(ProjectRequest("sync", project.directory, no_boot=True), self.log.append)
                self.assertTrue(project.bit.is_file())
                self.assertFalse(project.boot.exists())
                self.assertIsNone(open_project(project.directory).manifest["boot_path"])
                run_project(ProjectRequest("sync", project.directory, xsa=project.pre_synth), self.log.append)
                self.assertFalse(project.bit.exists())
                self.assertFalse(open_project(project.directory).manifest["bitstream_included"])
                with self.assertRaisesRegex(RuntimeError, "no bitstream"):
                    run_project_jtag(project.directory, server="tcp:somewhere:3121", cable="*")

    def test_legacy_aliases_rebuild_without_changing_project_kind_or_sources(self):
        template = self.root / "app-dev"
        project = run_project(ProjectRequest("init", template, "fz5", "19.edge_Diagnostics"), self.log.append).paths
        self.assertEqual(project.template_kind, "template")
        self.assertEqual(project.components.arguments(),
                         ("project_19_edge_dev_platform", "project_19_edge_dev_app", "project_19_edge_dev_app.elf"))
        source = project.vitis / "src/main.c"
        source.write_bytes(b"/* keep this */")
        rebuilt = run_project(ProjectRequest("build", template), self.log.append)
        self.assertEqual(rebuilt.paths.components, project.components)
        self.assertEqual(rebuilt.manifest["template_kind"], "template")
        self.assertEqual(source.read_bytes(), b"/* keep this */")
        self.assertTrue(project.boot.is_file())
        with self.assertRaisesRegex(ValueError, "Choose a new directory"):
            run_project(ProjectRequest("diagnostics", template), self.log.append)

        old = run_project(ProjectRequest("full", self.root / "old", "axu4ev"), self.log.append).paths
        saved = read_json(old.manifest)
        for key in ("template_kind", "platform_name", "app_name", "elf_name"):
            saved.pop(key)
        old.manifest.write_text(json.dumps(saved), encoding="utf-8")
        synced = run_project(ProjectRequest("sync", old.directory), self.log.append)
        self.assertEqual(synced.paths.components, old.components)
        self.assertEqual(synced.manifest["template_kind"], "diagnostics")
        self.assertEqual(read_json(old.manifest)["elf_name"], "axu4ev_diagnostics.elf")
        self.assertTrue(old.boot.is_file())

    def test_discovery_prefers_full_and_searches_impl_vivado_hw_and_project_root(self):
        project = ProjectPaths(self.root / "new", "fz5", "demo")
        pre = self.xsa("fz5", project.pre_synth)
        os.utime(pre, (500, 500))
        self.assertEqual(discover_xsa(project), pre)
        folders = (project.hardware, project.vivado, project.directory, project.vivado / "demo.runs" / "impl_1")
        for index, folder in enumerate(folders):
            current = self.xsa("fz5", folder / f"{index}.xsa", bit=bytes([index]))
            os.utime(current, (100 + index, 100 + index))
            self.assertEqual(discover_xsa(project), current)
        self.assertEqual(discover_xsa(project, pre), pre)
        with self.assertRaises(FileNotFoundError):
            discover_xsa(project, project.directory / "missing.xsa")

    def test_invalid_new_handoff_preserves_existing_project(self):
        project = run_project(ProjectRequest("full", self.root / "fz5", "fz5"), self.log.append).paths
        baseline = {path: path.read_bytes() for path in (project.xsa, project.bit, project.boot, project.manifest)}
        wrong_part = self.xsa("axu4ev", self.root / "wrong.xsa", bit=b"new")
        wrong_ddr = self.xsa("fz5", self.root / "other_fz5.xsa", bit=b"new", fz5c=True)
        bad_archive = self.root / "damaged.xsa"
        bad_archive.write_bytes(b"not a zip")
        for path, error in ((wrong_part, ValueError), (wrong_ddr, ValueError), (bad_archive, zipfile.BadZipFile)):
            with self.subTest(path=path), self.assertRaises(error):
                run_project(ProjectRequest("sync", project.directory, xsa=path), self.log.append)
            self.assertEqual({path: path.read_bytes() for path in baseline}, baseline)

    def test_failed_software_build_clears_old_outputs_and_can_retry(self):
        project = run_project(ProjectRequest("full", self.root / "axu4ev", "axu4ev"), self.log.append).paths
        marker = project.workspace / "keep_me"
        marker.touch()
        new_xsa = self.xsa(project.board, self.root / "new.xsa", bit=b"new bit")
        self.build_sw.side_effect = RuntimeError("simulated XSCT failure")
        request = ProjectRequest("sync", project.directory, xsa=new_xsa)
        with self.assertRaisesRegex(RuntimeError, "simulated XSCT failure"):
            run_project(request, self.log.append)
        self.assertFalse(project.elf.exists() or project.boot.exists() or project.build_record.exists())
        self.assertEqual(open_project(project.directory).manifest["vitis_status"], "pending")
        self.assertEqual(project.bit.read_bytes(), b"new bit")
        self.build_sw.side_effect = self.fake_vitis
        run_project(request, self.log.append)
        self.assertTrue(marker.exists())
        self.assertEqual(project.boot.read_bytes(), b"new bit")

    def test_init_can_skip_vitis_or_detect_that_it_is_unavailable(self):
        self.select.side_effect = [self.vivado, FileNotFoundError("No XSCT"), self.vivado]
        skipped = run_project(ProjectRequest("init", self.root / "only_hw", "fz5", skip_vitis=True), self.log.append)
        missing = run_project(ProjectRequest("init", self.root / "no_xsct", "axu4ev"), self.log.append)
        self.assertEqual(skipped.manifest["vitis_status"], "skipped")
        self.assertEqual(missing.manifest["vitis_status"], "unavailable")
        self.assertTrue(skipped.paths.xsa.exists() and missing.paths.xsa.exists())
        self.assertFalse(skipped.paths.workspace.exists() or missing.paths.workspace.exists())
        self.build_sw.assert_not_called()

    def test_zip_with_ambiguous_or_empty_bitstream_is_rejected(self):
        for bits, error in (({"empty.bit": b""}, "empty"), ({"a.bit": b"a", "b.bit": b"b"}, "multiple")):
            with self.subTest(bits=bits):
                path = self.root / "archive.xsa"
                with zipfile.ZipFile(path, "w") as archive:
                    for name, content in bits.items():
                        archive.writestr(name, content)
                with zipfile.ZipFile(path) as archive, self.assertRaisesRegex(ValueError, error):
                    bitstream_member(archive)
