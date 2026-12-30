# syntax=docker/dockerfile:1
# docs/DOCKER.md explains how to use this. Targets: `plain` (the default) and `browser` (with Chromium, much larger).
FROM python:3.13-slim-trixie AS base
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl git jq less openssh-client procps tini tzdata \
  && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml docker/needs.py /tmp/needs/
RUN python /tmp/needs/needs.py embeddings | pip install --no-cache-dir --root-user-action=ignore --disable-pip-version-check -r /dev/stdin
RUN ln -s /opt/castellan/docker/castellan /usr/local/bin/castellan \
  && useradd --uid 1000 --home-dir /data/home --no-create-home --shell /bin/bash castellan \
  && install -d -o castellan -g castellan /data /data/home /data/castellan
ENV HOME=/data/home PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/data/home/.local/bin PYTHONUNBUFFERED=1
WORKDIR /data
USER castellan
VOLUME /data
EXPOSE 8787
HEALTHCHECK --interval=30s --timeout=5s --start-period=90s --start-interval=2s --retries=3 CMD ["curl", "-fsS", "-o", "/dev/null", "http://127.0.0.1:8787/api/session"]
ENTRYPOINT ["tini", "--", "castellan"]
CMD ["serve"]

FROM base AS base-browser
USER root
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/browsers
RUN python /tmp/needs/needs.py --only browser | pip install --no-cache-dir --root-user-action=ignore --disable-pip-version-check -r /dev/stdin \
  && apt-get update && apt-get install -y --no-install-recommends libatomic1 \
  && python -m playwright install --with-deps --only-shell chromium && rm -rf /var/lib/apt/lists/*
USER castellan

# The program belongs to root and the agent does not run as root, so the agent cannot change it.
FROM base AS program
USER root
ARG CASTELLAN_COMMIT=""
COPY . /opt/castellan
RUN echo "export CASTELLAN_COMMIT=${CASTELLAN_COMMIT}" > /opt/castellan/docker/image.env && python -m compileall -q /opt/castellan/castellan

FROM base-browser AS browser
COPY --from=program /opt/castellan /opt/castellan

FROM base AS plain
COPY --from=program /opt/castellan /opt/castellan
