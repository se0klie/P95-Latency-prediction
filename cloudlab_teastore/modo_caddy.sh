set -euo pipefail
source cloudlab_teastore/comun.sh
MODO="${1:?Usage: modo_caddy.sh baseline|rr|lc|ml}"
case "$MODO" in
  baseline|rr) archivo="$DIR_CL/Caddyfile" ;;
  lc)       archivo="$DIR_CL/Caddyfile.lc" ;;
  ml)       archivo="$DIR_CL/Caddyfile.ml" ;;
  *) echo "Unknown mode: $MODO"; exit 1 ;;
esac
dk "$IP_CADDY" cp "$archivo" caddy:/app/Caddyfile
dk "$IP_CADDY" restart caddy > /dev/null
for _ in $(seq 1 30); do caddy_ok && break; sleep 1; done
caddy_ok && echo "Caddy in $MODO mode" || { echo "Caddy is not answering; check: docker -H tcp://$IP_CADDY:2375 logs caddy"; exit 1; }