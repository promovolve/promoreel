#!/bin/sh
# dev/cluster-tls.sh CONTEXT [NAMESPACE]
# Makes the Secret promoreel-cluster-tls (tls.crt, tls.key, ca.crt) the pods mount for mutual TLS
# on port 2551: a private CA and one certificate signed by it, both good for ten years. Every pod
# shares the one certificate: ohra accepts a peer whose certificate has a subject name its own
# has. Run it once before the first deploy. The CA's key is not kept; to replace the certificate,
# delete the Secret, run this again and restart the pods.
set -eu
[ $# -ge 1 ] || { echo "usage: $0 CONTEXT [NAMESPACE]" >&2; exit 2; }
umask 077
d=$(mktemp -d)
clean() {
  rm -f "$d/ca.key" "$d/ca.csr" "$d/ca.crt" "$d/ca.ext" \
    "$d/tls.key" "$d/tls.csr" "$d/tls.crt" "$d/tls.ext"
  rmdir "$d"
}
trap clean EXIT

# -extfile, not -addext: macOS's LibreSSL has no -addext
printf 'basicConstraints=critical,CA:true\n' > "$d/ca.ext"
printf 'subjectAltName=DNS:promoreel-cluster\nextendedKeyUsage=serverAuth,clientAuth\n' > "$d/tls.ext"

openssl ecparam -name prime256v1 -genkey -noout -out "$d/ca.key"
openssl req -new -key "$d/ca.key" -subj /CN=promoreel-cluster-ca -out "$d/ca.csr"
openssl x509 -req -in "$d/ca.csr" -signkey "$d/ca.key" -days 3650 -sha256 \
  -extfile "$d/ca.ext" -out "$d/ca.crt"

openssl ecparam -name prime256v1 -genkey -noout -out "$d/tls.key"
openssl req -new -key "$d/tls.key" -subj /CN=promoreel-cluster -out "$d/tls.csr"
openssl x509 -req -in "$d/tls.csr" -CA "$d/ca.crt" -CAkey "$d/ca.key" -set_serial 1 -days 3650 \
  -sha256 -extfile "$d/tls.ext" -out "$d/tls.crt"

kubectl --context "$1" -n "${2:-default}" create secret generic promoreel-cluster-tls \
  --from-file=tls.crt="$d/tls.crt" --from-file=tls.key="$d/tls.key" --from-file=ca.crt="$d/ca.crt"
