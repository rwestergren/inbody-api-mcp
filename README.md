# inbody-api-mcp

<!-- mcp-name: io.github.rwestergren/inbody-api-mcp -->

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://opensource.org/licenses/MIT)
[![CI](https://github.com/rwestergren/inbody-api-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/rwestergren/inbody-api-mcp/actions/workflows/ci.yml)
[![Build Docker image](https://github.com/rwestergren/inbody-api-mcp/actions/workflows/docker.yml/badge.svg)](https://github.com/rwestergren/inbody-api-mcp/actions/workflows/docker.yml)
[![PyPI](https://img.shields.io/pypi/v/inbody-api-mcp.svg)](https://pypi.org/project/inbody-api-mcp/)

> **Hosted version for Claude.ai, ChatGPT, and Grok coming soon.** [**Join the waitlist →**](https://tally.so/r/A7WVge?ref=inbody-api-mcp)

An [MCP (Model Context Protocol)](https://modelcontextprotocol.io/)
server for [InBody](https://inbody.com/) and InBody+. It uses the mobile apps'
unofficial REST APIs to fetch your profile, scan history, and body-composition
metrics. Tool results can contain personal and health information. Only connect
clients you trust.

**Existing InBody users:** no configuration changes are required. Version 0.2.0
adds an opt-in `plus` backend for US InBody+ accounts with email/password login.

## Quick Start

### 1. Install [uv](https://docs.astral.sh/uv/)

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

### 2. Choose your service

Each server process uses one backend. It never tries the other service with
your credentials. Restart the server after changing settings. Replace the
examples below with your own details in a private environment or secret store.

**InBody (`legacy`, default):** use the phone number you registered with,
digits only, without the country code or `+`, and your InBody password.
`INBODY_COUNTRY_CODE` is the two-letter country code for regional routing.

```bash
export INBODY_BACKEND=legacy
export INBODY_LOGIN_ID="2025550100"
export INBODY_LOGIN_PW="your-inbody-password"
export INBODY_COUNTRY_CODE=US
```

**InBody+ (`plus`, US only):** use your full sign-in email, including any `+`
alias, and your InBody+ password. Never enter a password for Google or another
social sign-in provider here. Other regions are rejected before login.

```bash
export INBODY_BACKEND=plus
export INBODY_LOGIN_ID="example+inbody@example.com"
export INBODY_LOGIN_PW="your-inbody-plus-password"
export INBODY_COUNTRY_CODE=US             # default
export INBODY_TIME_ZONE=America/New_York  # optional, Plus only; IANA time zone
```

#### Switching from Google or another social sign-in provider

This MCP server requires a username (your email address) and an InBody+
password. It can't sign in through Google or other social providers. If you
use social sign-in, switch your **existing InBody+ account** to email and
password in the app so the server can access your scan history.

> After switching, use your new email and InBody+ password. If you sign in
> with Google, InBody+ treats you as a new user.

InBody+ requires a different email address. Choose one you can verify before
starting the switch:

- **Gmail:** Add `+inbody` before `@gmail.com`. For example, if you use
  `email@gmail.com`, enter `email+inbody@gmail.com`. Gmail delivers the
  verification email to your usual inbox. We tested this with one Gmail account.
- **Other providers:** Check whether your provider supports `+` aliases. If it
  doesn't, you may need to use a different email account entirely.

1. While signed in to the account with your scans, open **Settings → Manage
   Sign-In Info → Social Sign-In → Edit → Change to another email**.
2. Enter the new address. If InBody+ rejects an alias, use a different address
   you can access. Verify the address to switch sign-in methods, then set your
   InBody+ password before signing out.
3. Set `INBODY_LOGIN_ID` to the exact address you verified, including `+inbody`
   if you used it, and `INBODY_LOGIN_PW` to your new InBody+ password.

### 3. Configure your MCP client

`uvx` downloads and runs the published package on demand. Plus requires version
0.2.0 or newer. These examples show both services; set `INBODY_BACKEND` and the
matching login details for your account.

#### OpenCode (`opencode.json`)

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "inbody": {
      "type": "local",
      "command": ["uvx", "inbody-api-mcp"],
      "environment": {
        "INBODY_BACKEND": "{env:INBODY_BACKEND}",
        "INBODY_LOGIN_ID": "{env:INBODY_LOGIN_ID}",
        "INBODY_LOGIN_PW": "{env:INBODY_LOGIN_PW}",
        "INBODY_COUNTRY_CODE": "US"
      },
      "enabled": true
    }
  }
}
```

#### Claude Desktop (`claude_desktop_config.json`)

```json
{
  "mcpServers": {
    "inbody": {
      "command": "uvx",
      "args": ["inbody-api-mcp"],
      "env": {
        "INBODY_BACKEND": "plus",
        "INBODY_LOGIN_ID": "example+inbody@example.com",
        "INBODY_LOGIN_PW": "your-inbody-plus-password",
        "INBODY_COUNTRY_CODE": "US"
      }
    }
  }
}
```

### Run from a local checkout

Copy `.env.example` to `.env` and fill in one account. Keep `.env` private.
Existing environment variables take precedence. The server uses stdio; configure
your MCP client to launch it from this directory:

```bash
uv run --locked inbody-api-mcp
```

To run the synthetic offline tests:

```bash
uv run --locked python -m unittest discover -v
```

### Docker

Build from the checkout and use the same `.env` settings, without shell `export`
prefixes. The image wraps the stdio server with supergateway for Streamable HTTP.

```bash
docker build -t inbody-api-mcp .
docker run --rm --env-file .env -p 127.0.0.1:8080:8080 inbody-api-mcp
```

Connect to `http://127.0.0.1:8080/mcp`. The health endpoint is `/healthz`.
The gateway has no built-in account access control in this configuration. Keep it
on loopback or put it behind an authenticated proxy.

## Available Tools

All currently available tools are read-only.

| Tool | Description |
|------|-------------|
| `get_profile()` | Identity and baseline metrics. Missing profile weight is `null`. |
| `get_scan_count()` | Total scan count. InBody+ uses the profile's `MeasureDataCount`. |
| `list_scans(limit=20, offset=0)` | Newest-first summaries with weight, BMI, body fat, muscle mass, and equipment. |
| `get_scan(raw_datetime=None)` | Latest scan, or the scan matching a `raw_datetime` from `list_scans`. |

`raw_datetime` is the local measurement time (`YYYYMMDDHHMMSS`). Legacy detail
lookup searches the latest 100 scans. InBody+ fetches the full history for each
list or detail request and applies pagination locally. It skips malformed scans
and reports an error if a nonempty history has no usable scans. The profile's
scan count can therefore exceed the number of scans you can list.

InBody+ preserves the offset from `MeasuredAt` in `datetime` when available.
If any scan lacks an offset-aware `MeasuredAt`, the whole history sorts by
local time. For duplicate `raw_datetime` values, `get_scan` returns the newest
match, using `MeasuredAt` to break local-time ties. Exact ties keep API order.

Measurements use kilograms and centimeters. **InBody+ exposes only these mapped
scan fields**, including available `_MIN`/`_MAX` ranges for metrics:

- **BCA** (body composition): `WT`, `BFM`, `TBW`, and `EQUIP`.
- **MFA**: `BMI`, `SMM`, and `PBF`.
- **additional_metrics**: `InBodyScore`, `BMR`, `VFALevel`, `WHR`, `FFM`, `BFMI`,
  and `MeasurementSource`.

**IMP (impedance) is always `null` for InBody+**, regardless of device. Legacy
scans can include impedance. Total body water (`TBW`) was unavailable on the
H30 scans tested. A `null` value means unavailable, never zero.

## How It Works

- **Legacy** resolves the regional `*.lookinbody.com` host and phone code via
  `POST /CommonAPI/GetCountryInfoV2`, matching the ISO country and `Type=API`.
  It signs in with `POST /V2/Main/GetLoginWithSyncDataPartV2` and fetches
  profiles and scans via POST requests to the original Android API.
- **Plus** signs in at `https://plus.live.inbody.dev/onboarding/login` and uses
  `GET /setting/profile/current-info` and `GET /inbody-data/measure-data`.

Both clients sign in on demand and keep bearer access tokens in memory.
Concurrent requests share one login. An authentication rejection on a read
can trigger one new login and one retry. Failed logins are never retried
within the same call. Automatic sign-in pauses for 30 seconds after a failed
login. The connector does not use the unverified InBody+ refresh-token flow.

## Python API

Use `create_client()` to honor `INBODY_BACKEND`, or instantiate `InBodyClient`
(legacy) or `InBodyPlusClient` explicitly. Both raise `InBodyError` for service
and configuration errors.

```python
from inbody_api_mcp import create_client

client = create_client()

# Total number of scans
count = client.get_scan_count()

# Recent scans (newest first), paginated
scans = client.get_scans(number=20, index=0)
latest = client.get_scan()

# User profile
profile = client.get_user_info()
```

## License

MIT
