"""US InBody+ API client with email and password authentication."""

import os
from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from email_validator import EmailNotValidError, validate_email

from .backend import (
    Backend,
    InBodyConfigError,
    InBodyRequestError,
    _Session,
    credentials,
)
from .normalize import find_scan, plus_profile, plus_scan, scan_count


class InBodyPlusClient(Backend):
    def __init__(self) -> None:
        super().__init__()
        if os.getenv("INBODY_COUNTRY_CODE", "US").upper() != "US":
            raise InBodyConfigError("InBody+ supports INBODY_COUNTRY_CODE=US only.")
        zone = os.getenv("INBODY_TIME_ZONE", "America/New_York")
        try:
            ZoneInfo(zone)
        except ZoneInfoNotFoundError, ValueError, OSError:
            raise InBodyConfigError(
                "INBODY_TIME_ZONE must be a valid IANA time zone such as America/New_York."
            ) from None
        self._http = httpx.Client(
            base_url="https://plus.live.inbody.dev",
            headers={
                "x-app-version": "1.5.24",
                "x-locale": "en-US",
                "x-region": "US",
                "x-time-zone": zone,
                "User-Agent": "okhttp/4.12.0",
                "Accept": "application/json",
            },
            timeout=30.0,
        )

    def _login_locked(self) -> _Session:
        email, password = credentials()
        try:
            validate_email(email, strict=True, check_deliverability=False)
        except EmailNotValidError:
            raise InBodyConfigError(
                "InBody+ requires a valid email address in INBODY_LOGIN_ID."
            ) from None
        response = self._request(
            "POST",
            "/onboarding/login",
            "InBody+ login",
            login=True,
            json={"LoginID": email, "LoginPW": password},
        )
        data = response.get("Data")
        if not isinstance(data, dict):
            raise InBodyRequestError("InBody+ login returned invalid data.")
        return _Session(data.get("AccessToken"))

    def _profile(self) -> dict:
        data = self._read("GET", "/setting/profile/current-info")
        if not isinstance(data, dict):
            raise InBodyRequestError("Invalid InBody+ profile.")
        return data

    def get_user_info(self) -> dict:
        return plus_profile(self._profile())

    def get_scan_count(self) -> int:
        return scan_count(self._profile().get("MeasureDataCount"))

    def _history(self) -> list[dict]:
        data = self._read("GET", "/inbody-data/measure-data")
        if not isinstance(data, list):
            raise InBodyRequestError("Invalid InBody+ scan history.")
        scans = []
        for row in data:
            try:
                scans.append(plus_scan(row))
            except InBodyRequestError:
                continue
        if data and not scans:
            raise InBodyRequestError("Invalid InBody+ scan history.")

        if all(scan.measured is not None for scan in scans):
            scans.sort(key=lambda scan: scan.measured, reverse=True)
        else:
            # Use one clock for the whole history. Known instants break local ties.
            unknown = datetime.min.replace(tzinfo=UTC)
            scans.sort(
                key=lambda scan: (scan.local, scan.measured or unknown), reverse=True
            )
        return [scan.record for scan in scans]

    def get_scans(self, number: int = 20, index: int = 0) -> list[dict]:
        """Page locally over the newest-first history returned by InBody+."""
        if number < 0 or index < 0:
            raise InBodyRequestError("Scan limit and offset must be non-negative.")
        return self._history()[index : index + number]

    def get_scan(self, raw_datetime: str | None = None) -> dict | None:
        return find_scan(self._history(), raw_datetime)
