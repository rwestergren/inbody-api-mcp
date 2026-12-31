"""MCP server for InBody and InBody+ body composition data."""

import json
import logging
import threading
from collections.abc import Callable
from datetime import datetime
from functools import wraps
from importlib.metadata import PackageNotFoundError, version

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from .backend import Backend, InBodyConfigError, InBodyRequestError, create_client

logger = logging.getLogger(__name__)


def _server_version() -> str:
    try:
        return version("inbody-api-mcp")
    except PackageNotFoundError:
        return "0+unknown"


mcp = MCPServer(
    "inbody",
    version=_server_version(),
    instructions=(
        "These tools access one InBody or InBody+ account. Use get_profile for "
        "baseline metrics, get_scan_count for the total number of scans, and "
        "list_scans for summaries, newest first. Pass a listed raw_datetime to "
        "get_scan for details. Metrics vary by device and service. Null means "
        "unavailable."
    ),
)

_client: Backend | None = None
_client_lock = threading.Lock()


def _get_client() -> Backend:
    global _client
    with _client_lock:
        if _client is None:
            _client = create_client()
        return _client


def _ok(data: dict) -> str:
    return json.dumps({"status": "success", **data}, indent=2)


def _err(e: Exception) -> str:
    if isinstance(e, (InBodyConfigError, InBodyRequestError)):
        msg = str(e)
    else:
        logger.warning(type(e).__name__)
        msg = "InBody request failed."
    return json.dumps({"status": "error", "message": msg})


def _redact_errors[**P](tool: Callable[P, str]) -> Callable[P, str]:
    @wraps(tool)
    def wrapped(*args: P.args, **kwargs: P.kwargs) -> str:
        try:
            return tool(*args, **kwargs)
        # Unexpected errors can contain credentials or health data.
        except Exception as e:  # noqa: BLE001
            return _err(e)

    return wrapped


def _fmt_datetime(raw: str | None) -> str | None:
    """Format an InBody DATETIMES string (YYYYMMDDHHMMSS) as ISO 8601."""
    if not raw or len(raw) < 14:
        return raw
    try:
        return datetime.strptime(raw[:14], "%Y%m%d%H%M%S").isoformat()
    except ValueError:
        return raw


def _scan_summary(record: dict) -> dict:
    """Slim a raw scan record down to the most useful headline metrics."""
    bca = record.get("BCA") or {}
    mfa = record.get("MFA") or {}
    return {
        "datetime": record.get("MeasuredAt") or _fmt_datetime(record.get("DATETIMES")),
        "raw_datetime": record.get("DATETIMES"),
        "weight_kg": bca.get("WT"),
        "bmi": mfa.get("BMI"),
        "percent_body_fat": mfa.get("PBF"),
        "skeletal_muscle_mass_kg": mfa.get("SMM"),
        "body_fat_mass_kg": bca.get("BFM"),
        "total_body_water_kg": bca.get("TBW"),
        "equipment": bca.get("EQUIP"),
    }


# ------------------------------------------------------------------
# Tools
# ------------------------------------------------------------------

_READONLY = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=True,
)


@mcp.tool(annotations=_READONLY)
@_redact_errors
def get_profile() -> str:
    """Get the InBody or InBody+ user profile.

    Returns identity and baseline body metrics (name, gender, age, height,
    weight, email). InBody+ can omit profile weight; use list_scans for measured weight.
    """
    client = _get_client()
    info = client.get_user_info()
    return _ok(
        {
            "profile": {
                "uid": info.get("UID"),
                "name": info.get("Name"),
                "gender": info.get("Gender"),
                "age": info.get("Age"),
                "birthday": info.get("Birthday"),
                "height_cm": info.get("Height"),
                "weight_kg": info.get("Weight"),
                "email": info.get("Email"),
            }
        }
    )


@mcp.tool(annotations=_READONLY)
@_redact_errors
def get_scan_count() -> str:
    """Get the total number of InBody scans available for the account."""
    client = _get_client()
    count = client.get_scan_count()
    return _ok({"scan_count": count})


@mcp.tool(annotations=_READONLY)
@_redact_errors
def list_scans(limit: int = 20, offset: int = 0) -> str:
    """List InBody scans with headline metrics, newest first.

    Returns a slim summary per scan (date, weight, BMI, %body fat, skeletal
    muscle mass, body fat mass, total body water, equipment). Unavailable values
    are null. Pass raw_datetime to get_scan for details. InBody+ pages locally.

    Args:
        limit: Maximum number of scans to return (default 20).
        offset: Pagination offset into the scan history (default 0).
    """
    client = _get_client()
    records = client.get_scans(number=limit, index=offset)
    scans = [_scan_summary(r) for r in records]
    return _ok({"count": len(scans), "scans": scans})


@mcp.tool(annotations=_READONLY)
@_redact_errors
def get_scan(raw_datetime: str | None = None) -> str:
    """Get the available metrics for a single InBody or InBody+ scan.

    Returns BCA (body composition), MFA (BMI/%fat/muscle with normal ranges),
    and IMP (impedance). InBody+ exposes only mapped fields in BCA, MFA, and
    additional_metrics. IMP is always null for InBody+, regardless of device.

    Args:
        raw_datetime: The scan's raw DATETIMES value (YYYYMMDDHHMMSS) from
            list_scans. Defaults to the most recent scan. Legacy lookup searches
            the latest 100 scans; InBody+ returns the newest matching scan
            across the entire history.
    """
    client = _get_client()
    record = client.get_scan(raw_datetime)
    if record is None:
        return _ok({"scan": None, "note": "No scans found."})

    summary = _scan_summary(record)
    scan = {
        "datetime": summary["datetime"],
        "raw_datetime": summary["raw_datetime"],
        "summary": summary,
        "BCA": record.get("BCA"),
        "MFA": record.get("MFA"),
        "IMP": record.get("IMP"),
    }
    if "additional_metrics" in record:
        scan["additional_metrics"] = record["additional_metrics"]
    return _ok({"scan": scan})


# ------------------------------------------------------------------
# Entry point
# ------------------------------------------------------------------


def main() -> None:
    """Run the MCP server over stdio.

    stdio is the only supported transport. The Docker image wraps this stdio
    process with supergateway to expose streamable-HTTP; local clients spawn it
    directly via uvx/uv.
    """
    # Load .env for local development. No-op if the file is missing.
    # override=False keeps real environment variables (Docker, systemd, MCP
    # client `env` blocks, etc.) authoritative over .env.
    from dotenv import find_dotenv, load_dotenv

    dotenv_path = find_dotenv(usecwd=True)
    if dotenv_path:
        load_dotenv(dotenv_path, override=False)

    logging.getLogger("httpx").setLevel(logging.WARNING)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
