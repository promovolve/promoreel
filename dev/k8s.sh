#!/bin/sh
# Promoreel as three pods on Docker Desktop's Kubernetes, see docs/k8s-trial.md:
#   dev/k8s.sh image | secret | stripe | up | restart | down | phone | owner
cd "$(dirname "$0")/.." || exit 1
kc() { kubectl --context docker-desktop "$@"; }
# The .env lines whose name matches $1, `export ` and one pair of quotes dropped; never printed
pick() {
  awk -v name="$1" '{ sub(/^export[ \t]+/, "") }
    $0 ~ "^" name "=" { i = index($0, "="); v = substr($0, i + 1); q = substr(v, 1, 1)
      if (length(v) > 1 && (q == "\"" || q == "\047") && substr(v, length(v)) == q) v = substr(v, 2, length(v) - 2)
      print substr($0, 1, i) v }' "${ENV_FILE:-.env}"
}
# Replaces Secret $1 with the lines on stdin. DRY=1 prints it instead: test files only
put() {
  kc create secret generic "$1" --from-env-file=/dev/stdin --dry-run=client -o yaml |
    if [ -n "$DRY" ]; then cat; else kc apply -f -; fi
}
case "$1" in
  image)  # Docker Desktop's Kubernetes doesn't see locally built images: load it onto the node
    docker build -t promoreel:dev . &&
      docker save promoreel:dev | docker exec -i desktop-control-plane ctr -n k8s.io images import - ;;
  secret)  # ask the owner first. Only the five PROMOREEL_R2_* of .env
    r2=$(pick 'PROMOREEL_R2_[A-Z0-9_]*') || exit 1
    n=$(printf '%s\n' "$r2" | cut -d= -f1 | sort -u | grep -c .)
    [ "$n" -eq 5 ] || { echo "$0 secret: want 5 PROMOREEL_R2_* keys in ${ENV_FILE:-.env}, found $n" >&2; exit 1; }
    printf '%s\n' "$r2" | put promoreel-r2 ;;
  stripe)  # ask the owner first. Only PROMOREEL_STRIPE_SECRET_KEY of .env, and only a test key
    key=$(pick PROMOREEL_STRIPE_SECRET_KEY) || exit 1
    case "$(printf '%s\n' "$key" | grep -c .)/${key#*=}" in
      1/sk_test_*|1/rk_test_*) printf '%s\n' "$key" | put promoreel-stripe ;;
      *) echo "$0 stripe: want one sk_test_/rk_test_ PROMOREEL_STRIPE_SECRET_KEY in ${ENV_FILE:-.env}" >&2; exit 1 ;;
    esac ;;
  up) kc apply -f deploy/k8s/promoreel.yaml ;;
  restart) "$0" image && kc rollout restart deploy/promoreel ;;
  down) kc delete -f deploy/k8s/promoreel.yaml ;;  # the Postgres volume claim stays: kc delete pvc data-postgres-0
  phone)  # a phone on this Wi-Fi scans: QR links name this Mac's address (`up` drops it again).
    # Sign-in stays on localhost: passkeys need it over http.
    ip=$(ipconfig getifaddr en0) || { echo "$0 phone: no Wi-Fi address on en0" >&2; exit 1; }
    kc set env deploy/promoreel "PROMOREEL_SCAN_ORIGIN=http://$ip:8150" &&
      echo "With an integration, its scan page: http://$ip:8142/scan" ;;
  owner)  # the owner's member site, played by dev/owner.py on :8142 against :8150 (Ctrl-C stops it).
    # OWNER_KEY: the key the owner's Integration page shows. On the Wi-Fi too, for `phone`
    [ -n "$OWNER_KEY" ] || { echo "$0 owner: set OWNER_KEY to the owner's key (Integration page)" >&2; exit 1; }
    PROMOREEL_URL=http://localhost:8150 exec uv run uvicorn --app-dir dev owner:app --host 0.0.0.0 --port 8142 ;;
  *) echo "usage: $0 image|secret|stripe|up|restart|down|phone|owner" >&2; exit 1 ;;
esac
