import json
import os

import httpx

from inbody_api_mcp import InBodyClient, InBodyError, client, server

from .support import ConnectorTest

HOST = "https://region.lookinbody.com"
SCAN = {
    "DATETIMES": "20250203140506",
    "BCA": {"WT": 72, "BFM": 18, "TBW": 37, "EQUIP": "Test"},
    "MFA": {"BMI": 24, "PBF": 25, "SMM": 27, "BMI_MAX": 25},
    "IMP": {"RA": 450},
    "Other": "ignored",
}
SUMMARY = {
    "datetime": "2025-02-03T14:05:06",
    "raw_datetime": "20250203140506",
    "weight_kg": 72,
    "bmi": 24,
    "percent_body_fat": 25,
    "skeletal_muscle_mass_kg": 27,
    "body_fat_mass_kg": 18,
    "total_body_water_kg": 37,
    "equipment": "Test",
}


class LegacyTests(ConnectorTest):
    def setUp(self):
        super().setUp()
        os.environ.update(INBODY_LOGIN_ID="2025550100", INBODY_LOGIN_PW="test-only")
        self.success(
            [
                {"Type": "API", "Code2": "CA", "Number": "1", "Domain": "wrong"},
                {"Type": "WEB", "Code2": "US", "Number": "1", "Domain": "wrong"},
                {"Type": "API", "Code2": "US", "Number": 1, "Domain": HOST + "/"},
            ]
        )
        self.success({"UID": "user-1"}, Token="test-token", RefreshToken="refresh")

    def test_default_routing_login_and_profile(self):
        self.assertIs(InBodyClient, client.InBodyClient)
        self.assertIs(InBodyError, client.InBodyError)
        self.success(
            [
                {
                    "UID": "user-1",
                    "Name": "Example",
                    "Gender": "F",
                    "Age": 25,
                    "Birthday": "2000-01-01",
                    "Height": 173,
                    "Weight": 72,
                    "Email": "test@example.com",
                }
            ]
        )
        self.assertEqual(
            self.result(server.get_profile),
            {
                "profile": {
                    "uid": "user-1",
                    "name": "Example",
                    "gender": "F",
                    "age": 25,
                    "birthday": "2000-01-01",
                    "height_cm": 173,
                    "weight_kg": 72,
                    "email": "test@example.com",
                }
            },
        )
        self.assertIsInstance(server._get_client(), InBodyClient)
        self.success({"InBodyDataCount": "120"})
        self.assertEqual(self.result(server.get_scan_count), {"scan_count": 120})
        self.assertEqual(
            [str(r.url) for r in self.requests],
            [
                "https://appapicommon.lookinbody.com/CommonAPI/GetCountryInfoV2",
                HOST + "/V2/Main/GetLoginWithSyncDataPartV2",
                HOST + "/V2/Main/GetUserInfo",
                HOST + "/V2/InBody/GetInBodyDataTotalCount",
            ],
        )
        self.assertTrue(all(r.method == "POST" for r in self.requests))
        country, login, profile, count = [json.loads(r.content) for r in self.requests]
        self.assertEqual(country["CountryCode"], "")
        self.assertEqual(login["CountryCode"], "1")
        self.assertEqual(login["LoginID"], "2025550100")
        self.assertEqual(login["LoginPW"], "test-only")
        self.assertEqual(login["SyncDatetime"], "1990-01-01 11:11:11")
        self.assertEqual(profile["uid"], "user-1")
        self.assertEqual(count["UID"], "user-1")
        for request in self.requests[2:]:
            self.assertEqual(request.headers["Authorization"], "Bearer test-token")

    def test_list_and_detail(self):
        self.success([SCAN])
        self.assertEqual(
            self.result(server.list_scans, limit=3, offset=7),
            {"count": 1, "scans": [SUMMARY]},
        )
        read = self.requests[-1]
        self.assertEqual(str(read.url), HOST + "/V2/InBody/GetInBodyData")
        payload = json.loads(read.content)
        self.assertEqual(payload["NumberPerData"], "3")
        self.assertEqual(payload["CurrentIndex"], "7")
        self.success([{"DATETIMES": "20250405120000"}, SCAN])
        self.assertEqual(
            self.result(server.get_scan, raw_datetime="20250203140506"),
            {
                "scan": {
                    "datetime": SUMMARY["datetime"],
                    "raw_datetime": SUMMARY["raw_datetime"],
                    "summary": SUMMARY,
                    "BCA": SCAN["BCA"],
                    "MFA": SCAN["MFA"],
                    "IMP": SCAN["IMP"],
                }
            },
        )
        self.assertEqual(json.loads(self.requests[-1].content)["NumberPerData"], "100")

    def test_empty_and_missing(self):
        self.success([])
        self.assertEqual(
            self.result(server.get_scan), {"scan": None, "note": "No scans found."}
        )
        self.success([SCAN])
        error = self.error(server.get_scan, raw_datetime="20250101000000")
        self.assertIn("No scan found", error)

    def test_failed_login_does_not_leak_or_retry(self):
        self.responses[1] = httpx.Response(
            200,
            json={
                "IsSuccess": False,
                "ErrorMsg": "sensitive login details",
                "Data": {"UID": "sensitive-user"},
            },
        )
        with self.assertLogs("inbody_api_mcp", level="DEBUG") as logs:
            self.error(server.get_profile)
        self.assertEqual(
            logs.output,
            ["DEBUG:inbody_api_mcp.client:Resolved regional InBody API host"],
        )
        self.assertEqual(len(self.requests), 2)

    def test_expired_session_recovers_without_logging_secrets(self):
        os.environ["INBODY_BACKEND"] = "legacy"
        self.responses.append(
            httpx.Response(
                200, json={"IsSuccess": False, "ErrorMsg": "expired token sensitive"}
            )
        )
        self.success({"UID": "user-1"}, Token="replacement")
        self.success({"InBodyDataCount": 2})
        with self.assertLogs("inbody_api_mcp", level="DEBUG") as logs:
            self.assertEqual(self.result(server.get_scan_count), {"scan_count": 2})
        self.assertEqual(
            logs.output,
            [
                "DEBUG:inbody_api_mcp.client:Resolved regional InBody API host",
                "DEBUG:inbody_api_mcp.backend:InBody login successful",
                "WARNING:inbody_api_mcp.backend:InBody authentication rejected; re-authenticating",
                "DEBUG:inbody_api_mcp.backend:InBody login successful",
            ],
        )
        self.assertEqual(len(self.requests), 5)
        self.assertEqual(
            self.requests[-1].headers["Authorization"], "Bearer replacement"
        )

    def test_rejected_reads_renew_once_and_retry_with_new_token(self):
        client = InBodyClient()
        client.login()
        token = "test-token"
        for reason in (
            401,
            403,
            "expired",
            "Authentication required",
            "Token not valid",
            "Token is null",
        ):
            with (
                self.subTest(reason=reason),
                self.assertLogs("inbody_api_mcp", "WARNING"),
            ):
                self.requests.clear()
                rejection = (
                    httpx.Response(reason)
                    if isinstance(reason, int)
                    else httpx.Response(
                        200, json={"IsSuccess": False, "ErrorMsg": reason}
                    )
                )
                self.responses = [rejection]
                renewed = f"{token}-new"
                self.success({"UID": "user-1"}, Token=renewed)
                self.success({"InBodyDataCount": 2})
                self.assertEqual(client.get_scan_count(), 2)
                read, login, retry = self.requests
                self.assertEqual(login.url.path, "/V2/Main/GetLoginWithSyncDataPartV2")
                self.assertEqual(read.url, retry.url)
                self.assertEqual(read.content, retry.content)
                self.assertEqual(read.headers["Authorization"], f"Bearer {token}")
                self.assertEqual(retry.headers["Authorization"], f"Bearer {renewed}")
                token = renewed

    def test_second_http_rejection_is_final_and_clears_session(self):
        self.responses.append(httpx.Response(401))
        self.success({"UID": "user-1"}, Token="rejected")
        self.responses.append(httpx.Response(403))
        with self.assertLogs("inbody_api_mcp", "WARNING"):
            self.assertIn("authentication rejected", self.error(server.get_scan_count))
        self.assertEqual(len(self.requests), 5)

        self.success({"UID": "user-1"}, Token="fresh")
        self.success({"InBodyDataCount": 2})
        self.assertEqual(self.result(server.get_scan_count), {"scan_count": 2})
        self.assertEqual(self.requests[-1].headers["Authorization"], "Bearer fresh")

    def test_rejected_relogin_is_never_retried(self):
        self.responses.extend([httpx.Response(403), httpx.Response(401)])
        with self.assertLogs("inbody_api_mcp", "WARNING"):
            self.assertIn("login failed", self.error(server.get_scan_count))
        self.assertEqual(len(self.requests), 4)
