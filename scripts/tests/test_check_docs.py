"""Tests for scripts/check_docs.py (run with: python3 -m unittest discover -s scripts/tests)."""

from __future__ import annotations

import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import check_docs  # noqa: E402


def make_repo(files: dict[str, str]) -> Path:
    """Create a temporary git repository containing the given tracked files."""
    root = Path(tempfile.mkdtemp())
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    return root


def kinds(findings: list[check_docs.Finding]) -> list[str]:
    return sorted(f.kind for f in findings)


class SlugTests(unittest.TestCase):
    def test_github_style_slug(self) -> None:
        self.assertEqual(check_docs.slugify("Repository contribution workflow"), "repository-contribution-workflow")
        self.assertEqual(check_docs.slugify("Environments: LOCAL vs GCP"), "environments-local-vs-gcp")
        self.assertEqual(check_docs.slugify("`X-Request-ID` contract"), "x-request-id-contract")
        self.assertEqual(check_docs.slugify("Chained requests (pf-svc-income: preview → import)"),
                         "chained-requests-pf-svc-income-preview--import")

    def test_duplicate_headings_get_suffixes(self) -> None:
        anchors = check_docs.anchors_for("# A\n## Notes\n## Notes\n")
        self.assertIn("notes", anchors)
        self.assertIn("notes-1", anchors)


class LinkTests(unittest.TestCase):
    def test_valid_links_and_anchors_pass(self) -> None:
        root = make_repo({
            "README.md": "[a](docs/x.md) [b](docs/x.md#second-part) [c](#top) [d](https://example.com)\n# Top\n",
            "docs/x.md": "# X\n## Second part\n[up](../README.md)\n",
        })
        self.assertEqual(check_docs.check_repository(root), [])

    def test_missing_file_is_reported(self) -> None:
        root = make_repo({"README.md": "[a](docs/missing.md)\n"})
        self.assertEqual(kinds(check_docs.check_repository(root)), ["broken-link"])

    def test_missing_anchor_is_reported(self) -> None:
        root = make_repo({"README.md": "# Title\n[a](#nope)\n"})
        self.assertEqual(kinds(check_docs.check_repository(root)), ["broken-anchor"])

    def test_links_in_code_are_ignored(self) -> None:
        root = make_repo({"README.md": "`[a](missing.md)`\n```\n[b](missing.md)\n```\n"})
        self.assertEqual(check_docs.check_repository(root), [])

    def test_untracked_target_is_reported_even_if_it_exists_on_disk(self) -> None:
        root = make_repo({"README.md": "[m](modules/other/AGENTS.md)\n"})
        (root / "modules/other").mkdir(parents=True)
        (root / "modules/other/AGENTS.md").write_text("# Other\n", encoding="utf-8")
        self.assertEqual(kinds(check_docs.check_repository(root)), ["broken-link"])

    def test_link_outside_repository_is_reported(self) -> None:
        root = make_repo({"docs/a.md": "[s](../../outside/README.md)\n"})
        findings = check_docs.check_repository(root)
        self.assertEqual(kinds(findings), ["broken-link"])
        self.assertIn("outside the repository", findings[0].detail)

    def test_link_to_tracked_directory_passes(self) -> None:
        root = make_repo({"README.md": "[d](docs/)\n", "docs/a.md": "# A\n"})
        self.assertEqual(check_docs.check_repository(root), [])

    def test_repository_root_relative_link(self) -> None:
        root = make_repo({"docs/a.md": "[r](/README.md)\n", "README.md": "# R\n"})
        self.assertEqual(check_docs.check_repository(root), [])


class LocalReferenceTests(unittest.TestCase):
    def test_home_paths_are_reported_in_tracked_text_files(self) -> None:
        root = make_repo({
            "README.md": "Clone into /Users/someone/Documents/pf\n",  # check-docs: ignore
            "scripts/run.sh": 'source "$HOME/Documents/scripts/helper.sh"\n',  # check-docs: ignore
            "ci.yml": "path: /home/alice/work\n",  # check-docs: ignore
        })
        self.assertEqual(kinds(check_docs.check_repository(root)), ["local-reference"] * 3)

    def test_placeholders_and_runner_paths_are_allowed(self) -> None:
        root = make_repo({
            "README.md": "Example: /Users/<name>/Documents/... and /home/runner/work and ~/.bashrc\n"
                         "See https://script.google.com/u/0/home/projects/abc/edit\n",
        })
        self.assertEqual(check_docs.check_repository(root), [])


class IgnoreMarkerTests(unittest.TestCase):
    def test_marked_lines_are_exempt_from_local_reference_check(self) -> None:
        root = make_repo({
            "notes.md": "pattern /Users/x/ here  <!-- check-docs: ignore -->\n",  # check-docs: ignore
        })
        self.assertEqual(check_docs.check_repository(root), [])


class ExitCodeTests(unittest.TestCase):
    def test_advisory_mode_exits_zero_and_strict_exits_one(self) -> None:
        root = make_repo({"README.md": "[a](missing.md)\n"})
        # Silence output so CI does not render fixture findings as annotations.
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(check_docs.main(["--root", str(root)]), 0)
            self.assertEqual(check_docs.main(["--root", str(root), "--strict"]), 1)


if __name__ == "__main__":
    unittest.main()
