"""Local append-only JSONL audit. Only controlled domain data is recorded."""

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from ..models import OperationResult


class Journal:
    def __init__(self, path: Path | None):
        self.path = path

    def append(self, event: str, operation_id: str, data: dict) -> None:
        if self.path is None:
            return
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "operation_id": operation_id,
            "event": event,
            **data,
        }
        # No headers, response bodies, tokens, or exception text enter this journal.
        with os.fdopen(
            os.open(self.path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600),
            "a",
            encoding="utf-8",
        ) as stream:
            stream.write(json.dumps(record, ensure_ascii=True) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

    def finish(self, operation_id: str, result: OperationResult) -> None:
        try:
            self.append("result", operation_id, {"result": result.to_dict()})
        except OSError:
            # Do not lose the permission outcome after successful writes if disk logging fails.
            result.journal_errors.append("Could not append the final audit result")
