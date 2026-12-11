#!/usr/bin/env python3
"""Check PF documentation for broken links and machine-local references.

Checks the git-tracked files of one repository:

* ``broken-link``: a relative Markdown link points to a path that is not tracked in
  this repository (a file that exists only in a local workspace counts as broken,
  so results match CI and GitHub rendering);
* ``broken-anchor``: a link fragment does not match a heading in the target
  Markdown file (GitHub heading slugs);
* ``local-reference``: a tracked text file contains a maintainer-local absolute
  path such as ``/Users/<name>/`` or ``$HOME/Documents/``.  # check-docs: ignore

A line containing ``check-docs: ignore`` is exempt from the local-reference check
(for example, the patterns below or test fixtures).

Advisory by default (exit 0, findings printed). ``--strict`` exits 1 on findings.
No third-party dependencies, so it runs in any CI checkout.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

TEXT_SUFFIXES = {
    ".md", ".sh", ".py", ".yml", ".yaml", ".json", ".toml", ".txt", ".sql", ".mk", ".cfg", ".ini", ".js",
}
TEXT_NAMES = {"Makefile", "Dockerfile", ".npmrc", ".env.example"}
LOCAL_PATTERNS = [
    # Not preceded by a URL/path character, so URL paths such as
    # https://host/u/0/home/projects/... are not reported.
    re.compile(r"(?<![\w.~/-])/Users/[A-Za-z0-9._-]+/"),
    re.compile(r"(?<![\w.~/-])/home/(?!runner/)[A-Za-z0-9._-]+/"),
    re.compile(r"\$HOME/Documents/"),  # check-docs: ignore
    re.compile(r"~/Documents/"),  # check-docs: ignore
]
LINK_RE = re.compile(r"(?<!!)\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)")
FENCE_RE = re.compile(r"^\s*(```|~~~)")
INLINE_CODE_RE = re.compile(r"`[^`]*`")
HEADING_RE = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
SKIP_SCHEMES = ("http://", "https://", "mailto:", "tel:", "ftp://")
IGNORE_MARKER = "check-docs: ignore"


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    kind: str
    detail: str

    def render(self, github: bool) -> str:
        if github:
            return f"::warning file={self.path},line={self.line}::{self.kind}: {self.detail}"
        return f"{self.path}:{self.line}: {self.kind}: {self.detail}"


def slugify(text: str) -> str:
    """Return the GitHub anchor slug for a heading text."""
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = text.strip().lower()
    text = re.sub(r"[^\w\- ]", "", text, flags=re.UNICODE)
    return text.replace(" ", "-")


def strip_code(lines: list[str]) -> list[str]:
    """Blank fenced code blocks and inline code spans, keeping line numbers."""
    out: list[str] = []
    in_fence = False
    for line in lines:
        if FENCE_RE.match(line):
            in_fence = not in_fence
            out.append("")
            continue
        out.append("" if in_fence else INLINE_CODE_RE.sub("", line))
    return out


def anchors_for(markdown: str) -> set[str]:
    """Return all heading anchors GitHub would generate for a Markdown document."""
    anchors: set[str] = set()
    counts: dict[str, int] = {}
    in_fence = False
    for line in markdown.splitlines():
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = HEADING_RE.match(line)
        if not match:
            continue
        slug = slugify(match.group(2))
        n = counts.get(slug, 0)
        anchors.add(slug if n == 0 else f"{slug}-{n}")
        counts[slug] = n + 1
    return anchors


def tracked_files(root: Path) -> list[str]:
    result = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"], check=True, capture_output=True, text=True
    )
    return [p for p in result.stdout.split("\0") if p]


def is_text(rel: str) -> bool:
    path = Path(rel)
    return path.suffix in TEXT_SUFFIXES or path.name in TEXT_NAMES


def tracked_paths(files: list[str]) -> set[str]:
    """Return tracked files plus every directory that contains a tracked file."""
    paths = set(files)
    for rel in files:
        parent = Path(rel).parent
        while str(parent) not in (".", ""):
            paths.add(parent.as_posix())
            parent = parent.parent
    paths.add("")
    return paths


def check_links(
    root: Path, rel: str, text: str, cache: dict[Path, set[str]], tracked: set[str]
) -> list[Finding]:
    findings: list[Finding] = []
    source = root / rel
    for number, line in enumerate(strip_code(text.splitlines()), start=1):
        for target in LINK_RE.findall(line):
            if target.startswith(SKIP_SCHEMES) or target.startswith("<"):
                continue
            path_part, _, fragment = target.partition("#")
            if path_part:
                resolved = (root / path_part.lstrip("/")) if path_part.startswith("/") else (source.parent / path_part)
                resolved = Path(os.path.normpath(resolved))
                try:
                    inside = resolved.relative_to(root).as_posix()
                except ValueError:
                    findings.append(Finding(rel, number, "broken-link", f"{target} (outside the repository)"))
                    continue
                if inside == ".":
                    inside = ""
                if inside not in tracked:
                    findings.append(Finding(rel, number, "broken-link", target))
                    continue
            else:
                resolved = source
            if fragment and resolved.suffix == ".md" and resolved.is_file():
                if resolved not in cache:
                    cache[resolved] = anchors_for(resolved.read_text(encoding="utf-8", errors="replace"))
                if fragment.lower() not in cache[resolved]:
                    findings.append(Finding(rel, number, "broken-anchor", target))
    return findings


def check_local_references(rel: str, text: str) -> list[Finding]:
    findings: list[Finding] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if IGNORE_MARKER in line:
            continue
        for pattern in LOCAL_PATTERNS:
            match = pattern.search(line)
            if match:
                findings.append(Finding(rel, number, "local-reference", match.group(0)))
                break
    return findings


def check_repository(root: Path) -> list[Finding]:
    findings: list[Finding] = []
    cache: dict[Path, set[str]] = {}
    files = tracked_files(root)
    tracked = tracked_paths(files)
    for rel in files:
        if not is_text(rel) or not (root / rel).is_file():
            continue
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
        if rel.endswith(".md"):
            findings.extend(check_links(root, rel, text, cache, tracked))
        findings.extend(check_local_references(rel, text))
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", default=".", help="repository root to check (default: current directory)")
    parser.add_argument("--strict", action="store_true", help="exit 1 when any finding is reported")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    findings = check_repository(root)
    github = os.environ.get("GITHUB_ACTIONS") == "true"
    for finding in findings:
        print(finding.render(github))
    print(f"check_docs: {len(findings)} finding(s) in {root.name}", file=sys.stderr)
    return 1 if findings and args.strict else 0


if __name__ == "__main__":
    sys.exit(main())
