# The testbench's pricing service: the price report's math as MCP tools.
# No secrets, no model calls, nothing written to disk (server.py).
# Pinned like everything else; the same base as the platform's usage-mcp.
FROM python:3.12-slim@sha256:dddfd7e07f9d15aeeca61529320492139d21cac7f0070c00609243e51e4e0016
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# The math, its findings and the page (README.md says whose each is).
COPY pricing.py findings.json search.json report.html notice.py server.py ./
# The privacy notice lives at the repo's top, so compose hands the repo in as
# a second build context named "notice" (compose.yml), and only NOTICE.md
# comes from it.
COPY --from=notice NOTICE.md ./
RUN useradd -r -u 10001 svc
USER svc
EXPOSE 8080
CMD ["python", "server.py"]
