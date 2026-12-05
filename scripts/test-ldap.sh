#!/usr/bin/env bash
# Start or stop a disposable OpenLDAP with TLS for the ldap group source tests (spec 1.12).
#
#   eval "$(scripts/test-ldap.sh start)"   # exports PGR_TEST_LDAP_URL and PGR_TEST_LDAP_CA
#   scripts/test-ldap.sh stop
#
# A throwaway CA signs a certificate for localhost; the directory is loaded from
# tests/ldap/seed.ldif. As scripts/test-db.sh, it runs on the host network with only the
# caller's UID, mapped to the image's user 1001 and group 0, whom its configuration ACL
# expects; so it works with rootless podman on lxplus.
set -euo pipefail

NAME=${PGR_TEST_LDAP_CONTAINER:-pgr-test-ldap}
PORT=${PGR_TEST_LDAP_PORT:-51389}
TLS_PORT=${PGR_TEST_LDAP_TLS_PORT:-51636}
IMAGE=${PGR_TEST_LDAP_IMAGE:-docker.io/bitnamilegacy/openldap:2.6.10}
ENGINE=${CONTAINER_ENGINE:-$(command -v podman || command -v docker)}
HERE=$(cd "$(dirname "$0")/.." && pwd)
DIR=${PGR_TEST_LDAP_DIR:-${TMPDIR:-/tmp}/pgr-test-ldap-$(id -u)}

case "${1:-}" in
start)
    "$ENGINE" rm -f "$NAME" >/dev/null 2>&1 || true
    rm -rf "$DIR" && mkdir -p "$DIR/certs" "$DIR/ldifs"
    cp "$HERE/tests/ldap/seed.ldif" "$DIR/ldifs/"
    (
        cd "$DIR/certs"
        openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj "/CN=pgr test CA" \
            -keyout ca.key -out ca.crt 2>/dev/null
        openssl req -newkey rsa:2048 -nodes -subj "/CN=localhost" \
            -keyout server.key -out server.csr 2>/dev/null
        printf 'subjectAltName=DNS:localhost,IP:127.0.0.1\n' >ext.cnf
        openssl x509 -req -in server.csr -CA ca.crt -CAkey ca.key -CAcreateserial \
            -days 2 -extfile ext.cnf -out server.crt 2>/dev/null
        chmod 644 ./*.key
    )
    chmod -R a+rX "$DIR"
    USERNS=()
    if [[ $(basename "$ENGINE") == podman ]]; then  # rootless: map the one UID we have
        USERNS=(--userns=keep-id:uid=1001,gid=0 --user 1001:0)
    fi
    "$ENGINE" run -d --name "$NAME" --network host "${USERNS[@]}" \
        --tmpfs /bitnami/openldap:rw,mode=1777 \
        -v "$DIR/certs:/certs:ro,z" -v "$DIR/ldifs:/ldifs:ro,z" \
        -e LDAP_PORT_NUMBER="$PORT" -e LDAP_LDAPS_PORT_NUMBER="$TLS_PORT" \
        -e LDAP_ROOT=dc=test,dc=org -e LDAP_ADMIN_USERNAME=admin -e LDAP_ADMIN_PASSWORD=admin \
        -e LDAP_SKIP_DEFAULT_TREE=yes -e LDAP_CUSTOM_LDIF_DIR=/ldifs \
        -e LDAP_ENABLE_TLS=yes -e LDAP_TLS_CERT_FILE=/certs/server.crt \
        -e LDAP_TLS_KEY_FILE=/certs/server.key -e LDAP_TLS_CA_FILE=/certs/ca.crt \
        "$IMAGE" >/dev/null
    for _ in $(seq 1 60); do
        if (echo >"/dev/tcp/127.0.0.1/$TLS_PORT") 2>/dev/null; then
            sleep 1
            echo "export PGR_TEST_LDAP_URL='ldaps://127.0.0.1:$TLS_PORT'"
            echo "export PGR_TEST_LDAP_STARTTLS_URL='ldap://127.0.0.1:$PORT'"
            echo "export PGR_TEST_LDAP_CA='$DIR/certs/ca.crt'"
            exit 0
        fi
        sleep 1
    done
    echo "directory did not come up; see: $ENGINE logs $NAME" >&2
    exit 1
    ;;
stop)
    "$ENGINE" rm -f "$NAME" >/dev/null
    rm -rf "$DIR"
    ;;
*)
    echo "usage: $0 start|stop" >&2
    exit 2
    ;;
esac
