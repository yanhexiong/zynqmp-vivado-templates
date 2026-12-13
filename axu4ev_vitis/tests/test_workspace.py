"""XSCT workspace contract for axu4ev."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests"))
from vitis_workspace_cases import WorkspaceTclCases


class WorkspaceTcl(WorkspaceTclCases, unittest.TestCase):
    board = "axu4ev"
