# TerraZIM Multi-Region Builder Container (x86_64 / amd64 for remote build hosts & GCP Spot)
FROM --platform=linux/amd64 python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    GDAL_CACHEMAX=256 \
    GDAL_DISABLE_READDIR_ON_OPEN=EMPTY_DIR \
    CPL_VSIL_CURL_ALLOWED_EXTENSIONS=.tif \
    GDAL_HTTP_TIMEOUT=30 \
    GDAL_HTTP_MAX_RETRY=3 \
    GDAL_HTTP_RETRY_DELAY=2

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    libexpat1 \
    osmium-tool \
    tippecanoe \
    aria2 \
    sqlite3 \
    rclone \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install runtime Python geospatial & ZIM dependencies in a cacheable layer
RUN pip install --no-cache-dir \
    "rasterio>=1.3" \
    "shapely>=2.0" \
    "pyproj>=3.6" \
    "numpy>=1.26" \
    "mercantile>=1.2" \
    "pmtiles>=3.3" \
    "Pillow>=10.0" \
    "requests>=2.31" \
    "libzim>=3.6" \
    "blake3>=0.4" \
    "pyoxipng>=9.0" \
    "beautifulsoup4>=4.12" \
    "lxml>=5.0" \
    "click>=8.1" \
    "duckdb>=1.1" && \
    python3 -c "import duckdb; c = duckdb.connect(); c.execute('INSTALL httpfs; INSTALL spatial;')"

COPY pyproject.toml /app/pyproject.toml
COPY terrazim /app/terrazim

RUN pip install --no-cache-dir --no-deps .

# Prepare non-root runtime user, standard mount points, and deterministic entrypoint supporting both:
#   docker run ... terrazim-builder build-region ...
#   docker run ... terrazim-builder terrazim build-region ...
RUN groupadd --gid 10001 nosignal && \
    useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin nosignal && \
    mkdir -p /out /app/viewer_dist /tmp/terrazim_scratch && \
    chown -R nosignal:nosignal /app /out /tmp/terrazim_scratch && \
    printf '#!/bin/sh\nset -e\nif [ "$1" = "terrazim" ]; then shift; fi\nexec terrazim "$@"\n' > /usr/local/bin/terrazim-entrypoint && \
    chmod 0755 /usr/local/bin/terrazim-entrypoint

VOLUME ["/out"]

USER nosignal

ENTRYPOINT ["/usr/local/bin/terrazim-entrypoint"]
CMD ["--help"]
