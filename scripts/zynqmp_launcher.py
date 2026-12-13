"""Full-screen entry point for the configuration editors discovered in a checkout."""
from __future__ import annotations

import locale
import os
from pathlib import Path
import sys

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from zynqmp_host import REPO_ROOT, discover_boards, run_template_config

LANGUAGES = ("zh", "en", "both")
COPY = {
    "title": ("选择开发板", "Select a board"),
    "saved": ("已保存配置", "Saved configuration"),
    "defaults": ("使用默认配置", "Kconfig defaults"),
    "keys": ("↑↓ 选板 · Enter 配置 · F4 语言 · Esc/F10 退出",
             "↑↓ Select · Enter Configure · F4 Language · Esc/F10 Exit"),
    "terminal": ("请在交互式终端中打开开发板选择界面。", "Open the board selector in an interactive terminal."),
    "empty": ("未找到开发板清单 board.json。", "No board.json manifests found in the template checkout."),
    "status": ("上一配置器的退出代码为 {code}。", "The previous editor exited with code {code}."),
}


def _language(language: str | None) -> str:
    if language in LANGUAGES:
        return language
    detected = next(
        (os.environ[key] for key in ("LC_ALL", "LC_MESSAGES", "LANG") if os.environ.get(key)),
        locale.getlocale()[0] or "en",
    )
    return "zh" if detected.lower().startswith(("zh", "chinese")) else "en"


def _bilingual(language: str, zh: str, en: str) -> str:
    if language == "zh" or zh == en:
        return zh
    return f"{zh} / {en}" if language == "both" else en


class BoardSelectorApp(App[str | None]):
    ENABLE_COMMAND_PALETTE = False
    CSS = """
    Screen { background: #071b45; color: #e6efff; }
    #board-heading { height: 3; padding: 1 2; background: #104a96; text-style: bold; }
    #boards { height: 1fr; margin: 1 2 0 2; padding: 0 1; border: double #86b7f6; background: #0a2352; }
    #boards > .option-list--option-highlighted { background: #1e60a9; color: white; text-style: bold; }
    #board-summary { height: auto; min-height: 2; margin: 1 2 0 2; color: #a8ddff; }
    #board-status { height: auto; margin: 0 2; color: #ffdf7e; }
    #board-keys { height: auto; padding: 1 2; background: #0b2e63; color: #e6efff; }
    """
    BINDINGS = [Binding("f4", "language", show=False), Binding("escape,f10", "quit", show=False)]

    def __init__(self, boards: dict[str, dict], language: str, repo_root: Path, *,
                 selected: str | None = None, last_exit: int = 0):
        super().__init__()
        self.boards = boards
        self.language = language
        self.repo_root = repo_root
        self.selected = selected
        self.last_exit = last_exit

    def translate(self, key: str) -> str:
        return _bilingual(self.language, *COPY[key])

    def compose(self) -> ComposeResult:
        yield Static(id="board-heading", markup=False)
        yield OptionList(id="boards")
        yield Static(id="board-summary", markup=False)
        yield Static(id="board-status", markup=False)
        yield Static(id="board-keys", markup=False)

    def on_mount(self):
        self.refresh_boards()
        self.query_one("#boards", OptionList).focus()

    def refresh_boards(self):
        options = []
        for ident, spec in self.boards.items():
            saved = (self.repo_root / spec["template_dir"] / ".config").is_file()
            title = _bilingual(self.language, spec["name_zh"], spec["name_en"])
            prompt = Text(title, style="bold")
            prompt.append(f"\n  {spec['chip']} · {self.translate('saved' if saved else 'defaults')}")
            options.append(Option(prompt, id=ident))
        listing = self.query_one("#boards", OptionList)
        listing.clear_options()
        listing.add_options(options)
        if options:
            index = next((index for index, option in enumerate(options) if option.id == self.selected), 0)
            listing.highlighted = index
            self.show_board(options[index].id)
        self.query_one("#board-heading", Static).update(self.translate("title"))
        self.query_one("#board-keys", Static).update(self.translate("keys"))
        self.query_one("#board-status", Static).update(self.translate("status").format(code=self.last_exit)
                                                       if self.last_exit else "")

    def show_board(self, board: str):
        self.selected = board
        spec = self.boards[board]
        self.query_one("#board-summary", Static).update(_bilingual(self.language, spec["summary_zh"], spec["summary_en"]))

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted):
        self.show_board(event.option.id)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected):
        self.exit(event.option.id)

    def action_language(self):
        self.language = LANGUAGES[(LANGUAGES.index(self.language) + 1) % len(LANGUAGES)]
        self.refresh_boards()


def run_board_selector(language: str | None = None, *, repo_root: Path = REPO_ROOT) -> int:
    language = _language(language)
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise RuntimeError(_bilingual(language, *COPY["terminal"]))
    selected, last_exit = None, 0
    while True:
        boards = discover_boards(repo_root)
        if not boards:
            raise ValueError(_bilingual(language, *COPY["empty"]))
        selector = BoardSelectorApp(boards, language, repo_root, selected=selected, last_exit=last_exit)
        selected = selector.run()
        if selected is None:
            return 0
        language = selector.language
        last_exit = run_template_config(selected, ["--lang", language, "menu"], repo_root=repo_root)
