"""Discover, launch, and configure an uninstalled board without editing the CLI."""
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from textual.widgets import OptionList, Static

import zynqmp
from zynqmp_host import REPO_ROOT, discover_boards, load_config_model, uv_python
from zynqmp_launcher import BoardSelectorApp, run_board_selector


class Fixture:
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="zynqmp boards ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for original in REPO_ROOT.glob("*/board.json"):
            destination = self.root / original.parent.name
            destination.mkdir()
            shutil.copy2(original, destination / original.name)
        self.before = discover_boards(self.root)
        self.template = self.root / "demo_board_template"
        self.package = self.template / "demo_board_cfg"
        self.package.mkdir(parents=True)
        manifest = {
            "id": "demo_board",
            "name_zh": "示例开发板",
            "name_en": "Demo board",
            "summary_zh": "从清单自动发现的开发板。",
            "summary_en": "A board discovered from its manifest.",
            "chip": "test-chip",
            "vitis_dir": "demo_board_vitis",
            "config_package": self.package.name,
            "config_cli": "demo-cfg",
            "design_name": "demo_design",
            "platform_name": "demo_platform",
            "diagnostics_app_name": "demo_test",
            "diagnostics_elf_name": "demo_test.elf",
            "xsa_name": "demo_design.xsa",
            "bit_name": "demo_design.bit",
            "default_profile": "demo",
            "matrix_profiles": ["demo"],
        }
        (self.template / "board.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        (self.template / "Kconfig").write_text('mainmenu "Demo configuration"\n', encoding="utf-8")
        (self.template / ".config").touch()
        (self.package / "__init__.py").touch()
        (self.package / "cli.py").write_text(
            'def load_model(root):\n    return (root / "Kconfig").read_text(encoding="utf-8").strip()\n', encoding="utf-8",
        )
        (self.package / "__main__.py").write_text(
            "from pathlib import Path\nimport sys\nfrom .cli import load_model\n"
            "print(load_model(Path.cwd()), *sys.argv[1:])\n", encoding="utf-8",
        )


class BoardDiscoveryTests(Fixture, unittest.TestCase):
    def test_third_board_appears_in_config_and_project_cli_at_runtime(self):
        found = discover_boards(self.root)
        self.assertEqual(set(found) - set(self.before), {"demo_board"})
        self.assertEqual(found["demo_board"]["template_dir"], "demo_board_template")
        self.assertEqual(load_config_model("demo_board", self.root), 'mainmenu "Demo configuration"')
        parsed = zynqmp.build_parser(self.root).parse_args([
            "project", "template", "demo_board", "--dir", "example",
        ])
        self.assertEqual(parsed.board, "demo_board")
        runner = "import sys, zynqmp; from pathlib import Path; raise SystemExit(zynqmp.main(sys.argv[2:], repo_root=Path(sys.argv[1])))"
        result = subprocess.run(
            [*uv_python(), "-c", runner, str(self.root), "config", "demo_board", "get", "DEMO"],
            cwd=REPO_ROOT, capture_output=True, encoding="utf-8",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('mainmenu "Demo configuration" get DEMO', result.stdout)

    def test_root_and_config_without_a_board_launch_selector(self):
        for args, language in (([], None), (["--lang", "both"], "both"), (["config"], None),
                               (["config", "--lang", "zh"], "zh")):
            with self.subTest(args=args), patch("zynqmp.run_board_selector", return_value=0) as launch:
                self.assertEqual(zynqmp.main(args, repo_root=self.root), 0)
                launch.assert_called_once_with(language, repo_root=self.root)

    def test_return_from_editor_resumes_selector_on_same_board(self):
        seen = []

        def choose(app):
            self.assertIn("demo_board", app.boards)
            seen.append((app.selected, app.language))
            if len(seen) == 1:
                app.language = "both"
                return "demo_board"
            return None

        with patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True), patch(
            "zynqmp_launcher.BoardSelectorApp.run", autospec=True, side_effect=choose,
        ), patch("zynqmp_launcher.run_template_config", return_value=0) as config:
            self.assertEqual(run_board_selector("en", repo_root=self.root), 0)
        self.assertEqual(seen, [(None, "en"), ("demo_board", "both")])
        config.assert_called_once_with("demo_board", ["--lang", "both", "menu"], repo_root=self.root)


class BoardSelectorPilot(Fixture, unittest.IsolatedAsyncioTestCase):
    async def test_keyboard_lists_and_opens_uninstalled_board(self):
        boards = discover_boards(self.root)
        app = BoardSelectorApp(boards, "zh", self.root)
        async with app.run_test(size=(80, 24)) as pilot:
            listing = app.query_one("#boards", OptionList)
            self.assertEqual(listing.option_count, len(self.before) + 1)
            await pilot.press("home", *["down"] * list(boards).index("demo_board"), "f4", "f4")
            self.assertEqual(app.language, "both")
            self.assertEqual(app.selected, "demo_board")
            option = str(listing.get_option("demo_board").prompt)
            for expected in ("示例开发板", "Demo board", "test-chip", "Saved configuration"):
                self.assertIn(expected, option)
            self.assertIn("A board discovered from its manifest.", str(app.query_one("#board-summary", Static).render()))
            await pilot.press("enter")
        self.assertEqual(app.return_value, "demo_board")
