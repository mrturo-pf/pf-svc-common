#!/usr/bin/env python3
"""Compare the API Gateway route map with a live configuration, or check the map alone.

    gateway_route_drift.py compare <route-map.json> <live.json>
    gateway_route_drift.py rules <route-map.json>

``compare`` takes the checked-in Swagger 2.0 route map and a second file that is either a
Swagger 2.0 document or a full-view API configuration description (``openapiDocuments`` with a
base64 ``contents`` and ``gatewayServiceAccount``). It reports differences in operation
presence, effective security, backend address, audience, deadline, path_translation, the
referenced securityDefinitions and, for a full view, the gateway service account. The expected
service account comes only from the environment variable
``PF_GATEWAY_EXPECTED_SERVICE_ACCOUNT`` (never argv).
``rules`` checks the route map alone (deadline 0 < d <= 300, one backend address, audience equal
to it, defined security references, no ``/user/internal`` path, no brace in the first segment and no brace in the second segment under ``/user``).
Hardening (code and security reviews): a path may not have an empty, ``.`` or ``..`` segment and is
at most 512 characters (``invalid-path``); names are at most 128 characters (``invalid-name``);
a file over 5 MiB or not a regular file is ``unreadable`` (read bounded, never opened if
FIFO/device/socket); an integer too long for ``json`` is ``invalid-number``; equality is
type-aware (``True`` is not ``1``) for ``path_translation`` and the compared definitions.

Output (stdout) holds only methods, paths, field names and reason codes, never a value.
Errors go to stderr as ``error <code>``. Exit codes: 0 no difference, 1 at least one
difference or rule failure, 2 could not compare (2 beats 1; zero operations is never 0; no
``result`` line on 2). One top-level handler turns any unexpected exception into
``error internal`` with no traceback, because a traceback can quote a value.

Decisions where the design is silent: ``rules`` with zero operations exits 2 (``no-operations``);
a non-numeric deadline exits 2 (``invalid-number``) in both modes; ``rules`` prints
``rule-failed METHOD PATH <field>`` with field ``deadline``, ``address``, ``audience``,
``security`` or ``path``, plus ``rule-failed top-level security`` for an undefined top-level
reference, and one ``result operations=N differences=M`` line on exit 0 or 1.

Stdlib only.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import os
import re
import stat
import sys
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

SA_ENV = "PF_GATEWAY_EXPECTED_SERVICE_ACCOUNT"
METHODS = ("get", "put", "post", "delete", "options", "head", "patch")
PATH_RE = re.compile(r"/[A-Za-z0-9._~{}/-]*")
NAME_RE = re.compile(r"[A-Za-z0-9_.-]+")
# shortcut: duplicates the proxy and Cloud Run timeout (300 s); change it together with them.
MAX_DEADLINE = 300
# Caps. Input: one 5 MiB cap on the file; there is no separate decoded-``contents`` cap because
# the base64 decode is always smaller than the file that carries it, so one cap suffices.
MAX_INPUT = 5 * 1024 * 1024
MAX_PATH = 512
MAX_NAME = 128
MAX_DEPTH = 100  # a route map nests about 8 levels
MISSING = object()
# (key inside x-google-backend, name printed)
BACKEND_FIELDS = (("address", "address"), ("jwt_audience", "audience"),
                  ("deadline", "deadline"), ("path_translation", "path_translation"))


class Fail(Exception):
    """Cannot compare; ``code`` is printed as ``error <code>``."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Operation:
    security: frozenset
    backend: dict


@dataclass(frozen=True)
class Document:
    ops: dict  # (path, METHOD) -> Operation
    definitions: dict
    top_security: frozenset
    full_view: bool = False
    service_account: Any = MISSING


def _pairs(pairs: list) -> dict:
    out: dict = {}
    for key, value in pairs:
        if key in out:
            raise Fail("duplicate-key")
        out[key] = value
    return out


def _constant(_name: str) -> Any:
    raise Fail("invalid-number")


def parse_json(text: str) -> Any:
    try:
        doc = json.loads(text, parse_float=Decimal, parse_constant=_constant, object_pairs_hook=_pairs)
    except json.JSONDecodeError:
        raise Fail("not-json") from None
    except ValueError:  # Python 3.11+ int digit limit (not a JSONDecodeError)
        raise Fail("invalid-number") from None
    # Newer Python parses any depth without RecursionError; refuse absurd nesting (reported as not-json).
    stack = [(doc, 1)]
    while stack:
        node, depth = stack.pop()
        if depth > MAX_DEPTH:
            raise Fail("not-json")
        if isinstance(node, (dict, list)):
            stack.extend((child, depth + 1) for child in (node.values() if isinstance(node, dict) else node))
    return doc


def valid_path(path: str) -> bool:
    """Regex, length cap, and no empty, ``.`` or ``..`` segment (one trailing slash is allowed)."""
    if len(path) > MAX_PATH or not PATH_RE.fullmatch(path):
        return False
    segs = path[1:].split("/")
    if segs[-1] == "":
        segs.pop()
    return not any(seg in ("", ".", "..") for seg in segs)


def same(a: Any, b: Any) -> bool:
    """Equality where a bool is never equal to a number; numbers (int/Decimal) compare by value."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    if isinstance(a, (dict, list)) or isinstance(b, (dict, list)):
        return False
    return a == b


def canon_security(raw: Any) -> frozenset:
    """Swagger 2.0: list = OR of requirements, schemes inside one requirement = AND."""
    if not isinstance(raw, list):
        raise Fail("not-swagger-2")
    reqs = set()
    for req in raw:
        if not isinstance(req, dict):
            raise Fail("not-swagger-2")
        pairs = []
        for name, scopes in req.items():
            if len(name) > MAX_NAME or not NAME_RE.fullmatch(name):
                raise Fail("invalid-name")
            if not isinstance(scopes, list) or not all(isinstance(s, str) for s in scopes):
                raise Fail("not-swagger-2")
            pairs.append((name, tuple(sorted(scopes))))
        reqs.add(frozenset(pairs))
    return frozenset(reqs)


def sec_names(security: frozenset) -> set:
    return {name for req in security for name, _ in req}


def build(doc: Any, full_view: bool = False, service_account: Any = MISSING) -> Document:
    if not isinstance(doc, dict) or doc.get("swagger") != "2.0":
        raise Fail("not-swagger-2")
    paths = doc.get("paths")
    defs = doc.get("securityDefinitions", {})
    top_backend = doc.get("x-google-backend", {})
    if not isinstance(paths, dict) or not isinstance(defs, dict) or not isinstance(top_backend, dict):
        raise Fail("not-swagger-2")
    for name in defs:
        if len(name) > MAX_NAME or not NAME_RE.fullmatch(name):
            raise Fail("invalid-name")
    top_security = canon_security(doc.get("security", []))
    ops: dict = {}
    for path, item in paths.items():
        if not valid_path(path):
            raise Fail("invalid-path")
        if not isinstance(item, dict):
            raise Fail("not-swagger-2")
        for key, op in item.items():
            if key in METHODS:
                if not isinstance(op, dict):
                    raise Fail("not-swagger-2")
                security = canon_security(op["security"]) if "security" in op else top_security
                backend = op["x-google-backend"] if "x-google-backend" in op else top_backend
                if not isinstance(backend, dict):
                    raise Fail("not-swagger-2")
                deadline = backend.get("deadline", 0)
                if isinstance(deadline, bool) or not isinstance(deadline, (int, Decimal)):
                    raise Fail("invalid-number")
                ops[(path, key.upper())] = Operation(security, backend)
            elif key != "parameters" and not key.startswith("x-"):
                raise Fail("unknown-path-key")
    if not ops:
        raise Fail("no-operations")
    return Document(ops, defs, top_security, full_view, service_account)


def load(path: str) -> Document:
    try:
        # O_NONBLOCK: opening a FIFO never blocks; fstat on the descriptor closes the stat/open race.
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise Fail("unreadable")
            data = handle.read(MAX_INPUT + 1)  # never more than the cap plus one byte
        if len(data) > MAX_INPUT:
            raise Fail("unreadable")
        text = data.decode("utf-8")
    except OSError:
        raise Fail("unreadable") from None
    except UnicodeDecodeError:
        raise Fail("not-json") from None
    doc = parse_json(text)
    if not (isinstance(doc, dict) and "openapiDocuments" in doc):
        return build(doc)
    docs = doc["openapiDocuments"]
    if not isinstance(docs, list) or len(docs) != 1:
        raise Fail("document-count")
    try:
        contents = docs[0]["document"]["contents"]
        raw = base64.b64decode(contents, validate=True)
    except (KeyError, TypeError, IndexError, ValueError, binascii.Error):
        raise Fail("invalid-base64") from None
    try:
        inner = parse_json(raw.decode("utf-8"))
    except UnicodeDecodeError:
        raise Fail("not-json") from None
    return build(inner, True, doc.get("gatewayServiceAccount", MISSING))


def present(doc: Document, path: str, method: str, key: str) -> Any:
    return doc.ops[(path, method)].backend.get(key, MISSING)


def compare(repo: Document, live: Document) -> tuple:
    lines: list = []
    diffs = 0
    for path, method in sorted(set(repo.ops) | set(live.ops)):
        in_repo, in_live = (path, method) in repo.ops, (path, method) in live.ops
        if not (in_repo and in_live):
            lines.append(f"{'only-in-repo' if in_repo else 'only-in-live'} {method} {path}")
            diffs += 1
            continue
        if repo.ops[(path, method)].security != live.ops[(path, method)].security:
            lines.append(f"differs {method} {path} security")
            diffs += 1
        for key, label in BACKEND_FIELDS:
            a, b = present(repo, path, method, key), present(live, path, method, key)
            if a is MISSING and b is MISSING:
                reason = " missing-in-both" if key == "deadline" else None
            elif a is MISSING or b is MISSING:
                reason = " missing-in-repo" if a is MISSING else " missing-in-live"
            else:
                reason = "" if not same(a, b) else None
            if reason is not None:
                lines.append(f"differs {method} {path} {label}{reason}")
                diffs += 1
    referenced = set()
    for doc in (repo, live):
        for op in doc.ops.values():
            referenced |= sec_names(op.security)
    for name in sorted(referenced):
        if not same(repo.definitions.get(name, MISSING), live.definitions.get(name, MISSING)):
            lines.append(f"differs securityDefinitions {name}")
            diffs += 1
    if live.full_view:
        expected = os.environ.get(SA_ENV)
        if not expected:
            raise Fail("expected-service-account-missing")
        if live.service_account == expected:
            lines.append("matches config gatewayServiceAccount")
        else:
            lines.append("differs config gatewayServiceAccount")
            diffs += 1
    else:
        lines.append("skipped config gatewayServiceAccount")
    lines.append(f"result operations={len(set(repo.ops) | set(live.ops))} differences={diffs}")
    return lines, diffs


def check_rules(doc: Document) -> tuple:
    lines: list = []
    addresses = Counter(a for a in (present(doc, p, m, "address") for p, m in doc.ops) if isinstance(a, str) and a)
    reference = min(addresses, key=lambda a: (-addresses[a], a)) if addresses else None
    for path, method in sorted(doc.ops):
        op = doc.ops[(path, method)]
        failed = []
        deadline = op.backend.get("deadline", MISSING)
        if deadline is MISSING or not 0 < deadline <= MAX_DEADLINE:
            failed.append("deadline")
        address = op.backend.get("address")
        if not (isinstance(address, str) and address and address == reference):
            failed.append("address")
        if not (isinstance(address, str) and address and op.backend.get("jwt_audience") == address):
            failed.append("audience")
        if not sec_names(op.security) <= set(doc.definitions):
            failed.append("security")
        parts = path.split("/")
        if path == "/user/internal" or path.startswith("/user/internal/") or re.search(r"[{}]", parts[1]) or (
                parts[1] == "user" and len(parts) > 2 and re.search(r"[{}]", parts[2])):
            failed.append("path")
        lines += [f"rule-failed {method} {path} {name}" for name in failed]
    if not sec_names(doc.top_security) <= set(doc.definitions):
        lines.append("rule-failed top-level security")
    diffs = len(lines)
    lines.append(f"result operations={len(doc.ops)} differences={diffs}")
    return lines, diffs


def run(args: argparse.Namespace) -> int:
    if args.mode == "compare":
        lines, diffs = compare(load(args.route_map), load(args.live))
    else:
        lines, diffs = check_rules(load(args.route_map))
    sys.stdout.write("".join(line + "\n" for line in lines))
    return 1 if diffs else 0


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="mode", required=True)
    cmp_parser = sub.add_parser("compare", help="compare the route map with a live document")
    cmp_parser.add_argument("route_map")
    cmp_parser.add_argument("live")
    rules_parser = sub.add_parser("rules", help="check the route map alone")
    rules_parser.add_argument("route_map")
    args = parser.parse_args(argv)
    try:
        return run(args)
    except Fail as exc:
        print(f"error {exc.code}", file=sys.stderr)
    except Exception:  # noqa: BLE001 - includes RecursionError; a traceback could quote a value
        print("error internal", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
