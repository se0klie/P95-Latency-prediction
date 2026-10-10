set -euo pipefail
source cloudlab/comun.sh
MODO="${1:?Uso: modo_caddy.sh baseline|dinamico}"
tmp=$(mktemp)
case "$MODO" in
  baseline) sed -E 's/^([[:space:]]*)dynamic_max_conns/\1# dynamic_max_conns/' cloudlab/Caddyfile > "$tmp" ;;
  dinamico) sed -E 's/^([[:space:]]*)#[[:space:]]*dynamic_max_conns/\1dynamic_max_conns/' cloudlab/Caddyfile > "$tmp" ;;
  *) echo "Modo desconocido: $MODO"; exit 1 ;;
esac
dk "$IP_CADDY" cp "$tmp" caddy:/app/Caddyfile
dk "$IP_CADDY" restart caddy > /dev/null
rm -f "$tmp"
for _ in $(seq 1 30); do caddy_ok && break; sleep 1; done
caddy_ok && echo "Caddy en modo $MODO" || { echo "Caddy no responde; revisa: docker -H tcp://$IP_CADDY:2375 logs caddy"; exit 1; }
