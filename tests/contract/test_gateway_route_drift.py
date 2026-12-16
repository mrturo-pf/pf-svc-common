"""Contract tests for scripts/gateway_route_drift.py (IMP-043, tests first).

Run with: python3 -m unittest discover -s tests/contract

Black-box: every case runs the script through ``subprocess`` from the repository root. Fixtures are
the checked-in route map plus deep-copied mutations written to a temporary directory. The full-view
configuration is built in the test with a synthetic service account. Real addresses, audiences and
issuers are read from the fixture at runtime only to prove they are never printed.
"""

from __future__ import annotations

import base64
import copy
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "gateway_route_drift.py"
ROUTE_MAP = REPO / "gateway" / "openapi" / "pf-svc-gateway-proxy.json"

SA_ENV = "PF_GATEWAY_EXPECTED_SERVICE_ACCOUNT"
SA = "backend@example.invalid"
OTHER_SA = "other@example.invalid"
CHANGED_ADDR = "https://changed.example.invalid"
CHANGED_AUD = "https://changed-audience.example.invalid"
METHODS = ("get", "put", "post", "delete", "options", "head", "patch")
SECRET_KEYS = {"address", "jwt_audience", "x-google-issuer", "x-google-jwks_uri", "x-google-audiences",
               "authorizationUrl"}
ERROR_CODES = ("unreadable|not-json|duplicate-key|not-swagger-2|document-count|invalid-base64|invalid-number|"
               "no-operations|expected-service-account-missing|unknown-path-key|invalid-path|invalid-name|internal")

_M = "(?:GET|PUT|POST|DELETE|OPTIONS|HEAD|PATCH)"
_PATH = r"/[A-Za-z0-9._~{}/-]*"
_FIELD = r"[A-Za-z_]+"
_REASON = r"(?: [a-z-]+)?"
# Output grammar of recommendation section 4; stdout lines must match one alternative exactly.
GRAMMAR = re.compile("|".join([
    rf"differs {_M} {_PATH} {_FIELD}{_REASON}",
    r"differs securityDefinitions [A-Za-z0-9_.-]+",
    r"differs config gatewayServiceAccount",
    rf"only-in-repo {_M} {_PATH}",
    rf"only-in-live {_M} {_PATH}",
    r"matches config gatewayServiceAccount",
    r"skipped config gatewayServiceAccount",
    r"rule-failed [A-Za-z0-9_./{}~ -]+",
    r"result operations=\d+ differences=\d+",
]))

SECURITY_FIELD = "security"
ADDRESS_FIELD = "address"
AUDIENCE_FIELD = "audience|jwt_audience"
DEADLINE_FIELD = "deadline"
TRANSLATION_FIELD = "path_translation|path-translation|pathTranslation"


def ops(doc):
    for path, item in doc["paths"].items():
        for method in METHODS:
            if method in item:
                yield path, method, item[method]


def first_op(doc, pred=None):
    for path, method, op in ops(doc):
        if pred is None or pred(op):
            return path, method, op
    raise AssertionError("the route map has no operation matching the test's requirement")


def at(doc, path, method):
    return doc["paths"][path][method]


def secrets_from(doc):
    found = set()

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key in SECRET_KEYS and isinstance(value, str) and value:
                    found.add(value)
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(doc)
    return sorted(found)


def define(doc, *names):
    for name in names:
        doc.setdefault("securityDefinitions", {})[name] = {"type": "apiKey", "name": "x-key", "in": "header"}


def full_view(doc_or_text, sa=SA, documents=1):
    text = doc_or_text if isinstance(doc_or_text, str) else json.dumps(doc_or_text)
    contents = base64.b64encode(text.encode()).decode()
    return {
        "openapiDocuments": [{"document": {"path": "openapi.json", "contents": contents}} for _ in range(documents)],
        "gatewayServiceAccount": sa,
    }


def reverse_keys(node):
    if isinstance(node, dict):
        return {k: reverse_keys(v) for k, v in reversed(list(node.items()))}
    if isinstance(node, list):
        return [reverse_keys(v) for v in node]
    return node


def with_extra_json(doc, fragment):
    """Serialize doc and append raw JSON members (used to build duplicate keys)."""
    return json.dumps(doc)[:-1] + ", " + fragment + "}"


class DriftCase(unittest.TestCase):
    def setUp(self) -> None:
        # Without this guard a missing script exits 2 and would make the exit-2 cases pass wrongly.
        self.assertTrue(SCRIPT.is_file(), "scripts/gateway_route_drift.py does not exist yet (IMP-043 tests first)")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.base = json.loads(ROUTE_MAP.read_text(encoding="utf-8"))
        self.count = len(list(ops(self.base)))
        self.assertGreater(self.count, 0)
        self.secrets = secrets_from(self.base) + [SA, OTHER_SA, CHANGED_ADDR, CHANGED_AUD]
        self.assertGreaterEqual(len(self.secrets), 6)

    # -- running -----------------------------------------------------------------------------
    def put(self, name, content):
        if isinstance(content, Path):
            return content
        path = self.tmp / name
        path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")
        return path

    def run_script(self, *args, sa=None):
        env = {k: v for k, v in os.environ.items() if k != SA_ENV}
        if sa is not None:
            env[SA_ENV] = sa
        proc = subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], cwd=REPO, env=env,
                              capture_output=True, text=True, timeout=120)
        self.check_invariants(proc)
        return proc

    def cmp(self, repo, live, sa=None):
        return self.run_script("compare", self.put("repo.json", repo), self.put("live.json", live), sa=sa)

    def rules(self, doc):
        return self.run_script("rules", self.put("repo.json", doc))

    def check_invariants(self, proc):
        """Case 11: no fixture value leaks, every stdout line fits the grammar, exit 2 never looks clean."""
        out_lines = proc.stdout.splitlines()
        for stream, text in (("stdout", proc.stdout), ("stderr", proc.stderr)):
            self.assertNotIn("Traceback", text, f"traceback on {stream}")
            for secret in self.secrets:
                self.assertFalse(secret in text, f"a fixture value leaked into {stream}")
        for line in out_lines:
            self.assertIsNotNone(GRAMMAR.fullmatch(line), f"stdout line outside the output grammar: {line!r}")
        self.assertIn(proc.returncode, (0, 1, 2), proc.stderr)
        results = [line for line in out_lines if line.startswith("result")]
        if proc.returncode == 2:
            self.assertEqual(results, [], "exit 2 must not print a result line")
            for line in proc.stderr.splitlines():
                self.assertRegex(line, rf"^error ({ERROR_CODES})$")
            self.assertTrue(proc.stderr.strip(), "exit 2 must explain itself on stderr")
        else:
            self.assertEqual(len(results), 1, "exactly one result line expected")
            self.assertEqual(out_lines[-1], results[0], "result must be the last line")

    # -- assertions --------------------------------------------------------------------------
    def lines(self, proc):
        return proc.stdout.splitlines()

    def diff_count(self, proc):
        match = re.search(r"differences=(\d+)", proc.stdout)
        return int(match.group(1))

    def assert_rc(self, proc, rc):
        self.assertEqual(proc.returncode, rc, f"stdout={proc.stdout!r} stderr={proc.stderr!r}")

    def assert_clean(self, proc):
        self.assert_rc(proc, 0)
        self.assertEqual(self.diff_count(proc), 0)
        self.assertEqual([line for line in self.lines(proc) if line.startswith(("differs", "only-in"))], [])

    def assert_error(self, proc, *codes):
        self.assert_rc(proc, 2)
        self.assertTrue(any(f"error {code}" in proc.stderr.splitlines() for code in codes),
                        f"expected one of {codes}, got {proc.stderr!r}")

    def assert_one_diff(self, proc, method, path, field):
        self.assert_rc(proc, 1)
        diffs = [line for line in self.lines(proc) if line.startswith("differs ")]
        self.assertEqual(len(diffs), 1, proc.stdout)
        self.assertRegex(diffs[0], rf"^differs {method.upper()} {re.escape(path)} (?:{field}){_REASON}$")
        self.assertEqual(self.diff_count(proc), 1)

    def assert_cannot_compare(self, bad, codes, sides=("repo", "live"), sa=None):
        for side in sides:
            with self.subTest(side=side):
                a, b = (bad, self.base) if side == "repo" else (self.base, bad)
                self.assert_error(self.cmp(a, b, sa=sa), *codes)

    def pair(self):
        return copy.deepcopy(self.base), copy.deepcopy(self.base)


class IdenticalAndFieldTests(DriftCase):
    def test_case01_map_against_itself(self) -> None:
        proc = self.run_script("compare", ROUTE_MAP, ROUTE_MAP)
        self.assert_clean(proc)
        self.assertIn(f"result operations={self.count} differences=0", self.lines(proc))

    def test_case01_path_level_parameters_and_extensions_are_ignored(self) -> None:
        repo, live = self.pair()
        path, _, _ = first_op(live)
        live["paths"][path]["parameters"] = [{"name": "q", "in": "query", "type": "string"}]
        live["paths"][path]["x-note"] = {"anything": 1}
        self.assert_clean(self.cmp(repo, live))

    def test_case02_security_changed(self) -> None:
        repo, live = self.pair()
        path, method, op = first_op(live, lambda o: "security" not in o)
        op["security"] = [{"identity_platform": []}]
        self.assert_one_diff(self.cmp(repo, live), method, path, SECURITY_FIELD)

    def test_case02_address_changed(self) -> None:
        repo, live = self.pair()
        path, method, op = first_op(live)
        op["x-google-backend"]["address"] = CHANGED_ADDR
        self.assert_one_diff(self.cmp(repo, live), method, path, ADDRESS_FIELD)

    def test_case02_audience_changed(self) -> None:
        repo, live = self.pair()
        path, method, op = first_op(live)
        op["x-google-backend"]["jwt_audience"] = CHANGED_AUD
        self.assert_one_diff(self.cmp(repo, live), method, path, AUDIENCE_FIELD)

    def test_case02_deadline_changed(self) -> None:
        repo, live = self.pair()
        path, method, op = first_op(live)
        op["x-google-backend"]["deadline"] = 61.0
        self.assert_one_diff(self.cmp(repo, live), method, path, DEADLINE_FIELD)

    def test_case02_deadline_removed_from_live(self) -> None:
        repo, live = self.pair()
        path, method, op = first_op(live)
        del op["x-google-backend"]["deadline"]
        self.assert_one_diff(self.cmp(repo, live), method, path, DEADLINE_FIELD)

    def test_case02_deadline_removed_from_repo(self) -> None:
        repo, live = self.pair()
        path, method, _ = first_op(live)
        del at(repo, path, method)["x-google-backend"]["deadline"]
        self.assert_one_diff(self.cmp(repo, live), method, path, DEADLINE_FIELD)

    def test_case02_deadline_missing_on_both_sides_is_a_difference(self) -> None:
        repo, live = self.pair()
        path, method, _ = first_op(live)
        del at(repo, path, method)["x-google-backend"]["deadline"]
        del at(live, path, method)["x-google-backend"]["deadline"]
        self.assert_one_diff(self.cmp(repo, live), method, path, DEADLINE_FIELD)

    def test_case02_path_translation_changed(self) -> None:
        repo, live = self.pair()
        path, method, op = first_op(live)
        op["x-google-backend"]["path_translation"] = "CONSTANT_ADDRESS"
        self.assert_one_diff(self.cmp(repo, live), method, path, TRANSLATION_FIELD)

    def test_case02_path_translation_absent_differs_from_present(self) -> None:
        repo, live = self.pair()
        path, method, op = first_op(live)
        del op["x-google-backend"]["path_translation"]
        self.assert_one_diff(self.cmp(repo, live), method, path, TRANSLATION_FIELD)


class PresenceTests(DriftCase):
    def test_case03_operation_only_in_repo(self) -> None:
        repo, live = self.pair()
        path, method, _ = first_op(live)
        del live["paths"][path][method]
        if not any(m in live["paths"][path] for m in METHODS):
            del live["paths"][path]
        proc = self.cmp(repo, live)
        self.assert_rc(proc, 1)
        self.assertIn(f"only-in-repo {method.upper()} {path}", self.lines(proc))
        self.assertEqual(self.diff_count(proc), 1)

    def test_case03_operation_only_in_live(self) -> None:
        repo, live = self.pair()
        path, method, _ = first_op(live)
        del repo["paths"][path][method]
        if not any(m in repo["paths"][path] for m in METHODS):
            del repo["paths"][path]
        proc = self.cmp(repo, live)
        self.assert_rc(proc, 1)
        self.assertIn(f"only-in-live {method.upper()} {path}", self.lines(proc))
        self.assertEqual(self.diff_count(proc), 1)

    def test_case03_added_method_on_existing_path_is_only_in_live(self) -> None:
        repo, live = self.pair()
        path, method, op = first_op(live, lambda o: True)
        free = next(m for m in METHODS if m not in live["paths"][path])
        live["paths"][path][free] = copy.deepcopy(op)
        proc = self.cmp(repo, live)
        self.assert_rc(proc, 1)
        self.assertIn(f"only-in-live {free.upper()} {path}", self.lines(proc))

    def test_case03_whole_path_missing_from_live_lists_each_method(self) -> None:
        repo, live = self.pair()
        path = next(iter(live["paths"]))
        expected = sorted(f"only-in-repo {m.upper()} {path}" for m in METHODS if m in live["paths"][path])
        del live["paths"][path]
        proc = self.cmp(repo, live)
        self.assert_rc(proc, 1)
        self.assertEqual(sorted(line for line in self.lines(proc) if line.startswith("only-in")), expected)


class NumberTests(DriftCase):
    def test_case04_60_equals_60_point_0(self) -> None:
        repo, live = self.pair()
        path, method, op = first_op(live, lambda o: o["x-google-backend"].get("deadline") == 60)
        at(repo, path, method)["x-google-backend"]["deadline"] = 60
        self.assertIsInstance(at(repo, path, method)["x-google-backend"]["deadline"], int)
        self.assert_clean(self.cmp(repo, live))

    def test_case04_non_number_deadlines_cannot_compare(self) -> None:
        for bad in ("60", True, False, None, [60], {"v": 60}):
            for side in ("repo", "live"):
                with self.subTest(deadline=repr(bad), side=side):
                    repo, live = self.pair()
                    path, method, _ = first_op(live)
                    at(live if side == "live" else repo, path, method)["x-google-backend"]["deadline"] = bad
                    self.assert_error(self.cmp(repo, live), "invalid-number")

    def test_case14_true_against_1_cannot_compare(self) -> None:
        for repo_value, live_value in ((1, True), (True, 1)):
            with self.subTest(repo=repo_value, live=live_value):
                repo, live = self.pair()
                path, method, _ = first_op(live)
                at(repo, path, method)["x-google-backend"]["deadline"] = repo_value
                at(live, path, method)["x-google-backend"]["deadline"] = live_value
                self.assert_error(self.cmp(repo, live), "invalid-number")


class SecurityTests(DriftCase):
    def target(self, repo, live):
        self.assertNotIn("security", self.base, "fixture assumption: no top-level security")
        path, method, _ = first_op(live, lambda o: "security" not in o)
        return path, method, at(repo, path, method), at(live, path, method)

    def test_case05_empty_list_equals_absent_key(self) -> None:
        repo, live = self.pair()
        _, _, repo_op, _ = self.target(repo, live)
        repo_op["security"] = []
        self.assert_clean(self.cmp(repo, live))

    def test_case05_top_level_inherited_equals_explicit_per_operation(self) -> None:
        repo, live = self.pair()
        repo["security"] = [{"identity_platform": []}]
        for _, _, op in ops(live):
            if "security" not in op:
                op["security"] = [{"identity_platform": []}]
        self.assert_clean(self.cmp(repo, live))

    def test_case05_empty_list_overriding_top_level_differs(self) -> None:
        repo, live = self.pair()
        repo["security"] = [{"identity_platform": []}]
        live["security"] = [{"identity_platform": []}]
        path, method, repo_op, _ = self.target(repo, live)
        repo_op["security"] = []
        self.assert_one_diff(self.cmp(repo, live), method, path, SECURITY_FIELD)

    def test_case05_requirement_order_is_ignored(self) -> None:
        repo, live = self.pair()
        for doc in (repo, live):
            define(doc, "scheme_a", "scheme_b")
        _, _, repo_op, live_op = self.target(repo, live)
        repo_op["security"] = [{"scheme_a": []}, {"scheme_b": []}]
        live_op["security"] = [{"scheme_b": []}, {"scheme_a": []}]
        self.assert_clean(self.cmp(repo, live))

    def test_case13_and_differs_from_or(self) -> None:
        for and_side in ("repo", "live"):
            with self.subTest(and_side=and_side):
                repo, live = self.pair()
                for doc in (repo, live):
                    define(doc, "scheme_a", "scheme_b")
                path, method, repo_op, live_op = self.target(repo, live)
                anded = [{"scheme_a": [], "scheme_b": []}]
                ored = [{"scheme_a": []}, {"scheme_b": []}]
                repo_op["security"], live_op["security"] = (anded, ored) if and_side == "repo" else (ored, anded)
                self.assert_one_diff(self.cmp(repo, live), method, path, SECURITY_FIELD)

    def test_case13_empty_requirement_differs_from_empty_list(self) -> None:
        for empty_requirement_side in ("repo", "live"):
            with self.subTest(side=empty_requirement_side):
                repo, live = self.pair()
                path, method, repo_op, live_op = self.target(repo, live)
                repo_op["security"], live_op["security"] = (
                    ([{}], []) if empty_requirement_side == "repo" else ([], [{}]))
                self.assert_one_diff(self.cmp(repo, live), method, path, SECURITY_FIELD)

    def test_case13_scope_order_is_ignored_but_scope_change_differs(self) -> None:
        repo, live = self.pair()
        for doc in (repo, live):
            define(doc, "scheme_a")
        path, method, repo_op, live_op = self.target(repo, live)
        repo_op["security"] = [{"scheme_a": ["s1", "s2"]}]
        live_op["security"] = [{"scheme_a": ["s2", "s1"]}]
        self.assert_clean(self.cmp(repo, live))
        live_op["security"] = [{"scheme_a": ["s1", "s3"]}]
        self.assert_one_diff(self.cmp(repo, live), method, path, SECURITY_FIELD)


class BackendInheritanceTests(DriftCase):
    def test_case06_top_level_block_equals_same_block_per_operation(self) -> None:
        repo, live = self.pair()
        block = copy.deepcopy(first_op(repo)[2]["x-google-backend"])
        repo["x-google-backend"] = copy.deepcopy(block)
        inherited = 0
        for _, _, op in ops(repo):
            if op.get("x-google-backend") == block:
                del op["x-google-backend"]
                inherited += 1
        self.assertGreater(inherited, 0)
        self.assert_clean(self.cmp(repo, live))

    def test_case06_operation_block_replaces_top_level_block(self) -> None:
        repo, live = self.pair()
        repo["x-google-backend"] = {"address": CHANGED_ADDR, "jwt_audience": CHANGED_ADDR,
                                    "path_translation": "CONSTANT_ADDRESS", "deadline": 1.0}
        self.assert_clean(self.cmp(repo, live))


class OutOfScopeTests(DriftCase):
    def test_case07_key_order_is_ignored(self) -> None:
        repo, live = self.pair()
        self.assert_clean(self.cmp(repo, reverse_keys(live)))

    def test_case07_parameters_responses_operation_id_and_info_are_ignored(self) -> None:
        repo, live = self.pair()
        for _, _, op in ops(live):
            op["parameters"] = []
            op["responses"] = {"200": {"description": "changed"}}
            op["operationId"] = "changed_operation_id"
        live["info"] = {"title": "changed", "version": "0"}
        self.assert_clean(self.cmp(repo, live))


class SecurityDefinitionTests(DriftCase):
    def test_case08_referenced_definition_changed(self) -> None:
        repo, live = self.pair()
        self.assertTrue(any("identity_platform" in r for _, _, o in ops(live) for r in o.get("security", [])))
        live["securityDefinitions"]["identity_platform"]["x-google-audiences"] = CHANGED_AUD
        proc = self.cmp(repo, live)
        self.assert_rc(proc, 1)
        self.assertEqual([line for line in self.lines(proc) if line.startswith("differs")],
                         ["differs securityDefinitions identity_platform"])

    def test_case08_unreferenced_definition_changed(self) -> None:
        repo, live = self.pair()
        repo.setdefault("securityDefinitions", {})["unused_scheme"] = {"type": "apiKey", "name": "a", "in": "header"}
        live.setdefault("securityDefinitions", {})["unused_scheme"] = {"type": "apiKey", "name": "b", "in": "query"}
        self.assert_clean(self.cmp(repo, live))
        del live["securityDefinitions"]["unused_scheme"]
        self.assert_clean(self.cmp(repo, live))

    def test_case16_referenced_on_one_side_only_is_a_difference(self) -> None:
        repo, live = self.pair()
        define(repo, "scheme_a")
        _, _, repo_op = first_op(repo, lambda o: "security" not in o)
        repo_op["security"] = [{"scheme_a": []}]
        proc = self.cmp(repo, live)
        self.assert_rc(proc, 1)
        self.assertIn("differs securityDefinitions scheme_a", self.lines(proc))

    def test_case16_referenced_on_both_sides_but_defined_on_one(self) -> None:
        repo, live = self.pair()
        define(repo, "scheme_a")
        path, method, repo_op = first_op(repo, lambda o: "security" not in o)
        repo_op["security"] = [{"scheme_a": []}]
        at(live, path, method)["security"] = [{"scheme_a": []}]
        proc = self.cmp(repo, live)
        self.assert_rc(proc, 1)
        self.assertIn("differs securityDefinitions scheme_a", self.lines(proc))


class CannotCompareTests(DriftCase):
    def test_case09_missing_file(self) -> None:
        self.assert_cannot_compare(self.tmp / "does-not-exist.json", ("unreadable",))

    def test_case09_empty_file(self) -> None:
        self.assert_cannot_compare("", ("not-json", "unreadable"))

    def test_case09_invalid_json(self) -> None:
        self.assert_cannot_compare("{not json", ("not-json",))

    def test_case09_yaml_text(self) -> None:
        self.assert_cannot_compare("swagger: '2.0'\npaths:\n  /a:\n    get: {}\n", ("not-json",))

    def test_case09_duplicate_key(self) -> None:
        self.assert_cannot_compare(with_extra_json(self.base, '"x-dup": 1, "x-dup": 2'), ("duplicate-key",))

    def test_case09_duplicate_path_would_hide_an_operation(self) -> None:
        text = '{"swagger": "2.0", "paths": {"/a": {"get": {}}, "/a": {"post": {}}}}'
        self.assert_cannot_compare(text, ("duplicate-key",))

    def test_case09_not_swagger_2(self) -> None:
        bad_docs = [dict(self.base, swagger="3.0"), {"openapi": "3.0.0", "paths": {}}, {}, []]
        for bad in bad_docs:
            with self.subTest(keys=sorted(bad) if isinstance(bad, dict) else "list"):
                self.assert_cannot_compare(bad, ("not-swagger-2",))

    def test_case09_no_operations(self) -> None:
        for paths in ({}, {"/a": {"parameters": []}}):
            with self.subTest(paths=paths):
                self.assert_cannot_compare(dict(self.base, paths=paths), ("no-operations",))

    def test_case09_unknown_path_level_key(self) -> None:
        for key in ("$ref", "GET", "trace"):
            with self.subTest(key=key):
                bad = copy.deepcopy(self.base)
                bad["paths"][next(iter(bad["paths"]))][key] = {}
                self.assert_cannot_compare(bad, ("unknown-path-key",))

    def test_case09_full_view_document_count(self) -> None:
        for count in (0, 2):
            with self.subTest(documents=count):
                self.assert_cannot_compare(full_view(self.base, documents=count), ("document-count",),
                                           sides=("live",), sa=SA)

    def test_case09_full_view_without_contents(self) -> None:
        bad = full_view(self.base)
        del bad["openapiDocuments"][0]["document"]["contents"]
        self.assert_cannot_compare(bad, ("document-count", "invalid-base64", "not-json"), sides=("live",), sa=SA)

    def test_case09_full_view_bad_base64(self) -> None:
        bad = full_view(self.base)
        bad["openapiDocuments"][0]["document"]["contents"] = "***not base64***"
        self.assert_cannot_compare(bad, ("invalid-base64",), sides=("live",), sa=SA)

    def test_case09_full_view_contents_not_json_or_not_swagger_or_empty(self) -> None:
        cases = [("yaml", "swagger: '2.0'\n", ("not-json",)),
                 ("not-swagger", json.dumps(dict(self.base, swagger="3.0")), ("not-swagger-2",)),
                 ("no-operations", json.dumps(dict(self.base, paths={})), ("no-operations",))]
        for name, text, codes in cases:
            with self.subTest(contents=name):
                self.assert_cannot_compare(full_view(text), codes, sides=("live",), sa=SA)

    def test_case14_nan_and_infinity_at_file_level(self) -> None:
        for value in (float("nan"), float("inf"), float("-inf")):
            for side in ("repo", "live"):
                with self.subTest(value=repr(value), side=side):
                    bad = copy.deepcopy(self.base)
                    path, method, _ = first_op(bad)
                    at(bad, path, method)["x-google-backend"]["deadline"] = value
                    self.assert_cannot_compare(bad, ("invalid-number", "not-json"), sides=(side,))

    def test_case14_nan_infinity_and_duplicates_inside_contents(self) -> None:
        for value in (float("nan"), float("inf")):
            with self.subTest(value=repr(value)):
                bad = copy.deepcopy(self.base)
                path, method, _ = first_op(bad)
                at(bad, path, method)["x-google-backend"]["deadline"] = value
                self.assert_cannot_compare(full_view(bad), ("invalid-number", "not-json"), sides=("live",), sa=SA)
        dup = with_extra_json(self.base, '"x-dup": 1, "x-dup": 2')
        self.assert_cannot_compare(full_view(dup), ("duplicate-key",), sides=("live",), sa=SA)

    def test_case15_path_with_newline_or_colon_or_space_forges_no_line(self) -> None:
        forged = "/x\nresult operations=1 differences=0"
        for bad_path in (forged, "/a:b", "/a b", "no-leading-slash"):
            for side in ("repo", "live"):
                with self.subTest(path=bad_path, side=side):
                    bad = copy.deepcopy(self.base)
                    bad["paths"][bad_path] = copy.deepcopy(next(iter(bad["paths"].values())))
                    proc = self.cmp(*((bad, self.base) if side == "repo" else (self.base, bad)))
                    self.assert_error(proc, "invalid-path")
                    self.assertEqual(self.lines(proc), [])

    def test_case15_invalid_path_inside_contents(self) -> None:
        bad = copy.deepcopy(self.base)
        bad["paths"]["/a:b"] = copy.deepcopy(next(iter(bad["paths"].values())))
        self.assert_cannot_compare(full_view(bad), ("invalid-path",), sides=("live",), sa=SA)

    def test_case15_bad_definition_name(self) -> None:
        for name in ("bad name!", "a\nresult operations=0 differences=0", "x:y"):
            for side in ("repo", "live"):
                with self.subTest(name=name, side=side):
                    bad = copy.deepcopy(self.base)
                    define(bad, name)
                    _, _, op = first_op(bad, lambda o: "security" not in o)
                    op["security"] = [{name: []}]
                    proc = self.cmp(*((bad, self.base) if side == "repo" else (self.base, bad)))
                    self.assert_error(proc, "invalid-name")
                    self.assertEqual(self.lines(proc), [])

    def test_case15_deeply_nested_document_gives_no_traceback(self) -> None:
        depth = 100000
        text = '{"swagger": "2.0", "paths": {}, "x": ' + "[" * depth + "]" * depth + "}"
        self.assert_cannot_compare(text, ("internal", "not-json"))
        self.assert_cannot_compare(full_view(text), ("internal", "not-json"), sides=("live",), sa=SA)
        proc = self.run_script("rules", self.put("deep.json", text))
        self.assert_error(proc, "internal", "not-json")

    def test_case15_error_takes_priority_over_differences(self) -> None:
        repo, live = self.pair()
        path, method, op = first_op(live)
        del op["x-google-backend"]["deadline"]
        live["paths"]["/a:b"] = copy.deepcopy(live["paths"][path])
        proc = self.cmp(repo, live)
        self.assert_error(proc, "invalid-path")
        self.assertEqual(self.lines(proc), [])


class ServiceAccountTests(DriftCase):
    def test_case10_matching_service_account(self) -> None:
        proc = self.cmp(self.base, full_view(self.base), sa=SA)
        self.assert_clean(proc)
        self.assertIn("matches config gatewayServiceAccount", self.lines(proc))

    def test_case10_mismatching_service_account(self) -> None:
        proc = self.cmp(self.base, full_view(self.base), sa=OTHER_SA)
        self.assert_rc(proc, 1)
        self.assertIn("differs config gatewayServiceAccount", self.lines(proc))
        self.assertEqual(self.diff_count(proc), 1)

    def test_case10_full_view_contents_are_compared_like_a_document(self) -> None:
        repo, live = self.pair()
        path, method, op = first_op(live)
        del op["x-google-backend"]["deadline"]
        proc = self.cmp(repo, full_view(live), sa=OTHER_SA)
        self.assert_rc(proc, 1)
        self.assertIn("differs config gatewayServiceAccount", self.lines(proc))
        self.assertTrue(any(re.match(rf"differs {method.upper()} {re.escape(path)} deadline", line)
                            for line in self.lines(proc)))
        self.assertEqual(self.diff_count(proc), 2)

    def test_case10_openapi_input_skips_the_service_account_check(self) -> None:
        for sa in (None, SA):
            with self.subTest(env_set=sa is not None):
                proc = self.cmp(self.base, self.base, sa=sa)
                self.assert_clean(proc)
                self.assertIn("skipped config gatewayServiceAccount", self.lines(proc))
                self.assertFalse([line for line in self.lines(proc) if " config " in line and
                                  not line.startswith("skipped")])

    def test_case18_full_view_without_expected_service_account(self) -> None:
        for sa in (None, ""):
            with self.subTest(env=repr(sa)):
                self.assert_error(self.cmp(self.base, full_view(self.base), sa=sa), "expected-service-account-missing")


class RulesTests(DriftCase):
    def broken(self, mutate):
        doc = copy.deepcopy(self.base)
        mutate(doc)
        return self.rules(doc)

    def test_case12_passes_on_the_checked_in_map(self) -> None:
        proc = self.run_script("rules", ROUTE_MAP)
        self.assert_rc(proc, 0)
        self.assertEqual([line for line in self.lines(proc) if line.startswith("rule-failed")], [])
        self.assertEqual(self.diff_count(proc), 0)

    def test_case12_missing_deadline(self) -> None:
        path, method, _ = first_op(self.base)
        proc = self.broken(lambda d: at(d, path, method)["x-google-backend"].pop("deadline"))
        self.assert_rc(proc, 1)
        self.assertTrue(any(re.match(rf"rule-failed {method.upper()} {re.escape(path)} deadline", line)
                            for line in self.lines(proc)))

    def test_case12_and_17_deadline_bounds(self) -> None:
        path, method, _ = first_op(self.base)

        def deadline(value):
            return lambda d: at(d, path, method)["x-google-backend"].__setitem__("deadline", value)

        for value in (0, 0.0, 301, 301.0, 300.0001, -1, -0.5):
            with self.subTest(deadline=value):
                proc = self.broken(deadline(value))
                self.assert_rc(proc, 1)
                self.assertTrue(any(line.startswith("rule-failed") for line in self.lines(proc)))
        for value in (300, 300.0, 0.001, 1):
            with self.subTest(deadline=value):
                self.assert_rc(self.broken(deadline(value)), 0)

    def test_case12_second_address(self) -> None:
        path, method, _ = first_op(self.base)

        def second(doc):
            backend = at(doc, path, method)["x-google-backend"]
            backend["address"] = backend["jwt_audience"] = CHANGED_ADDR

        proc = self.broken(second)
        self.assert_rc(proc, 1)
        self.assertTrue(any(line.startswith("rule-failed") for line in self.lines(proc)))

    def test_case12_audience_different_from_address(self) -> None:
        path, method, _ = first_op(self.base)
        proc = self.broken(lambda d: at(d, path, method)["x-google-backend"].__setitem__("jwt_audience", CHANGED_AUD))
        self.assert_rc(proc, 1)
        self.assertTrue(any(line.startswith("rule-failed") for line in self.lines(proc)))

    def test_case12_undefined_security_reference_on_operation(self) -> None:
        path, method, _ = first_op(self.base)
        proc = self.broken(lambda d: at(d, path, method).__setitem__("security", [{"undefined_scheme": []}]))
        self.assert_rc(proc, 1)
        self.assertTrue(any(line.startswith("rule-failed") for line in self.lines(proc)))

    def test_case17_undefined_security_reference_at_top_level(self) -> None:
        proc = self.broken(lambda d: d.__setitem__("security", [{"undefined_scheme": []}]))
        self.assert_rc(proc, 1)
        self.assertTrue(any(line.startswith("rule-failed") for line in self.lines(proc)))

    def test_case12_user_internal_path(self) -> None:
        for bad_path in ("/user/internal/x", "/user/internal"):
            with self.subTest(path=bad_path):
                def add(doc, p=bad_path):
                    doc["paths"][p] = {"get": copy.deepcopy(first_op(doc)[2])}

                proc = self.broken(add)
                self.assert_rc(proc, 1)
                self.assertTrue(any(line.startswith("rule-failed") for line in self.lines(proc)))

    def test_case12_similar_path_prefix_is_not_user_internal(self) -> None:
        def add(doc):
            doc["paths"]["/user/internal-x"] = {"get": copy.deepcopy(first_op(doc)[2])}

        self.assert_rc(self.broken(add), 0)

    def test_case09_rules_cannot_read_input(self) -> None:
        for name, content, codes in (("missing", self.tmp / "nope.json", ("unreadable",)),
                                     ("yaml", "swagger: '2.0'\n", ("not-json",)),
                                     ("duplicate", with_extra_json(self.base, '"a": 1, "a": 2'), ("duplicate-key",))):
            with self.subTest(input=name):
                self.assert_error(self.run_script("rules", self.put("r.json", content)), *codes)


class DeterminismTests(DriftCase):
    def test_every_case_two_runs_give_identical_output(self) -> None:
        repo, live = self.pair()
        for path, method, op in list(ops(live))[:3]:
            del op["x-google-backend"]["deadline"]
        live["paths"]["/zz/extra"] = copy.deepcopy(next(iter(live["paths"].values())))
        runs = [self.cmp(repo, full_view(live), sa=OTHER_SA) for _ in range(2)]
        self.assert_rc(runs[0], 1)
        self.assertEqual((runs[0].returncode, runs[0].stdout, runs[0].stderr),
                         (runs[1].returncode, runs[1].stdout, runs[1].stderr))
        bad = copy.deepcopy(self.base)
        first_op(bad)[2]["x-google-backend"]["deadline"] = 0
        rules = [self.rules(bad) for _ in range(2)]
        self.assertEqual((rules[0].returncode, rules[0].stdout), (rules[1].returncode, rules[1].stdout))


MIB5 = 5 * 1024 * 1024


class HardeningCase(DriftCase):
    """Review-driven additions (IMP-043 code and security reviews): path segments, caps, FIFOs, big ints."""

    def run_fast(self, *args, sa=None):
        env = {k: v for k, v in os.environ.items() if k != SA_ENV}
        if sa is not None:
            env[SA_ENV] = sa
        try:
            proc = subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], cwd=REPO, env=env,
                                  capture_output=True, text=True, timeout=10)
        except subprocess.TimeoutExpired:
            self.fail("the script hung for 10 s (blocking read of a non-regular input?)")
        self.check_invariants(proc)
        return proc

    def with_path(self, path, doc=None):
        doc = copy.deepcopy(self.base if doc is None else doc)
        doc["paths"][path] = {"get": copy.deepcopy(first_op(doc)[2])}
        return doc

    def with_reference(self, name, doc=None):
        doc = copy.deepcopy(self.base if doc is None else doc)
        define(doc, name)
        first_op(doc, lambda o: "security" not in o)[2]["security"] = [{name: []}]
        return doc

    def assert_short(self, proc):
        self.assertLess(len(proc.stdout), 2000)
        self.assertLess(len(proc.stderr), 2000)

    def assert_error_everywhere(self, bad, *codes, short=False):
        """compare on the repo side, the live side, inside a full-view contents, and rules."""
        procs = [("repo", self.cmp(bad, self.base)), ("live", self.cmp(self.base, bad)),
                 ("contents", self.cmp(self.base, full_view(bad), sa=SA)),
                 ("rules", self.rules(bad))]
        for where, proc in procs:
            with self.subTest(where=where):
                self.assert_error(proc, *codes)
                if short:
                    self.assert_short(proc)

    def padded(self, doc, size):
        text = json.dumps(doc)
        self.assertLessEqual(len(text), size)
        return (text + " " * (size - len(text))).encode("ascii")

    def write_bytes(self, name, data):
        path = self.tmp / name
        path.write_bytes(data)
        return path


class PathSegmentTests(HardeningCase):
    BAD = ("/user//internal/x", "/user/./internal/x", "/a/../b", "/a//b", "/a/./b", "/a/b/..", "/a/b/.")

    def test_hardening01_empty_dot_and_dotdot_segments_are_invalid_paths(self) -> None:
        for bad_path in self.BAD:
            with self.subTest(path=bad_path):
                self.assert_error_everywhere(self.with_path(bad_path), "invalid-path")

    def test_hardening01_dotted_names_that_are_not_dot_segments_stay_valid(self) -> None:
        for good in ("/a/..b", "/a/b.c", "/a/.../b", "/a/.hidden"):
            with self.subTest(path=good):
                doc = self.with_path(good)
                self.assert_rc(self.rules(doc), 0)
                self.assert_clean(self.cmp(doc, doc))


class UserSecondSegmentRuleTests(HardeningCase):
    def failed(self, path):
        proc = self.rules(self.with_path(path))
        self.assert_rc(proc, 1)
        pattern = rf"^rule-failed GET {re.escape(path)} path$"
        self.assertTrue(any(re.match(pattern, line) for line in self.lines(proc)), proc.stdout)

    def test_hardening02_templated_second_segment_under_user_is_rejected(self) -> None:
        for path in ("/user/{x}", "/user/{a}/{b}", "/user/{x}/internal"):
            with self.subTest(path=path):
                self.failed(path)

    def test_hardening02_non_template_user_paths_pass(self) -> None:
        for path in ("/user/me/x", "/user/me/{id}", "/users/{x}", "/user-x/{x}"):
            with self.subTest(path=path):
                self.assert_rc(self.rules(self.with_path(path)), 0)

    def test_hardening02_existing_internal_cases_still_fail_and_the_real_map_passes(self) -> None:
        for path in ("/user/internal", "/user/internal/x"):
            with self.subTest(path=path):
                self.failed(path)
        self.assert_rc(self.run_script("rules", ROUTE_MAP), 0)
        for path in self.base["paths"]:
            parts = path.split("/")
            if parts[1:2] == ["user"] and len(parts) > 2:
                self.assertNotIn("{", parts[2], "fixture assumption: no templated second segment under /user")


class TemplatedRoutingSegmentTests(HardeningCase):
    """`rules` must reject braces in the first segment, and in the second segment under /user."""

    def failed(self, path):
        proc = self.rules(self.with_path(path))
        self.assert_rc(proc, 1)
        pattern = rf"^rule-failed GET {re.escape(path)} path$"
        self.assertTrue(any(re.match(pattern, line) for line in self.lines(proc)), proc.stdout)

    def test_hardening09_brace_in_first_segment_is_rejected(self) -> None:
        for path in ("/{svc}/internal/x", "/{a}/{b}", "/{a}/{b}/x", "/in{x}/y"):
            with self.subTest(path=path):
                self.failed(path)

    def test_hardening09_brace_in_second_segment_under_user_is_rejected(self) -> None:
        for path in ("/user/in{x}", "/user/{x}nal", "/user/{a}x", "/user/{x}", "/user/{a}/{b}"):
            with self.subTest(path=path):
                self.failed(path)

    def test_hardening09_templates_in_later_segments_pass(self) -> None:
        for path in ("/user/me/x", "/user/workspaces/{id}", "/reference/items/{id}"):
            with self.subTest(path=path):
                self.assert_rc(self.rules(self.with_path(path)), 0)
        self.assert_rc(self.run_script("rules", ROUTE_MAP), 0)

    def test_hardening09_compare_still_accepts_a_templated_first_segment(self) -> None:
        doc = self.with_path("/{svc}/x")
        self.assert_clean(self.cmp(doc, doc))


class SymlinkInputTests(HardeningCase):
    def test_hardening10_symlink_to_a_regular_route_map_works_in_compare(self) -> None:
        self.assertTrue(hasattr(os, "symlink"), "os.symlink is unavailable on this platform")
        link = self.tmp / "link.json"
        os.symlink(ROUTE_MAP, link)
        self.assert_clean(self.run_script("compare", link, link))


class LengthCapTests(HardeningCase):
    def test_hardening03_path_over_512_characters_is_invalid(self) -> None:
        long_path = "/" + "a" * 512
        self.assertEqual(len(long_path), 513)
        self.assert_error_everywhere(self.with_path(long_path), "invalid-path", short=True)

    def test_hardening03_path_of_exactly_512_characters_is_accepted(self) -> None:
        path = "/" + "a" * 511
        self.assertEqual(len(path), 512)
        doc = self.with_path(path)
        self.assert_rc(self.rules(doc), 0)
        self.assert_clean(self.cmp(doc, doc))

    def test_hardening03_definition_name_over_128_characters_is_invalid(self) -> None:
        name = "a" * 129
        self.assert_error_everywhere(self.with_reference(name), "invalid-name", short=True)

    def test_hardening03_definition_name_of_exactly_128_characters_is_accepted(self) -> None:
        doc = self.with_reference("a" * 128)
        self.assert_rc(self.rules(doc), 0)
        self.assert_clean(self.cmp(doc, doc))


class InputSizeTests(HardeningCase):
    def test_hardening04_file_over_5_mib_is_unreadable_in_both_positions(self) -> None:
        big = self.write_bytes("big.json", self.padded(self.base, MIB5 + 1))
        self.assert_error(self.cmp(big, self.base), "unreadable")
        self.assert_error(self.cmp(self.base, big), "unreadable")
        self.assert_error(self.run_script("rules", big), "unreadable")

    def test_hardening04_file_of_exactly_5_mib_still_works(self) -> None:
        exact = self.write_bytes("exact.json", self.padded(self.base, MIB5))
        for proc in (self.cmp(exact, self.base), self.cmp(self.base, exact), self.run_script("rules", exact)):
            self.assertIn(proc.returncode, (0, 1), proc.stderr)

    def test_hardening04_full_view_with_contents_over_5_mib_cannot_compare(self) -> None:
        # The outer file is ~7 MiB (base64), so the file cap may answer first: both codes are accepted
        # because a decoded cap alone cannot be isolated under a 5 MiB file cap.
        proc = self.cmp(self.base, full_view(self.padded(self.base, MIB5 + 1).decode("ascii")), sa=SA)
        self.assert_error(proc, "not-json", "unreadable")


class NonRegularInputTests(HardeningCase):
    def fifo(self):
        self.assertTrue(hasattr(os, "mkfifo"), "os.mkfifo is unavailable on this platform; the FIFO case cannot run")
        path = self.tmp / "pipe.json"
        os.mkfifo(path)
        return path

    def test_hardening05_fifo_input_is_unreadable_and_does_not_hang(self) -> None:
        pipe = self.fifo()
        base_path = self.put("base.json", self.base)
        for name, args in (("repo", ("compare", pipe, base_path)), ("live", ("compare", base_path, pipe)),
                           ("rules", ("rules", pipe))):
            with self.subTest(position=name):
                self.assert_error(self.run_fast(*args), "unreadable")

    def test_hardening05_directory_input_is_unreadable(self) -> None:
        base_path = self.put("base.json", self.base)
        self.assert_error(self.run_fast("compare", self.tmp, base_path), "unreadable")
        self.assert_error(self.run_fast("compare", base_path, self.tmp), "unreadable")
        self.assert_error(self.run_fast("rules", self.tmp), "unreadable")


class HugeIntegerTests(HardeningCase):
    def text(self):
        sentinel = 123456789987654321
        bad = copy.deepcopy(self.base)
        path, method, _ = first_op(bad)
        at(bad, path, method)["x-google-backend"]["deadline"] = sentinel
        text = json.dumps(bad)
        self.assertEqual(text.count(str(sentinel)), 1)
        return text.replace(str(sentinel), "9" * 5000)

    def test_hardening06_5000_digit_deadline_is_a_clean_error(self) -> None:
        text = self.text()
        self.assert_cannot_compare(text, ("invalid-number", "not-json"))
        self.assert_error(self.run_script("rules", self.put("r.json", text)), "invalid-number", "not-json")

    def test_hardening06_5000_digit_deadline_inside_contents(self) -> None:
        self.assert_cannot_compare(full_view(self.text()), ("invalid-number", "not-json"), sides=("live",), sa=SA)


class TypeAwareEqualityTests(HardeningCase):
    def test_hardening07_path_translation_true_is_not_1(self) -> None:
        for repo_value, live_value in ((True, 1), (1, True), (False, 0), (0, False)):
            with self.subTest(repo=repo_value, live=live_value):
                repo, live = self.pair()
                path, method, _ = first_op(live)
                at(repo, path, method)["x-google-backend"]["path_translation"] = repo_value
                at(live, path, method)["x-google-backend"]["path_translation"] = live_value
                self.assert_one_diff(self.cmp(repo, live), method, path, TRANSLATION_FIELD)

    def test_hardening07_true_is_not_1_inside_a_referenced_security_definition(self) -> None:
        for repo_value, live_value in ((True, 1), (1, True)):
            with self.subTest(repo=repo_value, live=live_value):
                repo, live = self.pair()
                repo["securityDefinitions"]["identity_platform"]["x-flag"] = repo_value
                live["securityDefinitions"]["identity_platform"]["x-flag"] = live_value
                proc = self.cmp(repo, live)
                self.assert_rc(proc, 1)
                self.assertEqual([line for line in self.lines(proc) if line.startswith("differs")],
                                 ["differs securityDefinitions identity_platform"])


class SkippedServiceAccountTests(HardeningCase):
    def test_hardening08_skipped_line_and_result_line_both_print(self) -> None:
        for sa in (None, SA):
            with self.subTest(env_set=sa is not None):
                proc = self.cmp(self.base, self.base, sa=sa)
                self.assert_clean(proc)
                lines = self.lines(proc)
                self.assertIn("skipped config gatewayServiceAccount", lines)
                self.assertEqual(lines[-1], f"result operations={self.count} differences=0")

    def test_hardening08_skipped_does_not_count_as_a_difference(self) -> None:
        repo, live = self.pair()
        path, method, op = first_op(live)
        del op["x-google-backend"]["deadline"]
        proc = self.cmp(repo, live)
        self.assert_rc(proc, 1)
        lines = self.lines(proc)
        self.assertIn("skipped config gatewayServiceAccount", lines)
        self.assertEqual(lines[-1], f"result operations={self.count} differences=1")


if __name__ == "__main__":
    unittest.main()
