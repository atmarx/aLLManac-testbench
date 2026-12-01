# The testbench's web service (web_search, read_page, weather) and its egress proxy, one
# image, two commands: server.py, and egress.py (compose.yml).  README.md here
# has the design.
FROM python:3.12-slim@sha256:dddfd7e07f9d15aeeca61529320492139d21cac7f0070c00609243e51e4e0016

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
 && pip uninstall -y pip setuptools wheel >/dev/null 2>&1 || true

COPY server.py pages.py weather.py zcta.tsv.gz egress.py ./
RUN useradd -r -u 10001 svc
USER 10001
EXPOSE 8080
CMD ["python", "server.py"]
