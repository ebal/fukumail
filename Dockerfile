# Halcyon webmail. There is no upstream image for this app, so it builds on the
# official Python image; nothing else is installed on the host.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HALCYON_CONFIG=/config/config.yaml \
    HALCYON_DATA=/data

WORKDIR /app
# poppler-utils: pdftoppm/pdfinfo draw PDF pages for browsers without a PDF viewer
# (the attachment-preview plugin).
RUN apt-get update \
 && apt-get install -y --no-install-recommends poppler-utils \
 && rm -rf /var/lib/apt/lists/*
COPY app/requirements.txt .
RUN pip install -r requirements.txt

COPY VERSION /app/VERSION
COPY app/halcyon /app/halcyon
COPY app/plugins /app/plugins
COPY app/static /app/static

EXPOSE 8780
CMD ["uvicorn", "halcyon.main:app", "--host", "0.0.0.0", "--port", "8780", \
     "--proxy-headers", "--forwarded-allow-ips", "*", "--no-server-header"]
