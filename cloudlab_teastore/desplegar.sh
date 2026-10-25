#!/usr/bin/env bash
# Full initial deployment of TeaStore, from the 'carga' machine: bash cloudlab_teastore/desplegar.sh
set -uo pipefail
source cloudlab_teastore/comun.sh

echo "1/6 Checking Docker on every machine..."
for ip in "$IP_CADDY" "${IPS_BACKEND[@]}" "$IP_SERVICIOS"; do
  dk "$ip" info > /dev/null 2>&1 || { echo "  Docker is not answering on $ip (did the setup finish? check /tmp/setup-listo)"; exit 1; }
done
echo "  OK"

echo "2/6 Removing containers from the previous campaign, if any..."
for ip in "${IPS_BACKEND[@]}"; do
  dk "$ip" rm -f backend-1 backend-2 backend-3 > /dev/null 2>&1
done
dk "$IP_SERVICIOS" rm -f postgres > /dev/null 2>&1
echo "  OK"

echo "3/6 Shared services on $IP_SERVICIOS (registry, db, persistence, auth, image, recommender)..."
DOCKER_HOST="tcp://$IP_SERVICIOS:2375" docker compose -f "$DIR_CL/compose-servicios.yml" -p servicios up -d > /dev/null
for _ in $(seq 1 120); do
  curl -sf -m 5 "http://$IP_SERVICIOS:1111/tools.descartes.teastore.persistence/rest/categories" 2>/dev/null \
    | grep -q '"id"' && break
  sleep 3
done
n=$(curl -sf -m 10 "http://$IP_SERVICIOS:1111/tools.descartes.teastore.persistence/rest/categories" | grep -o '"id"' | wc -l)
echo "  Persistence answers with $n categories"
[ "$n" -gt 0 ] || echo "  WARNING: no categories. Open the WebUI status page and generate the database."

echo "4/6 WebUI replicas (profile p1; the first time the image is downloaded)..."
for ip in "${IPS_BACKEND[@]}"; do dk "$ip" pull -q descartesresearch/teastore-webui > /dev/null & done
wait
aplicar_perfil p1 || exit 1
for i in 1 2 3; do echo "  webui-$i ready at $(url_webui "$i")"; done

echo "5/6 Caddy (compiles your fork; the first time takes several minutes)..."
DOCKER_HOST="tcp://$IP_CADDY:2375" docker compose -f "$DIR_CL/compose-caddy.yml" -p caddy build
DOCKER_HOST="tcp://$IP_CADDY:2375" docker compose -f "$DIR_CL/compose-caddy.yml" -p caddy up -d --force-recreate > /dev/null
bash "$DIR_CL/modo_caddy.sh" baseline || exit 1

echo "6/6 End-to-end test through Caddy:"
for _ in $(seq 1 30); do curl -s -m 10 -o /dev/null "http://$IP_CADDY:8000$RUTA_WEBUI/"; done
curl -s -m 5 "http://$IP_CADDY:9200/estadisticas" | python3 -m json.tool 2>/dev/null \
  || echo "  Statistics endpoint not answering on $IP_CADDY:9200"
echo "Deployment ready."
