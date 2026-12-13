"""Project export interactions in the axu4ev configuration editor."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
from tui_export_cases import ExportPilotCases


class ProjectExportTUI(ExportPilotCases, unittest.IsolatedAsyncioTestCase):
    board = "axu4ev"
