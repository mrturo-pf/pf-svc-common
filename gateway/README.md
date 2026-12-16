# PF API Gateway facade

This directory contains the reviewed OpenAPI route map for the GCP API Gateway facade in
front of `pf-svc-gateway-proxy`.

## Route map

[`openapi/pf-svc-gateway-proxy.json`](openapi/pf-svc-gateway-proxy.json) is the only list
of routes; no list is repeated here. It is a Swagger 2.0 document in which every operation
carries its own `x-google-backend` (address, audience, path translation, deadline).

Merging a route-map change does **not** apply it: the live gateway keeps serving the
previous configuration until the owner applies the new one (see [Apply](#apply)). Until
then the live check reports the merged change as a difference.

The facade routes `/reference/*`, `/income/*`, and user business `/user/*` paths through
`pf-svc-gateway-proxy` to the corresponding Cloud Run service. The user service's internal
introspection endpoint is deliberately absent from the route map (the `rules` check fails
any `/user/internal` path) and is callable only by the proxy runtime identity. Direct Cloud
Run URLs remain rollback paths.

The liveness operation (`GET /health`) is keyless. Backend health (`/reference/health`,
`/income/health`) is deliberately not exposed through the gateway; private backends use native
Cloud Run startup and liveness probes on `/health`, configured in `deploy-reusable.yml`. The
`/user/*` business operations are protected by the `identity_platform` security definition
(Identity Platform JWT validated by API Gateway); income and reference operations are
forwarded to `pf-svc-gateway-proxy`, which revalidates the user token and rejects
unauthenticated requests (`USER_CONTEXT_REQUIRED=true`). The gateway API key was retired and
is not part of the route map.

The backend service account used by API Gateway must have only the required
`roles/run.invoker` permissions. The proxy runtime service account receives `roles/run.invoker`
on `pf-svc-user` for both business forwarding and private introspection; API Gateway never
receives access to the user service directly. Do not add API keys, credentials, tokens, or
real project, gateway, address, audience, or service-account values to this repository.

## Checks

- `CI / Gateway route map` (every pull request, no cloud access) runs
  `python3 -m unittest discover -s tests/contract` and
  `python3 -I scripts/gateway_route_drift.py rules gateway/openapi/pf-svc-gateway-proxy.json`.
  It fails on any failing test, on zero discovered tests, and on any rule violation. It is not a required status check at first; the owner decides
  after about two weeks of real pull requests.
- `compare` (owner, below) compares the route map with a live configuration. It prints
  only methods, paths, field names, and reason codes, never a value. Exit `0` means no
  difference, `1` a difference, `2` that it could not compare; never treat `2` as a pass.
  Caps: 5 MiB input file, 512-character paths, and 128-character names (a path may not
  have an empty, `.`, or `..` segment).
- The token-introspection endpoint of the user service is internal and must never appear in
  the route map; the `rules` check covers `/user/internal/*`, a brace in the first path segment, and any
  brace in the second segment under `/user` (templates in later segments are allowed).

## Who applies

The owner, from Cloud Shell, with their own credentials. Placeholders used below:
`<project>`, `<api>`, `<gateway>`, `<region>`. No real value is committed. The `gcloud`
flags and field names below are **unverified** until the first real run; the owner records
the verified flags in the item's evidence.

```bash
PROJECT='<project>'; API='<api>'; GATEWAY='<gateway>'; REGION='<region>'
```

Replace each placeholder. Never run with `set -x`. Every command below runs from the root of
the `pf-svc-common` checkout.

## Naming

`<api>-<YYYYMMDD>-<short commit>`: the UTC date of the apply plus
`git rev-parse --short=7` of the merged `main` commit that holds the route map. A second
apply of the same commit on the same day reuses the existing configuration only if its
verify-before-switching check (step 4) gives exit 0, including the service account;
otherwise create `<api>-<YYYYMMDD>-<short commit>-r<n>`. Nothing is deleted. The earlier
names are kept, because configurations cannot be renamed (inferred).

## Apply

Live check, used in steps 2, 4, and 6 and for the weekly and rollback checks. Set `CFG` to
the configuration name and `SA` to the expected service account first; the document never
passes through the terminal and the temporary file is removed on exit, including Ctrl-C.
Run the script as `python3 -I`, so a stray `json.py` or `decimal.py` cannot shadow the
standard library. For the weekly check, `CFG` is the resolved active configuration (see
below), and its full resource name is checked against the API; treat any
`skipped config gatewayServiceAccount` line as a failure (the script keeps printing it for a
plain Swagger file). For rollback, `SA` comes from the mode-600 file
`$HOME/.pf-gateway-expected-sa` (see step 1).

```bash
(
  set -euo pipefail; umask 077
  W="$(mktemp -d)"; trap 'rm -rf -- "$W"' EXIT
  gcloud api-gateway api-configs describe "$CFG" --api="$API" --project="$PROJECT" --view=FULL --format=json >"$W/live.json"
  rc=0; PF_GATEWAY_EXPECTED_SERVICE_ACCOUNT="$SA" python3 -I scripts/gateway_route_drift.py compare gateway/openapi/pf-svc-gateway-proxy.json "$W/live.json" || rc=$?
  echo "exit=$rc"
)
```

The active configuration is always resolved from the gateway as a full resource name whose
API segment must equal `$API`; it is never "the newest configuration":

```bash
resolve_active() {
  local ACTIVE
  unset CURRENT
  ACTIVE="$(gcloud api-gateway gateways describe "$GATEWAY" --location="$REGION" --project="$PROJECT" --format='value(apiConfig)')" || return 1
  case "$ACTIVE" in
    */apis/"$API"/configs/*) CURRENT="${ACTIVE##*/}" ;;
    *) echo "STOP: active configuration is not of $API" >&2; return 1 ;;
  esac
}
```

Call it as `resolve_active || echo STOP`, then check that `CURRENT` is set and non-empty
(`[[ -n "${CURRENT:-}" ]] && echo OK`); it sets `CURRENT` as a global and never exits the
shell. Stop when it does not print `OK`.

Steps:

0. Merge the route-map pull request. Then check that the working tree is the merged
   `main`, so the comparator that runs is the one on `main`, and compute the short commit:

   ```bash
   git fetch origin main
   git diff --quiet origin/main -- && [ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ] && [ -z "$(git status --porcelain scripts)" ] && echo OK
   C="$(git rev-parse --short=7 origin/main)"
   ```

   Stop unless it prints `OK`. The `scripts` check also fails on untracked files there.
1. Record the previous configuration and its service account. Resolve the active
   configuration as above (the resolver stops when it is not of `$API`) and set
   `PREV="$CURRENT"`. Read the service account into a variable without printing it:

   ```bash
   PREV="$CURRENT"
   SA="$(gcloud api-gateway api-configs describe "$PREV" --api="$API" --project="$PROJECT" --view=FULL --format='value(gatewayServiceAccount)')"
   [[ -n "$PREV" && -n "$SA" ]] && echo OK
   ```

   Stop unless it prints `OK`: an empty `--backend-auth-service-account` repeats the IMP-021
   failure. This first expected service account is a trust-on-first-use baseline: check it
   once against IAM before relying on it. Write `SA` to the owner-held file used by the
   weekly and rollback checks, mode 600 and in the home directory, created safely:

   ```bash
   rm -f "$HOME/.pf-gateway-expected-sa"
   ( umask 077; set -C; printf '%s\n' "$SA" >"$HOME/.pf-gateway-expected-sa" )
   chmod 600 "$HOME/.pf-gateway-expected-sa"
   ```

   Persist `PREV` the same way, in a second mode-600 file that rollback reads:

   ```bash
   : "${HOME:?}" "${PREV:?}"
   rm -f "$HOME/.pf-gateway-prev"
   ( umask 077; set -C; printf '%s\n' "$PREV" >"$HOME/.pf-gateway-prev" )
   chmod 600 "$HOME/.pf-gateway-prev"
   ```

   For those later runs, and for any new shell, set `SA="$(cat "$HOME/.pf-gateway-expected-sa")"`
   from that mode-600 file; if the file is missing, stop. The expected value must not come
   from the configuration being checked, or the check is vacuous.
2. Pre-check: run the live check with `CFG="$PREV"`. The lines must be exactly the
   intended change, written in the pull request. Any other line: stop (see
   [Never copy live into the repository](#never-copy-live-into-the-repository)). Here the
   service-account line is true by construction (its expected value was read from the
   configuration being checked); the independent checks are steps 4 and 6 and the weekly and
   rollback runs.
3. Create. The service account is always passed explicitly:

   ```bash
   (
     set -euo pipefail
     NEW="$API-$(date -u +%Y%m%d)-$C"
     : "${SA:?}" "${API:?}" "${C:?}" "${NEW:?}"
     gcloud api-gateway api-configs create "$NEW" --api="$API" --openapi-spec=gateway/openapi/pf-svc-gateway-proxy.json --backend-auth-service-account="$SA" --project="$PROJECT"
   )
   NEW="$API-$(date -u +%Y%m%d)-$C"
   ```

   The block runs in a subshell, so a failed guard stops it before the create; the last line
   sets `NEW` in your shell for the next steps (use the same `NEW` if the date rolled over).

   If the name exists, follow [Naming](#naming).
4. Verify before switching: run the live check with `CFG="$NEW"`. It must give exit 0, and
   the state must be `ACTIVE`:

   ```bash
   gcloud api-gateway api-configs describe "$NEW" --api="$API" --project="$PROJECT" --format='value(state)'
   ```

   Any difference: stop. Do not switch; the gateway is unchanged.
5. Apply:

   ```bash
   gcloud api-gateway gateways update "$GATEWAY" --api="$API" --api-config="$NEW" --location="$REGION" --project="$PROJECT"
   ```

6. Post-check: resolve the active configuration again (`CURRENT` must be non-empty). It must equal `$NEW` (also non-empty), and the live
   check with `CFG="$NEW"` must give exit 0. Any difference: roll back.
7. Call the changed route once through the gateway and record the expected status.
8. Record in the public evidence only the commit, the date, and the exit code of each check.
   Configuration names carry the real API name and stay out of public evidence; no values.

## Rollback

Read `PREV` from `$HOME/.pf-gateway-prev` and `SA` from `$HOME/.pf-gateway-expected-sa`
(stop if either file is missing or empty), then run `gateways update` (step 5) back to
`$PREV` in one block:

```bash
(
  set -euo pipefail
  PREV="$(cat "${HOME:?}/.pf-gateway-prev")"
  : "${PREV:?}" "${GATEWAY:?}" "${API:?}"
  gcloud api-gateway gateways update "$GATEWAY" --api="$API" --api-config="$PREV" --location="$REGION" --project="$PROJECT"
)
PREV="$(cat "$HOME/.pf-gateway-prev")"; SA="$(cat "$HOME/.pf-gateway-expected-sa")"
```

Then run the live check with `CFG="$PREV"`. The difference must equal the intended change, reversed. Open a revert pull
request of the route map; after it merges, the check must give exit 0. Until then the drift
is known and recorded.

## Retention

Never delete the previous configuration before the next apply has passed its post-check.
Nothing is deleted automatically. After that the owner may delete configurations older than
the previous one. Keeping them costs nothing (unverified: no storage charge was found, and a
per-API configuration quota may exist).

## Adding one route

A worked example with a hypothetical route `POST /<service>/<route>`:

1. Copy an existing operation's `x-google-backend` block and set `"deadline": 150.0`.
2. Set `security` explicitly: `[]` for a keyless route, or
   `[{"identity_platform": []}]` for a protected one.
3. Open the pull request. `CI / Gateway route map` passes (`rules` accepts `0 < deadline <= 300`).
4. After merge, apply with steps 0 to 8. At step 2 the expected line is exactly
   `only-in-repo POST /<service>/<route>`; at steps 4 and 6 the check gives exit 0.

## Per-route deadline

Every operation sets its own `x-google-backend.deadline`. Without it API Gateway applies its
short default (about 15 seconds), and with scale-to-zero the first request after an idle
period starts the proxy and the backend in sequence (up to roughly 30 seconds), so it returned
`504` even though both services answered `200`. Keep the deadline in every operation when
regenerating the route map. It is not authorization to lock down direct Cloud Run
invocation without the corresponding IAM and rollback evidence.

Order the timeouts: caller timeout < gateway deadline <= proxy and Cloud Run timeout (for
example 120 < 150 <= 300). Values above 300 fail `rules`. 300 is the proxy and Cloud Run
timeout, not a verified gateway maximum: if the gateway's maximum is lower, the create step
fails and the gateway stays unchanged (inferred). A 300-second route has no headroom,
because the proxy's token introspection can take up to 30 seconds first. The constant in
`scripts/gateway_route_drift.py` duplicates the proxy timeout and must change with it.

## Never copy live into the repository

A difference is resolved by deciding which side is correct, never by copying the live
configuration into the route map: an earlier hand sync carried a lost deadline into the
repository. If the live side is wrong, fix it by applying the repository map; if the
repository is wrong, fix it in a pull request.

## Cost and rollout

The gateway is intended for `us-central1`, matching the Cloud Run services. Confirm current
API Gateway pricing, shared billing-account free-tier usage, and egress before expanding the
facade. The checks above add no infrastructure cost.
