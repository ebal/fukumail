# FukuMail. There is no upstream image for this app, so it builds on the
# official Python image; nothing else is installed on the host.
# Pinned by digest, so a rebuild of the same commit gets the same base; Dependabot
# (.github/dependabot.yml) proposes the new digest each week.
FROM python:3.15-slim@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    FUKUMAIL_CONFIG=/config/config.yaml \
    FUKUMAIL_DATA=/data \
    SQLITE_TMPDIR=/data \
    FORWARDED_ALLOW_IPS=127.0.0.1,::1,172.16.0.0/12

# SQLITE_TMPDIR: SQLite's temporary files (VACUUM builds a whole copy of the database) go
# to the data folder, not /tmp, which can be a small tmpfs counted against the memory limit.
# FORWARDED_ALLOW_IPS: the proxies whose X-Forwarded-For / -Proto FukuMail believes, as
# addresses or networks. The default is this container's loopback and Docker's own networks,
# which is where a reverse proxy on the host (or in another container) connects from. Never
# use "*": anyone could then pick the address the login rate limiter sees.

WORKDIR /app
# poppler-utils: pdftoppm/pdfinfo draw PDF pages for browsers without a PDF viewer
# (the attachment-preview plugin). The upgrade takes Debian's security fixes released
# since the base image was built.
RUN apt-get update \
 && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends poppler-utils \
 && rm -rf /var/lib/apt/lists/*
# Exact versions and hashes (scripts/lock.sh writes the lock from requirements.txt).
# Then pip goes: FukuMail never runs it, and it carries old copies of urllib3, msgpack
# and pkg_resources that image scanners rightly report. (The unit tests put it back
# with ensurepip.)
COPY app/requirements.lock .
RUN pip install --require-hashes --no-deps -r requirements.lock \
 && pip uninstall -y -q pip

COPY VERSION /app/VERSION
COPY app/fukumail /app/fukumail
COPY app/plugins /app/plugins
COPY app/static /app/static

# Not root, even when started without docker-compose.yml (which sets PUID:PGID): the same
# 1000:1000 as its default. An empty /data belongs to that user, for a run without a volume.
RUN mkdir -p /data && chown 1000:1000 /data
USER 1000:1000

EXPOSE 8780
CMD ["uvicorn", "fukumail.main:app", "--host", "0.0.0.0", "--port", "8780", \
     "--proxy-headers", "--no-server-header"]
