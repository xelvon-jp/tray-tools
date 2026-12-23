"""EDDy の「別プロセスの Python を起こさない」設定(editor/child_python.py)。"""
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from editor import child_python, macro_py, rxfind  # noqa: E402
from editor import window as windowmod  # noqa: E402


class ChildPythonTest(unittest.TestCase):
    def tearDown(self):
        child_python.configure({})

    def test_default_is_allowed(self):
        for section in (None, {}, {"allow_child_python": True}):
            child_python.configure(section)
            self.assertTrue(child_python.allowed)

    def test_off_never_starts_a_process(self):
        child_python.configure({"allow_child_python": False})
        with mock.patch.object(subprocess, "Popen", side_effect=AssertionError("起動した")):
            with self.assertRaises(rxfind.RegexFault):
                rxfind.run_operation("find_next", text="a", pattern="a")
            with self.assertRaises(macro_py.PythonMacroError):
                macro_py.PythonStepper("x = 1", object())
            self.assertIsNone(windowmod.trial_patterns(["a"]))


if __name__ == "__main__":
    unittest.main()
