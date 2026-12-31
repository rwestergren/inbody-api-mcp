"""Exercise public client methods against a synthetic regional API."""

import json
import os
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import httpx

from inbody_api_mcp import InBodyClient, InBodyError, InBodyPlusClient, server

WORKERS = 8


def concurrent_calls(fn):
    start = threading.Barrier(WORKERS, timeout=5)

    def call(_):
        start.wait()
        return fn()

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        return list(pool.map(call, range(WORKERS)))


class ServerConcurrencyTests(unittest.TestCase):
    def test_lazy_client_is_a_singleton(self):
        with (
            patch.object(server, "_client", None),
            patch.object(server, "create_client", side_effect=object) as factory,
        ):
            clients = concurrent_calls(server._get_client)
        factory.assert_called_once_with()
        self.assertTrue(all(client is clients[0] for client in clients))


class PlusConcurrencyTests(unittest.TestCase):
    def test_first_reads_and_rejections_share_one_login_each(self):
        first_reads = threading.Barrier(WORKERS, timeout=5)
        logins = []

        def respond(request):
            if request.url.path == "/onboarding/login":
                token = f"fixture-token-{len(logins) + 1}"
                logins.append(token)
                data = {"AccessToken": token}
            else:
                self.assertEqual(request.url.path, "/setting/profile/current-info")
                if request.headers["Authorization"] == "Bearer fixture-token-1":
                    first_reads.wait()
                    return httpx.Response(401)
                self.assertEqual(
                    request.headers["Authorization"], "Bearer fixture-token-2"
                )
                data = {"MeasureDataCount": 2}
            return httpx.Response(200, json={"IsSuccess": True, "Data": data})

        with (
            patch.dict(
                os.environ,
                clear=True,
                INBODY_LOGIN_ID="test+plus@example.com",
                INBODY_LOGIN_PW="fixture-password",
            ),
            httpx.Client(
                base_url="https://plus.fixture.invalid",
                transport=httpx.MockTransport(respond),
                trust_env=False,
            ) as http,
            patch.object(httpx, "Client", return_value=http),
            self.assertLogs("inbody_api_mcp.backend", level="WARNING") as logs,
        ):
            client = InBodyPlusClient()
            self.assertEqual(concurrent_calls(client.get_scan_count), [2] * WORKERS)
        self.assertEqual(len(logins), 2)
        self.assertEqual(len(logs.records), 1)


class ClientConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(
            patch.dict(
                os.environ,
                INBODY_LOGIN_ID="2025550100",
                INBODY_LOGIN_PW="fixture-password",
                INBODY_COUNTRY_CODE="US",
                PYTHON_DOTENV_DISABLED="1",
            )
        )
        self.lock = threading.Lock()
        self.regions = self.logins = 0
        self.reads = []
        self.login_error = None
        self.reuse_token = False
        self.read_barrier = None
        self.reject_reads = 0
        self.rejection = 401
        self.enterContext(
            patch("inbody_api_mcp.client.COMMON_URL", "https://common.fixture.invalid")
        )
        transport = httpx.MockTransport(self.respond)
        http = self.enterContext(httpx.Client(transport=transport, trust_env=False))
        with patch.object(httpx, "Client", return_value=http):
            self.client = InBodyClient()

    def respond(self, request):
        path = request.url.path
        body = json.loads(request.content)
        if path == "/CommonAPI/GetCountryInfoV2":
            with self.lock:
                self.regions += 1
            region = {
                "Type": "API",
                "Code2": "US",
                "Number": "1",
                "Domain": "https://api.fixture.invalid",
            }
            return httpx.Response(200, json={"IsSuccess": True, "Data": [region]})

        self.assertEqual(request.url.host, "api.fixture.invalid")
        self.assertEqual(body["CountryCode"], "1")
        if path == "/V2/Main/GetLoginWithSyncDataPartV2":
            with self.lock:
                self.logins += 1
                session_id = 1 if self.reuse_token else self.logins
            self.assertEqual(body["LoginID"], "2025550100")
            self.assertEqual(body["LoginPW"], "fixture-password")
            if self.login_error:
                return httpx.Response(
                    self.login_error,
                    json={"IsSuccess": False, "ErrorMsg": "fixture-token rejected"},
                )
            return httpx.Response(
                200,
                json={
                    "IsSuccess": True,
                    "Token": f"fixture-token-{session_id}",
                    "Data": {"UID": f"fixture-uid-{session_id}"},
                },
            )

        if path in ("/V2/Main/GetUserInfo", "/V2/InBody/GetInBodyData"):
            self.assertEqual(body["uid"], "fixture-uid-1")
            self.assertEqual(request.headers["Authorization"], "Bearer fixture-token-1")
            row = (
                {"UID": body["uid"]}
                if path.endswith("GetUserInfo")
                else {"DATETIMES": "20000101000000"}
            )
            return httpx.Response(200, json={"IsSuccess": True, "Data": [row]})

        self.assertEqual(path, "/V2/InBody/GetInBodyDataTotalCount")
        with self.lock:
            self.reads.append((request.headers["Authorization"], body["UID"]))
            index = len(self.reads)
        if self.read_barrier and index <= WORKERS:
            self.read_barrier.wait()
        if index <= self.reject_reads:
            return httpx.Response(
                self.rejection,
                json={"IsSuccess": False, "ErrorMsg": "fixture-token expired"},
            )
        return httpx.Response(
            200, json={"IsSuccess": True, "Data": {"InBodyDataCount": 0}}
        )

    def test_tool_success_envelopes_share_one_session(self):
        with patch.object(server, "_client", self.client):
            profile = json.loads(server.get_profile())
            count = json.loads(server.get_scan_count())
            listing = json.loads(server.list_scans())
            result = json.loads(server.get_scan("20000101000000"))

        for envelope in (profile, count, listing, result):
            self.assertEqual(envelope["status"], "success")
        self.assertEqual(profile["profile"]["uid"], "fixture-uid-1")
        self.assertEqual(count["scan_count"], 0)
        self.assertEqual(listing["count"], 1)
        self.assertEqual(listing["scans"], [result["scan"]["summary"]])
        self.assertEqual(result["scan"]["datetime"], "2000-01-01T00:00:00")
        self.assertEqual((self.regions, self.logins), (1, 1))

    def test_invalid_country_returns_guidance_before_login(self):
        with (
            patch.dict(os.environ, INBODY_COUNTRY_CODE="fixture-unknown"),
            patch.object(server, "_client", self.client),
        ):
            result = json.loads(server.get_scan_count())
        self.assertEqual(result["status"], "error")
        self.assertIn("INBODY_COUNTRY_CODE", result["message"])
        self.assertNotIn("fixture-unknown", result["message"])
        self.assertEqual(self.logins, 0)

    def test_first_reads_share_one_login_and_run_concurrently(self):
        self.read_barrier = threading.Barrier(WORKERS, timeout=5)
        self.assertEqual(concurrent_calls(self.client.get_scan_count), [0] * WORKERS)
        self.assertEqual((self.regions, self.logins), (1, 1))
        self.assertEqual(
            self.reads, [("Bearer fixture-token-1", "fixture-uid-1")] * WORKERS
        )

    def check_renewal_burst(self, expected_session):
        self.reject_reads = WORKERS
        self.read_barrier = threading.Barrier(WORKERS, timeout=5)
        self.assertEqual(concurrent_calls(self.client.get_scan_count), [0] * WORKERS)
        self.assertEqual((self.regions, self.logins), (1, 2))
        self.assertEqual(
            self.reads,
            [("Bearer fixture-token-1", "fixture-uid-1")] * WORKERS
            + [expected_session] * WORKERS,
        )

    def test_stale_401_burst_causes_one_renewal(self):
        self.check_renewal_burst(("Bearer fixture-token-2", "fixture-uid-2"))

    def test_renewal_can_return_the_same_token(self):
        self.reuse_token = True
        self.check_renewal_burst(("Bearer fixture-token-1", "fixture-uid-1"))

    def assert_login_fails(self):
        with self.assertRaisesRegex(InBodyError, "^InBody authentication failed$"):
            self.client.get_scan_count()

    def test_failed_first_login_is_shared_and_recovers_after_backoff(self):
        self.login_error = 200
        with patch("inbody_api_mcp.backend.monotonic", return_value=100) as clock:
            concurrent_calls(self.assert_login_fails)
            self.assertEqual(self.logins, 1)
            self.assertEqual(self.reads, [])
            self.login_error = None
            clock.return_value = 131
            self.assertEqual(self.client.get_scan_count(), 0)
            self.assertEqual(self.logins, 2)

    def test_failed_renewal_is_shared_and_discards_rejected_session(self):
        self.client.login()
        self.login_error = 200
        self.reject_reads = WORKERS
        self.read_barrier = threading.Barrier(WORKERS, timeout=5)
        concurrent_calls(self.assert_login_fails)
        self.assert_login_fails()
        self.assertEqual((self.logins, len(self.reads)), (2, WORKERS))
        self.login_error = None
        self.client.login()
        self.assertEqual(self.client.uid, "fixture-uid-3")

    def test_http_password_rejection_is_not_retried(self):
        self.login_error = 401
        with self.assertRaises(httpx.HTTPStatusError):
            self.client.get_scan_count()
        self.assert_login_fails()
        self.assertEqual(self.logins, 1)
        self.assertEqual(self.reads, [])

    def test_403_is_retried_once(self):
        self.reject_reads = 1
        self.rejection = 403
        self.assertEqual(self.client.get_scan_count(), 0)
        self.assertEqual((self.logins, len(self.reads)), (2, 2))

    def test_repeated_http_rejection_is_bounded(self):
        self.reject_reads = 2
        with self.assertRaises(httpx.HTTPStatusError):
            self.client.get_scan_count()
        self.assertEqual((self.logins, len(self.reads)), (2, 2))

    def test_repeated_body_rejection_is_bounded(self):
        self.reject_reads = 2
        self.rejection = 200
        with self.assertRaisesRegex(InBodyError, "^InBody API request failed$"):
            self.client.get_scan_count()
        self.assertEqual((self.logins, len(self.reads)), (2, 2))

    def test_auth_logs_exclude_credentials_token_uid_and_upstream_errors(self):
        self.reject_reads = 1
        self.rejection = 200
        with self.assertLogs("inbody_api_mcp", level="DEBUG") as logs:
            self.assertEqual(self.client.get_scan_count(), 0)
            self.login_error = 200
            with self.assertRaises(InBodyError):
                self.client.login()
        self.assertNotIn("fixture-", "\n".join(logs.output))
        self.assertNotIn("2025550100", "\n".join(logs.output))
