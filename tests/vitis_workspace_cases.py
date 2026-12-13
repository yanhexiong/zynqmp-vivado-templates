"""Validate the XSCT contract with a Tcl interpreter and stubbed tool commands."""
from pathlib import Path
import shutil
import tempfile
import unittest

from zynqmp_host import REPO_ROOT

try:
    import tkinter
except ImportError:
    tkinter = None
else:
    try:
        tkinter.Tcl()
    except tkinter.TclError:
        tkinter = None


@unittest.skipIf(tkinter is None, "Optional Tcl interpreter not installed")
class WorkspaceTclCases:
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix=f"{self.board} Vitis 项目 ")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = REPO_ROOT / f"{self.board}_vitis"
        self.script = self.root / "scripts/create_workspace.tcl"
        self.hardware = self.base / "hw"
        self.workspace = self.base / "workspace"
        self.source = self.base / "vitis sources"
        self.hardware.mkdir()
        (self.hardware / f"{self.board}_system.xsa").write_bytes(b"pre-synthesis hardware")
        (self.hardware / f"{self.board}_config.h").write_text("hardware config", encoding="utf-8")
        shutil.copytree(self.root / "src", self.source)
        (self.source / "main.c").write_bytes(b"custom app")
        (self.source / f"{self.board}_config.h").write_bytes(b"project config")
        self.tcl = tkinter.Tcl()
        self.tcl.eval(r"""
            set calls {}
            proc exit {code} { set ::exit_status $code }
            proc touch {file} { close [open $file w] }
            proc setws {ws} {
                set ::workspace $ws
                file mkdir $ws
            }
            proc platform {verb args} {
                lappend ::calls [list platform $verb {*}$args]
                if {$verb eq "create"} {
                    set dir [file join $::workspace [lindex $args 1]]
                    file mkdir $dir
                    touch [file join $dir platform.spr]
                }
            }
            proc domain {args} { lappend ::calls [list domain {*}$args] }
            proc bsp {args} { lappend ::calls [list bsp {*}$args] }
            proc app {verb args} {
                lappend ::calls [list app $verb {*}$args]
                set name [lindex $args 1]
                set base [file join $::workspace $name]
                if {$verb eq "create"} {
                    file mkdir [file join $base src]
                    touch [file join $base .project]
                }
                if {$verb eq "build"} {
                    file mkdir [file join $base Debug]
                    touch [file join $base Debug $name.elf]
                }
            }
        """)

    def use_workspace_script(self, source=None, *, names=()):
        arguments = [self.hardware.as_posix(), self.workspace.as_posix()]
        if source is not None:
            arguments.append(source.as_posix())
            arguments.extend(names)
        self.tcl.setvar("argv", tuple(arguments))
        self.tcl.setvar("calls", ())
        self.tcl.call("source", self.script.as_posix())
        self.assertEqual(int(self.tcl.getvar("exit_status")), 0)
        return [tuple(map(str, command)) for command in self.tcl.splitlist(self.tcl.getvar("calls"))]

    def test_platform_creation_and_in_place_refresh_use_project_sources(self):
        calls = self.use_workspace_script(self.source)
        self.assertIn(("platform", "create", "-name", f"{self.board}_platform", "-hw",
                       (self.hardware / f"{self.board}_system.xsa").as_posix()), calls)
        self.assertIn(("app", "build", "-name", f"{self.board}_diagnostics"), calls)
        self.assertTrue(any(call[:2] == ("domain", "create") for call in calls))

        app = self.workspace / f"{self.board}_diagnostics"
        src = app / "src"
        self.assertEqual((src / "main.c").read_bytes(), b"custom app")
        self.assertEqual((src / f"{self.board}_config.h").read_bytes(), b"project config")
        (src / "obsolete.c").touch()
        (self.source / "main.c").write_bytes(b"second source version")
        extra = self.source / "lib"
        extra.mkdir()
        (extra / "extra.c").touch()
        (app / ".project").write_text("workspace meta preserved", encoding="utf-8")
        (self.hardware / f"{self.board}_system.xsa").write_bytes(b"post-implementation hardware")
        calls = self.use_workspace_script(self.source)
        self.assertIn(("platform", "config", "-updatehw", (self.hardware / f"{self.board}_system.xsa").as_posix()), calls)
        self.assertIn(("platform", "clean"), calls)
        self.assertIn(("platform", "generate"), calls)
        self.assertIn(("app", "clean", "-name", f"{self.board}_diagnostics"), calls)
        self.assertIn(("app", "build", "-name", f"{self.board}_diagnostics"), calls)
        self.assertFalse(any(call[:2] in (("platform", "create"), ("app", "create")) for call in calls))
        self.assertEqual((app / ".project").read_text(), "workspace meta preserved")
        self.assertFalse((src / "obsolete.c").exists())
        self.assertTrue((src / "lib/extra.c").exists())
        self.assertEqual((src / "main.c").read_bytes(), b"second source version")
        self.assertEqual((self.source / "main.c").read_bytes(), b"second source version")

    def test_legacy_two_argument_workflow_uses_template_source_and_bundle_header(self):
        self.use_workspace_script()
        source = self.workspace / f"{self.board}_diagnostics" / "src"
        self.assertEqual((source / "main.c").read_bytes(), (self.root / "src/main.c").read_bytes())
        self.assertEqual((source / f"{self.board}_config.h").read_text(), "hardware config")

    def test_development_workspace_uses_the_requested_names_and_keeps_the_platform(self):
        names = ("edge_dev_platform", "edge_dev_app", "edge_artifact.elf", "selected.xsa")
        (self.hardware / names[3]).write_bytes(b"selected pre-synthesis hardware")
        calls = self.use_workspace_script(self.source, names=names)
        self.assertIn(("platform", "create", "-name", names[0], "-hw", (self.hardware / names[3]).as_posix()), calls)
        self.assertIn(("app", "build", "-name", names[1]), calls)
        src = self.workspace / names[1] / "src/main.c"
        self.assertEqual(src.read_bytes(), b"custom app")
        self.assertTrue((src.parent.parent / "Debug" / names[2]).is_file())
        (self.source / "main.c").write_bytes(b"/* keep my edit */")
        calls = self.use_workspace_script(self.source, names=names)
        self.assertIn(("platform", "active", names[0]), calls)
        self.assertIn(("platform", "config", "-updatehw", (self.hardware / names[3]).as_posix()), calls)
        self.assertEqual(src.read_bytes(), b"/* keep my edit */")

    def test_jtag_reads_the_named_platform_elf_and_hardware_files(self):
        platform, app, elf = "custom_platform", "custom_app", "custom_payload.elf"
        xsa, bit = "selected.xsa", "selected.bit"
        bootdir = self.workspace / platform / "export" / platform / "sw" / platform / "boot"
        bootdir.mkdir(parents=True)
        for path in (bootdir / "fsbl.elf", bootdir / "pmufw.elf", self.workspace.parent / elf,
                     self.hardware / xsa, self.hardware / bit):
            path.touch()
        vendor = self.base / "fake Vitis"
        utils = vendor / "scripts/vitis/util/zynqmp_utils.tcl"
        utils.parent.mkdir(parents=True)
        utils.touch()
        self.tcl.setvar("fake_vitis", vendor.as_posix())
        self.tcl.eval(r"""
            proc unknown {cmd args} { lappend ::calls [list $cmd {*}$args] }
            rename after native_after
            proc after {args} {}
            proc mrd {args} { return 0x18 }
        """)
        self.tcl.setvar("argv", (self.hardware.as_posix(), self.workspace.as_posix(), "tcp:demo:3121", "*",
                                 platform, app, elf, xsa, bit))
        self.tcl.setvar("jtag_script", (self.root / "scripts/run_jtag.tcl").as_posix())
        self.tcl.eval(r"""
            set had_vitis [info exists ::env(XILINX_VITIS)]
            if {$had_vitis} { set old_vitis $::env(XILINX_VITIS) }
            set ::env(XILINX_VITIS) $fake_vitis
            source $jtag_script
            if {$had_vitis} { set ::env(XILINX_VITIS) $old_vitis } else { unset ::env(XILINX_VITIS) }
        """)
        calls = [tuple(map(str, command)) for command in self.tcl.splitlist(self.tcl.getvar("calls"))]
        self.assertEqual(int(self.tcl.getvar("exit_status")), 0)
        self.assertIn(("dow", str((bootdir / "fsbl.elf").as_posix())), calls)
        self.assertIn(("dow", (self.workspace.parent / elf).as_posix()), calls)
        self.assertIn(("fpga", "-file", (self.hardware / bit).as_posix()), calls)
        self.assertTrue(any(args[:3] == ("loadhw", "-hw", (self.hardware / xsa).as_posix()) for args in calls))
