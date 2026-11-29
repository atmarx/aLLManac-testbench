# The testbench's compute service: run_python, in a sealed worker per call.
# The design and every limit are in compute/README.md; the walls are in sandbox.py.
#
# The same pinned base as the pricing service.
FROM python:3.12-slim@sha256:dddfd7e07f9d15aeeca61529320492139d21cac7f0070c00609243e51e4e0016

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    # matplotlib wants its config directory writable, and the root is read-only:
    # the font cache is built in the tmpfs once, by the fork server, at start.
    # Workers may read it (sandbox.read_paths) and not write it.
    MPLCONFIGDIR=/tmp/mpl \
    MPLBACKEND=Agg \
    OPENBLAS_NUM_THREADS=1 \
    OMP_NUM_THREADS=1 \
    MKL_NUM_THREADS=1

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
 # pip has no use at run time, and a program could read it.
 && pip uninstall -y pip setuptools wheel >/dev/null 2>&1 || true

COPY sandbox.py server.py store.py house.mplstyle ./
RUN useradd -r -u 10001 svc \
 # The script store's directory (store.py): a named volume takes this owner.
 && mkdir -m 700 /data && chown 10001 /data
USER 10001
EXPOSE 8080
CMD ["python", "server.py"]
