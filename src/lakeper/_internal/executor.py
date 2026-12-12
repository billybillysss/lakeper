"""Execute planned writes once, stop on failures, then reconcile through safe reads."""

import time
from uuid import uuid4

from ..exceptions import HTTPError, TransportError
from ..models import OperationResult, Status
from .journal import Journal
from .permissions import ordered
from .transport import POWERBI_SCOPE
from .verification import verify


class Executor:
    def __init__(self, client, reader):
        self.client = client
        self.reader = reader

    def execute(self, artifacts, principals, plan, result: OperationResult) -> OperationResult:
        journal = Journal(self.client.journal)
        operation_id = str(uuid4())
        # If the initial audit cannot be written, fail before changing permissions.
        journal.append("plan", operation_id, {"result": result.to_dict()})
        accepted = []
        uncertain = []
        stopped = False
        for request in plan.requests:
            if stopped:
                for change in request.changes:
                    target = getattr(result.results[change.principal_id], change.artifact)
                    target.state = Status.UNSENT
                    target.reason = "Stopped after an earlier request failed"
                continue
            # Journal intent before dispatch, so interruption leaves a reconcilable record.
            try:
                journal.append(
                    "dispatch", operation_id,
                    {
                        "method": request.method,
                        "changes": [
                            {
                                "principal_id": c.principal_id,
                                "artifact": c.artifact,
                                "desired": c.desired,
                            }
                            for c in request.changes
                        ],
                    },
                )
            except OSError:
                result.error = {"type": "journal_error"}
                result.journal_errors.append(
                    "Could not record dispatch intent; remaining writes stopped"
                )
                stopped = True
                for change in request.changes:
                    target = getattr(result.results[change.principal_id], change.artifact)
                    target.state = Status.UNSENT
                continue
            result.sent_requests += 1
            try:
                response = self.client._transport.request(
                    request.method,
                    f"{artifacts.metadata_origin}/metadata/access",
                    POWERBI_SCOPE,
                    json=request.payload,
                )
                response.close()
            except HTTPError as exc:
                result.error = {
                    "type": "http_error",
                    "http": exc.status_code,
                    "retry_after": exc.retry_after,
                }
                # A rejected HTTP batch can still have partial effects in an
                # undocumented API. Read back, never replay it automatically.
                for change in request.changes:
                    target = getattr(result.results[change.principal_id], change.artifact)
                    target.state = Status.UNKNOWN_RECONCILE
                    target.reason = f"HTTP {exc.status_code}; inspect before retrying"
                uncertain.extend(request.changes)
                stopped = True
            except TransportError:
                result.error = {"type": "transport_error"}
                for change in request.changes:
                    target = getattr(result.results[change.principal_id], change.artifact)
                    target.state = Status.UNKNOWN_RECONCILE
                    target.reason = "Request outcome is uncertain; inspect before retrying"
                uncertain.extend(request.changes)
                stopped = True
            except Exception:
                # Credential/token acquisition can fail before dispatch. Conservatively
                # preserve an unknown outcome rather than discard earlier writes.
                result.error = {"type": "request_error"}
                for change in request.changes:
                    target = getattr(result.results[change.principal_id], change.artifact)
                    target.state = Status.UNKNOWN_RECONCILE
                    target.reason = "Request failed; inspect before retrying"
                uncertain.extend(request.changes)
                stopped = True
            else:
                for change in request.changes:
                    target = getattr(result.results[change.principal_id], change.artifact)
                    target.state = Status.PENDING_VERIFICATION
                accepted.extend(request.changes)
        attempted = accepted + uncertain
        preserved = []
        for principal_id in {c.principal_id for c in attempted}:
            for name in ("lakehouse", "sql"):
                target = getattr(result.results[principal_id], name)
                if target.state in (Status.UNCHANGED, Status.ABSENT):
                    preserved.append((principal_id, name, target.state))
        pending = list(attempted)
        for attempt in range(self.client.retry.verification_attempts):
            if not pending:
                break
            if attempt:
                time.sleep(self.client.retry.verification_interval)
            try:
                snapshot = self.reader.read(artifacts, {p.object_id for p in principals})
                result.after = snapshot
            except Exception:
                # Readback/authentication failure must not obscure prior write outcomes.
                if result.error is None:
                    result.error = {"type": "verification_error"}
                break
            for change in attempted:
                target = getattr(result.results[change.principal_id], change.artifact)
                target.state = (
                    Status.UNKNOWN_RECONCILE if change in uncertain else Status.PENDING_VERIFICATION
                )
            pending = [
                change
                for change in attempted
                if not verify(
                    change, snapshot,
                    getattr(result.results[change.principal_id], change.artifact),
                )
            ]
            preserve_failed = False
            for principal_id, name, original_state in preserved:
                target = getattr(result.results[principal_id], name)
                before_rows = getattr(result.before, name).for_principal(principal_id)
                after_rows = getattr(snapshot, name).for_principal(principal_id)
                target.after = ordered(
                    p for row in after_rows if not row.inherited for p in row.permissions
                )
                # Preserve the entire assignment set, including unknown SQL masks,
                # not just the subset of names the adapter recognizes.
                if before_rows == after_rows:
                    target.state = original_state
                    target.reason = None
                else:
                    target.state = Status.PENDING_VERIFICATION
                    target.reason = "An artifact expected to remain unchanged differs on readback"
                    preserve_failed = True
            if preserve_failed and not pending:
                # Keep polling reads, but do not resend the write.
                pending = list(attempted)
        journal.finish(operation_id, result)
        return result
