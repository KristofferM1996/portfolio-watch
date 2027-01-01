"""One small HTTP function. Everything that talks to the network takes it as an argument,
so the tests can replace it."""

import http.client
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

TIMEOUT_SECONDS = 20
MAX_BYTES = 1_000_000


@dataclass(frozen=True)
class Response:
    status: int
    body: bytes = b""

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


class NetworkError(Exception):
    """No usable answer. The request may or may not have reached the server."""


Transport = Callable[[str, str, dict[str, str], bytes | None], Response]


def send(method: str, url: str, headers: dict[str, str], body: bytes | None = None) -> Response:
    if not url.startswith("https://"):
        raise ValueError("only https is allowed")
    request = urllib.request.Request(url, data=body, method=method)  # noqa: S310
    request.add_header("User-Agent", "portfolio-watch")
    for name, value in headers.items():
        # Unredirected: a key must never follow a redirect to another host.
        request.add_unredirected_header(name, value)
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as answer:  # noqa: S310
            return Response(answer.status, answer.read(MAX_BYTES))
    except urllib.error.HTTPError as error:
        with error:
            return Response(error.code)
    except urllib.error.URLError as error:
        raise NetworkError(f"{type(error.reason).__name__}: {error.reason}") from error
    except (OSError, http.client.HTTPException) as error:
        raise NetworkError(type(error).__name__) from error
