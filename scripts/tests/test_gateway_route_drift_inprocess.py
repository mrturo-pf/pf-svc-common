"""In-process tests for scripts/gateway_route_drift.py (measurable with coverage).

Run with: python3 -m unittest discover -s scripts/tests
The script only reads local files, so no cloud, network or gcloud call exists to fake; every
file lives in a temporary directory.
"""

from __future__ import annotations

import base64
import contextlib
import io
import json
import os
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))

import gateway_route_drift as gd  # noqa: E402

ADDR = "https://backend.example"
B = {"address": ADDR, "jwt_audience": ADDR, "deadline": 30, "path_translation": "APPEND_PATH_TO_ADDRESS"}


def swagger(paths: dict, defs: dict | None = None, security: list | None = None, backend: dict | None = None) -> dict:
    doc: dict = {"swagger": "2.0", "paths": paths}
    if defs is not None:
        doc["securityDefinitions"] = defs
    if security is not None:
        doc["security"] = security
    if backend is not None:
        doc["x-google-backend"] = backend
    return doc


def get_op(security: list | None = None, backend: dict | None = None) -> dict:
    op: dict = {}
    if security is not None:
        op["security"] = security
    if backend is not None:
        op["x-google-backend"] = backend
    return {"get": op}


def full_view(inner: dict, **extra: object) -> dict:
    contents = base64.b64encode(json.dumps(inner).encode()).decode()
    return {"openapiDocuments": [{"document": {"contents": contents}}], **extra}


class Base(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def write(self, name: str, content: object) -> str:
        path = self.dir / name
        if isinstance(content, bytes):
            path.write_bytes(content)
        elif isinstance(content, str):
            path.write_text(content, encoding="utf-8")
        else:
            path.write_text(json.dumps(content), encoding="utf-8")
        return str(path)

    def code(self, exc: Exception) -> str:
        return exc.code  # type: ignore[attr-defined]

    def assertFail(self, code: str, func, *args) -> None:  # noqa: N802
        with self.assertRaises(gd.Fail) as ctx:
            func(*args)
        self.assertEqual(ctx.exception.code, code)


class ParseTests(Base):
    def test_valid_and_float_is_decimal(self) -> None:
        self.assertEqual(gd.parse_json('{"a": [1, 2.5, {"b": null}]}')["a"][1], gd.Decimal("2.5"))

    def test_duplicate_key(self) -> None:
        self.assertFail("duplicate-key", gd.parse_json, '{"a":1,"a":2}')

    def test_constant_rejected(self) -> None:
        self.assertFail("invalid-number", gd.parse_json, "NaN")

    def test_not_json(self) -> None:
        self.assertFail("not-json", gd.parse_json, "{")

    def test_value_error_is_invalid_number(self) -> None:
        with mock.patch.object(gd.json, "loads", side_effect=ValueError):
            self.assertFail("invalid-number", gd.parse_json, "1")

    def test_depth_limit(self) -> None:
        self.assertFail("not-json", gd.parse_json, "[" * 101 + "]" * 101)
        gd.parse_json("[" * 100 + "]" * 100)


class PathAndSameTests(Base):
    def test_valid_path(self) -> None:
        for path in ("/", "/a/b", "/a/", "/{id}/x", "/a.b-c_d~e"):
            self.assertTrue(gd.valid_path(path), path)

    def test_invalid_path(self) -> None:
        for path in ("a", "/a b", "/" + "a" * 512, "/a//b", "/./a", "/a/..", "//"):
            self.assertFalse(gd.valid_path(path), path)

    def test_same(self) -> None:
        self.assertFalse(gd.same(True, 1))
        self.assertFalse(gd.same(1, True))
        self.assertTrue(gd.same(True, True))
        self.assertFalse(gd.same(True, False))
        self.assertTrue(gd.same({"a": [1, {"b": 2}]}, {"a": [1, {"b": 2}]}))
        self.assertFalse(gd.same({"a": 1}, {"b": 1}))
        self.assertFalse(gd.same({"a": 1}, {"a": 2}))
        self.assertFalse(gd.same([1], [1, 2]))
        self.assertFalse(gd.same([1], [2]))
        self.assertFalse(gd.same({}, 1))
        self.assertFalse(gd.same(1, []))
        self.assertFalse(gd.same({}, []))
        self.assertTrue(gd.same(1, gd.Decimal("1")))
        self.assertFalse(gd.same("a", "b"))


class SecurityTests(Base):
    def test_canon(self) -> None:
        got = gd.canon_security([{"a": ["y", "x"], "b": []}, {}])
        self.assertEqual(got, frozenset({frozenset({("a", ("x", "y")), ("b", ())}), frozenset()}))
        self.assertEqual(gd.sec_names(got), {"a", "b"})

    def test_canon_errors(self) -> None:
        self.assertFail("not-swagger-2", gd.canon_security, {})
        self.assertFail("not-swagger-2", gd.canon_security, ["x"])
        self.assertFail("invalid-name", gd.canon_security, [{"a" * 129: []}])
        self.assertFail("invalid-name", gd.canon_security, [{"bad name": []}])
        self.assertFail("not-swagger-2", gd.canon_security, [{"a": "x"}])
        self.assertFail("not-swagger-2", gd.canon_security, [{"a": [1]}])


class BuildTests(Base):
    def test_top_level_errors(self) -> None:
        self.assertFail("not-swagger-2", gd.build, [])
        self.assertFail("not-swagger-2", gd.build, {"swagger": "3.0", "paths": {}})
        self.assertFail("not-swagger-2", gd.build, {"swagger": "2.0", "paths": []})
        self.assertFail("not-swagger-2", gd.build, {"swagger": "2.0", "paths": {}, "securityDefinitions": []})
        self.assertFail("not-swagger-2", gd.build, {"swagger": "2.0", "paths": {}, "x-google-backend": []})
        self.assertFail("invalid-name", gd.build, swagger({}, defs={"bad name": {}}))
        self.assertFail("invalid-name", gd.build, swagger({}, defs={"a" * 129: {}}))

    def test_path_and_operation_errors(self) -> None:
        self.assertFail("invalid-path", gd.build, swagger({"a": {}}))
        self.assertFail("not-swagger-2", gd.build, swagger({"/a": []}))
        self.assertFail("not-swagger-2", gd.build, swagger({"/a": {"get": []}}))
        self.assertFail("not-swagger-2", gd.build, swagger({"/a": {"get": {"x-google-backend": []}}}))
        self.assertFail("invalid-number", gd.build, swagger({"/a": get_op(backend={"deadline": True})}))
        self.assertFail("invalid-number", gd.build, swagger({"/a": get_op(backend={"deadline": "30"})}))
        self.assertFail("unknown-path-key", gd.build, swagger({"/a": {"bogus": {}}}))
        self.assertFail("no-operations", gd.build, swagger({"/a": {"parameters": [], "x-ext": 1}}))
        self.assertFail("no-operations", gd.build, swagger({}))

    def test_inheritance_and_overrides(self) -> None:
        top = [{"t": []}]
        doc = gd.build(
            swagger({"/a": get_op(), "/b": get_op(security=[{"o": []}], backend=B)},
                    defs={"t": {}, "o": {}}, security=top, backend={"deadline": 5}),
            True, "sa")
        self.assertEqual(doc.ops[("/a", "GET")].security, gd.canon_security(top))
        self.assertEqual(doc.ops[("/a", "GET")].backend, {"deadline": 5})
        self.assertEqual(doc.ops[("/b", "GET")].security, gd.canon_security([{"o": []}]))
        self.assertEqual(doc.ops[("/b", "GET")].backend, B)
        self.assertTrue(doc.full_view)
        self.assertEqual(doc.service_account, "sa")


class LoadTests(Base):
    def test_plain_swagger(self) -> None:
        doc = gd.load(self.write("a.json", swagger({"/a": get_op(backend=B)})))
        self.assertFalse(doc.full_view)
        self.assertIs(doc.service_account, gd.MISSING)

    def test_unreadable(self) -> None:
        self.assertFail("unreadable", gd.load, str(self.dir / "missing.json"))
        self.assertFail("unreadable", gd.load, str(self.dir))  # a directory is not a regular file
        self.assertFail("unreadable", gd.load, self.write("big.json", b" " * (gd.MAX_INPUT + 1)))

    @unittest.skipUnless(hasattr(os, "mkfifo"), "os.mkfifo is unavailable on this platform")
    def test_fifo_is_not_regular(self) -> None:
        fifo = str(self.dir / "pipe")
        os.mkfifo(fifo)  # O_NONBLOCK in load() means opening it without a writer does not block
        self.assertFail("unreadable", gd.load, fifo)

    @unittest.skipUnless(os.path.exists(os.devnull), "os.devnull is missing on this platform")
    def test_device_is_not_regular(self) -> None:
        self.assertFail("unreadable", gd.load, os.devnull)

    def test_not_json(self) -> None:
        self.assertFail("not-json", gd.load, self.write("bin.json", b"\xff\xfe"))
        self.assertFail("not-json", gd.load, self.write("bad.json", "{"))

    def test_non_dict_root_is_not_swagger(self) -> None:
        self.assertFail("not-swagger-2", gd.load, self.write("list.json", "[]"))

    def test_full_view(self) -> None:
        inner = swagger({"/a": get_op(backend=B)})
        doc = gd.load(self.write("fv.json", full_view(inner, gatewayServiceAccount="sa@x")))
        self.assertTrue(doc.full_view)
        self.assertEqual(doc.service_account, "sa@x")
        doc = gd.load(self.write("fv2.json", full_view(inner)))
        self.assertIs(doc.service_account, gd.MISSING)

    def test_full_view_errors(self) -> None:
        self.assertFail("document-count", gd.load, self.write("a.json", {"openapiDocuments": {}}))
        self.assertFail("document-count", gd.load, self.write("b.json", {"openapiDocuments": []}))
        for name, docs in (("c", [{}]), ("d", [{"document": {"contents": "!!!"}}]),
                           ("e", [{"document": {"contents": 5}}])):
            self.assertFail("invalid-base64", gd.load, self.write(f"{name}.json", {"openapiDocuments": docs}))
        bad = base64.b64encode(b"\xff").decode()
        self.assertFail("not-json", gd.load, self.write("f.json", {"openapiDocuments": [{"document": {"contents": bad}}]}))


class CompareTests(Base):
    def doc(self, paths: dict, defs: dict | None = None, **kw: object) -> gd.Document:
        return gd.build(swagger(paths, defs=defs), **kw)  # type: ignore[arg-type]

    def test_only_in_one_side(self) -> None:
        repo = self.doc({"/r": get_op(backend=B)})
        live = self.doc({"/l": get_op(backend=B)})
        lines, diffs = gd.compare(repo, live)
        self.assertEqual(diffs, 2)
        self.assertIn("only-in-repo GET /r", lines)
        self.assertIn("only-in-live GET /l", lines)
        self.assertEqual(lines[-1], "result operations=2 differences=2")

    def test_field_differences(self) -> None:
        repo = self.doc({"/a": get_op(security=[{"s1": []}], backend={"address": "A", "deadline": 10})},
                        defs={"s1": {"type": "x"}})
        live = self.doc({"/a": get_op(security=[{"s2": []}], backend={"address": "B", "jwt_audience": "X"})},
                        defs={"s2": {"type": "x"}})
        lines, diffs = gd.compare(repo, live)
        self.assertEqual(diffs, 6)
        for expected in ("differs GET /a security", "differs GET /a address",
                         "differs GET /a audience missing-in-repo", "differs GET /a deadline missing-in-live",
                         "differs securityDefinitions s1", "differs securityDefinitions s2",
                         "skipped config gatewayServiceAccount", "result operations=1 differences=6"):
            self.assertIn(expected, lines)
        self.assertFalse(any("path_translation" in line for line in lines))

    def test_missing_deadline_in_both_and_identical(self) -> None:
        both = {"/a": get_op(backend={"address": "A"})}
        lines, diffs = gd.compare(self.doc(both), self.doc(both))
        self.assertEqual(diffs, 1)
        self.assertIn("differs GET /a deadline missing-in-both", lines)
        same = {"/a": get_op(security=[{"s": []}], backend=B)}
        lines, diffs = gd.compare(self.doc(same, {"s": {"t": 1}}), self.doc(same, {"s": {"t": 1}}))
        self.assertEqual((diffs, lines[-1]), (0, "result operations=1 differences=0"))

    def test_full_view_service_account(self) -> None:
        paths = {"/a": get_op(backend=B)}
        repo = self.doc(paths)
        with mock.patch.dict(os.environ, {gd.SA_ENV: "sa@x"}):
            lines, diffs = gd.compare(repo, self.doc(paths, full_view=True, service_account="sa@x"))
            self.assertEqual(diffs, 0)
            self.assertIn("matches config gatewayServiceAccount", lines)
            lines, diffs = gd.compare(repo, self.doc(paths, full_view=True, service_account="other"))
            self.assertEqual(diffs, 1)
            self.assertIn("differs config gatewayServiceAccount", lines)
        with mock.patch.dict(os.environ):
            os.environ.pop(gd.SA_ENV, None)
            self.assertFail("expected-service-account-missing", gd.compare, repo,
                            self.doc(paths, full_view=True, service_account="sa@x"))


class RulesTests(Base):
    def test_rules(self) -> None:
        def be(**over: object) -> dict:
            return {**B, **over}

        paths = {
            "/ok": get_op(security=[{"s": []}], backend=B),
            "/slow": get_op(backend=be(deadline=301)),
            "/zero": get_op(backend=be(deadline=0)),
            "/nodeadline": get_op(backend={}),
            "/sec": get_op(security=[{"undefined": []}], backend=B),
            "/other": get_op(backend=be(address="https://b", jwt_audience="https://b")),
            "/aud": get_op(backend=be(jwt_audience="https://z")),
            "/user/internal": get_op(backend=B),
            "/user/internal/x": get_op(backend=B),
            "/{id}": get_op(backend=B),
            "/user/{id}": get_op(backend=B),
            "/user": get_op(backend=B),
            "/user/me": get_op(backend=B),
        }
        doc = gd.build(swagger(paths, defs={"s": {}}))
        lines, diffs = gd.check_rules(doc)
        failed = set(lines[:-1])
        self.assertEqual(diffs, len(failed))
        self.assertEqual(failed, {
            "rule-failed GET /slow deadline", "rule-failed GET /zero deadline",
            "rule-failed GET /nodeadline deadline", "rule-failed GET /nodeadline address",
            "rule-failed GET /nodeadline audience", "rule-failed GET /sec security",
            "rule-failed GET /other address", "rule-failed GET /aud audience",
            "rule-failed GET /user/internal path", "rule-failed GET /user/internal/x path",
            "rule-failed GET /{id} path", "rule-failed GET /user/{id} path",
        })
        self.assertEqual(lines[-1], f"result operations={len(paths)} differences={diffs}")

    def test_no_addresses_and_top_level_security(self) -> None:
        doc = gd.build(swagger({"/a": get_op(backend={"deadline": 5})}, security=[{"undef": []}]))
        lines, diffs = gd.check_rules(doc)
        self.assertIn("rule-failed GET /a address", lines)
        self.assertIn("rule-failed GET /a audience", lines)
        self.assertIn("rule-failed GET /a security", lines)
        self.assertIn("rule-failed top-level security", lines)
        self.assertEqual(diffs, 4)


class MainTests(Base):
    def main(self, *argv: str) -> tuple:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = gd.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def route_map(self) -> str:
        return self.write("map.json", swagger({"/a": get_op(security=[{"s": []}], backend=B)}, defs={"s": {}}))

    def test_rules_ok_and_failing(self) -> None:
        rc, out, err = self.main("rules", self.route_map())
        self.assertEqual((rc, out, err), (0, "result operations=1 differences=0\n", ""))
        bad = self.write("bad.json", swagger({"/a": get_op(backend={**B, "deadline": 999})}))
        rc, out, _ = self.main("rules", bad)
        self.assertEqual(rc, 1)
        self.assertIn("rule-failed GET /a deadline", out)

    def test_compare(self) -> None:
        path = self.route_map()
        rc, out, _ = self.main("compare", path, path)
        self.assertEqual(rc, 0)
        self.assertIn("skipped config gatewayServiceAccount", out)
        other = self.write("other.json", swagger({"/b": get_op(backend=B)}))
        rc, out, _ = self.main("compare", path, other)
        self.assertEqual(rc, 1)
        self.assertIn("only-in-repo GET /a", out)

    def test_fail_exit_2(self) -> None:
        rc, out, err = self.main("rules", str(self.dir / "missing.json"))
        self.assertEqual((rc, out, err), (2, "", "error unreadable\n"))

    def test_unexpected_exception_exit_2(self) -> None:
        with mock.patch.object(gd, "run", side_effect=RuntimeError("secret")):
            rc, out, err = self.main("rules", "x")
        self.assertEqual((rc, out, err), (2, "", "error internal\n"))

    def test_argv_none_and_script_entry_point(self) -> None:
        path = self.route_map()
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["gateway_route_drift.py", "rules", path]), \
                contextlib.redirect_stdout(out):
            self.assertEqual(gd.main(), 0)
            with self.assertRaises(SystemExit) as ctx:
                runpy.run_path(str(SCRIPTS / "gateway_route_drift.py"), run_name="__main__")
        self.assertEqual(ctx.exception.code, 0)


if __name__ == "__main__":
    unittest.main()
