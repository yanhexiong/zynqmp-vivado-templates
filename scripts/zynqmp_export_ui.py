"""Textual dialogs shared by the board configuration editors."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Callable

from rich.text import Text
from textual import events, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, Input, OptionList, RichLog, Static
from textual.widgets.option_list import Option

from zynqmp_host import LogSink, REPO_ROOT, discover_toolchains
from zynqmp_project import EXPORT_MODES, ProjectRequest, ProjectResult, project_name

ExportRunner = Callable[[ProjectRequest, LogSink], ProjectResult]
MAX_DIR_ENTRIES = 200


@dataclass(frozen=True)
class DirectoryEntry:
    label: str
    path: Path
    is_parent: bool = False
    is_project: bool = False


@dataclass(frozen=True)
class DirectoryBrowseState:
    target: Path | None
    browse_dir: Path | None
    prefix: str
    entries: tuple[DirectoryEntry, ...]
    prefix_matches: tuple[Path, ...]
    status: str  # "empty" | "invalid" | "file" | "exists" | "project" | "create"


def _has_file_ancestor(path: Path) -> bool:
    for parent in path.parents:
        try:
            if parent.exists():
                return not parent.is_dir()
        except OSError:
            return False
    return False


def _nearest_existing_dir(path: Path) -> Path | None:
    for candidate in (path, *path.parents):
        try:
            if candidate.is_dir():
                return candidate
        except OSError:
            continue
    return None


def _list_subdirs(directory: Path, *, include_hidden: bool) -> list[Path]:
    result: list[Path] = []
    try:
        children = list(directory.iterdir())
    except OSError:
        return result
    for child in children:
        if not include_hidden and child.name.startswith("."):
            continue
        try:
            if child.is_dir():
                result.append(child)
        except OSError:
            continue
    result.sort(key=lambda item: (item.name.casefold(), item.name))
    return result


def browse_directory_candidates(raw_path: str, *, base_dir: Path | None = None) -> DirectoryBrowseState:
    """Resolve user path input and return current-level directory suggestions."""
    text = raw_path.strip()
    fallback_base = (base_dir or Path.cwd()).expanduser().resolve()
    if not text:
        subdirs = _list_subdirs(fallback_base, include_hidden=False)[:MAX_DIR_ENTRIES]
        entries = _build_dir_entries(fallback_base, subdirs)
        return DirectoryBrowseState(None, fallback_base, "", entries, (), "empty")

    expanded = os.path.expanduser(text)
    separators = (os.sep, os.altsep) if os.altsep else (os.sep,)
    has_trailing_sep = text.endswith(separators)
    is_drive_only = os.name == "nt" and len(expanded) == 2 and expanded[1] == ":" and expanded[0].isalpha()
    try:
        candidate = Path(expanded + os.sep) if is_drive_only else Path(expanded)
        if not candidate.is_absolute() and base_dir is not None:
            target = (fallback_base / candidate).resolve()
        else:
            target = candidate.resolve()
    except (OSError, RuntimeError, ValueError):
        return DirectoryBrowseState(None, None, "", (), (), "invalid")

    try:
        exists = target.exists()
        is_dir = target.is_dir() if exists else False
    except OSError:
        return DirectoryBrowseState(None, None, "", (), (), "invalid")

    if exists:
        if not is_dir:
            status = "file"
        elif (target / "project.json").is_file():
            status = "project"
        else:
            status = "exists"
    elif _has_file_ancestor(target):
        status = "file"
    else:
        status = "create"

    prefix = ""
    if has_trailing_sep or is_drive_only or is_dir:
        browse_dir = target if is_dir else _nearest_existing_dir(target.parent)
    else:
        browse_dir = _nearest_existing_dir(target.parent)
        if browse_dir == target.parent:
            prefix = target.name

    if browse_dir is None:
        return DirectoryBrowseState(target, None, prefix, (), (), status)

    subdirs = _list_subdirs(browse_dir, include_hidden=prefix.startswith("."))
    prefix_key = os.path.normcase(prefix)
    prefix_matches = tuple(d for d in subdirs if os.path.normcase(d.name).startswith(prefix_key)) if prefix else ()
    shown = list(prefix_matches) if prefix_matches else subdirs
    entries = _build_dir_entries(browse_dir, shown[:MAX_DIR_ENTRIES])
    return DirectoryBrowseState(target, browse_dir, prefix, entries, prefix_matches, status)


def _build_dir_entries(browse_dir: Path, subdirs: list[Path]) -> tuple[DirectoryEntry, ...]:
    entries: list[DirectoryEntry] = []
    if browse_dir.parent != browse_dir:
        entries.append(DirectoryEntry(f"..{os.sep}", browse_dir.parent, is_parent=True))
    for subdir in subdirs:
        try:
            is_project = (subdir / "project.json").is_file()
        except OSError:
            is_project = False
        label = f"{subdir.name}{os.sep}" + ("  [project]" if is_project else "")
        entries.append(DirectoryEntry(label, subdir, is_project=is_project))
    return tuple(entries)


def complete_directory_input(raw_path: str, *, base_dir: Path | None = None) -> str | None:
    """Return Tab-completed directory path when a prefix matches existing subdirectories."""
    state = browse_directory_candidates(raw_path, base_dir=base_dir)
    if not state.prefix or not state.prefix_matches or state.browse_dir is None:
        return None
    if len(state.prefix_matches) == 1:
        return directory_input(state.prefix_matches[0])
    names = [item.name for item in state.prefix_matches]
    prefix_len = len(os.path.commonprefix([os.path.normcase(name) for name in names]))
    if prefix_len > len(state.prefix):
        return str(state.browse_dir / names[0][:prefix_len])
    return None


def directory_input(path: Path) -> str:
    value = str(path)
    return value if value.endswith(os.sep) else value + os.sep


EXPORT_CSS = """
ExportDialog .export-dialog { width: 94; max-width: 98%; height: 100%; max-height: 32; padding: 0 1; }
ExportDialog .dialog-title { margin-bottom: 0; }
ExportDialog .export-fields { height: 1fr; scrollbar-size: 1 1; }
ExportDialog .export-dialog Input { height: 1; border: none; padding: 0 1; }
ExportDialog #export-dir-status { height: auto; color: #a8ddff; }
ExportDialog #export-dir-list { height: 3; border: none; background: #0a2352; }
ExportDialog #export-dir-list:focus { background: #0d2e68; }
ExportDialog #export-mode-group { height: auto; }
ExportDialog #export-mode { height: auto; border: none; background: #0a2352; padding: 0; }
ExportDialog #export-mode-hint { height: auto; color: #a8ddff; }
ExportDialog .dialog-actions { margin-top: 0; }
ExportDialog .dialog-actions Button { height: 2; border: none; }
ExportDialog #export-keys { height: auto; color: #a8ddff; }
ExportDialog #export-validation { height: auto; color: #ffb8b2; display: none; }
ExportDialog #export-validation.visible { display: block; }
ExportProgressDialog .export-progress { width: 108; height: 88%; }
ExportProgressDialog #export-status { height: auto; min-height: 1; margin-bottom: 1; }
ExportProgressDialog #export-status.success { color: #a7eaaa; }
ExportProgressDialog #export-status.failure { color: #ffb8b2; }
ExportProgressDialog RichLog { height: 1fr; background: #071b45; border: solid #3868a8; }
ExportProgressDialog #export-progress-keys { height: auto; color: #a8ddff; }
ExportProgressDialog Button { margin-top: 1; }
"""


class ExportDialog(ModalScreen[ProjectRequest | None]):
    TAB_ORDER = ("export-dir", "export-name", "export-mode", "export-version", "export-start", "export-cancel")
    BINDINGS = [
        Binding("escape", "dismiss(None)", show=False, priority=True),
        Binding("tab", "form_tab", show=False, priority=True),
        Binding("shift+tab", "move_focus(-1)", show=False, priority=True),
        Binding("down", "browse", show=False, priority=True),
        Binding("up", "to_directory", show=False, priority=True),
        Binding("backspace", "parent_directory", show=False, priority=True),
        Binding("space", "activate_focused", show=False, priority=True),
        Binding("left,right", "switch_button", show=False, priority=True),
    ]

    def __init__(
        self, ui, board: str, config: Path, save: Callable[[], object], *, input_type: type[Input] = Input,
    ):
        super().__init__()
        self.ui = ui
        self.board = board
        self.config = config
        self.save = save
        self.input_type = input_type
        self.default_directory = REPO_ROOT.parent / f"{board}_project"
        self.mode = "template"
        self._dir_entries: tuple[DirectoryEntry, ...] = ()

    def compose(self) -> ComposeResult:
        installs = discover_toolchains()
        vivado = ", ".join(dict.fromkeys(item.version for item in installs if item.product == "Vivado"))
        vitis = ", ".join(dict.fromkeys(
            item.version if item.has_xsct else self.ui.t("tui_export_no_xsct", version=item.version)
            for item in installs if item.product == "Vitis"
        ))
        with Vertical(classes="dialog export-dialog"):
            yield Static(self.ui.t("tui_export_title"), classes="dialog-title", markup=False)
            with VerticalScroll(classes="export-fields") as fields:
                fields.can_focus = False
                yield Static(self.ui.t("tui_export_dir_hint"), markup=False)
                yield self.input_type(str(self.default_directory), id="export-dir")
                yield Static(id="export-dir-status", markup=False)
                yield OptionList(id="export-dir-list")
                yield Static(self.ui.t("tui_export_name"), markup=False)
                yield self.input_type(id="export-name", placeholder=self.ui.t("tui_export_name_hint"))
                with Vertical(id="export-mode-group"):
                    yield Static(self.ui.t("tui_export_mode"), markup=False)
                    yield OptionList(*(Option(self._mode_prompt(mode), id=mode) for mode in EXPORT_MODES),
                                     id="export-mode", compact=True)
                    yield Static(self.ui.t(f"tui_export_hint_{self.mode}"), id="export-mode-hint", markup=False)
                yield Static(self.ui.t("tui_export_version"), markup=False)
                yield self.input_type(id="export-version", placeholder=self.ui.t("tui_export_auto"))
                missing = self.ui.t("tui_export_not_detected")
                yield Static(
                    self.ui.t("tui_export_toolchains", vivado=vivado or missing, vitis=vitis or missing),
                    id="export-toolchains", markup=False,
                )
            yield Static(id="export-validation", markup=False)
            yield Static(self.ui.t("tui_export_keys"), id="export-keys", markup=False)
            with Horizontal(classes="dialog-actions"):
                yield Button(self.ui.t("tui_export_start"), id="export-start", variant="primary")
                yield Button(self.ui.t("tui_cancel"), id="export-cancel")

    def on_mount(self):
        self.query_one("#export-mode", OptionList).highlighted = EXPORT_MODES.index(self.mode)
        field = self.query_one("#export-dir", Input)
        self.set_focus(field, scroll_visible=False)
        field.action_select_all()
        self._refresh_dir_suggestions(field.value)

    def _mode_prompt(self, mode: str) -> Text:
        prompt = Text("● " if mode == self.mode else "○ ")
        prompt.append(self.ui.t(f"tui_export_mode_{mode}"))
        prompt.append(" · " + self.ui.t(f"tui_export_summary_{mode}"), style="dim")
        return prompt

    def _format_dir_status(self, state: DirectoryBrowseState) -> str:
        if state.status == "empty":
            return f"{state.browse_dir or Path.cwd()} · {self.ui.t('tui_export_dir_listing')}"
        if state.status == "invalid" or state.target is None:
            return self.ui.t("tui_export_bad_dir")
        key = {
            "file": "tui_export_dir_not_dir",
            "project": "tui_export_dir_project",
            "exists": "tui_export_dir_exists",
            "create": "tui_export_dir_missing_sync" if self.mode == "sync" else "tui_export_dir_create",
        }[state.status]
        return f"{state.target} · {self.ui.t(key)}"

    def _refresh_dir_suggestions(self, raw_path: str) -> None:
        state = browse_directory_candidates(raw_path)
        self._dir_entries = state.entries
        self.query_one("#export-dir-status", Static).update(self._format_dir_status(state))
        dir_list = self.query_one("#export-dir-list", OptionList)
        dir_list.clear_options()
        if state.entries:
            dir_list.add_options([Option(Text(entry.label)) for entry in state.entries])
            dir_list.highlighted = 0
        else:
            dir_list.add_option(Option(self.ui.t("tui_export_dir_none"), disabled=True))

    def on_input_changed(self, event: Input.Changed):
        if event.input.id == "export-dir":
            self._refresh_dir_suggestions(event.value)
        self._show_validation()

    def _show_validation(self, message: str = ""):
        status = self.query_one("#export-validation", Static)
        status.update(message)
        status.set_class(bool(message), "visible")

    def check_action(self, action, parameters):
        focused_id = self.focused.id if self.focused is not None else None
        if action == "browse":
            return focused_id == "export-dir" and bool(self._dir_entries)
        if action == "to_directory":
            return focused_id == "export-dir-list" and self.focused.highlighted in (None, 0)
        if action == "parent_directory":
            return focused_id == "export-dir-list" and bool(self._dir_entries) and self._dir_entries[0].is_parent
        if action == "activate_focused":
            return isinstance(self.focused, (OptionList, Button))
        if action == "switch_button":
            return isinstance(self.focused, Button)
        return True

    def action_move_focus(self, direction: int):
        fields = [self.query_one(f"#{field_id}") for field_id in self.TAB_ORDER]
        available = [field for field in fields if not field.disabled]
        if self.focused in available:
            index = (available.index(self.focused) + direction) % len(available)
        else:
            # Directory suggestions are entered with Down, outside the form's Tab order.
            index = 0 if direction < 0 else 1
        self.set_focus(available[index], scroll_visible=False)

    def action_form_tab(self):
        field = self.focused
        if isinstance(field, Input) and field.id == "export-dir":
            completed = complete_directory_input(field.value)
            if completed is not None and completed != field.value:
                field.value = completed
                field.cursor_position = len(completed)
                return
        self.action_move_focus(1)

    def action_browse(self):
        listing = self.query_one("#export-dir-list", OptionList)
        listing.highlighted = 0
        self.set_focus(listing, scroll_visible=False)

    def action_to_directory(self):
        self.set_focus(self.query_one("#export-dir"), scroll_visible=False)

    def _select_directory(self, entry: DirectoryEntry):
        field = self.query_one("#export-dir", Input)
        field.value = directory_input(entry.path)
        field.cursor_position = len(field.value)
        self.set_focus(field, scroll_visible=False)

    def action_parent_directory(self):
        self._select_directory(self._dir_entries[0])

    def action_activate_focused(self):
        if isinstance(self.focused, Button):
            self.focused.press()
        else:
            self.focused.action_select()

    def action_switch_button(self):
        next_id = "#export-cancel" if self.focused.id == "export-start" else "#export-start"
        self.set_focus(self.query_one(next_id, Button), scroll_visible=False)

    def on_descendant_focus(self, event: events.DescendantFocus):
        if self.query_one(".export-fields") in event.widget.ancestors:
            self.call_after_refresh(self._reveal_field, event.widget)

    def _reveal_field(self, focused: Widget):
        if self.focused is focused:
            widget = self.query_one("#export-mode-group") if focused.id == "export-mode" else focused
            widget.scroll_visible(animate=False, immediate=True)

    def on_input_submitted(self, event: Input.Submitted):
        event.stop()
        self.action_move_focus(1)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected):
        event.stop()
        if event.option_list.id == "export-mode":
            self.set_focus(self.query_one("#export-version"), scroll_visible=False)
        elif event.option_list.id == "export-dir-list" and 0 <= event.option_index < len(self._dir_entries):
            self._select_directory(self._dir_entries[event.option_index])

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted):
        if event.option_list.id != "export-mode":
            return
        event.stop()
        if self.mode == event.option.id:
            return
        previous, self.mode = self.mode, event.option.id
        for mode in (previous, self.mode):
            event.option_list.replace_option_prompt(mode, self._mode_prompt(mode))
        self.query_one("#export-name", Input).disabled = self.mode == "sync"
        self.query_one("#export-mode-hint", Static).update(self.ui.t(f"tui_export_hint_{self.mode}"))
        self._show_validation()
        path = self.query_one("#export-dir", Input).value
        self.query_one("#export-dir-status", Static).update(self._format_dir_status(browse_directory_candidates(path)))
        self.call_after_refresh(self._reveal_field, event.option_list)

    def on_button_pressed(self, event: Button.Pressed):
        event.stop()
        if event.button.id == "export-cancel":
            self.dismiss(None)
            return
        if event.button.id != "export-start":
            return
        target = self.query_one("#export-dir", Input).value.strip()
        if not target:
            self._show_validation(self.ui.t("tui_export_empty_dir"))
            return
        try:
            directory = Path(target).expanduser().resolve()
            if (directory.exists() and not directory.is_dir()) or _has_file_ancestor(directory):
                self._show_validation(self.ui.t("tui_export_bad_dir"))
                return
        except (ValueError, OSError, RuntimeError) as error:
            self._show_validation(self.ui.error(error))
            return
        name = None
        if self.mode == "sync":
            if not (directory / "project.json").is_file():
                self._show_validation(self.ui.t("tui_export_no_project"))
                return
        else:
            name = self.query_one("#export-name", Input).value.strip() or None
            try:
                if name or not (directory / "project.json").is_file():
                    project_name(directory, name)
            except ValueError:
                self._show_validation(self.ui.t("tui_export_bad_name"))
                return
        try:
            self.save()
        except (ValueError, OSError) as error:
            self._show_validation(self.ui.error(error))
            return
        self.dismiss(ProjectRequest(
            self.mode, directory, board=self.board, name=name,
            config=self.config if self.mode != "sync" else None,
            tool_version=self.query_one("#export-version", Input).value.strip() or None,
        ))


class ExportProgressDialog(ModalScreen[None]):
    BINDINGS = [
        Binding("escape", "close", show=False, priority=True),
        Binding("tab,shift+tab", "switch_focus", show=False, priority=True),
        Binding("up", "show_log", show=False, priority=True),
        Binding("space", "close_button", show=False, priority=True),
    ]

    def __init__(self, ui, request: ProjectRequest, runner: ExportRunner):
        super().__init__()
        self.ui = ui
        self.request = request
        self.runner = runner
        self.finished = False

    def compose(self) -> ComposeResult:
        with Vertical(classes="dialog export-progress"):
            yield Static(self.ui.t("tui_export_title"), classes="dialog-title", markup=False)
            yield Static(self.ui.t("tui_export_running"), id="export-status", markup=False)
            yield RichLog(id="export-log", wrap=True, max_lines=5000)
            yield Static(self.ui.t("tui_export_progress_keys"), id="export-progress-keys", markup=False)
            yield Button(self.ui.t("tui_export_close"), id="export-close", disabled=True)

    def on_mount(self):
        self.set_focus(self.query_one(RichLog))
        self.run_export()

    def check_action(self, action, parameters):
        return action not in ("show_log", "close_button") or (
            self.focused is not None and self.focused.id == "export-close"
        )

    def action_show_log(self):
        self.set_focus(self.query_one(RichLog))

    def action_switch_focus(self):
        if self.focused is self.query_one(RichLog):
            if self.finished:
                self.set_focus(self.query_one("#export-close"))
        else:
            self.action_show_log()

    @work(thread=True, exit_on_error=False)
    def run_export(self):
        log = self.query_one("#export-log", RichLog)

        def emit(line: str) -> None:
            self.app.call_from_thread(log.write, line)

        try:
            result = self.runner(self.request, emit)
        except Exception as error:
            self.app.call_from_thread(self.finish, None, error)
        else:
            self.app.call_from_thread(self.finish, result)

    def finish(self, result: ProjectResult | None, error: Exception | None = None):
        status = self.query_one("#export-status", Static)
        log = self.query_one("#export-log", RichLog)
        if error is not None:
            status.update(self.ui.t("tui_export_failed"))
            status.add_class("failure")
            log.write(self.ui.error(error))
        else:
            status.update(self.ui.t("tui_export_succeeded"))
            status.add_class("success")
            manifest, paths = result.manifest, result.paths
            log.write(self.ui.t("tui_export_xpr", path=paths.xpr))
            log.write(self.ui.t("tui_export_hw", path=paths.hardware))
            for key, label in (("workspace_path", "workspace"), ("elf_path", "elf"), ("boot_path", "boot")):
                path = manifest.get(key)
                if path is not None:
                    log.write(self.ui.t(f"tui_export_{label}", path=paths.directory / path))
            if not manifest.get("bitstream_included"):
                log.write(self.ui.t("tui_export_without_bit"))
            log.write(self.ui.t("tui_export_next"))
            log.write(result.sync_command())
        self.finished = True
        close = self.query_one("#export-close", Button)
        close.disabled = False
        self.set_focus(close)

    def on_button_pressed(self, event: Button.Pressed):
        event.stop()
        if event.button.id == "export-close":
            self.action_close()

    def action_close(self):
        if self.finished:
            self.dismiss(None)

    action_close_button = action_close
