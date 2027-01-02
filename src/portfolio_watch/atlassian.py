"""The part Jira and Confluence share: one JSON call and one kind of error."""

import json

from .http import NetworkError, Response, Transport


class AtlassianError(Exception):
    """`uncertain` means the change may have been made even though we got no confirmation.
    `down` means there is no point in trying the next call in this run."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status
        self.uncertain = status is None or status >= 500
        self.temporary = self.uncertain or status == 429
        self.down = self.uncertain or status in (401, 403, 429)


class Api:
    def __init__(self, http: Transport, base_url: str, headers: dict[str, str]):
        self._http = http
        self._base = base_url.rstrip("/")
        self._headers = {"Accept": "application/json", "Content-Type": "application/json"} | headers

    def call(self, method: str, path: str, data: dict | None = None) -> dict:
        body = None if data is None else json.dumps(data).encode()
        # Errors end up in logs, so they never contain the address or a response body.
        where = f"{method} {path.split('?')[0]}"
        try:
            answer: Response = self._http(method, self._base + path, self._headers, body)
        except NetworkError as error:
            raise AtlassianError(f"{where}: no answer") from error
        if not 200 <= answer.status < 300:
            raise AtlassianError(f"{where}: HTTP {answer.status}", answer.status)
        try:
            return json.loads(answer.body) if answer.body else {}
        except ValueError as error:
            raise AtlassianError(f"{where}: the answer was not JSON") from error
