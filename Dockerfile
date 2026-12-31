# InBody MCP image, wrapped with supergateway.
#
# Exposes the stdio MCP server over streamable-HTTP so it can be reverse-proxied
# or run as a standalone container:
#   - MCP streamable-HTTP on 0.0.0.0:$PORT at /mcp
#   - Health endpoint at /healthz
#   - stdio-speaking MCP process is spawned by supergateway as a child.
#
# Base: supercorp/supergateway:uvx (Alpine + Node 20 + uv).
# We install Python 3.14 via uv.

FROM supercorp/supergateway:uvx@sha256:2ffee900c18d8375096b392c8be15cd344535a05b753a5b182da227ab6306a15

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_INSTALL_DIR=/opt/uv-python \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PATH=/app/.venv/bin:$PATH \
    PORT=8080

WORKDIR /app

# The bundled Node SDK rejects 2025-11-25 requests after Python negotiates it.
RUN npm install --prefix /usr/local/lib/node_modules/supergateway \
    --no-save --no-audit --no-fund @modelcontextprotocol/sdk@1.30.0

RUN uv python install 3.14
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
# Install the locked runtime into /app/.venv and fail the build on import errors.
RUN uv sync --locked --no-dev --no-editable --python 3.14 \
    && python -c 'from inbody_api_mcp.server import main'

# supergateway wraps the stdio MCP; `docker run -p` remaps $PORT.
# --stateful enables Mcp-Session-Id semantics per the MCP streamable-HTTP spec.
# --sessionTimeout is generous so a forgotten session eventually self-heals.
ENTRYPOINT ["/bin/sh", "-c", "exec supergateway \
  --stdio 'inbody-api-mcp' \
  --outputTransport streamableHttp \
  --stateful \
  --streamableHttpPath /mcp \
  --healthEndpoint /healthz \
  --port \"${PORT}\" \
  --sessionTimeout 3600000 \
  --logLevel info"]
