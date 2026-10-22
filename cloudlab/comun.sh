IP_CADDY=10.10.1.2
IP_DB=10.10.1.6
IPS_BACKEND=(10.10.1.3 10.10.1.4 10.10.1.5)
COMPOSE_BACKEND=cloudlab/compose-backend.yml
ARCHIVO_PERFILES="${ARCHIVO_PERFILES:-scripts/perfiles.txt}"
K6_IMAGE="${K6_IMAGE:-grafana/k6}"

dk() { 
  local ip=$1; shift
  docker -H "tcp://$ip:2375" "$@"
}

perfiles_limpios() { tr -d '\r' < "$ARCHIVO_PERFILES" | awk '$1 !~ /^#/ && NF >= 4'; }

desplegar_backend() {
  local i=$1 ip=${IPS_BACKEND[$(($1 - 1))]}
  DOCKER_HOST="tcp://$ip:2375" NODE_NAME="backend-$i" PORT="800$i" BIND_IP="$ip" \
    B_CPUS="$2" B_WORK="$3" B_LAT="$4" B_MEM="$5" \
    docker compose -f "$COMPOSE_BACKEND" -p "backend$i" up -d --force-recreate $6 > /dev/null
}

aplicar_perfil() {
  local linea; linea=$(perfiles_limpios | awk -v p="$1" '$1 == p')
  [ -z "$linea" ] && { echo "Perfil $1 no existe en $ARCHIVO_PERFILES"; return 1; }
  local _ n1 n2 n3; read -r _ n1 n2 n3 <<< "$linea"
  local i=1 nodo cpus work lat mem
  for nodo in "$n1" "$n2" "$n3"; do
    IFS=: read -r cpus work lat mem <<< "$nodo"
    desplegar_backend "$i" "$cpus" "$work" "$lat" "$mem" "${2:-}"
    i=$((i + 1))
  done
  esperar_backends
}

esperar_backends() {
  local i
  for i in 1 2 3; do
    for _ in $(seq 1 90); do
      curl -sf "http://${IPS_BACKEND[$((i - 1))]}:800$i/health" > /dev/null && break
      sleep 1
    done
  done
}

caddy_ok() { curl -sf "http://$IP_CADDY:8000/health" > /dev/null; }

contenedores_colector() {
  echo "backend-1@${IPS_BACKEND[0]}=http://${IPS_BACKEND[0]}:8001" \
       "backend-2@${IPS_BACKEND[1]}=http://${IPS_BACKEND[1]}:8002" \
       "backend-3@${IPS_BACKEND[2]}=http://${IPS_BACKEND[2]}:8003" \
       "postgres@$IP_DB"
}

k6_run() {  
  docker run --rm --network host -u "$(id -u):$(id -g)" -v "$PWD":/w -w /w "$K6_IMAGE" run "$@"
}
