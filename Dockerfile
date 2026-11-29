FROM python:3.12-slim

WORKDIR /app

# Install system trust roots explicitly; TLS verification stays enabled.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl openssl \
    && update-ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Add pinned Russian Trusted CA roots for MOEX ISS HTTPS, failing closed
# if the authoritative download or SHA-256 certificate fingerprint differs.
COPY scripts/install_russian_trusted_ca.sh /tmp/install_russian_trusted_ca.sh
RUN sh /tmp/install_russian_trusted_ca.sh \
    && rm /tmp/install_russian_trusted_ca.sh

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Настройки пользователей сохраняются в /app/data
VOLUME /app/data

CMD ["python", "bot.py"]
