"""Cross-platform toolchain discovery, multi-version selection, and Tcl safety tests."""
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import zynqmp_host as host  # noqa: E402

try:
    import tkinter
except ImportError:
    tkinter = None
else:
    try:
        tkinter.Tcl()
    except tkinter.TclError:
        tkinter = None


def _make_fake_install(root: Path, product: str, *, is_windows: bool, with_xsct: bool = True, with_bootgen: bool = True) -> None:
    suffix = ".bat" if is_windows else ""
    bin_dir = root / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    if product == "Vivado":
        (bin_dir / f"vivado{suffix}").write_text("", encoding="utf-8")
    else:
        (bin_dir / f"vitis{suffix}").write_text("", encoding="utf-8")
        if with_xsct:
            (bin_dir / f"xsct{suffix}").write_text("", encoding="utf-8")
    if with_bootgen:
        (bin_dir / f"bootgen{suffix}").write_text("", encoding="utf-8")


class ToolchainDiscoveryTests(unittest.TestCase):
    def test_discovers_both_standard_and_amd_layouts_on_linux_and_windows(self):
        for is_win in (False, True):
            with self.subTest(is_windows=is_win), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp) / "Xilinx"
                v2023 = base / "Vivado" / "2023.1"
                v2024 = base / "Vivado" / "2024.1"
                v2025 = base / "2025.1" / "Vivado"
                t2023 = base / "Vitis" / "2023.1"
                t2025 = base / "2025.1" / "Vitis"
                _make_fake_install(v2023, "Vivado", is_windows=is_win)
                _make_fake_install(v2024, "Vivado", is_windows=is_win)
                _make_fake_install(v2025, "Vivado", is_windows=is_win)
                _make_fake_install(t2023, "Vitis", is_windows=is_win, with_xsct=True)
                _make_fake_install(t2025, "Vitis", is_windows=is_win, with_xsct=False)

                installs = host.discover_toolchains(env={}, search_bases=[base], is_windows=is_win)
                vivados = [i for i in installs if i.product == "Vivado"]
                vitises = [i for i in installs if i.product == "Vitis"]

                self.assertEqual([i.version for i in vivados], ["2023.1", "2025.1", "2024.1"])
                self.assertTrue(vivados[0].is_validated)
                self.assertFalse(vivados[1].is_validated)
                self.assertEqual([(i.version, i.has_xsct) for i in vitises], [("2023.1", True), ("2025.1", False)])

                chosen_default = host.select_toolchain("Vivado", env={}, search_bases=[base], is_windows=is_win)
                self.assertEqual(chosen_default.version, "2023.1")

                chosen_2024 = host.select_toolchain("Vivado", tool_version="2024.1", env={}, search_bases=[base], is_windows=is_win)
                self.assertEqual(chosen_2024.root, v2024)

                listing = host.format_toolchains(installs)
                self.assertIn("2023.1", listing)
                self.assertIn("2025.1", listing)
                self.assertIn("validated", listing)

    def test_explicit_dir_and_env_override_discovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "AMD"
            v2023 = base / "Vivado" / "2023.1"
            v2024 = base / "Vivado" / "2024.2"
            _make_fake_install(v2023, "Vivado", is_windows=False)
            _make_fake_install(v2024, "Vivado", is_windows=False)

            chosen_env = host.select_toolchain("Vivado", env={"XILINX_VIVADO": str(v2024)}, search_bases=[base], is_windows=False)
            self.assertEqual(chosen_env.version, "2024.2")

            chosen_explicit = host.select_toolchain(
                "Vivado",
                tool_dir=v2023,
                env={"XILINX_VIVADO": str(v2024)},
                search_bases=[base],
                is_windows=False,
            )
            self.assertEqual(chosen_explicit.version, "2023.1")

            with self.assertRaises(FileNotFoundError):
                host.select_toolchain("Vivado", tool_version="2099.1", env={}, search_bases=[base], is_windows=False)

    def test_path_only_install_and_classic_vitis_selection(self):
        for windows in (False, True):
            with self.subTest(windows=windows), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp).resolve()
                classic = base / "Vitis" / "2024.1"
                unified = base / "Vitis" / "2025.1"
                _make_fake_install(classic, "Vitis", is_windows=windows)
                _make_fake_install(unified, "Vitis", is_windows=windows, with_xsct=False)
                suffix = ".bat" if windows else ""
                xsct = classic / "bin" / f"xsct{suffix}"
                with patch.dict(os.environ, {}, clear=True), patch(
                    "zynqmp_host.shutil.which", side_effect=lambda name: str(xsct) if name.startswith("xsct") else None,
                ):
                    self.assertEqual(
                        host.select_toolchain("Vitis", search_bases=[], is_windows=windows, require_xsct=True).root, classic,
                    )
                with self.assertRaisesRegex(FileNotFoundError, "classic xsct"):
                    host.select_toolchain("Vitis", tool_dir=unified, is_windows=windows, require_xsct=True)

    def test_vivado_receives_uv_interpreter_and_external_project_arguments(self):
        install = host.ToolchainInstall("Vivado", "2023.1", Path("test Vivado"), "test")
        for board in host.discover_boards():
            with self.subTest(board=board), tempfile.TemporaryDirectory(prefix="project path ") as tmp, patch.dict(
                os.environ, {f"{board.upper()}_PYTHON": "foreign python"},
            ), patch("zynqmp_host.run_command_tee", return_value=0) as run:
                path = Path(tmp).resolve()
                host.run_vivado_action(board, "project", config_dir=path / "config", project_dir=path,
                                       project_name="test_name", install=install)
                env = run.call_args.kwargs["env"]
                self.assertEqual(env[f"{board.upper()}_PYTHON"], sys.executable)
                self.assertEqual(env["ZYNQMP_PROJECT_DIR"], str(path))
                self.assertEqual(env["ZYNQMP_PROJECT_NAME"], "test_name")
                self.assertEqual(run.call_args.kwargs["cwd"], path)
                self.assertIn(str(path / "config"), run.call_args.args[0])

    def test_vivado_preloads_libudev_for_the_linux_2023_1_bitstream_build(self):
        board = next(iter(host.discover_boards()))
        scenarios = (
            ("linux", "2023.1", "bitstream", "other.so", "libudev.so.1 other.so"),
            ("linux", "2023.1", "bitstream", "/lib/libudev.so.1:other.so", "/lib/libudev.so.1:other.so"),
            ("linux", "2023.1", "project", "other.so", "other.so"),
            ("linux", "2024.1", "bitstream", "other.so", "other.so"),
            ("win32", "2023.1", "bitstream", "other.so", "other.so"),
        )
        with tempfile.TemporaryDirectory() as tmp, patch("zynqmp_host.find_library", return_value="libudev.so.1"), patch(
            "zynqmp_host.run_command_tee", return_value=0,
        ) as run:
            for platform, version, mode, existing, expected in scenarios:
                with self.subTest(platform=platform, version=version, mode=mode), patch(
                    "zynqmp_host.sys.platform", platform,
                ), patch.dict(os.environ, {"LD_PRELOAD": existing}):
                    install = host.ToolchainInstall("Vivado", version, Path("test Vivado"), "test")
                    host.run_vivado_action(board, mode, project_dir=Path(tmp), install=install, emit=lambda _: None)
                    self.assertEqual(run.call_args.kwargs["env"]["LD_PRELOAD"], expected)

    def test_tool_output_streams_stdout_and_stderr_and_keeps_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            lines = []
            code = host.run_command_tee([
                *host.uv_python(), "-c",
                "import sys; print('progress', flush=True); print('diagnostic', file=sys.stderr); sys.exit(7)",
            ], cwd=path, env=os.environ.copy(), log_path=path / "run.log", emit=lines.append)
            self.assertEqual(code, 7)
            self.assertEqual(lines, ["progress", "diagnostic"])
            self.assertEqual((path / "run.log").read_text(encoding="utf-8").splitlines(), lines)

    def test_linux_jtag_uses_xsct_without_a_display(self):
        install = host.ToolchainInstall("Vitis", "2023.1", Path("test Vitis"), "test", has_xsct=True)
        for platform, launcher, options in (("linux", "xsct", ["-nodisp"]), ("win32", "xsct.bat", [])):
            with self.subTest(platform=platform), patch("zynqmp_host.sys.platform", platform), patch(
                "zynqmp_host.run_command_tee", return_value=0,
            ) as run:
                cmd = [launcher, "run_jtag.tcl", "hardware directory", "workspace directory"]
                host.run_xsct(install, cmd, Path("output/jtag.log"), "JTAG download")
                self.assertEqual(run.call_args.args[0], [launcher, *options, *cmd[1:]])

    def test_linux_vitis_workspace_build_can_use_the_xsct_virtual_display(self):
        install = host.ToolchainInstall("Vitis", "2023.1", Path("test Vitis"), "test", has_xsct=True)
        cmd = ["xsct", "create_workspace.tcl", "hardware directory", "workspace directory"]
        with patch("zynqmp_host.sys.platform", "linux"), patch("zynqmp_host._clean_tool_env", return_value={"PATH": "test"}), patch(
            "zynqmp_host.shutil.which", side_effect=[None, "/usr/bin/Xvfb"],
        ), patch("zynqmp_host.run_command_tee", return_value=0) as run:
            with self.assertRaisesRegex(FileNotFoundError, "Xvfb on PATH"):
                host.run_xsct(install, cmd, Path("output/vitis-build.log"), "build", needs_display=True)
            run.assert_not_called()
            host.run_xsct(install, cmd, Path("output/vitis-build.log"), "build", needs_display=True)
            self.assertEqual(run.call_args.args[0], cmd)


@unittest.skipIf(tkinter is None, "Optional Tcl interpreter not installed")
class TclVersionAndPythonTests(unittest.TestCase):
    def test_project_lib_warns_by_default_and_errors_when_strict(self):
        for template in ("fz5_template", "axu4ev_template"):
            with self.subTest(template=template):
                tcl = tkinter.Tcl()
                tcl.eval("proc version {arg} { return 2024.1 }")
                tcl.eval(f"source {{{(REPO_ROOT / template / 'tcl/project_lib.tcl').as_posix()}}}")
                ns = "fz5" if template == "fz5_template" else "axu4ev"
                # With ZYNQMP_STRICT_VERSION=1, mismatch fails immediately at version check.
                tcl.eval("set ::env(ZYNQMP_STRICT_VERSION) 1")
                with self.assertRaisesRegex(tkinter.TclError, "ZYNQMP_STRICT_VERSION=1"):
                    tcl.eval(f"::{ns}::initialize")
                # Without strict mode, version check passes and proceeds to configuration load.
                tcl.eval("unset -nocomplain ::env(ZYNQMP_STRICT_VERSION)")
                out = tcl.eval(
                    f"catch {{::{ns}::initialize {{nonexistent-dir}}}} msg; set msg"
                )
                self.assertIn("Missing", out)

    def test_external_initialization_keeps_local_constraints_and_template_snapshots_intact(self):
        for board in host.discover_boards():
            with self.subTest(board=board), tempfile.TemporaryDirectory(prefix="Vivado 测试 ") as tmp:
                work = Path(tmp)
                template = work / "template" / f"{board}_template"
                original = REPO_ROOT / f"{board}_template"
                shutil.copytree(original / "tcl", template / "tcl")
                (template / "board").mkdir()
                (template / "board/ps_config.tcl").touch()
                (template / "tcl/create_bd.tcl").write_text("make_test_bd\n", encoding="utf-8")
                shutil.copytree(original / "constraints", template / "constraints")
                scripts = template.parent / "scripts"
                scripts.mkdir()
                for name in ("vivado_project.tcl", "export_hw.tcl"):
                    shutil.copy2(REPO_ROOT / "scripts" / name, scripts)
                for folder in ("bd", "export"):
                    (template / folder).mkdir()
                    (template / folder / "untouched").touch()

                project = work / "external project"
                model = host.load_config_model(board)
                kconfig = model.load_config()
                model.set_values(kconfig, ["PL_RS232=y" if board == "fz5" else "PL_UART=y"])
                config_dir = project / "config"
                config = model.generate(
                    kconfig, config_dir, config_path=config_dir / ".config", project_snapshot=True, quiet=True,
                )
                tcl = tkinter.Tcl()
                tcl.eval(r"""
                    if {[llength [info commands try]]} { rename try {} }
                    proc version {arg} { return 2023.1 }
                    proc touch {path} { close [open $path w] }
                    proc create_project {force name directory args} {
                        set ::project_dir $directory
                        file mkdir $directory
                        touch [file join $directory $name.xpr]
                    }
                    proc make_test_bd {} {
                        set ::bd [file join $::project_dir test.bd]
                        touch $::bd
                    }
                    proc get_files {args} { return $::bd }
                    proc make_wrapper {args} {
                        set file [file join $::project_dir wrapper.v]
                        touch $file
                        return [list $file]
                    }
                    proc import_files {args} {
                        file copy -force [lindex $args end] $::project_dir
                    }
                    proc write_hw_platform {args} {
                        set ::hw_args $args
                        touch [lindex $args end]
                    }
                    proc get_property {prop args} {
                        switch -- $prop {
                            DIRECTORY {
                                if {[lindex $args 0] eq "project"} { return $::project_dir }
                                return $::run_dir
                            }
                            TOP { return top }
                            NEEDS_REFRESH { return $::stale }
                            STATUS { return {write_bitstream Complete!} }
                        }
                    }
                    proc current_project {args} { return project }
                    proc get_runs {name} { return $name }
                    proc unknown {args} { return {} }
                """)
                tcl.setvar("argv", ("project", config_dir.as_posix(), project.as_posix(), "demo"))
                tcl.call("source", (template / "tcl/build.tcl").as_posix())
                self.assertTrue((project / "vivado/demo.xpr").is_file())
                self.assertTrue(list((project / "vivado").glob("*.xdc")))
                self.assertTrue((project / "hw" / f"{board}_pre_synth.xsa").is_file())
                self.assertEqual((project / "hw/config_id.txt").read_text().strip(), config["CONFIG_ID"])
                self.assertEqual(sorted(p.name for p in (template / "bd").iterdir()), ["untouched"])
                self.assertEqual(sorted(p.name for p in (template / "export").iterdir()), ["untouched"])

                run = project / "vivado/demo.runs/impl_1"
                run.mkdir(parents=True)
                (run / "top.bit").write_bytes(b"this run's bits")
                tcl.setvar("run_dir", run.as_posix())
                tcl.setvar("stale", "1")
                helper = (project / "vivado/export_hw.tcl").as_posix()
                with self.assertRaisesRegex(tkinter.TclError, "current bitstream"):
                    tcl.call("source", helper)
                tcl.setvar("stale", "0")
                tcl.call("source", helper)
                args = tcl.splitlist(tcl.getvar("hw_args"))
                self.assertIn("-fixed", args)
                self.assertIn("-include_bit", args)
                self.assertEqual((project / "hw" / f"{board}_system.bit").read_bytes(), b"this run's bits")
                self.assertTrue((project / "hw" / f"{board}_system.xsa").is_file())

                tcl.setvar("argv", ("project", config_dir.as_posix()))
                tcl.call("source", (template / "tcl/build.tcl").as_posix())
                build = template / "build" / config["CONFIG_ID"][:12]
                self.assertTrue((build / "project" / f"{board}.xpr").is_file())
                self.assertTrue((build / f"{board}_pre_synth.xsa").is_file())


if __name__ == "__main__":
    unittest.main()
