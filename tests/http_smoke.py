"""Run inside the network-isolated gateway container with the expected version."""

import json
import sys
import time
from importlib.metadata import version

import httpx


def request(client: httpx.Client, method: str, params: dict, call_id: int) -> dict:
    response = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": call_id, "method": method, "params": params},
    ).raise_for_status()
    if method == "initialize":
        session = response.headers["Mcp-Session-Id"]
        assert session
        client.headers["Mcp-Session-Id"] = session

    if response.headers["content-type"].startswith("text/event-stream"):
        for line in response.iter_lines():
            if line.startswith("data:"):
                message = json.loads(line.removeprefix("data:"))
                if message.get("id") == call_id:
                    break
        else:
            raise AssertionError(f"No response to {method}")
    else:
        message = response.json()
    assert message["id"] == call_id and "error" not in message, method
    return message["result"]


def check_gateway(client: httpx.Client, expected_version: str) -> None:
    for _ in range(60):
        try:
            client.get("/healthz", timeout=1).raise_for_status()
            break
        except httpx.ConnectError:
            time.sleep(0.25)
    else:
        raise TimeoutError("Gateway did not become ready")

    client.headers["Accept"] = "application/json, text/event-stream"
    result = request(
        client,
        "initialize",
        {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "offline-smoke", "version": "1"},
        },
        1,
    )
    assert result["protocolVersion"] == "2025-11-25"
    assert result["serverInfo"]["name"] == "inbody"
    assert result["serverInfo"]["version"] == expected_version
    assert version("inbody-api-mcp") == expected_version
    client.headers["Mcp-Protocol-Version"] = result["protocolVersion"]
    notification = client.post(
        "/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}
    ).raise_for_status()
    assert notification.status_code == 202

    tools = request(client, "tools/list", {}, 2)["tools"]
    assert sorted(t["name"] for t in tools) == [
        "get_profile",
        "get_scan",
        "get_scan_count",
        "list_scans",
    ]
    for tool in tools:
        assert tool["description"].strip()
        assert tool["annotations"] == {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
            "openWorldHint": True,
        }
    print(f"InBody {expected_version}: Streamable HTTP 2025-11-25, four tools")


if __name__ == "__main__":
    with httpx.Client(
        base_url="http://127.0.0.1:8080", trust_env=False, timeout=10
    ) as client:
        check_gateway(client, sys.argv[1])
