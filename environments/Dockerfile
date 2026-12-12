# Full Mathlib environment image for Minerva.
#
# Build from the repository root (the build context is the repository):
#   docker build -f environments/Dockerfile -t minerva:mathlib .
#
# The image installs Mathlib's oleans into the Lean toolchain prefix and starts
# the server with the Mathlib manifest, so environment() advertises Mathlib and
# environment_id is derived from the toolchain version plus that manifest.
FROM leanprover/lean4:v4.36.0

ARG MATHLIB_REF=v4.36.0
ENV MATHLIB_REF=${MATHLIB_REF} \
    DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        ca-certificates curl git python3 python3-venv \
 && rm -rf /var/lib/apt/lists/*

COPY environments/build-mathlib-environment.sh /opt/minerva/environments/build-mathlib-environment.sh
RUN chmod +x /opt/minerva/environments/build-mathlib-environment.sh \
 && /opt/minerva/environments/build-mathlib-environment.sh /opt/mathlib

COPY . /opt/minerva
RUN python3 -m venv /opt/minerva-venv \
 && /opt/minerva-venv/bin/pip install --no-cache-dir /opt/minerva

ENV MINERVA_LEAN_BIN=lean \
    MINERVA_ENVIRONMENT_MANIFEST=/opt/minerva/environments/mathlib.json \
    MINERVA_HOST=0.0.0.0 \
    MINERVA_PORT=8000 \
    MINERVA_CACHE_DIR=/var/cache/minerva

RUN mkdir -p /var/cache/minerva
VOLUME ["/var/cache/minerva"]
EXPOSE 8000

# MINERVA_TOKEN must be supplied at run time; the development default is not a
# deployment credential.
CMD ["/opt/minerva-venv/bin/minerva"]
