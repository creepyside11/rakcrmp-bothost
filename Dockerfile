FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /opt/rakcrmp

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates lua5.4 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY . .
EXPOSE 3000
CMD ["python", "bothost.py"]
