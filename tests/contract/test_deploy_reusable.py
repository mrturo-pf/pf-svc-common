"""Contract tests for .github/workflows/deploy-reusable.yml (IMP-056 plan step 5, tests first).

Run with: python3 -m unittest discover -s tests/contract

Mechanism (stdlib only, no PyYAML, no GitHub runner): the ``run:`` script of a named step is
extracted from the workflow text, its ``${{ ... }}`` expressions are resolved from the declared
input defaults plus the caller's values, and the script is executed with bash against a fake
``gcloud`` on PATH that records every call. Tests assert on the recorded calls, the exit code and
the printed command, so they prove observable behavior and not the YAML layout.

Input names the tests expect (chosen here; the implementation must follow them):
``database_mode`` (``required`` | ``none``), ``extra_secret`` (``ENV=SECRET``),
``max_instances`` (default 2), ``concurrency`` (default 80) and ``allow_first_deploy`` (boolean,
default false). Fake-gcloud knobs: FAKE_UPDATE_ERROR, FAKE_DESCRIBE_ERROR, FAKE_UPDATE_STDERR,
FAKE_DESCRIBE_STDERR, FAKE_NO_NEW_REVISION.
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
import tempfile
import unittest
from dataclasses import dataclass, field
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = REPO / ".github" / "workflows" / "deploy-reusable.yml"

PREFLIGHT = "Verify Secret Manager secrets exist"
DEPLOY = "Deploy to Cloud Run"

PROJECT = "proj-test"
SHA = "abc123"
REGION = "us-central1"
DIGEST = "sha256:deadbeef"

FAKE_GCLOUD = r"""#!/usr/bin/env bash
printf '%s\n' "$*" >> "$FAKE_LOG"
deploys=$(cat "$FAKE_STATE/deploys" 2>/dev/null || echo 0)
current="rev-$(( FAKE_SERVICE_EXISTS + deploys ))"
exists=$(( FAKE_SERVICE_EXISTS + deploys ))
case "$1 $2" in
  "secrets describe")
    [[ " $FAKE_SECRETS " == *" $3 "* ]] && exit 0
    echo "ERROR: NOT_FOUND $3" >&2
    exit 1 ;;
  "artifacts docker") echo "sha256:deadbeef" ;;
  "run deploy") [ -n "$FAKE_NO_NEW_REVISION" ] || echo $(( deploys + 1 )) > "$FAKE_STATE/deploys" ;;
  "run revisions") echo '{"status":{"conditions":[{"type":"Ready","status":"True"}]}}' ;;
  "run services")
    if [[ "$*" == *" update "* && "$*" != *update-traffic* && -n "$FAKE_UPDATE_ERROR" ]]; then
      echo "$FAKE_UPDATE_ERROR" >&2
      exit 1
    fi
    # The previous-revision lookup is the only describe of latestCreatedRevisionName before a deploy.
    if [[ "$*" == *latestCreatedRevisionName* && "$deploys" -eq 0 && -n "$FAKE_DESCRIBE_ERROR" ]]; then
      echo "$FAKE_DESCRIBE_ERROR" >&2
      exit 1
    fi
    if [ "$exists" -eq 0 ]; then
      echo "ERROR: Cannot find service $4" >&2
      exit 1
    fi
    # Successful calls that also write to stderr (stdout must stay clean of it).
    if [[ "$*" == *" update "* && "$*" != *update-traffic* && -n "$FAKE_UPDATE_STDERR" ]]; then
      echo "$FAKE_UPDATE_STDERR" >&2
    fi
    if [[ "$*" == *latestCreatedRevisionName* && "$deploys" -eq 0 && -n "$FAKE_DESCRIBE_STDERR" ]]; then
      echo "$FAKE_DESCRIBE_STDERR" >&2
    fi
    case "$*" in
      *status.url*) echo "https://svc.invalid" ;;
      *update-traffic*|*" update "*) ;;
      *) echo "$current" ;;
    esac ;;
esac
exit 0
"""

# BSD mktemp (macOS) ignores TMPDIR when called without arguments; this fake honors it on every OS
# and supports only the no-argument form the workflow uses.
FAKE_MKTEMP = r"""#!/usr/bin/env bash
f="${TMPDIR:-/tmp}/tmp.$$.$RANDOM$RANDOM"
: > "$f"
printf '%s\n' "$f"
"""


def declared_inputs() -> dict[str, dict[str, str]]:
    text = WORKFLOW.read_text()
    section = re.search(r"^    inputs:\n(.*?)^    secrets:", text, re.S | re.M)
    inputs: dict[str, dict[str, str]] = {}
    current: dict[str, str] | None = None
    for line in section.group(1).splitlines():
        head = re.match(r"^      ([a-z_]+):\s*$", line)
        if head:
            current = inputs.setdefault(head.group(1), {})
            continue
        field = re.match(r"^        (required|type|default):\s*(.*)$", line)
        if field and current is not None:
            value = field.group(2).strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            current[field.group(1)] = value
    return inputs


def step_parts(name: str) -> tuple[dict[str, str], str]:
    """Return the (env mapping, dedented run script) of the named step."""
    lines = WORKFLOW.read_text().splitlines()
    start = lines.index(f"      - name: {name}")
    end = start + 1
    while end < len(lines) and not re.match(r"^(      - |  \S|\S)", lines[end]):
        end += 1
    block = lines[start:end]
    env: dict[str, str] = {}
    script: list[str] = []
    i = 0
    while i < len(block):
        if re.match(r"^        env:\s*$", block[i]):
            i += 1
            while i < len(block) and (block[i].startswith("          ") or not block[i].strip()):
                pair = re.match(r"^          ([A-Za-z_][A-Za-z0-9_]*):\s*(.*)$", block[i])
                if pair:
                    env[pair.group(1)] = pair.group(2).strip().strip("'\"")
                i += 1
            continue
        if re.match(r"^        run: \|\s*$", block[i]):
            i += 1
            while i < len(block) and (block[i].startswith(" " * 10) or not block[i].strip()):
                script.append(block[i][10:] if len(block[i]) >= 10 else "")
                i += 1
            continue
        i += 1
    return env, "\n".join(script) + "\n"


def resolve(expr: str, ctx: dict[str, dict[str, str]]) -> str:
    def operand(token: str) -> str:
        token = token.strip()
        if len(token) >= 2 and token[0] == token[-1] == "'":
            return token[1:-1]
        ref = re.fullmatch(r"(inputs|secrets|env|github)\.([A-Za-z_][A-Za-z0-9_]*)", token)
        if not ref:
            raise ValueError(f"unsupported expression in a tested step: {expr!r}")
        return str(ctx[ref.group(1)].get(ref.group(2), ""))

    for op in (" == ", " != "):
        if op in expr:
            left, right = expr.split(op, 1)
            same = operand(left) == operand(right)
            return str(same == (op == " == ")).lower()
    for token in expr.split("||"):
        value = operand(token)
        if value:
            return value
    return ""


def render(text: str, ctx: dict[str, dict[str, str]]) -> str:
    return re.sub(r"\$\{\{\s*(.*?)\s*\}\}", lambda m: resolve(m.group(1), ctx), text)


@dataclass
class Result:
    returncode: int
    stdout: str
    stderr: str
    calls: list[str]
    outputs: str
    marker_files: list[str]
    tmp_leftovers: list[str] = field(default_factory=list)  # files left in the step's TMPDIR


def run_step(name, inputs=None, *, existing_secrets=(), service_exists=True, cloudsql="",
             update_error="", describe_error="", update_stderr="", describe_stderr="",
             no_new_revision=False):
    base = {
        "repo_name": "pf-svc-income",
        "workload_identity_provider": "wip",
        "deployer_service_account": "deployer@example.invalid",
    }
    values = {k: v.get("default", "") for k, v in declared_inputs().items()}
    values.update(base)
    values.update({k: str(v) for k, v in (inputs or {}).items()})
    service = values.get("service_name") or values["repo_name"]
    runtime_sa = values.get("runtime_service_account") or f"{values['repo_name']}@{PROJECT}.iam.gserviceaccount.com"
    env = {
        "REGION": REGION,
        "AR_REPO": values.get("artifact_registry_repo") or values["repo_name"],
        "SERVICE_NAME": service,
        "RUNTIME_SA": runtime_sa,
    }
    secrets = {"GCP_PROJECT_ID": PROJECT, "GCP_CLOUD_SQL_INSTANCE": cloudsql}
    ctx = {"inputs": values, "secrets": secrets, "env": env, "github": {"sha": SHA}}
    step_env, script = step_parts(name)
    script = render(script, ctx)
    step_env = {k: render(v, ctx) for k, v in step_env.items()}

    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        bindir = tmpdir / "bin"
        bindir.mkdir()
        (tmpdir / "state").mkdir()
        (tmpdir / "tmp").mkdir()
        for tool, body in (("gcloud", FAKE_GCLOUD), ("sleep", "#!/usr/bin/env bash\nexit 0\n"),
                           ("mktemp", FAKE_MKTEMP)):
            path = bindir / tool
            path.write_text(body)
            path.chmod(path.stat().st_mode | stat.S_IEXEC)
        script_path = tmpdir / "step.sh"
        script_path.write_text(script)
        outputs = tmpdir / "github_output"
        outputs.write_text("")
        proc_env = {
            **step_env,
            **env,
            "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
            "TMPDIR": str(tmpdir / "tmp"),
            "GITHUB_OUTPUT": str(outputs),
            "FAKE_LOG": str(tmpdir / "calls.log"),
            "FAKE_STATE": str(tmpdir / "state"),
            "FAKE_SECRETS": " ".join(existing_secrets),
            "FAKE_SERVICE_EXISTS": "1" if service_exists else "0",
            "FAKE_UPDATE_ERROR": update_error,
            "FAKE_DESCRIBE_ERROR": describe_error,
            "FAKE_UPDATE_STDERR": update_stderr,
            "FAKE_DESCRIBE_STDERR": describe_stderr,
            "FAKE_NO_NEW_REVISION": "1" if no_new_revision else "",
        }
        proc = subprocess.run(
            ["bash", str(script_path)], env=proc_env, cwd=tmpdir, capture_output=True, text=True, timeout=60
        )
        log = tmpdir / "calls.log"
        calls = log.read_text().splitlines() if log.exists() else []
        return Result(
            proc.returncode, proc.stdout, proc.stderr, calls, outputs.read_text(),
            sorted(p.name for p in tmpdir.iterdir()),
            sorted(p.name for p in (tmpdir / "tmp").iterdir()),
        )


STARTUP = ("--startup-probe=httpGet.path=/health,httpGet.port=8080,initialDelaySeconds=0,"
           "timeoutSeconds=3,periodSeconds=5,failureThreshold=24")
LIVENESS = ("--liveness-probe=httpGet.path=/health,httpGet.port=8080,initialDelaySeconds=0,"
            "timeoutSeconds=5,periodSeconds=30,failureThreshold=5")


def deploy_command(service, secrets, env_vars="FINANCIAL_DATA_HTTP_PROXY=", max_instances="2",
                   concurrency="80", tail=""):
    image = f"{REGION}-docker.pkg.dev/{PROJECT}/{service}/{service}@{DIGEST}"
    return (
        f"gcloud run deploy {service} --image={image} --region={REGION} --platform=managed "
        f"--no-allow-unauthenticated --service-account={service}@{PROJECT}.iam.gserviceaccount.com "
        f"--min-instances=0 --max-instances={max_instances} --concurrency={concurrency} --timeout=300 "
        f"--memory=512Mi --cpu=1 --port=8080 {STARTUP} {LIVENESS} --set-secrets={secrets} "
        f"--set-env-vars={env_vars} --quiet{tail}"
    )


def deploy_call(result: Result) -> str | None:
    return next((c for c in result.calls if c.startswith("run deploy ")), None)


def set_secrets_of(call: str) -> list[str]:
    arg = next((a for a in call.split() if a.startswith("--set-secrets=")), None)
    return arg.removeprefix("--set-secrets=").split(",") if arg else []


INCOME_DB = "PF_SVC_INCOME_DATABASE_URL"
SMTP = "PF_OPS_BILLING_SMTP=PF_OPS_BILLING_SMTP"
INVALID_EXTRA = [
    "lower=SECRET", "A=", "=SECRET", "A B=SECRET", "A=S,B=T", "A=S=T", "A=S;B", "A=S\nB=T",
    "1A=SECRET", "A=S/x", "A=S:latest", "A", "A=S T",
]


class TestWorkflowIsExecutableUnderTest(unittest.TestCase):
    """Guards the mechanism itself: the extracted steps exist and the declared defaults are read."""

    def test_existing_input_defaults_unchanged(self):
        inputs = declared_inputs()
        self.assertEqual(inputs["database_secret_name"]["default"], INCOME_DB)
        self.assertEqual(inputs["api_key_secret_name"]["default"], "")


class TestNewInputsDeclared(unittest.TestCase):
    def test_database_mode_defaults_to_required(self):
        spec = declared_inputs().get("database_mode")
        self.assertIsNotNone(spec, "input database_mode is not declared")
        self.assertEqual(spec.get("default"), "required")
        self.assertNotEqual(spec.get("required"), "true")

    def test_extra_secret_defaults_to_empty(self):
        spec = declared_inputs().get("extra_secret")
        self.assertIsNotNone(spec, "input extra_secret is not declared")
        self.assertEqual(spec.get("default"), "")
        self.assertNotEqual(spec.get("required"), "true")

    def test_max_instances_default_reproduces_today(self):
        spec = declared_inputs().get("max_instances")
        self.assertIsNotNone(spec, "input max_instances is not declared")
        self.assertEqual(spec.get("default"), "2")
        self.assertEqual(spec.get("type"), "number")

    def test_concurrency_default_reproduces_today(self):
        spec = declared_inputs().get("concurrency")
        self.assertIsNotNone(spec, "input concurrency is not declared")
        self.assertEqual(spec.get("default"), "80")
        self.assertEqual(spec.get("type"), "number")

    def test_allow_first_deploy_is_an_optional_boolean_defaulting_to_false(self):
        spec = declared_inputs().get("allow_first_deploy")
        self.assertIsNotNone(spec, "input allow_first_deploy is not declared")
        self.assertEqual(spec.get("type"), "boolean")
        self.assertEqual(spec.get("default"), "false")
        self.assertNotEqual(spec.get("required"), "true")


class TestCompatibilityDefaultInputs(unittest.TestCase):
    """With default inputs the pre-flight and deploy behavior of every existing consumer is unchanged."""

    def test_income_deploy_is_byte_identical(self):
        result = run_step(DEPLOY)
        self.assertEqual(result.returncode, 0, result.stderr)
        expected = deploy_command("pf-svc-income", f"PF_SVC_INCOME_DATABASE_URL={INCOME_DB}:latest")
        self.assertIn(f"Executing: {expected}", result.stdout.splitlines())
        self.assertIn("No Cloud SQL instance configured (optional)", result.stdout)

    def test_income_full_call_sequence_is_unchanged(self):
        result = run_step(DEPLOY)
        image = f"{REGION}-docker.pkg.dev/{PROJECT}/pf-svc-income/pf-svc-income"
        describe = f"run services describe pf-svc-income --region={REGION} --format=value(status.latestCreatedRevisionName)"
        expected = [
            f"artifacts docker images describe {image}:{SHA} --format=value(image_summary.digest)",
            f"run services update pf-svc-income --region={REGION} --remove-secrets=PF_SVC_API_KEY --quiet",
            describe,
            deploy_command("pf-svc-income", f"PF_SVC_INCOME_DATABASE_URL={INCOME_DB}:latest")[len("gcloud "):],
            describe,
            f"run revisions describe rev-2 --region={REGION} --format=json",
            f"run services update-traffic pf-svc-income --region={REGION} --to-revisions=rev-2=100 --quiet",
            f"run services describe pf-svc-income --region={REGION} --format=value(status.traffic[0].revisionName)",
        ]
        self.assertEqual(result.calls, expected)
        self.assertIn("revision_name=rev-2", result.outputs)

    def test_reference_variant_with_api_key_and_cloud_sql_is_byte_identical(self):
        result = run_step(
            DEPLOY,
            {
                "repo_name": "pf-svc-reference",
                "database_secret_name": "PF_SVC_REFERENCE_DATABASE_URL",
                "api_key_secret_name": "PF_API_KEY",
                "dependency_env_name": "DEP_URL",
                "dependency_url": "https://dep.invalid",
            },
            cloudsql="proj:region:inst",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        secrets = ("PF_SVC_REFERENCE_DATABASE_URL=PF_SVC_REFERENCE_DATABASE_URL:latest,"
                   "PF_API_KEY=PF_API_KEY:latest,"
                   "PF_SVC_REFERENCE_GDRIVE_EXPORT_FOLDER_ID=PF_SVC_REFERENCE_GDRIVE_EXPORT_FOLDER_ID:latest")
        expected = deploy_command(
            "pf-svc-reference", secrets, env_vars="FINANCIAL_DATA_HTTP_PROXY=,DEP_URL=https://dep.invalid",
            tail=" --add-cloudsql-instances=proj:region:inst",
        )
        self.assertIn(f"Executing: {expected}", result.stdout.splitlines())
        self.assertFalse(any(" update pf-svc-reference " in f" {c} " and "--remove-secrets" in c for c in result.calls))

    def test_explicit_required_mode_equals_default(self):
        default = run_step(DEPLOY)
        explicit = run_step(DEPLOY, {"database_mode": "required"})
        self.assertEqual(explicit.returncode, 0, explicit.stderr)
        self.assertEqual(explicit.calls, default.calls)
        self.assertEqual(explicit.stdout, default.stdout)

    def test_preflight_checks_only_the_database_secret_by_default(self):
        result = run_step(PREFLIGHT, existing_secrets=[INCOME_DB])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.calls, [f"secrets describe {INCOME_DB} --quiet"])
        self.assertIn("All required secrets exist.", result.stdout)

    def test_preflight_still_fails_on_missing_database_secret(self):
        result = run_step(PREFLIGHT, existing_secrets=[])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(INCOME_DB, result.stdout)

    def test_empty_extra_secret_changes_nothing(self):
        self.assertEqual(run_step(DEPLOY, {"extra_secret": ""}).calls, run_step(DEPLOY).calls)


class TestDatabaseModeNone(unittest.TestCase):
    NONE = {"database_mode": "none", "database_secret_name": "SHOULD_BE_IGNORED"}

    def test_preflight_skips_database_secret(self):
        result = run_step(PREFLIGHT, self.NONE, existing_secrets=[])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse([c for c in result.calls if "SHOULD_BE_IGNORED" in c or INCOME_DB in c], result.calls)

    def test_deploy_mounts_no_database_secret(self):
        result = run_step(DEPLOY, self.NONE, cloudsql="proj:region:inst")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        call = deploy_call(result)
        self.assertIsNotNone(call)
        self.assertNotIn("DATABASE_URL", call)
        self.assertNotIn("SHOULD_BE_IGNORED", call)

    def test_deploy_attaches_no_cloud_sql_even_if_configured(self):
        result = run_step(DEPLOY, self.NONE, cloudsql="proj:region:inst")
        self.assertIsNotNone(deploy_call(result))
        self.assertNotIn("--add-cloudsql-instances", deploy_call(result))
        self.assertNotIn("proj:region:inst", result.stdout)

    def test_deploy_without_any_secret_passes_no_empty_set_secrets(self):
        result = run_step(DEPLOY, self.NONE)
        call = deploy_call(result)
        self.assertIsNotNone(call)
        self.assertNotIn("--set-secrets=", call.split())

    def test_database_mode_other_value_is_rejected(self):
        for step in (PREFLIGHT, DEPLOY):
            with self.subTest(step=step):
                result = run_step(step, {"database_mode": "maybe"}, existing_secrets=[INCOME_DB])
                self.assertNotEqual(result.returncode, 0)
                self.assertIsNone(deploy_call(result))


class TestExtraSecret(unittest.TestCase):
    def test_preflight_checks_extra_secret_exists(self):
        result = run_step(PREFLIGHT, {"database_mode": "none", "extra_secret": SMTP},
                          existing_secrets=["PF_OPS_BILLING_SMTP"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("secrets describe PF_OPS_BILLING_SMTP --quiet", result.calls)

    def test_preflight_fails_when_extra_secret_missing(self):
        result = run_step(PREFLIGHT, {"database_mode": "none", "extra_secret": SMTP}, existing_secrets=[])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("PF_OPS_BILLING_SMTP", result.stdout)

    def test_deploy_mounts_extra_secret_as_latest(self):
        result = run_step(DEPLOY, {"database_mode": "none", "extra_secret": SMTP})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(set_secrets_of(deploy_call(result)), ["PF_OPS_BILLING_SMTP=PF_OPS_BILLING_SMTP:latest"])

    def test_extra_secret_with_different_env_and_name(self):
        result = run_step(DEPLOY, {"database_mode": "none", "extra_secret": "A1_B=my-secret_2"})
        self.assertEqual(set_secrets_of(deploy_call(result)), ["A1_B=my-secret_2:latest"])

    def test_extra_secret_is_added_to_the_database_secret_in_required_mode(self):
        result = run_step(DEPLOY, {"extra_secret": SMTP})
        self.assertEqual(
            set(set_secrets_of(deploy_call(result))),
            {f"PF_SVC_INCOME_DATABASE_URL={INCOME_DB}:latest", "PF_OPS_BILLING_SMTP=PF_OPS_BILLING_SMTP:latest"},
        )

    def test_invalid_values_are_rejected_in_preflight_and_deploy(self):
        for value in INVALID_EXTRA:
            for step in (PREFLIGHT, DEPLOY):
                with self.subTest(value=value, step=step):
                    result = run_step(step, {"database_mode": "none", "extra_secret": value},
                                      existing_secrets=["PF_OPS_BILLING_SMTP"])
                    self.assertNotEqual(result.returncode, 0, result.stdout)
                    self.assertIsNone(deploy_call(result))


class TestInstanceLimits(unittest.TestCase):
    def test_billing_values_are_applied(self):
        result = run_step(DEPLOY, {"database_mode": "none", "max_instances": 1, "concurrency": 1})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        args = deploy_call(result).split()
        self.assertIn("--max-instances=1", args)
        self.assertIn("--concurrency=1", args)
        self.assertNotIn("--max-instances=2", args)
        self.assertNotIn("--concurrency=80", args)

    def test_each_limit_is_independent(self):
        args = deploy_call(run_step(DEPLOY, {"max_instances": 5})).split()
        self.assertIn("--max-instances=5", args)
        self.assertIn("--concurrency=80", args)

    def test_defaults_reproduce_today(self):
        args = deploy_call(run_step(DEPLOY)).split()
        self.assertIn("--max-instances=2", args)
        self.assertIn("--concurrency=80", args)

    # Ceilings: max_instances 1..10, concurrency 1..1000 (Cloud Run's maximum).
    VALID = {"max_instances": ("1", "2", "10"), "concurrency": ("1", "2", "80", "100", "1000")}
    ABOVE_CEILING = {
        "max_instances": ("11", "100", "1000", "99999999999999999999"),
        "concurrency": ("1001", "2000", "10000", "99999999999999999999"),
    }

    def test_valid_positive_integers_up_to_the_ceiling_are_accepted(self):
        for key, values in self.VALID.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    result = run_step(DEPLOY, {key: value})
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIn(f"--{key.replace('_', '-')}={value}", deploy_call(result).split())

    def test_values_above_the_ceiling_are_rejected_before_any_deploy(self):
        for key, values in self.ABOVE_CEILING.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    result = run_step(DEPLOY, {key: value})
                    self.assertNotEqual(result.returncode, 0, result.stdout)
                    self.assertIsNone(deploy_call(result))
                    self.assertNotIn("revision_name", result.outputs)

    def test_ceiling_is_independent_per_limit(self):
        # 11 is a valid concurrency but an invalid max_instances; 1000 the reverse of 1001.
        self.assertEqual(run_step(DEPLOY, {"concurrency": "11"}).returncode, 0)
        self.assertNotEqual(run_step(DEPLOY, {"max_instances": "11"}).returncode, 0)
        self.assertEqual(run_step(DEPLOY, {"concurrency": "1000"}).returncode, 0)
        self.assertNotEqual(run_step(DEPLOY, {"concurrency": "1001"}).returncode, 0)

    def test_both_defaults_are_inside_the_ceiling(self):
        result = run_step(DEPLOY, {"max_instances": "2", "concurrency": "80"})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(result.calls, run_step(DEPLOY).calls)

    def test_non_positive_leading_zero_and_non_integer_values_are_rejected(self):
        for value in ("0", "00", "007", "", "-1", "1.5", "abc", "1e3", "0x10", "1 0", "5 "):
            for key in ("max_instances", "concurrency"):
                with self.subTest(key=key, value=value):
                    result = run_step(DEPLOY, {key: value})
                    self.assertNotEqual(result.returncode, 0, result.stdout)
                    self.assertIsNone(deploy_call(result))


class TestDatabaseModeClearsPreviousAttachments(unittest.TestCase):
    """An existing service keeps old secrets and Cloud SQL attachments unless the deploy clears them."""

    def args(self, inputs=None, cloudsql=""):
        result = run_step(DEPLOY, inputs, cloudsql=cloudsql)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return deploy_call(result).split()

    def assert_mutually_exclusive(self, args):
        self.assertFalse("--clear-secrets" in args and any(a.startswith("--set-secrets=") for a in args), args)
        self.assertFalse(
            "--clear-cloudsql-instances" in args and any(a.startswith("--add-cloudsql-instances=") for a in args),
            args,
        )

    def test_none_without_any_secret_clears_secrets_and_cloud_sql(self):
        args = self.args({"database_mode": "none"}, cloudsql="proj:region:inst")
        self.assertIn("--clear-secrets", args)
        self.assertIn("--clear-cloudsql-instances", args)
        self.assertFalse([a for a in args if a.startswith(("--set-secrets=", "--add-cloudsql-instances="))])
        self.assert_mutually_exclusive(args)

    def test_none_clears_cloud_sql_even_without_a_configured_instance(self):
        args = self.args({"database_mode": "none"})
        self.assertIn("--clear-cloudsql-instances", args)
        self.assertIn("--clear-secrets", args)

    def test_none_with_extra_secret_sets_secrets_and_does_not_clear_them(self):
        args = self.args({"database_mode": "none", "extra_secret": SMTP}, cloudsql="proj:region:inst")
        self.assertIn("--set-secrets=PF_OPS_BILLING_SMTP=PF_OPS_BILLING_SMTP:latest", args)
        self.assertNotIn("--clear-secrets", args)
        self.assertIn("--clear-cloudsql-instances", args)
        self.assert_mutually_exclusive(args)

    def test_none_with_api_key_secret_sets_secrets_and_does_not_clear_them(self):
        args = self.args({"database_mode": "none", "api_key_secret_name": "PF_API_KEY"})
        self.assertIn("--set-secrets=PF_API_KEY=PF_API_KEY:latest", args)
        self.assertNotIn("--clear-secrets", args)
        self.assert_mutually_exclusive(args)

    def test_none_for_a_service_with_a_built_in_secret_does_not_clear_secrets(self):
        args = self.args({"database_mode": "none", "repo_name": "pf-svc-reference"})
        self.assertTrue([a for a in args if a.startswith("--set-secrets=")])
        self.assertNotIn("--clear-secrets", args)
        self.assert_mutually_exclusive(args)

    def test_required_mode_never_carries_a_clear_flag(self):
        cases = (
            ({}, ""),
            ({}, "proj:region:inst"),
            ({"extra_secret": SMTP}, "proj:region:inst"),
            ({"database_mode": "required"}, ""),
        )
        for inputs, cloudsql in cases:
            with self.subTest(inputs=inputs, cloudsql=cloudsql):
                args = self.args(inputs, cloudsql=cloudsql)
                self.assertNotIn("--clear-secrets", args)
                self.assertNotIn("--clear-cloudsql-instances", args)
                self.assert_mutually_exclusive(args)

    def test_required_mode_with_cloud_sql_still_adds_it(self):
        args = self.args(cloudsql="proj:region:inst")
        self.assertIn("--add-cloudsql-instances=proj:region:inst", args)


CANNOT_FIND = "ERROR: (gcloud.run.services.update) Cannot find service pf-svc-income"
CANNOT_FIND_DESCRIBE = "ERROR: (gcloud.run.services.describe) Cannot find service pf-svc-income"
OTHER_ERRORS = (
    "ERROR: (gcloud.run.services) PERMISSION_DENIED: Permission denied on pf-svc-income",
    "ERROR: (gcloud.run.services) NOT_FOUND: Project proj-wrong was not found",
    "ERROR: (gcloud.run.services) Cannot find service account deployer@example.invalid",
)


class TestFirstDeployOfANewService(unittest.TestCase):
    """A missing service is an error unless allow_first_deploy is true; any other error always fails."""

    ALLOW = {"allow_first_deploy": "true"}

    def test_default_fails_when_the_service_is_missing_and_never_deploys(self):
        result = run_step(DEPLOY, service_exists=False)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIsNone(deploy_call(result))
        self.assertNotIn("revision_name", result.outputs)

    def test_explicit_false_behaves_like_the_default(self):
        result = run_step(DEPLOY, {"allow_first_deploy": "false"}, service_exists=False)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIsNone(deploy_call(result))

    def test_default_fails_on_cannot_find_service_from_the_legacy_update(self):
        result = run_step(DEPLOY, update_error=CANNOT_FIND)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIsNone(deploy_call(result))

    def test_default_fails_on_cannot_find_service_from_the_previous_revision_describe(self):
        result = run_step(DEPLOY, describe_error=CANNOT_FIND_DESCRIBE)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIsNone(deploy_call(result))

    def test_default_fails_on_cannot_find_service_from_describe_when_no_update_runs(self):
        # api_key_secret_name set: the legacy update is skipped, so only describe can fail.
        result = run_step(DEPLOY, {"api_key_secret_name": "PF_API_KEY"}, describe_error=CANNOT_FIND_DESCRIBE)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIsNone(deploy_call(result))

    def test_allowed_first_deploy_succeeds(self):
        result = run_step(DEPLOY, {**self.ALLOW, "database_mode": "none", "extra_secret": SMTP},
                          service_exists=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIsNotNone(deploy_call(result))
        self.assertIn("revision_name=rev-1", result.outputs)
        self.assertIn("does not exist yet", result.stdout)

    def test_allowed_first_deploy_attempts_the_legacy_update_once(self):
        result = run_step(DEPLOY, {**self.ALLOW, "database_mode": "none"}, service_exists=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(len([c for c in result.calls if "--remove-secrets" in c]), 1, result.calls)
        self.assertIn("revision_name=rev-1", result.outputs)

    def test_allowed_with_default_database_mode_succeeds(self):
        result = run_step(DEPLOY, self.ALLOW, service_exists=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("revision_name=rev-1", result.outputs)

    def test_allowed_tolerates_cannot_find_service_from_the_update_alone(self):
        result = run_step(DEPLOY, self.ALLOW, update_error=CANNOT_FIND)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIsNotNone(deploy_call(result))
        self.assertIn("revision_name=rev-2", result.outputs)

    def test_allowed_tolerates_cannot_find_service_from_describe_alone(self):
        result = run_step(DEPLOY, self.ALLOW, describe_error=CANNOT_FIND_DESCRIBE)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIsNotNone(deploy_call(result))
        self.assertIn("revision_name=rev-2", result.outputs)

    def test_any_other_error_from_the_legacy_update_fails_in_both_modes(self):
        for allow in ("false", "true"):
            for exists in (False, True):
                for error in OTHER_ERRORS:
                    with self.subTest(allow=allow, service_exists=exists, error=error):
                        result = run_step(DEPLOY, {"allow_first_deploy": allow, "database_mode": "none"},
                                          service_exists=exists, update_error=error)
                        self.assertNotEqual(result.returncode, 0, result.stdout)
                        self.assertIsNone(deploy_call(result))
                        self.assertIn(error, result.stdout + result.stderr)

    def test_any_other_error_from_the_previous_revision_describe_fails_in_both_modes(self):
        for allow in ("false", "true"):
            for error in OTHER_ERRORS:
                with self.subTest(allow=allow, error=error):
                    result = run_step(DEPLOY, {"allow_first_deploy": allow}, describe_error=error)
                    self.assertNotEqual(result.returncode, 0, result.stdout)
                    self.assertIsNone(deploy_call(result))
                    self.assertIn(error, result.stdout + result.stderr)

    def test_other_describe_error_fails_even_when_no_legacy_update_runs(self):
        for allow in ("false", "true"):
            for error in OTHER_ERRORS:
                with self.subTest(allow=allow, error=error):
                    result = run_step(DEPLOY, {"allow_first_deploy": allow, "api_key_secret_name": "PF_API_KEY"},
                                      describe_error=error)
                    self.assertNotEqual(result.returncode, 0, result.stdout)
                    self.assertIsNone(deploy_call(result))

    def test_existing_service_still_gets_the_legacy_cleanup(self):
        result = run_step(DEPLOY, service_exists=True)
        self.assertTrue([c for c in result.calls if "--remove-secrets=PF_SVC_API_KEY" in c])


class TestStdoutAndStderrAreSeparated(unittest.TestCase):
    WARNING = "WARNING: unrelated gcloud notice"

    def test_describe_warning_on_stderr_does_not_pollute_the_previous_revision(self):
        # The deploy creates no new revision, so the polling guard must keep rejecting the stale
        # previous revision. A previous revision polluted by the stderr line would never equal the
        # candidate and the stale revision would be accepted.
        result = run_step(DEPLOY, describe_stderr=self.WARNING, no_new_revision=True)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertNotIn("revision_name", result.outputs)

    def test_describe_warning_on_stderr_does_not_break_a_normal_deploy(self):
        result = run_step(DEPLOY, describe_stderr=self.WARNING)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("revision_name=rev-2", result.outputs)

    def test_update_stderr_on_success_is_shown_in_the_step_log(self):
        result = run_step(DEPLOY, update_stderr=self.WARNING)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(self.WARNING, result.stdout + result.stderr)


BARE = "ERROR: (gcloud.run.services.{verb}) Cannot find service [pf-svc-income]"
TOLERATED_MISSING = {
    "bracketed bare": BARE,
    "bracketed with region": BARE + " in region [us-central1]",
    "unbracketed": "ERROR: (gcloud.run.services.{verb}) Cannot find service pf-svc-income",
    "unbracketed with region": "ERROR: (gcloud.run.services.{verb}) Cannot find service pf-svc-income in region [us-central1]",
    "could not be found": "ERROR: (gcloud.run.services.{verb}) Service [pf-svc-income] could not be found.",
}
NOT_TOLERATED_MISSING = {
    "same-prefix bracketed": "ERROR: (gcloud.run.services.{verb}) Cannot find service [pf-svc-income-v2]",
    "same-prefix unbracketed": "ERROR: (gcloud.run.services.{verb}) Cannot find service pf-svc-income-v2",
    "other service": "ERROR: (gcloud.run.services.{verb}) Cannot find service [other-service]",
    "other service could not be found": "ERROR: (gcloud.run.services.{verb}) Service [other-service] could not be found.",
    "same-prefix could not be found": "ERROR: (gcloud.run.services.{verb}) Service [pf-svc-income-v2] could not be found.",
    "suffix of the name": "ERROR: (gcloud.run.services.{verb}) Cannot find service [xpf-svc-income]",
    "service account": "ERROR: (gcloud.run.services.{verb}) Cannot find service account deployer@example.invalid",
    "bare NOT_FOUND": "ERROR: (gcloud.run.services.{verb}) NOT_FOUND: Resource 'pf-svc-income' was not found",
}


class TestBracketedMissingServiceWording(unittest.TestCase):
    """Real gcloud prints the service name in brackets: ``Cannot find service [pf-svc-income]``."""

    ALLOW = {"allow_first_deploy": "true"}

    def kwargs(self, where, error):
        return {"update_error" if where == "update" else "describe_error": error}

    def test_bracketed_and_unbracketed_wording_is_tolerated_with_the_flag(self):
        for where, verb in (("update", "update"), ("describe", "describe")):
            for label, template in TOLERATED_MISSING.items():
                with self.subTest(where=where, wording=label):
                    result = run_step(DEPLOY, self.ALLOW, **self.kwargs(where, template.format(verb=verb)))
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertIsNotNone(deploy_call(result))
                    self.assertIn("revision_name=rev-2", result.outputs)

    def test_optional_bracket_in_the_pattern_is_what_makes_the_bracketed_form_pass(self):
        # With the bracket removed from the pattern ("Cannot find service pf-svc-income") the bracketed
        # form "Cannot find service [pf-svc-income]" stops matching and the deploy fails; the optional
        # bracket is the only thing that keeps both wordings tolerated.
        for where in ("update", "describe"):
            with self.subTest(where=where):
                error = BARE.format(verb=where)
                self.assertIn("[pf-svc-income]", error)
                result = run_step(DEPLOY, self.ALLOW, **self.kwargs(where, error))
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                plain = run_step(DEPLOY, self.ALLOW, **self.kwargs(where, error.replace("[", "").replace("]", "")))
                self.assertEqual(plain.returncode, 0, plain.stdout + plain.stderr)

    def test_bracketed_wording_still_fails_without_the_flag(self):
        for where in ("update", "describe"):
            for label, template in TOLERATED_MISSING.items():
                with self.subTest(where=where, wording=label):
                    result = run_step(DEPLOY, **self.kwargs(where, template.format(verb=where)))
                    self.assertNotEqual(result.returncode, 0, result.stdout)
                    self.assertIsNone(deploy_call(result))

    def test_look_alike_errors_are_never_tolerated_in_either_mode(self):
        for allow in ("false", "true"):
            for where in ("update", "describe"):
                for label, template in NOT_TOLERATED_MISSING.items():
                    with self.subTest(allow=allow, where=where, wording=label):
                        result = run_step(DEPLOY, {"allow_first_deploy": allow},
                                          **self.kwargs(where, template.format(verb=where)))
                        self.assertNotEqual(result.returncode, 0, result.stdout)
                        self.assertIsNone(deploy_call(result))

    def test_look_alike_describe_errors_are_not_tolerated_when_no_legacy_update_runs(self):
        for label, template in NOT_TOLERATED_MISSING.items():
            with self.subTest(wording=label):
                result = run_step(DEPLOY, {"allow_first_deploy": "true", "api_key_secret_name": "PF_API_KEY"},
                                  describe_error=template.format(verb="describe"))
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIsNone(deploy_call(result))

    def test_a_custom_service_name_is_matched_exactly(self):
        inputs = {**self.ALLOW, "service_name": "my-svc"}
        ok = run_step(DEPLOY, inputs, update_error="ERROR: (gcloud.run.services.update) Cannot find service [my-svc]")
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        bad = run_step(DEPLOY, inputs, update_error=BARE.format(verb="update"))  # names pf-svc-income
        self.assertNotEqual(bad.returncode, 0, bad.stdout)
        self.assertIsNone(deploy_call(bad))


def first_deploy_warnings(result: Result) -> list[str]:
    return [line for line in (result.stdout + "\n" + result.stderr).splitlines()
            if line.startswith("::warning::") and "allow_first_deploy" in line]


class TestFirstDeployWarningAnnotation(unittest.TestCase):
    """Taking the first-deploy tolerance must be visible: a ``::warning::`` annotation on stdout."""

    ALLOW = {"allow_first_deploy": "true"}

    def assert_warned(self, result: Result):
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        stdout_lines = [l for l in result.stdout.splitlines() if l.startswith("::warning::")]
        warnings = [l for l in stdout_lines if "allow_first_deploy" in l]
        self.assertTrue(warnings, f"no ::warning:: annotation on stdout mentioning allow_first_deploy:\n{result.stdout}")
        text = warnings[0].lower()
        self.assertIn("remove", text)
        self.assertIn("first deploy", text)

    def test_warning_when_the_whole_service_is_missing(self):
        self.assert_warned(run_step(DEPLOY, self.ALLOW, service_exists=False))

    def test_warning_when_only_the_legacy_update_tolerates_the_missing_service(self):
        self.assert_warned(run_step(DEPLOY, self.ALLOW, update_error=BARE.format(verb="update")))

    def test_warning_when_only_the_describe_tolerates_the_missing_service(self):
        self.assert_warned(run_step(DEPLOY, self.ALLOW, describe_error=BARE.format(verb="describe")))

    def test_warning_when_no_legacy_update_runs_and_the_describe_tolerates(self):
        self.assert_warned(run_step(DEPLOY, {**self.ALLOW, "api_key_secret_name": "PF_API_KEY"},
                                    describe_error=BARE.format(verb="describe")))

    def test_no_warning_when_the_service_exists(self):
        result = run_step(DEPLOY, self.ALLOW, service_exists=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(first_deploy_warnings(result), [])

    def test_no_warning_with_default_inputs(self):
        result = run_step(DEPLOY)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(first_deploy_warnings(result), [])
        self.assertNotIn("::warning::", result.stdout)

    def test_no_warning_when_the_flag_is_false_and_the_service_is_missing(self):
        result = run_step(DEPLOY, {"allow_first_deploy": "false"}, service_exists=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(first_deploy_warnings(result), [])

    def test_no_warning_when_the_error_is_not_tolerated(self):
        for label, template in NOT_TOLERATED_MISSING.items():
            with self.subTest(wording=label):
                result = run_step(DEPLOY, self.ALLOW, update_error=template.format(verb="update"))
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(first_deploy_warnings(result), [])


class TestMissingSecretHints(unittest.TestCase):
    EXTRA = {"database_mode": "none", "extra_secret": SMTP}
    OPENSSL = "openssl rand -hex 32"

    def test_missing_extra_secret_does_not_get_the_generated_value_hint(self):
        result = run_step(PREFLIGHT, self.EXTRA, existing_secrets=[])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("PF_OPS_BILLING_SMTP", result.stdout)
        self.assertNotIn(self.OPENSSL, result.stdout)
        self.assertNotIn("openssl", result.stdout)

    def test_missing_extra_secret_hint_says_to_create_it_out_of_band(self):
        result = run_step(PREFLIGHT, self.EXTRA, existing_secrets=[])
        text = result.stdout.lower()
        self.assertIn("out of band", text)
        self.assertIn("secret manager", text)

    def test_missing_extra_secret_is_named_by_its_secret_not_its_env_variable(self):
        result = run_step(PREFLIGHT, {"database_mode": "none", "extra_secret": "SMTP_ENV=my-smtp-secret"},
                          existing_secrets=[])
        self.assertIn("my-smtp-secret", result.stdout)
        self.assertNotIn("openssl", result.stdout)

    def test_api_key_hint_keeps_the_generated_value_command(self):
        result = run_step(PREFLIGHT, {"api_key_secret_name": "PF_API_KEY"}, existing_secrets=[INCOME_DB])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(self.OPENSSL, result.stdout)
        self.assertIn("gcloud secrets create PF_API_KEY", result.stdout)

    def test_database_hint_keeps_the_connection_string_command(self):
        result = run_step(PREFLIGHT, existing_secrets=[])
        self.assertIn("<postgresql-connection-string>", result.stdout)
        self.assertIn(f"gcloud secrets create {INCOME_DB}", result.stdout)
        self.assertNotIn("openssl", result.stdout)

    def test_extra_hint_does_not_replace_the_api_key_hint_when_both_are_missing(self):
        result = run_step(PREFLIGHT, {**self.EXTRA, "api_key_secret_name": "PF_API_KEY"}, existing_secrets=[])
        self.assertEqual(result.stdout.count(self.OPENSSL), 1, result.stdout)
        self.assertIn("gcloud secrets create PF_API_KEY", result.stdout)
        self.assertIn("out of band", result.stdout.lower())


class TestTemporaryErrorFileIsRemoved(unittest.TestCase):
    """The step's TMPDIR is a fresh directory; nothing may be left behind, on success or on failure."""

    def assert_clean(self, result: Result):
        self.assertEqual(result.tmp_leftovers, [], "temporary files left in TMPDIR")

    def test_removed_after_a_successful_deploy(self):
        result = run_step(DEPLOY)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_clean(result)

    def test_removed_after_a_tolerated_first_deploy(self):
        result = run_step(DEPLOY, {"allow_first_deploy": "true"}, service_exists=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assert_clean(result)

    def test_removed_after_a_failed_legacy_update(self):
        result = run_step(DEPLOY, update_error=OTHER_ERRORS[0])
        self.assertNotEqual(result.returncode, 0)
        self.assert_clean(result)

    def test_removed_after_a_failed_previous_revision_describe(self):
        result = run_step(DEPLOY, describe_error=OTHER_ERRORS[0])
        self.assertNotEqual(result.returncode, 0)
        self.assert_clean(result)

    def test_removed_after_a_failure_later_in_the_step(self):
        result = run_step(DEPLOY, no_new_revision=True)
        self.assertNotEqual(result.returncode, 0)
        self.assert_clean(result)


if __name__ == "__main__":
    unittest.main()
