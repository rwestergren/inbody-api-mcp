"""Shared authentication and client interface for InBody and InBody+."""

import logging
import os
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass
from string import ascii_letters, digits
from time import monotonic

import httpx

logger = logging.getLogger(__name__)

_LOGIN_BACKOFF_SECONDS = 30
_BEARER_CHARS = frozenset(ascii_letters + digits + "-._~+/")


def _valid_bearer_token(token: str) -> bool:
    """RFC 6750 §2.1 allows '=' only as trailing padding."""
    body = token.rstrip("=")
    return bool(body) and _BEARER_CHARS.issuperset(body)


class InBodyError(Exception):
    """Raised when an InBody API call fails."""


class InBodyConfigError(InBodyError):
    """Local configuration guidance safe to show to the caller."""


class InBodyRequestError(InBodyError):
    """A sanitized request or response error safe to show to the caller."""


@dataclass(frozen=True, repr=False)
class _Session:
    token: str
    uid: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.token, str) or not _valid_bearer_token(self.token):
            raise InBodyRequestError("Login failed: missing or invalid access token.")


def credentials() -> tuple[str, str]:
    login_id = os.getenv("INBODY_LOGIN_ID")
    password = os.getenv("INBODY_LOGIN_PW")
    if not login_id or not password:
        raise InBodyConfigError(
            "INBODY_LOGIN_ID and INBODY_LOGIN_PW env vars must be set"
        )
    return login_id, password


class _AuthRejected(InBodyRequestError):
    pass


class _HTTPAuthRejected(httpx.HTTPStatusError, _AuthRejected):
    """Keep HTTP status handling available to existing Python callers."""


def _response_payload(
    response: httpx.Response,
    operation: str,
    auth_markers: tuple[str, ...],
    *,
    login: bool,
) -> dict:
    """Validate the envelope without forwarding upstream messages or data."""
    status = response.status_code
    if status in (401, 403):
        raise _HTTPAuthRejected(
            f"{operation} failed: authentication rejected.",
            request=response.request,
            response=response,
        )
    if status == 429:
        raise InBodyRequestError(
            "Rate limit exceeded. Wait a few minutes before retrying."
        )
    if not response.is_success:
        raise InBodyRequestError(f"{operation} failed (HTTP {status}).")
    try:
        payload = response.json()
    except ValueError, RecursionError:
        raise InBodyRequestError(f"{operation} returned invalid JSON.") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("IsSuccess"), bool):
        raise InBodyRequestError(f"{operation} returned an invalid response.")
    if not payload["IsSuccess"]:
        if login:
            raise InBodyRequestError("InBody authentication failed")
        for key in ("ErrorMsg", "Message"):
            message = payload.get(key)
            if not isinstance(message, str):
                continue
            message = message.lower()
            if any(marker in message for marker in auth_markers) or (
                ("expir" in message or "invalid" in message)
                and any(word in message for word in ("token", "session", "jwt", "auth"))
            ):
                raise _AuthRejected("InBody API request failed")
        raise InBodyRequestError(f"{operation} failed.")
    return payload


class Backend(ABC):
    _http: httpx.Client
    _auth_markers: tuple[str, ...] = ("unauthorized",)

    def __init__(self) -> None:
        self._session: _Session | None = None
        self._retry_login_at = 0.0
        self._lock = threading.RLock()

    @abstractmethod
    def _login_locked(self) -> _Session: ...

    @abstractmethod
    def get_user_info(self) -> dict: ...

    @abstractmethod
    def get_scan_count(self) -> int: ...

    @abstractmethod
    def get_scans(self, number: int = 20, index: int = 0) -> list[dict]: ...

    @abstractmethod
    def get_scan(self, raw_datetime: str | None = None) -> dict | None: ...

    def login(self) -> None:
        """Explicitly authenticate, even during automatic login backoff."""
        with self._lock:
            self._session = None
            try:
                self._session = self._login_locked()
            except InBodyConfigError:
                raise
            except InBodyError, httpx.HTTPError, ValueError:
                # Queued reads must not each submit the same failed password.
                self._retry_login_at = monotonic() + _LOGIN_BACKOFF_SECONDS
                raise
            self._retry_login_at = 0.0
            logger.debug("InBody login successful")

    def _ensure_auth(self, rejected: _Session | None = None) -> _Session:
        with self._lock:
            # A renewal may return the same token. Compare the session we sent.
            if self._session is not rejected:
                if self._session is None:
                    raise InBodyRequestError("InBody authentication failed")
                return self._session
            if monotonic() < self._retry_login_at:
                raise InBodyRequestError("InBody authentication failed")
            if rejected is not None:
                logger.warning("InBody authentication rejected; re-authenticating")
            self.login()
            assert self._session is not None
            return self._session

    def _request(
        self, method: str, url: str, operation: str, *, login: bool = False, **kwargs
    ) -> dict:
        try:
            response = self._http.request(method, url, **kwargs)
        except httpx.TimeoutException:
            raise InBodyRequestError(
                "InBody request timed out. Try again later."
            ) from None
        except httpx.HTTPError, httpx.InvalidURL:
            raise InBodyRequestError("Could not communicate with InBody.") from None
        return _response_payload(response, operation, self._auth_markers, login=login)

    def _read(
        self,
        method: str,
        url: str,
        *,
        headers: dict | None = None,
        json: dict | None = None,
        uid_key: str | None = None,
    ) -> dict | list | None:
        """Retry a rejected authenticated read once. Login itself is never retried."""
        session = self._ensure_auth()
        for attempt in range(2):
            body = json
            if uid_key is not None:
                body = {**(json or {}), uid_key: session.uid}
            try:
                payload = self._request(
                    method,
                    url,
                    "InBody request",
                    headers={
                        **(headers or {}),
                        "Authorization": f"Bearer {session.token}",
                    },
                    json=body,
                )
            except _AuthRejected:
                if attempt:
                    with self._lock:
                        if self._session is session:
                            self._session = None
                    raise
                session = self._ensure_auth(rejected=session)
                continue
            data = payload.get("Data")
            if data is not None and not isinstance(data, (dict, list)):
                raise InBodyRequestError("InBody returned invalid data.")
            return data


def create_client() -> Backend:
    """Select a single service explicitly; never probe with account credentials."""
    from .client import InBodyClient
    from .plus import InBodyPlusClient

    backend = os.getenv("INBODY_BACKEND", "legacy").lower()
    if backend == "legacy":
        return InBodyClient()
    if backend == "plus":
        return InBodyPlusClient()
    raise InBodyConfigError("INBODY_BACKEND must be 'legacy' or 'plus'.")
