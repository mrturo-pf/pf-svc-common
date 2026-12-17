# AGENTS.md — pf-svc-common

Ecosystem rules are defined once in the root
[`AGENTS.md`](https://github.com/mrturo-pf/pf-base/blob/main/AGENTS.md); this file adds
only what is specific to `pf-svc-common`.

## Scope

Shared infrastructure for the PF ecosystem: reusable Make targets, shell helpers,
validation scripts, templates, the reusable Cloud Run deployment workflow
(`.github/workflows/deploy-reusable.yml`), and the API Gateway route map
(`gateway/openapi/pf-svc-gateway-proxy.json`). This repository is not a deployable
service and has no HTTP API or database ownership.

It owns infrastructure intentionally consumed by more than one repository. The primary
consumers are `pf-svc-reference`, `pf-svc-income`, `pf-svc-user`, and `pf-ops-billing` (which uses
`database_mode: none`, `extra_secret`, `max_instances` and `concurrency` of
`deploy-reusable.yml`; defaults keep the other consumers unchanged). The deploy fails on a
missing service unless `allow_first_deploy: true` (default `false`), which tolerates only
gcloud's "Cannot find service <name>" error and then prints a `::warning::` annotation to remove
it after the first deploy. Limits are `max_instances` 1-10 and `concurrency` 1-1000 (integers). With `database_mode: none` the deploy always
adds `--clear-cloudsql-instances` and adds `--clear-secrets` only when no secret is mounted
(gcloud treats clear and set/add as mutually exclusive); `required` adds neither; the gateway route map is consumed
by the API Gateway configuration for `pf-svc-gateway-proxy`. Service-specific business
logic belongs in the consuming service repository.

## Architecture

- Make targets provide defaults that consuming repositories can override explicitly.
- Shell helpers expose small, composable functions and must not assume a particular
  service's application module, database schema, or deployment URL.
- Keep dependency direction one-way: consuming services may use `pf-svc-common`, but
  `pf-svc-common` must not import application code or private configuration from them.
- Prefer the smallest reusable abstraction that solves a demonstrated cross-service
  need. Do not add shared machinery for a single caller.

## Invariants

- Shared scripts validate inputs and fail clearly; never hide errors with silent
  fallbacks or broad exception suppression.
- Never commit API keys, passwords, tokens, connection strings, personal data,
  payroll data, or production payloads. Files under `secrets/` are templates or
  local-only material; inspect their contents before adding or changing them.
- Shared scripts must not print secret values or copy secrets into generated files.
  Runtime credentials belong to the consuming service's secret-management workflow.
- Cloud cost is the priority: `deploy-reusable.yml` must default every infrastructure
  setting to the cheapest viable option (`--min-instances=0`, free Trivy scanning
  over paid scanning, on-demand jobs over always-on services). Any change affects every
  consumer at once; state its cost and compatibility impact.
- Follow the root
  [gateway entry-point rule](https://github.com/mrturo-pf/pf-base/blob/main/AGENTS.md#shared-rules):
  shared deployment and configuration changes must not publish direct Cloud Run URLs
  as consumer endpoints.
- Do not change database schemas, service APIs, or deployment ownership here as a local
  workaround; coordinate with the owning repository.

## Contracts

Changes to shared infrastructure are cross-repository changes:

1. Identify every current consumer before changing a shared target, helper, workflow,
   or the gateway route map.
2. Preserve existing target names, function names, environment variables, workflow
   inputs, and exit codes unless a migration path is documented.
3. Run the relevant checks in each affected consumer before delivery.
4. Update `README.md` or the focused documentation when integration behavior changes.

The reusable workflows retain explicit `pf-svc-income` branches only for the
rollback window. Remove them after that window is closed and its evidence is recorded.
Current income deployments use Google identity tokens and trusted user context rather
than a client API-key secret.

## Development

This repository has no application installation or runtime. Its Makefile only
configures the repository's Git hooks (`make install`). Run commands from this
repository unless a script's documentation says otherwise.

Style:

- Use clear POSIX shell where portability permits; use Bash-specific features only
  when the script explicitly declares Bash.
- Quote shell paths and variables. Use `set -euo pipefail` in executable Bash
  scripts unless the script has a documented reason not to.
- Avoid duplicating constants, commands, or integration rules across templates and
  scripts.

## Validation

Use TDD for behavioral changes to shared infrastructure: define executable tests or
validation checks before implementation, and use contract tests for behavior consumed
by multiple repositories. Documentation-only, formatting-only, and mechanical changes
do not require new tests, but applicable validation must run.

```bash
python3 scripts/sync_deps.py
bash -n scripts/*.sh
python3 -m py_compile scripts/*.py
python3 -m unittest discover -s scripts/tests
python3 -m unittest discover -s tests/contract
python3 -I scripts/gateway_route_drift.py rules gateway/openapi/pf-svc-gateway-proxy.json
python3 scripts/check_docs.py --root .
```

CI requires 100% line and branch coverage of `scripts/*.py` (`.coveragerc`); the shell scripts (`.sh`) are not Python-measurable and are excluded by design. Reproduce the gate locally with
`python3 -m coverage run -m unittest discover -s scripts/tests && python3 -m coverage report`.

`tests/contract/` holds the black-box contract tests of `scripts/gateway_route_drift.py`
(the gateway route-map comparator); `CI / Gateway route map` runs them and the `rules`
command on every pull request. Implementation agents may run these tests but not edit them.
The owner-run live `compare` is documented in [`gateway/README.md`](gateway/README.md).

`scripts/check_docs.py` is the ecosystem documentation check (broken relative links,
missing anchors, maintainer-local paths). Every PF repository runs it through
`.github/workflows/docs-check-reusable.yml`, in strict mode (any finding fails the
job); keep its interface (`--root`, `--strict`,
the `check-docs: ignore` line marker) and the workflow inputs backward compatible.

When a shared change affects a consumer, also run that consumer's documented
`make check` (or the narrowest applicable target).

## Workflow

Follow the root
[contribution workflow](https://github.com/mrturo-pf/pf-base/blob/main/AGENTS.md#repository-contribution-workflow),
[shared rules](https://github.com/mrturo-pf/pf-base/blob/main/AGENTS.md#shared-rules)
(including language and versioning), and
[GitHub and network operations](https://github.com/mrturo-pf/pf-base/blob/main/AGENTS.md#github-and-network-operations).
Required checks: `Documentation language` and `Documentation links`. Never bypass TLS verification or expose
credentials in commands or logs.

## References

- [`README.md`](README.md): overview and quick start.
- [`docs/usage.md`](docs/usage.md) and [`docs/maintenance.md`](docs/maintenance.md).
- [`make/README.md`](make/README.md): shared Make targets and templates.
- [`gateway/README.md`](gateway/README.md): API Gateway route map.
- [`scripts/`](scripts/): helper implementations.
