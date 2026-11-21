set -uo pipefail
source cloudlab_stack/comun.sh

echo "1/7 Checking Docker on every machine..."
for ip in "$IP_CADDY" "${IPS_BACKEND[@]}" "$IP_DB"; do
  dk "$ip" info > /dev/null 2>&1 || { echo "  Docker is not answering on $ip"; exit 1; }
done
for ip in "${IPS_BACKEND[@]}"; do
  driver=$(dk "$ip" info --format '{{.CgroupDriver}} {{.CgroupVersion}}')
  [ "$driver" = "systemd 2" ] || { echo "  $ip uses cgroup driver '$driver'; this deployment needs 'systemd 2'"; exit 1; }
done
echo "  OK"

echo "2/7 Removing containers from previous campaigns..."
for ip in "${IPS_BACKEND[@]}"; do
  dk "$ip" rm -f webui-1 webui-2 webui-3 backend-1 backend-2 backend-3 > /dev/null 2>&1
  DOCKER_HOST="tcp://$ip:2375" docker compose -f "$DIR_ST/compose-stack.yml" -p stack down --timeout 5 > /dev/null 2>&1
done
dk "$IP_DB" rm -f ts-registry ts-persistence ts-auth ts-image ts-recommender ts-db postgres > /dev/null 2>&1
echo "  OK"

echo "3/7 Shared database on $IP_DB..."
DOCKER_HOST="tcp://$IP_DB:2375" docker compose -f "$DIR_ST/compose-db.yml" -p db up -d > /dev/null
for _ in $(seq 1 60); do timeout 1 bash -c "</dev/tcp/$IP_DB/3306" 2>/dev/null && break; sleep 2; done
timeout 1 bash -c "</dev/tcp/$IP_DB/3306" 2>/dev/null || { echo "  MariaDB is not answering on $IP_DB:3306"; exit 1; }
echo "  OK"

echo "4/7 Metrics agent on each backend (port 9300)..."
for ip in "${IPS_BACKEND[@]}"; do
  DOCKER_HOST="tcp://$ip:2375" IP_NODO="$ip" docker compose -f "$DIR_ST/compose-agente.yml" -p agente \
    up -d --build > /dev/null 2>&1 || { echo "  the agent failed to start on $ip"; exit 1; }
done
echo "  OK"

echo "5/7 TeaStore images on the backends (the first time they are downloaded)..."
for ip in "${IPS_BACKEND[@]}"; do
  DOCKER_HOST="tcp://$ip:2375" NOMBRE=x IP_NODO="$ip" IP_DB="$IP_DB" PROCS=1 H_WEBUI=1 H_PERS=1 H_IMG=1 H_REC=1 H_AUTH=1 H_REG=1 \
    docker compose -f "$DIR_ST/compose-stack.yml" -p stack pull -q > /dev/null 2>&1 &
done
wait
dk "${IPS_BACKEND[0]}" pull -q alpine:3.19 > /dev/null; dk "${IPS_BACKEND[1]}" pull -q alpine:3.19 > /dev/null; dk "${IPS_BACKEND[2]}" pull -q alpine:3.19 > /dev/null
echo "  OK"

echo "6/7 Three complete stacks with profile p1 (several minutes)..."
aplicar_perfil p1 || exit 1
for i in 1 2 3; do
  ip=${IPS_BACKEND[$((i - 1))]}
  if agente_ok "$ip"; then
    echo "  stack $i ready: $(url_webui "$i") | $(curl -s -m 3 "http://$ip:9300/metrics")"
  else
    echo "  stack $i is up, but its agent does not see teastore.slice: $(curl -s -m 3 "http://$ip:9300/metrics")"
  fi
done

echo "7/7 Caddy (your fork)..."
DOCKER_HOST="tcp://$IP_CADDY:2375" docker compose -f "$DIR_CL/compose-caddy.yml" -p caddy up -d --build > /dev/null
bash "$DIR_CL/modo_caddy.sh" rr || exit 1
for _ in $(seq 1 30); do curl -s -m 10 -o /dev/null "http://$IP_CADDY:8000$RUTA_WEBUI/"; done
curl -s -m 5 "http://$IP_CADDY:9200/estadisticas" | python3 -m json.tool 2>/dev/null \
  || echo "  Statistics endpoint not answering on $IP_CADDY:9200"
echo "Deployment ready."
