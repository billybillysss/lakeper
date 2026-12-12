# lakeper

Manage Microsoft Fabric Lakehouse permissions from Python.

## Why I built this

I built `lakeper` to control Lakehouse data sharing in CI/CD without giving
recipients a workspace role. Manual sharing in the Fabric portal didn't fit
the deployment process.

The missing piece was an API workflow for direct permissions. This library lets
me define recipients, inspect permissions, and grant or revoke access from Python
on a Lakehouse and its associated SQL analytics endpoint.

It uses the portal's undocumented metadata APIs and requires permission to manage
sharing; Read access alone isn't enough. It manages direct assignments, not
workspace roles or effective access, and does not bypass Fabric authorization.

> **Experimental and unsupported:** these APIs may change. Validate in an approved
> non-production workspace first. `grant()` and `revoke()` write immediately;
> there is no preview mode.

## Contents

- [Install](#install)
- [Quick start](#quick-start)
- [Revoke access](#revoke-access)
- [Recipients and directory lookup](#recipients-and-directory-lookup)
- [List permissions](#list-permissions)
- [Grant options](#grant-options)
- [Authentication and CI/CD](#authentication-and-cicd)
- [Configuration reference](#configuration-reference)
- [Results reference](#results-reference)
- [Audit and recovery](#audit-and-recovery)
- [Errors](#errors)
- [Examples and notebook](#examples-and-notebook)
- [Development](#development)

## Install

Requires **Python 3.11+**. Add `lakeper` to your project with [uv](https://docs.astral.sh/uv/):

```bash
uv add lakeper
```

Or install with pip:

```bash
python -m pip install lakeper
```

The package contains the library, not the repository examples. There is no installed CLI.

## Quick start

You need the workspace UUID, Lakehouse item UUID, and a recipient's Entra object
ID or exact user sign-in name (UPN). Use the Lakehouse ID, not its SQL endpoint ID.

For local use, sign in with `az login --tenant YOUR_TENANT_ID`.
`Lakeper` uses the standard `DefaultAzureCredential` chain automatically.
See [authentication](#authentication-and-cicd) for caller permissions.

### 1. Choose a recipient

Choose **one** setup.

**Service principal by object ID** — no Microsoft Graph lookup:

```python
from lakeper import Lakeper

client = Lakeper("YOUR_WORKSPACE_UUID", enable_graph=False)
principal = client.principals.service_principal(
    object_id="YOUR_ENTRA_SERVICE_PRINCIPAL_OBJECT_UUID",
)
lakehouse = client.lakehouse("YOUR_LAKEHOUSE_UUID")
```

Use the tenant-local service principal **object ID**, not its application/client ID.

**User by email-style sign-in name (UPN)** — requires Graph authorization and
experimental user-write support:

```python
from lakeper import ExperimentalOptions, Lakeper

client = Lakeper(
    "YOUR_WORKSPACE_UUID",
    experimental=ExperimentalOptions(allow_users=True),
)
principal = client.principals.user(upn="person@example.com")
lakehouse = client.lakehouse("YOUR_LAKEHOUSE_UUID")
```

Use the exact Entra UPN, which may differ from the user's contact email.
To avoid Graph lookup, replace the recipient line with:

```python
principal = client.principals.user(object_id="YOUR_ENTRA_USER_OBJECT_UUID")
```

### 2. Grant access

**This writes immediately.** It adds Lakehouse `Read` and `Execute`, preserves
existing SQL access, and creates SQL `Read` if absent.

```python
result = lakehouse.grant(principal, permissions=["Read", "Execute"])
print(result.summary)
```

Each mutation reads current assignments, plans changes, and verifies the result.
Check both artifacts and errors, not just whether the call returned:

```python
from lakeper import Status

successful = {Status.VERIFIED, Status.UNCHANGED}
if result.error or result.journal_errors or any(
    artifact.state not in successful
    for item in result.results.values()
    for artifact in (item.lakehouse, item.sql)
):
    print(result.to_dict())
    raise RuntimeError("Permission change needs review; inspect before retrying.")
```

### 3. List the recipient's permissions

```python
snapshot = lakehouse.inspect(principal)
for name, artifact in (
    ("Lakehouse", snapshot.lakehouse),
    ("SQL endpoint", snapshot.sql),
):
    for assignment in artifact.for_principal(principal.object_id):
        print(name, assignment.permissions, "inherited:", assignment.inherited)
```

`inspect()` only reads assignments. A verified assignment does not prove the
recipient can query data; other authorization layers can apply.

Reuse `client` across operations, like a `requests.Session`. The remaining
snippets reuse these variables unless they show their own setup. Grant and revoke
examples are independent operations, not one script to run from top to bottom.

## Revoke access

Run separately, only when you intend to remove direct access:

```python
result = lakehouse.revoke(principal)
print(result.summary)
print(result.to_dict())
```

Revoke removes the recipient's direct assignments from **both** artifacts,
including assignments that predate this library. It is not an undo of the last
grant. It does not remove workspace roles, group memberships, or inherited access.

Use the quick-start result check with `{Status.VERIFIED, Status.ABSENT}` as the
successful states. Inspect again if the result needs review.

## Recipients and directory lookup

A principal is a service principal, user, or group:

| Recipient | Inspect | Grant / revoke |
| --- | --- | --- |
| Service principal | Supported | Supported |
| User | Supported | Requires `ExperimentalOptions(allow_users=True)` |
| Group | Supported | Not supported |

### Define by object ID

Known object IDs need no Graph access:

```python
app = client.principals.service_principal(object_id=service_principal_object_id)
user = client.principals.user(object_id=user_object_id)
group = client.principals.group(object_id=group_object_id)
```

Or create references independently:

```python
from lakeper import Principal

app = Principal.service_principal(service_principal_object_id)
user = Principal.user(user_object_id)
group = Principal.group(group_object_id)
```

Both forms validate IDs locally without checking directory existence.

### Resolve through Microsoft Graph

Use a client with Graph enabled (the default):

```python
client = Lakeper("YOUR_WORKSPACE_UUID")
app = client.principals.service_principal(client_id=application_client_id)
user = client.principals.user(upn="person@example.com")
principal = client.principals.get(entra_object_id)
print(principal.object_id, principal.kind, principal.display_name)
```

- `service_principal()` accepts exactly one of `object_id` or `client_id`.
- `user()` accepts exactly one of `object_id` or `upn`.
  `user_principal_name` is an alias for `upn`; do not supply both.
- `group(object_id=...)` constructs a group reference; `get(object_id)` looks up
  a directory object's kind and details.
- UPN means exact sign-in name, not arbitrary email or display name. Display-name
  searching is not supported.
- Graph-resolved references include available display name, client ID, and UPN
  details. Resolution does not authorize permission changes.

Graph results are cached by object ID for subsequent `get()` calls.
Known-ID constructors do not populate that cache.
`client.principals.clear_cache()` clears directory results only.

### One or many recipients

All three operations accept a `Principal`, a UUID string, or a non-empty iterable
mixing both:

```python
recipients = [app, another_service_principal_object_id]
snapshot = lakehouse.inspect(recipients)
```

Strings always mean service-principal **object IDs**. Use explicit `Principal`
references for users and groups. Duplicate IDs are deduplicated; conflicting kinds
for the same ID are rejected.

Keep these identifiers distinct:

| Identifier | Meaning |
| --- | --- |
| Entra object ID | Tenant-local service principal, user, or group |
| Application/client ID | Application identifier; resolve it to a service principal |
| Fabric `userId` | Private numeric recipient ID used for updates/revocation |
| SQL internal ID | Numeric artifact ID, separate from its UUID |

## List permissions

Inspect one recipient or a list:

```python
snapshot = lakehouse.inspect(recipients)
print(snapshot.to_dict())

for assignment in snapshot.lakehouse.assignments:
    print(assignment.principal_id, assignment.permissions, assignment.known)

sql_assignments = snapshot.sql.for_principal(app.object_id)
```

Inspection reads each artifact once for the requested set and returns only those
recipients' assignments. It is not a directory search or effective-access audit.

`PermissionSnapshot` contains `lakehouse` and `sql` `ArtifactSnapshot` objects.
Each exposes `object_id`, optional numeric `internal_id`, `assignments`, and
`for_principal(object_id)`.

Each `Assignment` exposes `principal_id`, `permissions`, `user_id`, `inherited`,
`known`, `principal_kind`, `unknown_permissions`, `raw_permissions`, and
`raw_artifact_permissions`. Raw masks and numeric IDs may be unavailable.
Missing recognized permissions do not prove the recipient has no effective access.

## Grant options

These are independent write examples:

```python
# Default: add Read.
result = lakehouse.grant(principal)

# Add rights without removing recognized existing Lakehouse rights.
result = lakehouse.grant(recipients, permissions=["Read", "Execute"])

# Enforce the complete direct Lakehouse set.
result = lakehouse.grant(recipients, permissions=["Read"], mode="replace")
```

Both modes create missing assignments. Already-satisfied assignments are
`unchanged`; revoke reports missing direct assignments as `absent`.
There is no separate `update()` method.

### Permission sets

Names are case-sensitive. Supply a string or non-empty iterable; `Read` is always
required. Use `revoke()` rather than an empty permission list.

| Artifact | Supported sets |
| --- | --- |
| Lakehouse | `Read`, optional `Execute`, optional paired `ReadAll` + `SubscribeOneLakeEvents` |
| SQL endpoint | `["Read"]` or `["Read", "ReadAll", "ReadData"]` |

`Write` and `Reshare` are not exposed. Unpaired Lakehouse `ReadAll` or
`SubscribeOneLakeEvents` requires
`ExperimentalOptions(allow_individual_permission_mappings=True)`.

### SQL permissions

By default, `sql_permissions=None` preserves existing SQL access, including unknown
or inherited assignments, or creates `Read` if absent. This also applies to
Lakehouse replace mode.

Explicit SQL permissions follow the selected add/replace mode:

```python
result = lakehouse.grant(
    recipients,
    permissions=["Read", "Execute", "ReadAll", "SubscribeOneLakeEvents"],
    sql_permissions=["Read", "ReadAll", "ReadData"],
)
```

Changing an existing SQL permission set, including additive upgrades, requires
`allow_sql_replace=True`. Explicit SQL replace requires the flag before inspection:

```python
from lakeper import ExperimentalOptions, Lakeper

client = Lakeper(
    workspace_id,
    experimental=ExperimentalOptions(allow_sql_replace=True),
)
result = client.lakehouse(lakehouse_id).grant(
    recipients,
    permissions=["Read"],
    mode="replace",
    sql_permissions=["Read"],
)
```

These are Fabric item permissions, not database-level SQL `GRANT` statements.
Opt-ins do not grant service-side authorization.

### Safety checks

Changes fail closed for inherited, duplicate, unknown, or mismatched-kind
assignments. If either artifact is blocked, no changes are sent for that principal;
other safe principals may proceed. Preserved SQL assignments are checked unchanged
on readback.

Updates and revocation require an unambiguous Fabric numeric `userId`, resolved
automatically. Missing or ambiguous IDs, including some SQL-only assignments, need
manual review.

## Authentication and CI/CD

The caller manages sharing; the recipient receives access. They need not be the
same identity.

You need a Lakehouse with a provisioned SQL analytics endpoint and a credential
authorized for the relevant APIs:

| Purpose | Token scope | Caller authorization |
| --- | --- | --- |
| Lakehouse and SQL endpoint discovery | `https://api.fabric.microsoft.com/.default` | Delegated `Lakehouse.Read.All` or `Item.Read.All`, plus Lakehouse Read |
| Metadata discovery, assignment reads and writes | `https://analysis.windows.net/powerbi/api/.default` | Appropriate item/workspace rights; managing sharing requires more than Read |
| Optional directory lookups | `https://graph.microsoft.com/.default` | Appropriate Graph authorization |

Scopes select token audiences; they do not grant access.
The public [Get Lakehouse API](https://learn.microsoft.com/en-us/rest/api/fabric/lakehouse/items/get-lakehouse)
documents the delegated discovery scopes. The undocumented metadata APIs have no
verified minimum delegated-scope contract.

Permission inspection uses the metadata API, not the tenant Admin API.
`Tenant.Read.All` and the Fabric tenant-admin role are not required by this
workflow. Validate the intended caller's access against the portal's Manage
permissions experience.

### Default or explicit credential

`Lakeper(workspace_id)` creates a standard `DefaultAzureCredential()`, including
environment, workload-identity, managed-identity, and developer credentials.
For local delegated use:

```bash
az login --tenant YOUR_TENANT_ID
```

To supply a credential explicitly:

```python
import os

from azure.identity import DefaultAzureCredential
from lakeper import Lakeper

credential = DefaultAzureCredential()
client = Lakeper(
    os.environ["FABRIC_WORKSPACE_ID"],
    credential=credential,
    enable_graph=False,
    journal="deployment-permissions.jsonl",
)
principal = client.principals.service_principal(
    object_id=os.environ["FABRIC_PRINCIPAL_OBJECT_ID"],
)
lakehouse = client.lakehouse(os.environ["FABRIC_LAKEHOUSE_ID"])
print(lakehouse.inspect(principal).to_dict())  # Read-only access check.
```

Authentication does not guarantee app-only or managed-identity authorization in
the undocumented APIs. Validate with your tenant before adding writes.
Graph is queried only for directory lookups; known object IDs avoid that dependency.

### Pipeline checklist

1. Supply workspace, Lakehouse, and recipient IDs through deployment configuration.
2. Choose add mode to preserve existing Lakehouse rights, or replace mode to enforce
   the direct set. SQL access stays unchanged unless explicitly requested.
3. Check `result.error`, `result.journal_errors`, and both artifact states.
   `result.applied` is not a success flag.
4. Keep a protected, writable audit path per run, especially for concurrent jobs.
5. Inspect and reconcile uncertain writes. Do not blindly retry or automatically
   revoke after a failed grant.

`Lakeper` does not load `.env` files or `FABRIC_*` variables automatically; your
code or launcher reads them. Keep secrets and tokens out of source control.

## Configuration reference

All arguments after `workspace_id` are keyword-only:

| `Lakeper` argument | Default | Purpose |
| --- | --- | --- |
| `credential` | `DefaultAzureCredential()` | Azure token credential |
| `enable_graph` | `True` | Allow directory lookup |
| `base_url` | `None` | Explicit metadata HTTPS origin |
| `endpoints` | `Endpoints()` | Validated service origins |
| `batch` | `BatchOptions()` | Batching and pacing |
| `experimental` | `ExperimentalOptions()` | Explicit experimental opt-ins |
| `retry` | `RetryOptions()` | GET retries and verification reads |
| `timeout` | `30.0` | Positive finite HTTP timeout, seconds |
| `journal` | `"lakeper-audit.jsonl"` | Audit path; `None` disables |
| `session` | New `requests.Session` | Caller-supplied HTTP session |

### Batching, retries, and opt-ins

```python
from lakeper import BatchOptions, ExperimentalOptions, Lakeper, RetryOptions

client = Lakeper(
    workspace_id,
    batch=BatchOptions(grant_size=2, put_size=1, interval=1.0),
    retry=RetryOptions(
        read_retries=2,
        backoff=1.0,
        max_wait=60.0,
        verification_attempts=3,
        verification_interval=1.0,
    ),
    experimental=ExperimentalOptions(allow_users=True),
)
```

| `BatchOptions` | Default | Meaning |
| --- | --- | --- |
| `grant_size` | `2` | Recipients per POST create |
| `put_size` | `1` | Recipients per PUT update/revoke |
| `interval` | `1.0` | Seconds between requests; range `0.1`–`120` |

Batch sizes are integers from 1 to 100 (a local cap, not a verified service limit).
Sizes above 2 for grants or 1 for PUTs require `allow_unverified_batches=True`.
A recipient may contribute entries for both artifacts.

| `RetryOptions` | Default | Meaning |
| --- | --- | --- |
| `read_retries` | `2` | Additional GET attempts for network failures, HTTP 429 or 5xx |
| `backoff` | `1.0` | Initial exponential delay, seconds |
| `max_wait` | `60.0` | Maximum wait; longer server waits raise an error |
| `verification_attempts` | `3` | Maximum post-write snapshot reads |
| `verification_interval` | `1.0` | Seconds between verification attempts |

GET retries respect `Retry-After`. Writes are never retried; verification only reads.

All `ExperimentalOptions` flags default to `False`:

| Flag | Enables |
| --- | --- |
| `allow_users` | User grant/revoke |
| `allow_unverified_batches` | Grant batches above 2 or PUT batches above 1 |
| `allow_individual_permission_mappings` | Unpaired Lakehouse `ReadAll` or `SubscribeOneLakeEvents` |
| `allow_sql_replace` | Existing SQL permission changes and explicit SQL replace |

### Endpoint discovery and overrides

Normal operations discover routing lazily. To resolve it explicitly:

```python
endpoint = client.resolve_endpoint()
print(endpoint.base_url, endpoint.source)
```

Discovery first reads the workspace's `home-cluster-uri` header. If absent, or the
route returns 404/405, it reads `backendUrl` from
`https://api.powerbi.com/metadata/cluster`. Both use the Power BI token scope.
Discovery is tenant-dependent; hosts are not guessed from capacity regions.

To override routing, use the origin from your authorized Fabric browser session:

```python
from lakeper import Endpoints, Lakeper

client = Lakeper(
    workspace_id,
    base_url="https://<backend-host>.analysis.windows.net",
)
# Alternative: Lakeper(workspace_id, endpoints=Endpoints(metadata="https://..."))
print(client.resolve_endpoint().to_dict())
```

`ResolvedEndpoint.source` is `explicit`, `home_cluster_header`, or
`cluster_discovery`. Explicit routing skips discovery requests; conflicting
`base_url` and `Endpoints.metadata` values are rejected.

| `Endpoints` field | Default origin |
| --- | --- |
| `fabric` | `https://api.fabric.microsoft.com` |
| `powerbi` | `https://api.powerbi.com` |
| `graph` | `https://graph.microsoft.com` |
| `metadata` | `None` (automatic) |

Origins must be HTTPS on their allowlisted public-cloud hostnames
(`analysis.windows.net` for metadata), without paths, query strings, fragments,
credentials, or nonstandard ports. Arbitrary hosts and sovereign clouds are not
supported.

`client.clear_cache()` clears automatic endpoint, artifact, and principal caches;
explicit endpoint overrides remain. Discovery failure raises
`EndpointDiscoveryError`. Uncertain writes are never rerouted or replayed.

### Artifact IDs

`client.lakehouse(lakehouse_id)` creates a handle without network requests.
Operations discover the SQL endpoint through the public Lakehouse API, then its
numeric ID through metadata downstream relations.

If independently verified, supply numeric overrides:

```python
lakehouse = client.lakehouse(
    lakehouse_id,
    sql_internal_id=1234567,
    lakehouse_internal_id=1,
)
```

`sql_internal_id` must be positive and bypasses numeric SQL ID discovery, not
inspection. SQL ID conflicts are rejected; clear caches before rediscovery when
appropriate. The default Lakehouse grant ID is `1`, matching the captured protocol,
not an assumed service-internal item number.

### Sessions and cleanup

For real `requests.Session` objects, including supplied sessions, the client sets
`trust_env=False` and mounts an HTTPS adapter with retries disabled. Requests do not
follow redirects. Environment proxy and netrc settings are therefore disabled.

Reuse the client rather than closing it after each operation. When finished:

```python
client.close()
credential.close()  # Only if you created and supplied this credential.
```

`client.close()` is idempotent and closes only credentials and sessions it created.
Supplied resources remain your responsibility; do not close them while shared.
Closed clients reject operations. Context-manager cleanup is also supported.

## Results reference

`inspect()` returns `PermissionSnapshot`; writes return `OperationResult`.
Public models such as `Principal`, `ResolvedEndpoint`, `PermissionSnapshot`,
`PrincipalResult`, and `OperationResult` support `to_dict()` for JSON serialization.

```python
import json

print(result.summary)
print(result.planned_requests, result.sent_requests)
print(json.dumps(result.to_dict(), indent=2))
for principal_id, item in result.results.items():
    print(principal_id, item.state, item.lakehouse.state, item.sql.state)
```

| Model | Fields |
| --- | --- |
| `OperationResult` | `operation`, `mode`, `applied`, `planned_requests`, `sent_requests`, `results`, `before`, optional `after`, optional sanitized `error`, `journal_errors` |
| `PrincipalResult` | `lakehouse`, `sql`, aggregate `state` |
| `ArtifactResult` | `state`, `before`, `desired`, optional `after`, optional `reason` |

`results` is keyed by principal object ID. `summary` counts aggregate principal
states, prioritizing problems. Check both artifact states for partial outcomes.
`applied=True` means execution mode, even for blocked or no-op results; it does not
prove success or that a request was sent.

| Status | Meaning |
| --- | --- |
| `unchanged` | Already satisfied, or SQL access preserved |
| `verified` | Desired direct assignment observed on readback |
| `absent` | Revoke found no direct assignment |
| `blocked_existing` | Other artifact for this principal needs review |
| `blocked_inherited` | Inherited access prevents the direct change |
| `blocked_unknown` | Unknown/ambiguous assignment, missing ID, or SQL opt-in required; read `reason` |
| `pending_verification` | Accepted write or preserved state not fully confirmed |
| `unknown_reconcile` | Write outcome uncertain; inspect before another write |
| `unsent` | Not dispatched after an earlier failure or journal failure |

`planned` is an internal journal state before dispatch, not a normal final result.
There is no public plan-only mode. `verified` confirms assignments, not query access.

## Audit and recovery

Planned writes append `plan`, `dispatch`, and `result` JSONL events linked by
`operation_id` to `lakeper-audit.jsonl`. Inspection, blocked-only, and no-op
operations do not create write-audit events.

- Initial intent-recording failure prevents writes. Later failures appear in
  `result.journal_errors` without discarding permission outcomes.
- Keep the journal directory writable. Set `journal=None` to disable auditing.
- Journals contain sensitive IDs and snapshots, but exclude tokens, headers, raw
  response bodies, and exception text. Protect them with filesystem permissions.

Writes are sent at most once per planned request. After a failure, remaining
batches stop; earlier successful batches are still reconciled through readback.
Operations are not transactional and have no automatic rollback or distributed
locking. Same-client Lakehouse operations are serialized; external changes can race.

For uncertain outcomes:

1. Retain the result and journal, including sent-request counts.
2. Re-authenticate if needed, then inspect both artifacts.
3. Compare current assignments with the intended state.
4. Review before making any remaining change. Do not blindly retry, reroute, or
   automatically revoke.

An HTTP failure may still have partial effects. There is no journal-replay command.

## Errors

Library exceptions derive from `LakeperError`:

| Exception | Typical cause / action |
| --- | --- |
| `ValidationError` | Invalid/zero UUID, empty recipients, invalid permissions or mode |
| `ConfigurationError` | Invalid options, endpoint, or missing opt-in |
| `EndpointDiscoveryError` | Supply an authorized metadata HTTPS origin |
| `PrincipalNotFound` | Graph found no matching object |
| `ProtocolError` | Incomplete, paginated, conflicting, or unrecognized response; do not assume no access |
| `HTTPError` | Check `status_code` and optional `retry_after`; review authorization for 401/403 |
| `TransportError` | Token or network failure; a write may have reached the service |

```python
from lakeper import EndpointDiscoveryError, HTTPError, LakeperError

try:
    snapshot = lakehouse.inspect(recipients)
except EndpointDiscoveryError:
    print("Supply the metadata origin from your authorized Fabric session.")
except HTTPError as exc:
    print(exc.status_code, exc.retry_after)
except LakeperError as exc:
    print(type(exc).__name__, str(exc))
```

`EndpointDiscoveryError` subclasses `ConfigurationError`. Validation and
configuration exceptions also subclass `ValueError`.
Write failures may appear in `result.error` rather than raise; always check artifact
states and `journal_errors`. Native filesystem or credential exceptions may escape.

## Examples and notebook

### Script

[`examples/lakehouse_permissions.py`](examples/lakehouse_permissions.py) grants
`Read` + `Execute` when run. Importing it performs no authentication or requests.

PowerShell:

```powershell
$env:FABRIC_WORKSPACE_ID = "YOUR_WORKSPACE_UUID"
$env:FABRIC_LAKEHOUSE_ID = "YOUR_LAKEHOUSE_UUID"
$env:FABRIC_PRINCIPAL_OBJECT_ID = "YOUR_ENTRA_SERVICE_PRINCIPAL_OBJECT_UUID"
uv run python -m examples.lakehouse_permissions
```

Bash:

```bash
export FABRIC_WORKSPACE_ID="YOUR_WORKSPACE_UUID"
export FABRIC_LAKEHOUSE_ID="YOUR_LAKEHOUSE_UUID"
export FABRIC_PRINCIPAL_OBJECT_ID="YOUR_ENTRA_SERVICE_PRINCIPAL_OBJECT_UUID"
uv run python -m examples.lakehouse_permissions
```

Optionally set `FABRIC_METADATA_ORIGIN` to an authorized
`https://<backend-host>.analysis.windows.net` origin. Leave it unset for automatic
discovery. These variables are read by the example, not the library.

### Jupyter demo

[`examples/lakeper_demo.ipynb`](examples/lakeper_demo.ipynb) follows
**define → grant → inspect → revoke**, using a user UPN with alternative ID-based
setups. It includes optional replace, multiple-recipient, and routing examples.

**Run All grants and then revokes access.** Use a disposable recipient: revoke
also removes pre-existing direct assignments. The notebook stops on a blocked,
failed, or unverified grant instead of proceeding to revoke.

From the repository root:

```bash
uv sync --group dev
cp env.example .env
# Edit .env: workspace ID, Lakehouse ID, recipient UPN.
uv run --env-file .env --with jupyterlab --with ipykernel python -m jupyterlab examples/lakeper_demo.ipynb
```

In PowerShell, use `Copy-Item env.example .env`.
[`env.example`](env.example) documents required and optional settings.

- Select a Python 3.11+ kernel. Configure `FABRIC_WORKSPACE_ID`,
  `FABRIC_LAKEHOUSE_ID`, and `FABRIC_USER_UPN`, or edit notebook configuration.
- The notebook uses `DefaultAzureCredential` with browser sign-in as a fallback.
  Existing developer credentials must target the intended tenant; environment,
  workload-identity, and managed-identity credentials are also available.
- UPN resolution requires Graph authorization; user writes explicitly enable
  experimental support. Fabric/Power BI permissions are still required.
- `uv --env-file` loads settings before Jupyter starts; existing environment values
  take precedence. Restart Jupyter after changing `.env`.
- `.env` is gitignored. Keep secrets out of it, protect audit files, and clear
  notebook outputs before sharing. The notebook is not included in the wheel.

## Development

From a local checkout:

```bash
uv sync --group dev
uv run pytest -q
uv run ruff check src/lakeper tests examples
uv build
```

Default tests cover unit and protocol behavior without live tenant requests.
Notebook tests use mocked credentials and HTTP. Fixed protocol fixtures under
`tests/protocol/fixtures/` are regression checks, not proof of current API behavior.

For the optional **read-only** integration test, configure the script's three
`FABRIC_*` IDs and optionally `FABRIC_METADATA_ORIGIN`, then run:

```bash
LAKEPER_RUN_LIVE=1 uv run pytest tests/integration -q
```

PowerShell:

```powershell
$env:LAKEPER_RUN_LIVE = "1"
uv run pytest tests/integration -q
Remove-Item Env:LAKEPER_RUN_LIVE
```

Only run against a tenant you are authorized to inspect. Without
`LAKEPER_RUN_LIVE=1`, the integration test is skipped. No test command above applies
live permission changes.

### Publishing a release

The [release workflow](.github/workflows/release.yml) publishes to PyPI when a
GitHub Release is published, after tests pass on Python 3.11–3.14.

One-time setup:

1. Create a GitHub environment named `pypi` under repository **Settings →
   Environments**. Add required reviewers if you want manual approval.
2. Configure a PyPI Trusted Publisher for `lakeper` with owner `billybillysss`,
   repository `lakeper`, workflow filename `release.yml`, and environment `pypi`.
   For the first release, use PyPI's **Publishing → Add a new pending publisher**.
   For an existing project, add it under the project's **Publishing** settings.
   No PyPI API token or GitHub secret is required.

For each release:

1. Update `__version__` in `src/lakeper/__init__.py`, the single source of the
   package version.
2. Commit and push the changes, including the release workflow.
3. Create and publish a GitHub Release targeting that commit with a matching tag,
   such as `v0.1.0` for version `0.1.0` (the `v` prefix is optional).

The workflow checks the tag, builds and validates the wheel and source
distribution, then publishes them with Trusted Publishing. PyPI versions cannot
be overwritten; use a new version for each release.
