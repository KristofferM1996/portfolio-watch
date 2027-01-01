"""Local storage. aws.py has the same methods on top of S3 and DynamoDB."""

import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Protocol

from .incidents import empty_state

RECENT_RUNS = 90  # what the uptime on the status page is based on
LOCK_LEASE = timedelta(minutes=20)  # longer than a Lambda function can run


class Store(Protocol):
    def acquire_lock(self, now: datetime) -> bool: ...
    def release_lock(self) -> None: ...
    def save_run(self, run: dict) -> None: ...
    def load_runs(self, limit: int = RECENT_RUNS) -> list[dict]: ...
    def load_state(self) -> dict: ...
    def save_state(self, state: dict) -> None: ...


def write_json(path: Path, data: object) -> None:
    """Write beside the file and swap, so a crash never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, path)


class LocalStore:
    def __init__(self, folder: Path):
        self.folder = folder
        self._lock = folder / "lock"

    def acquire_lock(self, now: datetime) -> bool:
        self.folder.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                with self._lock.open("x", encoding="utf-8") as file:
                    file.write(now.isoformat())
                return True
            except FileExistsError:
                try:
                    taken_at = datetime.fromisoformat(self._lock.read_text(encoding="utf-8"))
                except ValueError:
                    return False  # another run is writing it right now
                if now - taken_at < LOCK_LEASE:
                    return False
                self._lock.unlink(missing_ok=True)  # left behind by a crashed run
        return False

    def release_lock(self) -> None:
        self._lock.unlink(missing_ok=True)

    def save_run(self, run: dict) -> None:
        write_json(self.folder / "runs" / f"{run['run_id']}.json", run)

    def load_runs(self, limit: int = RECENT_RUNS) -> list[dict]:
        files = sorted((self.folder / "runs").glob("*.json"))[-limit:]
        return [json.loads(file.read_text(encoding="utf-8")) for file in files]

    def load_state(self) -> dict:
        path = self.folder / "state.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else empty_state()

    def save_state(self, state: dict) -> None:
        write_json(self.folder / "state.json", state)
