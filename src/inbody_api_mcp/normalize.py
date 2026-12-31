"""Adapt flat InBody+ data to the profile and scan fields used by the tools."""

from datetime import datetime
from typing import NamedTuple

from .backend import InBodyRequestError


def scan_count(value: object) -> int:
    if isinstance(value, str) and value.isdecimal() and len(value) < 20:
        value = int(value)
    if type(value) is not int or value < 0:
        raise InBodyRequestError("Invalid scan count.")
    return value


def find_scan(records: list[dict], raw_datetime: str | None) -> dict | None:
    if not records:
        return None
    if raw_datetime is None:
        return records[0]
    for record in records:
        if record.get("DATETIMES") == raw_datetime:
            return record
    raise InBodyRequestError(
        "No scan found with that raw_datetime. Use list_scans to find valid values."
    )


def _field(data: dict, key: str):
    value = data.get(key)
    if isinstance(value, (list, dict)):
        raise InBodyRequestError("Unexpected InBody+ field format.")
    return value


def plus_profile(data: dict) -> dict:
    if not data.get("UID"):
        raise InBodyRequestError("Invalid InBody+ profile.")
    fields = ("UID", "Name", "Gender", "Age", "Height", "Email")
    return {
        **{key: _field(data, key) for key in fields},
        "Birthday": _field(data, "BirthDay"),
        "Weight": _field(data, "Weight"),
    }


def _metrics(data: dict, *keys: str) -> dict:
    metrics = {}
    for key in keys:
        for suffix in ("", "_MIN", "_MAX"):
            name = key + suffix
            if name in data:
                metrics[name] = _field(data, name)
    return metrics


class PlusScan(NamedTuple):
    local: datetime
    measured: datetime | None
    record: dict


def _timestamp(value: object) -> datetime:
    # fromisoformat also accepts a date alone and invents a midnight time.
    if isinstance(value, str) and len(value) > 10:
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            pass
    raise InBodyRequestError("Invalid InBody+ measurement timestamp.")


def plus_scan(data: object) -> PlusScan:
    if not isinstance(data, dict):
        raise InBodyRequestError("Invalid InBody+ scan.")
    local = _timestamp(data.get("DATETIMES")).replace(tzinfo=None)
    measured_at = data.get("MeasuredAt")
    measured = None
    if measured_at not in (None, ""):
        timestamp = _timestamp(measured_at)
        if timestamp.tzinfo is not None:
            measured = timestamp

    record = {
        "DATETIMES": local.strftime("%Y%m%d%H%M%S"),
        "MeasuredAt": measured_at if measured else None,
        "BCA": {
            "TBW": None,
            **_metrics(data, "WT", "BFM", "TBW"),
            "EQUIP": _field(data, "Equip"),
        },
        "MFA": _metrics(data, "BMI", "SMM", "PBF"),
        "IMP": None,
        "additional_metrics": _metrics(
            data,
            "InBodyScore",
            "BMR",
            "VFALevel",
            "WHR",
            "FFM",
            "BFMI",
            "MeasurementSource",
        ),
    }
    return PlusScan(local, measured, record)
