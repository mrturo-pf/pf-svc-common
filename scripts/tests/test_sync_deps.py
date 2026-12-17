"""Tests for scripts/sync_deps.py; everything runs inside temporary directories."""

import contextlib
import io
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import sync_deps  # noqa: E402


class ExtractDepsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def write(self, text):
        path = self.tmp / "pyproject.toml"
        path.write_text(text, encoding="utf-8")
        return path

    def test_runtime_and_dev_core_and_non_core(self):
        path = self.write(
            "[project]\n"
            'dependencies = ["fastapi>=0.1", "uvicorn[standard]>=2", "requests>=2"]\n'
            "[project.optional-dependencies]\n"
            'dev = ["pytest>=8", "black>=24"]\n'
        )
        self.assertEqual(
            sync_deps.extract_deps(path),
            {
                "fastapi": "fastapi>=0.1",
                "uvicorn": "uvicorn[standard]>=2",
                "pytest": "pytest>=8",
            },
        )

    def test_missing_sections(self):
        self.assertEqual(sync_deps.extract_deps(self.write("[tool.x]\na = 1\n")), {})


class MainTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        fake_file = self.root / "pf-svc-common" / "scripts" / "sync_deps.py"
        patcher = mock.patch.object(sync_deps, "__file__", str(fake_file))
        patcher.start()
        self.addCleanup(patcher.stop)

    def service(self, name, deps):
        d = self.root / name
        d.mkdir(exist_ok=True)
        (d / "pyproject.toml").write_text(
            "[project]\ndependencies = [%s]\n" % ", ".join(f'"{x}"' for x in deps),
            encoding="utf-8",
        )

    def run_main(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = sync_deps.main()
        return code, out.getvalue()

    def test_income_missing(self):
        code, out = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("pf-svc-income", out)
        self.assertIn("not found", out)

    def test_reference_missing(self):
        self.service("pf-svc-income", ["fastapi>=1"])
        code, out = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("pf-svc-reference", out)
        self.assertIn("not found", out)

    def test_synchronized(self):
        self.service("pf-svc-income", ["fastapi>=1", "requests>=1"])
        self.service("pf-svc-reference", ["fastapi>=1"])
        code, out = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn("synchronized", out)

    def test_mismatches(self):
        self.service("pf-svc-income", ["fastapi>=1", "structlog>=2"])
        self.service("pf-svc-reference", ["fastapi>=2", "pydantic>=2"])
        code, out = self.run_main()
        self.assertEqual(code, 1)
        self.assertIn("fastapi>=1", out)
        self.assertIn("fastapi>=2", out)
        self.assertIn("MISSING", out)
        self.assertIn("Found 3 mismatch(es)", out)


class EntryPointTest(unittest.TestCase):
    def test_dunder_main_exits_with_main_status(self):
        # Path.exists is patched so no sibling repository is ever touched.
        with mock.patch("pathlib.Path.exists", return_value=False):
            with contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit) as ctx:
                    runpy.run_path(str(SCRIPTS / "sync_deps.py"), run_name="__main__")
        self.assertEqual(ctx.exception.code, 1)


if __name__ == "__main__":
    unittest.main()
