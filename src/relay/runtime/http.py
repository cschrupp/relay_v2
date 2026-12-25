"""Requests to an OpenCode server's `/api`, with its errors made readable."""

from typing import Any

import httpx

from relay.runtime.events import as_list, as_object

REQUEST_TIMEOUT = httpx.Timeout(30.0, connect=10.0)
SUPPORTED_SERIES = (2, 6)
SUPPORTED = f"{SUPPORTED_SERIES[0]}.{SUPPORTED_SERIES[1]}.x"
DEFAULT_USERNAME = "opencode"


class OpenCodeError(RuntimeError):
    """OpenCode was unreachable, refused a request, or answered in an unexpected shape."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class OpenCodeApi:
    def __init__(
        self, base_url: str, transport: httpx.BaseTransport | None, password: str | None
    ) -> None:
        auth = httpx.BasicAuth(DEFAULT_USERNAME, password) if password is not None else None
        self.http = httpx.Client(
            base_url=base_url, transport=transport, timeout=REQUEST_TIMEOUT, auth=auth
        )

    def request(
        self,
        method: str,
        path: str,
        query: dict[str, str] | None = None,
        body: object = None,
    ) -> object:
        """Send one request under `/api` and return the decoded JSON answer."""
        try:
            response = self.http.request(method, f"/api{path}", params=query, json=body)
        except httpx.HTTPError as error:
            raise OpenCodeError(f"{method} {path} failed: {error}") from error
        if response.status_code == 401:
            raise OpenCodeError(
                f"OpenCode at {self.http.base_url} needs a password, or refused the one given: set"
                " OPENCODE_SERVER_PASSWORD to the one the server printed or was started with",
                401,
            )
        if response.status_code == 204:
            return None
        try:
            payload: object = response.json()
        except ValueError as error:
            raise OpenCodeError(
                f"this does not look like a supported OpenCode server: {method} {response.url}"
                f" answered {response.status_code} without JSON"
                f" (Relay supports OpenCode {SUPPORTED})"
            ) from error
        if response.status_code != 200:
            message = f"{method} {path} returned {response.status_code}: {str(payload)[:200]}"
            raise OpenCodeError(message, response.status_code)
        return payload

    def rows(self, path: str, query: dict[str, str]) -> list[dict[str, Any]]:
        """The objects a list endpoint answers under `data`."""
        data = as_object(self.request("GET", path, query)).get("data")
        return [as_object(row) for row in as_list(data)]
