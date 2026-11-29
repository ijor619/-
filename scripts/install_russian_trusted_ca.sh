#!/bin/sh
# Install only expected Russian Trusted CA certificates from the official
# Gosuslugi static domain. Fail closed if download or fingerprint validation fails.
set -eu

install_cert() {
    name="$1"
    expected="$2"
    source_url="https://gu-st.ru/content/lending/russian_trusted_${name}_ca_pem.crt"
    target="/usr/local/share/ca-certificates/russian_trusted_${name}_ca.crt"
    tmp="$(mktemp)"
    trap 'rm -f "$tmp"' EXIT
    curl --fail --location --silent --show-error --retry 2 --connect-timeout 10 --max-time 40 \
        "$source_url" -o "$tmp"
    # Reject HTML errors, malformed certificates, wrong CA, and changed certs.
    openssl x509 -in "$tmp" -noout >/dev/null
    actual="$(openssl x509 -in "$tmp" -noout -fingerprint -sha256 | cut -d= -f2 | tr -d ':' | tr '[:lower:]' '[:upper:]')"
    if [ "$actual" != "$expected" ]; then
        echo "Unexpected fingerprint for $source_url: $actual" >&2
        echo "Expected: $expected. Review official certificates before updating pin." >&2
        exit 1
    fi
    openssl x509 -in "$tmp" -noout -checkend 0 >/dev/null
    cp "$tmp" "$target"
    rm -f "$tmp"
    trap - EXIT
}

# These certificate pins must be reviewed against the independently
# authenticated official Gosuslugi root/intermediate certificates.
install_cert root D26D2D0231B7C39F92CC738512BA54103519E4405D68B5BD703E9788CA8ECF31
install_cert sub BBBDE2103E790B999EC62BD03CF625A5A2E7C316E10AFE6A490EEDEAD8B3FD9B
update-ca-certificates
