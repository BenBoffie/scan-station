# Scan Station for Paperless-ngx, as a container: the browser version on the network, with a login.
# See "Run it in a container" in the README.
FROM python:3.13-slim

# SANE and its drivers (canon_dr, fujitsu, epson2 and the rest), plus sane-airscan for
# network scanners that speak eSCL or WSD, and zbar for splitting at barcode sheets.
RUN apt-get update \
 && apt-get install -y --no-install-recommends sane-utils libsane1 sane-airscan zbar-tools \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements-web.txt .
RUN pip install --no-cache-dir -r requirements-web.txt

COPY app.py scanners.py config.json LICENSE VERSION ./
COPY static ./static

# Runs as an ordinary user in the scanner and lp groups. If the scanner is refused
# (permission denied), see the README: the USB device's group on the host decides.
RUN groupadd -f scanner && groupadd -f lp \
 && useradd --uid 1000 --user-group --groups scanner,lp --no-create-home scanstation \
 && mkdir /data && chown scanstation:scanstation /data
USER scanstation

ENV SCANSTATION_HOST=0.0.0.0 \
    SCANSTATION_PORT=8765 \
    SCANSTATION_DATA=/data \
    PYTHONUNBUFFERED=1 \
    SANE_USB_WORKAROUND=1
# SANE_USB_WORKAROUND: on many servers' USB controllers (seen on a Synology NAS) a USB scanner
# answered only the first scanimage after switching on, then "Pipe error" until power-cycled.
VOLUME /data
EXPOSE 8765
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/api/health' % os.environ.get('SCANSTATION_PORT', '8765'), timeout=4)"

LABEL org.opencontainers.image.title="Scan Station for Paperless-ngx" \
      org.opencontainers.image.source="https://github.com/BenBoffie/scan-station" \
      org.opencontainers.image.licenses="MIT"
CMD ["python", "app.py"]
