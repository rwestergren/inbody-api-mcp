import json
import os
import zoneinfo
from datetime import datetime, timedelta
from unittest.mock import patch

import httpx

from inbody_api_mcp import InBodyError, InBodyPlusClient, server

from .support import ConnectorTest

PROFILE = {
    "UID": "plus-user",
    "Name": "Example",
    "Gender": "F",
    "Age": 25,
    "BirthDay": "2000-01-01",
    "Height": 173,
    "Email": "example+plus@example.com",
    "MeasureDataCount": 123,
    "LoginType": "email",
    "Other": "sensitive",
}
METRICS = {
    "InBodyScore": 85,
    "BMR": 1460,
    "VFALevel": 5,
    "WHR": 0.8,
    "FFM": 54,
    "BFMI": 6.0,
    "MeasurementSource": "Scale",
}
H30 = {
    "DATETIMES": "2025-03-02T12:34:56",
    "MeasuredAt": "2025-03-02T12:34:56-05:00",
    "Equip": "H30",
    "WT": 72,
    "WT_MIN": 55,
    "WT_MAX": 76,
    "BFM": 18,
    "BMI": 24,
    "SMM": 27,
    "PBF": 25,
    "PBF_MIN": 18,
    "PBF_MAX": 28,
    **METRICS,
    "SerialNumber": "sensitive-serial",
    "Other_MAX": "sensitive-other",
}


class PlusTests(ConnectorTest):
    def setUp(self):
        super().setUp()
        os.environ.update(
            INBODY_BACKEND="plus",
            INBODY_LOGIN_ID="example+plus@example.com",
            INBODY_LOGIN_PW="sensitive-password",
        )
        self.success({"AccessToken": "sensitive-access", "RefreshToken": "sensitive-r"})

    def test_profile_count_and_requests(self):
        self.success(PROFILE)
        self.success(PROFILE)
        self.success([])
        self.assertEqual(
            self.result(server.get_profile),
            {
                "profile": {
                    "uid": "plus-user",
                    "name": "Example",
                    "gender": "F",
                    "age": 25,
                    "birthday": "2000-01-01",
                    "height_cm": 173,
                    "weight_kg": None,
                    "email": "example+plus@example.com",
                }
            },
        )
        self.assertIsInstance(server._get_client(), InBodyPlusClient)
        os.environ["INBODY_BACKEND"] = "legacy"
        self.assertEqual(self.result(server.get_scan_count), {"scan_count": 123})
        self.assertEqual(self.result(server.list_scans), {"count": 0, "scans": []})
        self.assertEqual(
            [(r.method, r.url.path) for r in self.requests],
            [
                ("POST", "/onboarding/login"),
                ("GET", "/setting/profile/current-info"),
                ("GET", "/setting/profile/current-info"),
                ("GET", "/inbody-data/measure-data"),
            ],
        )
        for request in self.requests:
            self.assertEqual(request.url.scheme, "https")
            self.assertEqual(request.url.host, "plus.live.inbody.dev")
            self.assertFalse(request.url.query)
            expected = {
                "x-app-version": "1.5.24",
                "x-locale": "en-US",
                "x-region": "US",
                "x-time-zone": "America/New_York",
                "User-Agent": "okhttp/4.12.0",
                "Accept": "application/json",
            }
            for key, value in expected.items():
                self.assertEqual(request.headers[key], value)
        login = self.requests[0]
        self.assertNotIn("Authorization", login.headers)
        self.assertEqual(
            json.loads(login.content),
            {"LoginID": "example+plus@example.com", "LoginPW": "sensitive-password"},
        )
        for read in self.requests[1:]:
            self.assertFalse(read.content)
            self.assertEqual(read.headers["Authorization"], "Bearer sensitive-access")

    def test_invalid_emails_fail_before_login(self):
        for email in (
            ".sensitive@example.com",
            "sensitive..user@example.com",
            "sensitive@incomplete",
            "sensitive@-example.com",
            "sensitive@example..com",
            "sensitive@example.com\n",
            "sensitive" * 8 + "@example.com",
        ):
            with (
                self.subTest(email=email),
                self.assertNoLogs("inbody_api_mcp", "DEBUG"),
            ):
                os.environ["INBODY_LOGIN_ID"] = email
                self.assertIn("INBODY_LOGIN_ID", self.error(server.get_profile))
        self.assertFalse(self.requests)

    def test_email_validation_preserves_alias_without_dns(self):
        email = "Test.User+InBody@Example.COM"
        os.environ["INBODY_LOGIN_ID"] = email
        with patch("dns.resolver.Resolver.resolve") as lookup:
            InBodyPlusClient().login()
        lookup.assert_not_called()
        self.assertEqual(json.loads(self.requests[0].content)["LoginID"], email)

    def test_invalid_time_zones_fail_before_login(self):
        for zone in (
            "America/Invalid",
            "../sensitive",
            "/sensitive",
            "",
            "sensitive" * 40,
        ):
            with self.subTest(zone=zone):
                os.environ["INBODY_TIME_ZONE"] = zone
                self.assertIn("INBODY_TIME_ZONE", self.error(server.get_profile))
        self.assertFalse(self.requests)

    def test_tzdata_fallback_without_system_zone_files(self):
        zone = "America/Argentina/Buenos_Aires"
        os.environ["INBODY_TIME_ZONE"] = zone
        self.addCleanup(zoneinfo.reset_tzpath, zoneinfo.TZPATH)
        self.addCleanup(zoneinfo.ZoneInfo.clear_cache, only_keys=[zone])
        zoneinfo.reset_tzpath(())
        zoneinfo.ZoneInfo.clear_cache(only_keys=[zone])
        self.success(PROFILE)
        self.result(server.get_profile)
        for request in self.requests:
            self.assertEqual(request.headers["x-time-zone"], zone)

    def test_h30_mapping(self):
        os.environ["INBODY_TIME_ZONE"] = "America/Chicago"
        self.success([H30])
        self.success([H30])
        summary = {
            "datetime": "2025-03-02T12:34:56-05:00",
            "raw_datetime": "20250302123456",
            "weight_kg": 72,
            "bmi": 24,
            "percent_body_fat": 25,
            "skeletal_muscle_mass_kg": 27,
            "body_fat_mass_kg": 18,
            "total_body_water_kg": None,
            "equipment": "H30",
        }
        self.assertEqual(
            self.result(server.list_scans), {"count": 1, "scans": [summary]}
        )
        self.assertEqual(
            self.result(server.get_scan)["scan"],
            {
                "datetime": summary["datetime"],
                "raw_datetime": summary["raw_datetime"],
                "summary": summary,
                "BCA": {
                    "WT": 72,
                    "WT_MIN": 55,
                    "WT_MAX": 76,
                    "BFM": 18,
                    "TBW": None,
                    "EQUIP": "H30",
                },
                "MFA": {"BMI": 24, "SMM": 27, "PBF": 25, "PBF_MIN": 18, "PBF_MAX": 28},
                "IMP": None,
                "additional_metrics": METRICS,
            },
        )
        for request in self.requests:
            self.assertEqual(request.headers["x-time-zone"], "America/Chicago")

    def test_local_paging_and_lookup_across_full_history(self):
        start = datetime(2025, 1, 1, 1, 2, 3)
        history = [
            {"DATETIMES": (start + timedelta(days=i)).isoformat(), "WT": 70 + i / 10}
            for i in range(123)
        ]
        for _ in range(5):
            self.success(history[1::2] + history[::2])
        page = self.result(server.list_scans)
        self.assertEqual(page["count"], 20)
        self.assertEqual(page["scans"][0]["datetime"], history[-1]["DATETIMES"])
        self.assertEqual(page["scans"][-1]["datetime"], history[-20]["DATETIMES"])
        latest = self.result(server.get_scan)["scan"]
        self.assertEqual(latest["summary"], page["scans"][0])
        tail = self.result(server.list_scans, limit=4, offset=121)
        self.assertEqual(tail["count"], 2)
        oldest = tail["scans"][1]
        self.assertEqual(oldest["raw_datetime"], "20250101010203")
        detail = self.result(server.get_scan, raw_datetime=oldest["raw_datetime"])
        self.assertEqual(detail["scan"]["summary"], oldest)
        self.assertEqual(self.result(server.list_scans, offset=123)["count"], 0)
        self.assertEqual(len(self.requests), 6)

    def test_empty_history_and_no_match(self):
        self.success([])
        self.success([H30])
        self.assertEqual(
            self.result(server.get_scan), {"scan": None, "note": "No scans found."}
        )
        error = self.error(server.get_scan, raw_datetime="sensitive")
        self.assertIn("No scan found", error)

    def test_offset_order_preserves_local_lookup_key(self):
        later = {
            "DATETIMES": "2025-03-02T11:30:00",
            "MeasuredAt": "2025-03-02T11:30:00-08:00",
        }
        self.success([H30, later])
        latest = self.result(server.get_scan)["scan"]
        self.assertEqual(latest["datetime"], later["MeasuredAt"])
        self.assertEqual(latest["raw_datetime"], "20250302113000")

    def test_iso_timestamps_keep_local_wall_clock_keys(self):
        for stamp in (
            "2025-03-02T12:34:56.123456",
            "2025-03-02T12:34:56Z",
            "2025-03-02T12:34:56.123+09:00",
            "2025-03-02 12:34:56-05:00",
        ):
            with self.subTest(timestamp=stamp):
                self.success([{"DATETIMES": stamp}])
                detail = self.result(server.get_scan, raw_datetime="20250302123456")
                self.assertEqual(detail["scan"]["raw_datetime"], "20250302123456")

    def test_missing_measured_at_sorts_every_scan_by_local_time(self):
        self.success(
            [
                {"DATETIMES": "2025-03-02T12:00:00"},
                {
                    "DATETIMES": "2025-03-02T11:30:00",
                    "MeasuredAt": "2025-03-02T11:30:00-08:00",
                },
                H30,
            ]
        )
        scans = self.result(server.list_scans)["scans"]
        self.assertEqual(
            [scan["raw_datetime"] for scan in scans],
            ["20250302123456", "20250302120000", "20250302113000"],
        )

    def test_duplicate_local_time_returns_newest_matching_scan(self):
        later = dict(H30, MeasuredAt="2025-03-02T12:34:56-08:00", WT=73)
        for extra in ([], [{"DATETIMES": "2025-03-03T00:00:00"}]):
            with self.subTest(missing_timestamp=bool(extra)):
                self.success([H30, later, *extra])
                detail = self.result(server.get_scan, raw_datetime="20250302123456")
                self.assertEqual(detail["scan"]["datetime"], later["MeasuredAt"])
                self.assertEqual(detail["scan"]["BCA"]["WT"], later["WT"])

    def test_local_sort_preserves_fractional_precision_for_duplicate_keys(self):
        self.success(
            [
                {"DATETIMES": "2025-03-02T12:34:56.01", "WT": 72},
                {"DATETIMES": "2025-03-02T12:34:56.99", "WT": 73},
            ]
        )
        detail = self.result(server.get_scan, raw_datetime="20250302123456")
        self.assertEqual(detail["scan"]["BCA"]["WT"], 73)

    def test_malformed_rows_are_skipped_before_paging_and_lookup(self):
        history = [
            None,
            {"DATETIMES": "sensitive"},
            {"DATETIMES": "2025-03-04"},
            dict(H30, WT={"nested": "sensitive"}),
            dict(H30, MeasuredAt="sensitive"),
            {"DATETIMES": "2025-03-01T00:00:00"},
            H30,
        ]
        self.success(history)
        self.success(history)
        page = self.result(server.list_scans, limit=1, offset=1)
        self.assertEqual(page["count"], 1)
        self.assertEqual(page["scans"][0]["raw_datetime"], "20250301000000")
        scan = self.result(server.get_scan, raw_datetime="20250302123456")["scan"]
        self.assertEqual(scan["BCA"]["WT"], H30["WT"])

    def test_wholly_malformed_history_is_an_error(self):
        for tool in (server.list_scans, server.get_scan):
            self.success([None, {"DATETIMES": "sensitive"}])
            self.assertIn("Invalid InBody+ scan history", self.error(tool))

    def test_network_errors_are_safe_in_python_and_mcp(self):
        self.responses.extend(
            [httpx.ReadError("sensitive"), httpx.ReadTimeout("sensitive")]
        )
        with self.assertRaises(InBodyError) as caught:
            server._get_client().get_scan_count()
        self.assertNotIn("sensitive", str(caught.exception))
        self.assertIn("timed out", self.error(server.get_scan_count))
        self.assertEqual([r.method for r in self.requests], ["POST", "GET", "GET"])

    def test_bearer_token_preserves_punctuation_and_padding(self):
        token = "aZ09-._~+/=="
        self.responses.clear()
        self.success({"AccessToken": token})
        self.success(PROFILE)
        self.result(server.get_profile)
        self.assertEqual(self.requests[-1].headers["Authorization"], f"Bearer {token}")

    def test_malformed_login_or_password_failure_never_retries(self):
        failures = [
            httpx.Response(401, text="sensitive"),
            httpx.Response(403, text="sensitive"),
            httpx.Response(200, text="sensitive"),
            httpx.Response(200, json=["sensitive"]),
            httpx.Response(
                200,
                json={
                    "IsSuccess": False,
                    "Data": "sensitive",
                    "ErrorMsg": "new user sensitive",
                },
            ),
            httpx.Response(200, json={"IsSuccess": "false", "Data": "sensitive"}),
        ]
        for data in (
            "sensitive",
            {},
            {"AccessToken": ""},
            {"AccessToken": "=="},
            {"AccessToken": "sensitive=middle"},
            {"AccessToken": "sensitive token"},
            {"AccessToken": "sensitive,other"},
            {"AccessToken": "sensitiveé"},
            {"AccessToken": "sensitive\r\nExtra: header"},
            {"AccessToken": "sensitive\n"},
            {"AccessToken": 5},
        ):
            failures.append(httpx.Response(200, json={"IsSuccess": True, "Data": data}))
        for failure in failures:
            with (
                self.subTest(status=failure.status_code),
                patch.object(server, "_client", None),
                self.assertNoLogs("inbody_api_mcp", level="DEBUG"),
            ):
                self.requests.clear()
                self.responses = [failure]
                self.error(server.get_profile)
                self.assertEqual(
                    [r.url.path for r in self.requests], ["/onboarding/login"]
                )

    def test_automatic_login_waits_after_bad_password(self):
        self.responses = [httpx.Response(401)]
        with patch("inbody_api_mcp.backend.monotonic", return_value=100) as clock:
            self.error(server.get_profile)
            self.error(server.get_profile)
            self.assertEqual(len(self.requests), 1)
            clock.return_value = 131
            self.success({"AccessToken": "replacement"})
            self.success(PROFILE)
            self.result(server.get_profile)
        self.assertEqual([r.method for r in self.requests], ["POST", "POST", "GET"])

    def test_auth_expiry_reauthenticates_once_and_reuses_replacement(self):
        self.responses.append(httpx.Response(401))
        self.success({"AccessToken": "replacement"})
        self.success(PROFILE)
        self.success([])
        with self.assertLogs("inbody_api_mcp.backend", level="WARNING") as logs:
            self.assertEqual(self.result(server.get_scan_count), {"scan_count": 123})
        self.assertEqual(len(logs.records), 1)
        self.result(server.list_scans)
        self.assertEqual(
            [r.headers.get("Authorization") for r in self.requests],
            [
                None,
                "Bearer sensitive-access",
                None,
                "Bearer replacement",
                "Bearer replacement",
            ],
        )
        self.assertEqual(self.requests[1].url, self.requests[3].url)

    def test_repeated_rejection_stops_after_one_retry(self):
        self.responses.append(
            httpx.Response(
                200, json={"IsSuccess": False, "ErrorMsg": "token expired sensitive"}
            )
        )
        self.success({"AccessToken": "replacement"})
        self.responses.append(httpx.Response(403, text="sensitive"))
        with self.assertLogs("inbody_api_mcp", level="DEBUG") as logs:
            self.error(server.list_scans)
        self.assertEqual(
            [record.levelname for record in logs.records], ["DEBUG", "WARNING", "DEBUG"]
        )
        for value in ("sensitive", "replacement", "example+plus@example.com"):
            self.assertNotIn(value, "\n".join(logs.output))
        self.assertEqual(
            [r.method for r in self.requests], ["POST", "GET", "POST", "GET"]
        )

    def test_relogin_failure_is_final(self):
        self.responses.extend([httpx.Response(401), httpx.Response(401)])
        with self.assertLogs("inbody_api_mcp.backend", level="DEBUG") as logs:
            self.error(server.get_profile)
        self.assertEqual([r.levelname for r in logs.records], ["DEBUG", "WARNING"])
        self.assertEqual([r.method for r in self.requests], ["POST", "GET", "POST"])

    def test_bad_reads_do_not_send_credentials_again(self):
        failures = [
            httpx.Response(429),
            httpx.Response(500, text="sensitive"),
            httpx.Response(200, json={"IsSuccess": False, "ErrorMsg": "Link expired"}),
            httpx.Response(200, json={"IsSuccess": False, "Data": "sensitive"}),
            httpx.Response(200, json={"IsSuccess": True, "Data": "sensitive"}),
            httpx.Response(200, json=None),
        ]
        self.responses.extend(failures)
        for _ in failures:
            self.error(server.get_profile)
        self.assertEqual(len(self.requests), len(failures) + 1)
        self.assertTrue(all(r.method == "GET" for r in self.requests[1:]))

    def test_invalid_shapes_are_safe(self):
        for tool, data in (
            (server.get_profile, []),
            (server.get_profile, {}),
            (server.get_scan_count, {"MeasureDataCount": "sensitive"}),
            (server.get_scan_count, {"MeasureDataCount": -1}),
            (server.list_scans, {}),
            (server.list_scans, ["sensitive"]),
            (server.list_scans, [{"DATETIMES": "sensitive"}]),
            (server.list_scans, [dict(H30, WT={"nested": "sensitive"})]),
        ):
            with self.subTest(tool=tool.__name__):
                self.success(data)
                self.error(tool)
