import asyncio
import os
from unittest.mock import patch

from inbody_api_mcp import InBodyError, create_client, server

from .support import ConnectorTest


class ServerTests(ConnectorTest):
    def test_read_only_tool_contracts(self):
        tools = asyncio.run(server.mcp.list_tools())
        signatures = {
            "get_profile": {},
            "get_scan_count": {},
            "list_scans": {"limit": 20, "offset": 0},
            "get_scan": {"raw_datetime": None},
        }
        self.assertEqual({t.name for t in tools}, set(signatures))
        for tool in tools:
            fields = tool.input_schema["properties"]
            self.assertEqual(
                {k: v["default"] for k, v in fields.items()}, signatures[tool.name]
            )
            self.assertTrue(tool.annotations.read_only_hint)
            self.assertTrue(tool.annotations.idempotent_hint)
            self.assertTrue(tool.annotations.open_world_hint)
            self.assertFalse(tool.annotations.destructive_hint)
        self.assertFalse(self.requests)

    def test_invalid_backend_and_region_fail_before_login(self):
        for backend, country in (("sensitive", "US"), ("", "US"), ("plus", "CA")):
            with self.subTest(backend=backend, country=country):
                os.environ.update(INBODY_BACKEND=backend, INBODY_COUNTRY_CODE=country)
                with self.assertRaises(InBodyError):
                    create_client()
                self.assertIn("INBODY_", self.error(server.get_profile))
        self.assertFalse(self.requests)

    def test_missing_or_mismatched_credentials_never_leave_process(self):
        for backend, login in (
            ("legacy", "test@example.com"),
            ("plus", "2025550100"),
            ("legacy", ""),
            ("plus", ""),
        ):
            with self.subTest(backend=backend), patch.object(server, "_client", None):
                os.environ.update(
                    INBODY_BACKEND=backend,
                    INBODY_LOGIN_ID=login,
                    INBODY_LOGIN_PW="sensitive-password",
                )
                self.assertIn("INBODY_LOGIN_ID", self.error(server.get_profile))
        self.assertFalse(self.requests)

    def test_unexpected_exceptions_log_only_the_type(self):
        for tool in (
            server.get_profile,
            server.get_scan_count,
            server.list_scans,
            server.get_scan,
        ):
            with (
                self.subTest(tool=tool.__name__),
                patch.object(server, "_get_client", side_effect=KeyError("sensitive")),
                self.assertLogs(server.__name__, "WARNING") as logs,
            ):
                self.assertEqual(self.error(tool), "InBody request failed.")
                self.assertEqual(logs.output, [f"WARNING:{server.__name__}:KeyError"])
                self.assertIsNone(logs.records[0].exc_info)
