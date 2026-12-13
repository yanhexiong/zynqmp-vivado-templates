"""Pilot cases run against each board's own Textual application and translations."""
import asyncio
from importlib import import_module
import os
from pathlib import Path
import tempfile
from threading import Event, get_ident
from unittest.mock import patch

from textual.widgets import Button, Input, OptionList, RichLog, Static

from zynqmp_host import REPO_ROOT, ToolchainInstall, get_board
from zynqmp_project import ProjectPaths, ProjectResult


class ExportPilotCases:
    def setUp(self):
        template = self.board + "_template"
        package = self.board + "_config"
        temp = tempfile.TemporaryDirectory(prefix=f"{self.board} build 项目 ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.target = self.root / "test project"
        self.config = self.root / "saved.config"
        self.out = self.root / "generated"
        self.tui = import_module(f"{package}.tui")
        model = import_module(f"{package}.cli").load_model(REPO_ROOT / template)
        self.ui = import_module(f"{package}.i18n").Translator("both")
        profile = get_board(self.board)["default_profile"]
        k = model.load_config(model.ROOT / "configs" / f"{profile}_defconfig")
        self.session = self.tui.ConfigSession(model, k, self.config, self.out, self.ui)
        installs = [
            ToolchainInstall("Vivado", "2023.1", self.root, "test"),
            ToolchainInstall("Vitis", "2023.2", self.root, "test", has_xsct=True),
            ToolchainInstall("Vitis", "2025.1", self.root, "test"),
        ]
        discover = patch("zynqmp_export_ui.discover_toolchains", return_value=installs)
        self.addCleanup(discover.stop)
        discover.start()

    def result(self, mode, name="demo"):
        paths = ProjectPaths(self.target, self.board, name, template_kind=mode if mode != "sync" else "template")
        return ProjectResult(paths, {
            "workspace_path": paths.relative(paths.workspace),
            "elf_path": paths.relative(paths.elf),
            "boot_path": paths.relative(paths.boot) if mode != "template" else None,
            "bitstream_included": mode != "template",
        })

    def log_text(self, screen):
        return "\n".join(line.text for line in screen.query_one("#export-log", RichLog).lines)

    async def test_f5_opens_bilingual_dialog_saves_and_streams_before_completion(self):
        started, release = Event(), Event()
        self.addCleanup(release.set)
        calls = []
        caller_thread = get_ident()

        def runner(request, emit):
            calls.append((request, get_ident(), self.config.read_text(encoding="utf-8")))
            emit("Vivado progress while build is running")
            started.set()
            if not release.wait(5):
                raise TimeoutError("Pilot did not release the simulated runner")
            emit("Vitis progress")
            return self.result(request.mode)

        self.session.change("PL_RESERVED_MB", "512")
        app = self.tui.ConfigApp(self.session, export_runner=runner)
        async with app.run_test(size=(120, 38)) as pilot:
            self.assertIn("构建导出", str(app.query_one("#export", Button).label))
            self.assertIn("Export / Build", str(app.query_one("#export", Button).label))
            await pilot.press("f5")
            dialog = app.screen
            self.assertIsInstance(dialog, self.tui.ExportDialog)
            self.assertEqual(dialog.query_one("#export-dir", Input).value, str(REPO_ROOT.parent / f"{self.board}_project"))
            hint = str(dialog.query_one("#export-toolchains", Static).render())
            for expected in ("2023.1", "2023.2", "2025.1 (no XSCT)"):
                self.assertIn(expected, hint)
            await self.type_value(app, pilot, str(self.target))
            await pilot.press("enter")
            await self.type_value(app, pilot, "demo")
            await pilot.press("enter", "enter")
            await self.type_value(app, pilot, "2023.1")
            await pilot.press("enter", "enter")
            try:
                self.assertTrue(await asyncio.to_thread(started.wait, 4))
                await pilot.pause()
                screen = app.screen
                self.assertIsInstance(screen, self.tui.ExportProgressDialog)
                self.assertIn("Running", str(screen.query_one("#export-status", Static).render()))
                self.assertIn("Vivado progress", self.log_text(screen))
                self.assertTrue(screen.query_one("#export-close", Button).disabled)
                await pilot.press("tab", "escape")
                self.assertIs(app.screen, screen)
                self.assertEqual(screen.focused.id, "export-log")
                self.assertEqual(calls[0][0].mode, "template")
                self.assertEqual(calls[0][0].directory, self.target)
                self.assertEqual(calls[0][0].tool_version, "2023.1")
                self.assertEqual(calls[0][0].config, self.config)
                self.assertNotEqual(calls[0][1], caller_thread)
                self.assertIn("CONFIG_PL_RESERVED_MB=512", calls[0][2])
                self.assertFalse(self.session.dirty)
            finally:
                release.set()
            await app.workers.wait_for_complete()
            await pilot.pause()
            self.assertIn("succeeded", str(screen.query_one("#export-status", Static).render()))
            for expected in ("demo.xpr", "Vitis workspace", "Vitis progress", "uv run zynqmp project sync --dir", "BOOT.BIN"):
                self.assertIn(expected, " ".join(self.log_text(screen).split()))
            await pilot.press("escape")
            self.assertEqual(app.screen.id, "_default")

    async def test_button_selects_diagnostics_and_sync_and_keeps_editor_after_failure(self):
        calls = []

        def runner(request, emit):
            calls.append(request)
            emit(f"Running mode {request.mode}")
            if request.mode == "sync":
                raise RuntimeError("XSCT update failed")
            return self.result(request.mode, name="test_project")

        app = self.tui.ConfigApp(self.session, export_runner=runner)
        async with app.run_test(size=(116, 36)) as pilot:
            await pilot.click("#export")
            await pilot.pause()
            dialog = app.screen
            self.assertIsInstance(dialog, self.tui.ExportDialog)
            dialog.query_one("#export-dir", Input).value = str(self.target)
            dialog.set_focus(dialog.query_one("#export-mode", OptionList))
            await pilot.press("up")
            self.assertEqual(dialog.query_one("#export-mode", OptionList).highlighted, 0)
            self.assertIn("hardware validation", str(dialog.query_one("#export-mode-hint", Static).render()))
            await pilot.click("#export-start")
            await pilot.pause()
            await app.workers.wait_for_complete()
            await pilot.pause()
            self.assertEqual(calls[0].mode, "diagnostics")
            self.assertIsNone(calls[0].name)  # The lifecycle derives a name for new projects.
            self.assertIn("BOOT.BIN", self.log_text(app.screen))
            await pilot.click("#export-close")

            self.target.mkdir()
            (self.target / "project.json").touch()
            await pilot.press("f5")
            dialog = app.screen
            dialog.query_one("#export-dir", Input).value = str(self.target)
            dialog.set_focus(dialog.query_one("#export-mode", OptionList))
            await pilot.press("down")
            self.assertTrue(dialog.query_one("#export-name", Input).disabled)
            await pilot.click("#export-start")
            await pilot.pause()
            await app.workers.wait_for_complete()
            await pilot.pause()
            self.assertEqual(calls[-1].mode, "sync")
            self.assertIsNone(calls[-1].config)
            self.assertIn("failed", str(app.screen.query_one("#export-status", Static).render()))
            self.assertIn("XSCT update failed", self.log_text(app.screen))
            await pilot.click("#export-close")
            self.assertEqual(app.screen.id, "_default")

    async def test_form_validation_and_save_error_stay_in_modal_on_a_small_terminal(self):
        def unexpected_runner(request, emit):
            self.fail("Invalid form or configuration reached the build runner")

        app = self.tui.ConfigApp(self.session, export_runner=unexpected_runner)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.press("f5")
            dialog = app.screen
            self.assertIsInstance(dialog, self.tui.ExportDialog)
            target = dialog.query_one("#export-dir", Input)
            error = dialog.query_one("#export-validation", Static)
            target.value = " "
            await pilot.click("#export-start")
            self.assertIn("Enter a target directory", str(error.render()))
            target.value = str(self.target)
            dialog.query_one("#export-name", Input).value = "invalid/name"
            await pilot.pause(0.2)  # Textual debounces repeated mouse presses on a button.
            await pilot.click("#export-start")
            self.assertIn("Vivado project name", str(error.render()))
            dialog.query_one("#export-name", Input).value = "demo"
            with patch.object(self.session, "save", side_effect=ValueError("invalid saved Kconfig")):
                await pilot.press("escape", "f5")
                dialog = app.screen
                dialog.query_one("#export-dir", Input).value = str(self.target)
                await pilot.click("#export-start")
                self.assertIn("invalid saved Kconfig", str(dialog.query_one("#export-validation", Static).render()))
                self.assertIs(app.screen, dialog)
            await pilot.press("escape")
            self.assertEqual(app.screen.id, "_default")

    async def test_directory_autocomplete_navigation_and_auto_create_hint(self):
        from zynqmp_export_ui import browse_directory_candidates, complete_directory_input

        alpha = self.root / "alpha_ws"
        alpha_child = alpha / "board_run"
        alpha_child.mkdir(parents=True)
        existing_proj = self.root / "beta_proj"
        existing_proj.mkdir()
        (existing_proj / "project.json").write_text("{}", encoding="utf-8")
        blocker = self.root / "plain.txt"
        blocker.write_text("not a dir", encoding="utf-8")

        # Pure helper checks: prefix filtering, Tab completion, nested auto-create, file ancestor rejection.
        state = browse_directory_candidates(str(self.root / "alp"))
        self.assertEqual(state.status, "create")
        self.assertEqual([e.path for e in state.entries if not e.is_parent], [alpha])
        completed = complete_directory_input(str(self.root / "alp"))
        self.assertEqual(Path(completed), alpha)
        nested = self.root / "new_parent" / "new_child"
        nested_state = browse_directory_candidates(str(nested))
        self.assertEqual(nested_state.status, "create")
        self.assertEqual(nested_state.browse_dir, self.root)
        self.assertEqual(browse_directory_candidates(str(blocker / "sub")).status, "file")

        calls = []

        def runner(request, emit):
            calls.append(request)
            request.directory.mkdir(parents=True, exist_ok=True)
            return self.result(request.mode, name="new_child")

        app = self.tui.ConfigApp(self.session, export_runner=runner)
        async with app.run_test(size=(120, 38)) as pilot:
            await pilot.press("f5")
            dialog = app.screen
            field = dialog.query_one("#export-dir", Input)
            dir_list = dialog.query_one("#export-dir-list", OptionList)
            status = dialog.query_one("#export-dir-status", Static)

            # Typing an existing directory immediately lists its subdirectories and marks exported projects.
            field.value = str(self.root)
            await pilot.pause()
            labels = [str(dir_list.get_option_at_index(i).prompt) for i in range(dir_list.option_count)]
            self.assertIn(f"..{os.sep}", labels)
            self.assertIn(f"alpha_ws{os.sep}", labels)
            self.assertIn(f"beta_proj{os.sep}  [project]", labels)
            self.assertIn("existing directory", str(status.render()))

            # Typing a partial prefix and pressing Tab completes it and lists next-level directories.
            field.value = str(self.root / "alp")
            field.focus()
            await pilot.pause()
            await pilot.press("tab")
            await pilot.pause()
            self.assertEqual(Path(field.value), alpha)
            child_labels = [str(dir_list.get_option_at_index(i).prompt) for i in range(dir_list.option_count)]
            self.assertIn(f"board_run{os.sep}", child_labels)

            # Down opens the directory list and Enter selects the parent.
            await pilot.press("down", "enter")
            await pilot.pause()
            self.assertEqual(Path(field.value), self.root)

            # Rejects path under an existing regular file.
            field.value = str(blocker / "sub")
            await pilot.pause()
            self.assertIn("not a directory", str(status.render()))
            await pilot.click("#export-start")
            self.assertIn("must be a directory", str(dialog.query_one("#export-validation", Static).render()))

            # Non-existent nested folder shows auto-create status and succeeds cleanly.
            field.value = str(nested)
            await pilot.pause()
            self.assertIn("will be created automatically", str(status.render()))
            await pilot.pause(0.2)
            await pilot.click("#export-start")
            await pilot.pause()
            await app.workers.wait_for_complete()
            await pilot.pause()
            self.assertEqual(calls[0].directory, nested)
            self.assertTrue(nested.is_dir())
            await pilot.click("#export-close")
            self.assertEqual(app.screen.id, "_default")

    async def type_value(self, app, pilot, value):
        app.copy_to_clipboard(value)
        await pilot.press("ctrl+a", "ctrl+v")

    async def test_keyboard_only_browses_modes_validates_starts_and_closes(self):
        base = self.root / "alpha"
        child = base / "workspace"
        child.mkdir(parents=True)
        calls = []

        def runner(request, emit):
            calls.append(request)
            emit("Keyboard build finished")
            return self.result(request.mode)

        app = self.tui.ConfigApp(self.session, export_runner=runner)
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.press("f5")
            dialog = app.screen
            self.assertIsInstance(dialog, self.tui.ExportDialog)
            self.assertEqual(dialog.focused.id, "export-dir")
            self.assertFalse(dialog.query_one(".export-fields").can_focus)
            self.assertIn("Esc Cancel", str(dialog.query_one("#export-keys", Static).render()))
            await self.type_value(app, pilot, str(self.root / "al"))
            await pilot.press("tab")
            self.assertEqual(dialog.focused.id, "export-dir")
            self.assertEqual(dialog.focused.value, str(base) + os.sep)
            await pilot.press("tab")
            self.assertEqual(dialog.focused.id, "export-name")
            await pilot.press("shift+tab", "down")
            self.assertEqual(dialog.focused.id, "export-dir-list")
            await pilot.press("up")
            self.assertEqual(dialog.focused.id, "export-dir")
            await pilot.press("down", "down", "enter")
            self.assertEqual(dialog.focused.id, "export-dir")
            self.assertEqual(dialog.focused.value, str(child) + os.sep)
            await pilot.press("down", "tab")
            self.assertEqual(dialog.focused.id, "export-name")
            await pilot.press("enter")
            self.assertEqual(dialog.focused.id, "export-mode")
            mode_hint = dialog.query_one("#export-mode-hint", Static)
            await pilot.press("up")
            self.assertEqual(dialog.mode, "diagnostics")
            self.assertIn("hardware validation", str(mode_hint.render()))
            await pilot.press("down")
            self.assertEqual(dialog.mode, "template")
            self.assertIn("clean Vitis starter", str(mode_hint.render()))
            await pilot.press("down")
            self.assertEqual(dialog.mode, "sync")
            self.assertTrue(dialog.query_one("#export-name", Input).disabled)
            await pilot.press("enter")
            self.assertEqual(dialog.focused.id, "export-version")
            await pilot.pause()
            self.assertTrue(dialog.can_view_entire(dialog.focused))
            await self.type_value(app, pilot, "2023.1")
            await pilot.press("enter", "right")
            self.assertEqual(dialog.focused.id, "export-cancel")
            await pilot.press("left", "enter")
            self.assertIs(app.screen, dialog)
            self.assertIn("existing exported project", str(dialog.query_one("#export-validation", Static).render()))
            self.assertEqual(calls, [])

            await pilot.press("shift+tab", "shift+tab", "up", "shift+tab")
            self.assertEqual(dialog.focused.id, "export-name")
            await self.type_value(app, pilot, "invalid/name")
            await pilot.press("enter", "space", "enter", "enter")
            self.assertIn("Vivado project name", str(dialog.query_one("#export-validation", Static).render()))
            self.assertEqual(calls, [])
            await pilot.press("shift+tab", "shift+tab", "shift+tab")
            self.assertEqual(dialog.focused.id, "export-name")
            await self.type_value(app, pilot, "edge_app")
            await pilot.press("enter", "enter", "enter", "space")
            await app.workers.wait_for_complete()
            await pilot.pause()
            self.assertEqual(len(calls), 1)
            request = calls[0]
            self.assertEqual((request.mode, request.directory, request.name, request.tool_version),
                             ("template", child, "edge_app", "2023.1"))
            progress = app.screen
            self.assertIsInstance(progress, self.tui.ExportProgressDialog)
            self.assertIn("Keyboard build finished", self.log_text(progress))
            await pilot.press("up")
            self.assertEqual(progress.focused.id, "export-log")
            await pilot.press("down", "tab")
            self.assertEqual(progress.focused.id, "export-close")
            await pilot.press("shift+tab", "tab")
            self.assertEqual(progress.focused.id, "export-close")
            await pilot.press("space")
            self.assertEqual(app.screen.id, "_default")
            await pilot.press("f5", "escape")
            self.assertEqual(app.screen.id, "_default")

    async def test_keyboard_only_sync_skips_disabled_name_when_tabbing_from_directory_list(self):
        self.target.mkdir()
        (self.target / "project.json").touch()
        calls = []

        def runner(request, emit):
            calls.append(request)
            emit("Updating existing hardware")
            raise RuntimeError("XSCT update failed")

        app = self.tui.ConfigApp(self.session, export_runner=runner)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.press("f5")
            await self.type_value(app, pilot, str(self.target))
            await pilot.press("tab", "tab", "down")
            dialog = app.screen
            self.assertEqual(dialog.mode, "sync")
            await pilot.press("shift+tab", "down", "tab")
            self.assertEqual(dialog.focused.id, "export-mode")
            await pilot.press("enter", "enter", "enter")
            await app.workers.wait_for_complete()
            await pilot.pause()
            self.assertEqual([(r.mode, r.directory, r.name, r.config) for r in calls],
                             [("sync", self.target, None, None)])
            self.assertIn("failed", str(app.screen.query_one("#export-status", Static).render()))
            self.assertIn("XSCT update failed", self.log_text(app.screen))
            await pilot.press("escape")
            self.assertEqual(app.screen.id, "_default")

    async def test_mode_list_has_room_for_all_rows_at_common_terminal_sizes(self):
        for size in ((80, 24), (100, 30), (120, 36)):
            with self.subTest(size=size):
                app = self.tui.ConfigApp(self.session)
                async with app.run_test(size=size) as pilot:
                    await pilot.press("f5", "tab", "tab")
                    dialog = app.screen
                    modes = dialog.query_one("#export-mode", OptionList)
                    self.assertEqual([modes.get_option_at_index(i).id for i in range(modes.option_count)],
                                     ["diagnostics", "template", "sync"])
                    self.assertLessEqual(modes.virtual_size.height, modes.content_region.height)
                    form = dialog.query_one(".export-fields")
                    group = dialog.query_one("#export-mode-group")
                    self.assertGreaterEqual(group.region.y, form.content_region.y)
                    self.assertLessEqual(group.region.bottom, form.content_region.bottom)
