FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /opt/rakcrmp

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates lua5.4 \
    && rm -rf /var/lib/apt/lists/*

RUN set -eu; \
    version=1.14.7; \
    arch="$(dpkg --print-architecture)"; \
    case "$arch" in \
        amd64) sha256=f75e976ec0159c7d4734708d66247303a3f5c923614aa37c5764bfd82e57b97a ;; \
        arm64) sha256=281d1ac13395622b14c79db146403fdae6d16b1eb7ac421dfbc29e55a6e0d54a ;; \
        *) echo "Unsupported sing-box architecture: $arch" >&2; exit 1 ;; \
    esac; \
    release="sing-box-${version}-linux-${arch}"; \
    tmp_dir="$(mktemp -d)"; \
    trap 'rm -rf "$tmp_dir"' EXIT; \
    archive="$tmp_dir/$release.tar.gz"; \
    python -c 'import socket, sys; from urllib.request import urlretrieve; socket.setdefaulttimeout(30); urlretrieve(sys.argv[1], sys.argv[2])' \
        "https://github.com/SagerNet/sing-box/releases/download/v${version}/$release.tar.gz" "$archive"; \
    echo "$sha256  $archive" | sha256sum -c -; \
    tar -xzf "$archive" -C "$tmp_dir" "$release/sing-box"; \
    install -m 0755 "$tmp_dir/$release/sing-box" /usr/local/bin/sing-box; \
    sing-box version

COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY . .
EXPOSE 3000
CMD ["python", "bothost.py"]
