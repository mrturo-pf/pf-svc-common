"""Coverage tests for scripts/check_docs.py (run with: python3 -m unittest discover -s scripts/tests)."""

from __future__ import annotations

import contextlib
import io
import os
import runpy
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import check_docs  # noqa: E402
from test_check_docs import kinds, make_repo  # noqa: E402

SCRIPT = Path(check_docs.__file__)


def run_main(argv: list[str], env: dict[str, str]) -> tuple[int, str]:
    out = io.StringIO()
    with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = check_docs.main(argv)
    return code, out.getvalue()


class RenderTests(unittest.TestCase):
    def test_github_actions_output_uses_warning_annotations(self) -> None:
        root = make_repo({"README.md": "[a](missing.md)\n"})
        code, out = run_main(["--root", str(root)], {"GITHUB_ACTIONS": "true"})
        self.assertEqual(code, 0)
        self.assertEqual(out, "::warning file=README.md,line=1::broken-link: missing.md\n")

    def test_plain_output_outside_github_actions(self) -> None:
        root = make_repo({"README.md": "[a](missing.md)\n"})
        code, out = run_main(["--root", str(root)], {"GITHUB_ACTIONS": "false"})
        self.assertEqual(code, 0)
        self.assertEqual(out, "README.md:1: broken-link: missing.md\n")


class AnchorTests(unittest.TestCase):
    def test_headings_inside_fenced_blocks_are_not_anchors(self) -> None:
        anchors = check_docs.anchors_for("# Real\n```\n# Hidden\n```\n## After\n")
        self.assertEqual(anchors, {"real", "after"})

    def test_link_to_heading_inside_fence_is_broken_anchor(self) -> None:
        root = make_repo({
            "README.md": "[a](docs/x.md#hidden)\n",
            "docs/x.md": "# X\n~~~\n# Hidden\n~~~\n",
        })
        self.assertEqual(kinds(check_docs.check_repository(root)), ["broken-anchor"])

    def test_repeated_fragments_to_one_file_use_the_cache(self) -> None:
        root = make_repo({
            "README.md": "[a](docs/x.md#one) [b](docs/x.md#two) [c](docs/x.md#nope)\n",
            "docs/x.md": "# One\n## Two\n",
        })
        with mock.patch.object(check_docs, "anchors_for", wraps=check_docs.anchors_for) as spy:
            findings = check_docs.check_repository(root)
        self.assertEqual(kinds(findings), ["broken-anchor"])
        self.assertEqual(spy.call_count, 1)


class PathTests(unittest.TestCase):
    def test_link_to_repository_root_passes(self) -> None:
        root = make_repo({"docs/a.md": "[r](..)\n", "README.md": "# R\n"})
        self.assertEqual(check_docs.check_repository(root), [])

    def test_non_text_and_missing_tracked_files_are_skipped(self) -> None:
        root = make_repo({
            "logo.png": "[a](missing.md)\n",
            "gone.md": "[a](missing.md)\n",
            "README.md": "# R\n",
        })
        (root / "gone.md").unlink()  # tracked in the index but absent on disk
        self.assertEqual(check_docs.check_repository(root), [])


class EntryPointTests(unittest.TestCase):
    def test_running_the_script_exits_with_main_status(self) -> None:
        root = make_repo({"README.md": "[a](missing.md)\n"})
        argv = [str(SCRIPT), "--root", str(root), "--strict"]
        with mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as raised:
                runpy.run_path(str(SCRIPT), run_name="__main__")
        self.assertEqual(raised.exception.code, 1)


if __name__ == "__main__":
    unittest.main()
