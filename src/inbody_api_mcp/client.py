"""InBody mobile API client.

Reverse-engineered from the InBody Android app (v2.8.31_914) via a mitmproxy
capture. Communicates with the regional lookinbody.com API hosts using clean
JSON payloads.

Auth model:
  - POST /CommonAPI/GetCountryInfoV2 (on appapicommon.lookinbody.com) returns a
    per-country host table; the row with Type=="API" gives the regional API base
    (US -> https://appapiusav2.lookinbody.com).
  - POST {api}/V2/Main/GetLoginWithSyncDataPartV2 with LoginID/LoginPW returns a
    JWT `Token` (24h lifetime), a `RefreshToken`, and the user profile incl. UID.
  - Authenticated calls send `Authorization: Bearer <JWT>`.
"""

import logging
import os

import httpx

from .backend import Backend, InBodyConfigError, InBodyError, _Session, credentials
from .normalize import find_scan, scan_count

logger = logging.getLogger(__name__)

COMMON_URL = "https://appapicommon.lookinbody.com"

# Sentinel sync datetime the app uses to request "everything".
_FULL_SYNC_DATETIME = "1990-01-01 11:11:11"

# Boilerplate device/app envelope sent with every request body.
_APP_ENVELOPE = {
    "Language": "en",
    "LogCode": "",
    "AppType": "Android",
    "OSVersion": "14",
    "PhoneModel": "Google Pixel 6 Pro",
    "RegAppType": "InBody",
    "AppVersion": "2.8.31_914",
}

# User agents observed in the capture.
_UA_OKHTTP = "okhttp/4.12.0"
_UA_DALVIK = "Dalvik/2.1.0 (Linux; U; Android 14; Pixel 6 Pro Build/AP2A.240905.003.F1)"


class InBodyClient(Backend):
    """Stateful client for the InBody mobile API.

    Resolves the regional API host, logs in with ID/password, caches the JWT in
    memory, and re-authenticates automatically when the session expires.
    """

    # Legacy can report expiry with just "expired" or "Token is null".
    _auth_markers = ("token", "auth", "expire")

    def __init__(self) -> None:
        super().__init__()
        self._api_base: str | None = None
        self._country_number: str | None = None
        self._http = httpx.Client(
            headers={
                "User-Agent": _UA_OKHTTP,
                "Content-Type": "application/json; charset=utf-8",
                "Accept-Encoding": "gzip",
            },
            timeout=30.0,
        )

    # ------------------------------------------------------------------
    # Credentials
    # ------------------------------------------------------------------

    def _get_credentials(self) -> tuple[str, str, str]:
        login_id, password = credentials()
        country = os.getenv("INBODY_COUNTRY_CODE", "US")
        if not login_id.isascii() or not login_id.isdigit():
            raise InBodyConfigError(
                "Legacy INBODY_LOGIN_ID must be a phone number (digits only)."
            )
        return login_id, password, country

    def _envelope(self, country: str, **extra: object) -> dict:
        """Build a request body merging the app envelope, country code, and extras.

        `country` here is the numeric phone code (CountryCode) the API bodies
        expect, e.g. "1" for the US.
        """
        return {**_APP_ENVELOPE, "CountryCode": country, **extra}

    # ------------------------------------------------------------------
    # Host resolution
    # ------------------------------------------------------------------

    def _resolve_api_base(self) -> str:
        """Resolve the regional API host for the configured country.

        Uses POST /CommonAPI/GetCountryInfoV2 and picks the Type=="API" row whose
        ISO Code2 matches INBODY_COUNTRY_CODE (e.g. "US"). The numeric phone code
        (Number) from that row is cached for use in request bodies. Cached after
        the first call.

        Note: the numeric phone code is ambiguous (US, CA, PR all share "1"), so
        we deliberately key host selection on the ISO Code2 rather than Number.
        """
        with self._lock:
            if self._api_base is None:
                self._api_base, self._country_number = self._resolve_region()
            return self._api_base

    def _resolve_region(self) -> tuple[str, str]:
        _, _, country = self._get_credentials()
        payload = self._envelope("", SyncDatetime=_FULL_SYNC_DATETIME)
        response = self._request(
            "POST",
            f"{COMMON_URL}/CommonAPI/GetCountryInfoV2",
            "GetCountryInfoV2",
            json=payload,
        )
        rows = response.get("Data")
        if not isinstance(rows, list):
            raise InBodyError("GetCountryInfoV2 returned invalid country data.")
        api_row = next(
            (
                r
                for r in rows
                if isinstance(r, dict)
                and r.get("Type") == "API"
                and str(r.get("Code2")).upper() == country.upper()
            ),
            None,
        )
        if api_row is None:
            raise InBodyConfigError(
                "No API region found. Set INBODY_COUNTRY_CODE to an ISO code such as 'US'."
            )

        # The version segment (e.g. "/V2") is already part of the per-endpoint
        # paths we send, so we keep only the bare domain as the base.
        domain = api_row.get("Domain")
        if not isinstance(domain, str) or not domain.startswith("https://"):
            raise InBodyError("GetCountryInfoV2 returned an invalid API host.")
        logger.debug("Resolved regional InBody API host")
        return domain.rstrip("/"), str(api_row.get("Number"))

    def _country_code(self) -> str:
        """Numeric phone code (CountryCode) for request bodies, e.g. '1' for US."""
        self._resolve_api_base()
        assert self._country_number is not None
        return self._country_number

    # ------------------------------------------------------------------
    # Authentication
    # ------------------------------------------------------------------

    def _login_locked(self) -> _Session:
        login_id, password, _ = self._get_credentials()
        base = self._resolve_api_base()
        country = self._country_code()

        payload = self._envelope(
            country,
            AuthProvider="",
            AuthProviderID="",
            AuthToken="",
            CustomKey="",
            DeviceType="Pixel 6 Pro 14",
            LoginID=login_id,
            LoginPW=password,
            Type="Login",
            SyncDatetime=_FULL_SYNC_DATETIME,
            SyncDatetimeBasalMedical=_FULL_SYNC_DATETIME,
            SyncDatetimeCardiac=_FULL_SYNC_DATETIME,
            SyncDatetimeExercise=_FULL_SYNC_DATETIME,
            SyncDatetimeInBody=_FULL_SYNC_DATETIME,
            SyncDatetimeNutrition=_FULL_SYNC_DATETIME,
            SyncDatetimeSleep=_FULL_SYNC_DATETIME,
            SyncType="Main;InBody;Exercise;Nutrition;Sleep;EasyTrainning;BasalMedical;",
        )

        data = self._request(
            "POST",
            f"{base}/V2/Main/GetLoginWithSyncDataPartV2",
            "InBody login",
            login=True,
            json=payload,
        )
        profile = data.get("Data")
        if not isinstance(profile, dict) or not profile.get("UID"):
            raise InBodyError("Login succeeded but no UID returned")
        return _Session(data.get("Token"), profile["UID"])

    @property
    def uid(self) -> str:
        uid = self._ensure_auth().uid
        assert uid is not None
        return uid

    # ------------------------------------------------------------------
    # Request helper
    # ------------------------------------------------------------------

    def _post(
        self, path: str, payload: dict, *, uid_key: str = "uid"
    ) -> dict | list | None:
        return self._read(
            "POST",
            f"{self._resolve_api_base()}{path}",
            json=payload,
            uid_key=uid_key,
            headers={
                "User-Agent": _UA_DALVIK,
                "Content-Type": "application/json; charset=UTF-8",
                "Accept": "application/json",
            },
        )

    # ------------------------------------------------------------------
    # Profile and scans
    # ------------------------------------------------------------------

    def get_user_info(self) -> dict:
        """Fetch the user profile (height, weight, age, gender, email, ...)."""
        country = self._country_code()
        payload = self._envelope(
            country,
            syncDatetime=_FULL_SYNC_DATETIME,
            NumberPerData="100",
            CurrentIndex="0",
            Language="en-US",
            UseInBodyHomeDevice="false",
        )
        records = self._post("/V2/Main/GetUserInfo", payload)
        if (
            not isinstance(records, list)
            or not records
            or not isinstance(records[0], dict)
        ):
            raise InBodyError("GetUserInfo returned no profile data")
        return records[0]

    def get_scan_count(self) -> int:
        """Return the total number of InBody scans available."""
        country = self._country_code()
        payload = self._envelope(
            country,
            SyncDatetimeInBody=_FULL_SYNC_DATETIME,
            UseInBodyHomeDevice="false",
        )
        data = (
            self._post("/V2/InBody/GetInBodyDataTotalCount", payload, uid_key="UID")
            or {}
        )
        if not isinstance(data, dict):
            raise InBodyError("Invalid scan count response.")
        return scan_count(data.get("InBodyDataCount", 0))

    def get_scans(self, number: int = 20, index: int = 0) -> list[dict]:
        """Fetch raw InBody scan records (paginated).

        Each record contains DATETIMES plus nested BCA (body composition
        analysis), MFA (BMI/%fat/SMM with norm ranges), and IMP (raw impedance)
        blocks.

        Args:
            number: Max records to return (NumberPerData).
            index: Pagination offset (CurrentIndex).
        """
        country = self._country_code()
        payload = self._envelope(
            country,
            syncDatetime=_FULL_SYNC_DATETIME,
            NumberPerData=str(number),
            CurrentIndex=str(index),
            Language="en-US",
            UseInBodyHomeDevice="false",
        )
        records = self._post("/V2/InBody/GetInBodyData", payload) or []
        if not isinstance(records, list) or not all(
            isinstance(r, dict) for r in records
        ):
            raise InBodyError("Invalid scan data.")
        return records

    def get_scan(self, raw_datetime: str | None = None) -> dict | None:
        return find_scan(self.get_scans(number=100), raw_datetime)
