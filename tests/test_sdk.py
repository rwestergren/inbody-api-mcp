"""Offline MCP 2 metadata, stdio, and tool contract checks."""

import inspect
import json
import subprocess
import sys
import unittest
from functools import partial
from importlib.metadata import PackageNotFoundError, version
from unittest.mock import patch

from mcp import Client, StdioServerParameters
from mcp.types import ToolAnnotations

from inbody_api_mcp import InBodyError, server
from inbody_api_mcp.normalize import find_scan

EMPTY_ENV = {
    "INBODY_LOGIN_ID": "",
    "INBODY_LOGIN_PW": "",
    "INBODY_COUNTRY_CODE": "US",
    "PYTHON_DOTENV_DISABLED": "1",
}


class SDKTests(unittest.TestCase):
    def test_server_version_matches_installed_package(self):
        self.assertEqual(server._server_version(), version("inbody-api-mcp"))

    def test_missing_package_version_has_fallback(self):
        with patch.object(server, "version", side_effect=PackageNotFoundError):
            self.assertEqual(server._server_version(), "0+unknown")

    def test_import_without_credentials_or_network(self):
        code = """
from unittest.mock import patch
with patch('socket.socket.connect', side_effect=AssertionError('network')) as connect:
    from inbody_api_mcp import server
    assert server._client is None
    connect.assert_not_called()
"""
        result = subprocess.run(
            [sys.executable, "-I", "-c", code],
            check=False,
            env=EMPTY_ENV,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_public_tool_signatures(self):
        signatures = {
            server.get_profile: "() -> str",
            server.get_scan_count: "() -> str",
            server.list_scans: "(limit: int = 20, offset: int = 0) -> str",
            server.get_scan: "(raw_datetime: str | None = None) -> str",
        }
        for tool, expected in signatures.items():
            self.assertEqual(str(inspect.signature(tool)), expected)

    def test_missing_scan_gives_actionable_error(self):
        with patch.object(server, "_get_client") as get_client:
            get_client.return_value.get_scan.side_effect = partial(
                find_scan, [{"DATETIMES": "20000101000000"}]
            )
            result = json.loads(server.get_scan("unknown"))
        self.assertEqual(result["status"], "error")
        self.assertIn("list_scans", result["message"])
        self.assertNotIn("unknown", result["message"])

    def test_untrusted_errors_are_redacted(self):
        for kind in (ValueError, InBodyError, RuntimeError):
            envelope = json.loads(server._err(kind("sensitive upstream response")))
            self.assertEqual(envelope["status"], "error")
            self.assertNotIn("sensitive", envelope["message"])


class StdioTests(unittest.IsolatedAsyncioTestCase):
    async def test_identity_tools_and_missing_credentials_on_wire(self):
        parameters = StdioServerParameters(
            command=sys.executable,
            args=["-I", "-m", "inbody_api_mcp.server"],
            env=EMPTY_ENV,
        )
        async with Client(parameters, mode="legacy", read_timeout_seconds=15) as client:
            info = client.server_info
            protocol = client.protocol_version
            listing = await client.list_tools()
            result = await client.call_tool("get_scan_count", {})

        self.assertEqual(info.name, "inbody")
        self.assertEqual(info.version, version("inbody-api-mcp"))
        self.assertEqual(protocol, "2025-11-25")
        error = json.loads(result.content[0].text)
        self.assertEqual(error["status"], "error")
        self.assertIn("INBODY_LOGIN_ID", error["message"])
        self.assertIn("INBODY_LOGIN_PW", error["message"])

        inputs = {
            "get_profile": {},
            "get_scan_count": {},
            "list_scans": {
                "limit": {"type": "integer", "default": 20},
                "offset": {"type": "integer", "default": 0},
            },
            "get_scan": {
                "raw_datetime": {
                    "anyOf": [{"type": "string"}, {"type": "null"}],
                    "default": None,
                }
            },
        }
        self.assertCountEqual([t.name for t in listing.tools], list(inputs))
        for tool in listing.tools:
            with self.subTest(tool=tool.name):
                self.assertTrue(tool.description and tool.description.strip())
                self.assertIsInstance(tool.annotations, ToolAnnotations)
                self.assertIs(tool.annotations.read_only_hint, True)
                self.assertIs(tool.annotations.destructive_hint, False)
                self.assertIs(tool.annotations.idempotent_hint, True)
                self.assertIs(tool.annotations.open_world_hint, True)
                self.assertEqual(tool.input_schema["type"], "object")
                self.assertEqual(tool.input_schema.get("required", []), [])
                self.assertEqual(tool.input_schema["properties"], inputs[tool.name])
