# Common settings and functions for the TeaStore campaign. Load with: source cloudlab_teastore/comun.sh
# Everything runs from the 'carga' machine, in the project root.
#
#   carga 10.10.1.1 | caddy 10.10.1.2 | backend1-3 10.10.1.3-5 (one WebUI each) | servicios 10.10.1.6

IP_CARGA=10.10.1.1
IP_CADDY=10.10.1.2
IP_SERVICIOS=10.10.1.6
IPS_BACKEND=(10.10.1.3 10.10.1.4 10.10.1.5)
PUERTO_WEBUI=8080
RUTA_WEBUI=/tools.descartes.teastore.webui
DIR_CL=cloudlab_teastore
ARCHIVO_PERFILES="${ARCHIVO_PERFILES:-scripts/perfiles_teastore.txt}"
K6_IMAGE="${K6_IMAGE:-grafana/k6}"
CALENTAMIENTO="${CALENTAMIENTO:-150}"   # warm-up requests per replica after (re)creating it

dk() {  # docker against another machine: dk <ip> <docker command...>
  local ip=$1; shift
  docker -H "tcp://$ip:2375" "$@"
}

perfiles_limpios() { tr -d '\r' < "$ARCHIVO_PERFILES" | awk '$1 !~ /^#/ && NF >= 4'; }

# tasa_perfil <profile>: the profile's peak visit rate (5th column), or empty if it has none
tasa_perfil() { perfiles_limpios | awk -v p="$1" '$1 == p { print $5 }'; }

HEAP_PCT="${HEAP_PCT:-40}"   # Java heap as % of the container's memory (the rest: ~500 threads, metaspace, monitoring agent, native)

mem_a_mb() {  # 1g -> 1024, 1536m -> 1536
  local v=${1,,}
  case "$v" in
    *g) awk -v x="${v%g}" 'BEGIN { printf "%d", x * 1024 }' ;;
    *m) echo "${v%m}" ;;
    *)  echo $(( v / 1024 / 1024 )) ;;
  esac
}

# desplegar_webui <i> <cpus> <mem>
desplegar_webui() {
  local i=$1 ip=${IPS_BACKEND[$(($1 - 1))]}
  local heap procs
  heap=$(( $(mem_a_mb "$3") * HEAP_PCT / 100 ))
  procs=$(awk -v c="$2" 'BEGIN { p = int(c); if (p < c) p++; if (p < 1) p = 1; print p }')  # ceil, min 1
  DOCKER_HOST="tcp://$ip:2375" NOMBRE="webui-$i" IP_NODO="$ip" IP_SERVICIOS="$IP_SERVICIOS" \
    W_CPUS="$2" W_MEM="$3" W_HEAP_MB="$heap" W_PROCS="$procs" \
    docker compose -f "$DIR_CL/compose-webui.yml" -p "webui$i" up -d --force-recreate > /dev/null
}

url_webui() { echo "http://${IPS_BACKEND[$(($1 - 1))]}:$PUERTO_WEBUI$RUTA_WEBUI"; }

# A replica is ready when its home page answers AND lists categories (it reached persistence)
webui_lista() { curl -sf -m 10 "$(url_webui "$1")/" 2>/dev/null | grep -q 'category?category='; }

esperar_webuis() {
  local i
  for i in 1 2 3; do
    for _ in $(seq 1 180); do webui_lista "$i" && break; sleep 2; done
    webui_lista "$i" || { echo "webui-$i is not ready after 6 minutes"; return 1; }
  done
}

calentar_webuis() {
  # Java runs slower until it has compiled the code of every page it serves. The warm-up must exercise
  # the WHOLE visit (home, category, product, login, cart), not only the home page: otherwise Java
  # keeps compiling during the first minutes of the run and that CPU ends up in the dataset.
  if caddy_ok && [ -f scripts/carga_teastore.js ]; then
    # Full shop visits through Caddy (round robin -> every replica gets the same warm-up)
    k6_run --quiet -e BASE_URL="http://$IP_CADDY:8000$RUTA_WEBUI" -e ESCENARIO=constante \
      -e MAX_TASA="${TASA_CALENTAMIENTO:-8}" -e DURACION="${DURACION_CALENTAMIENTO:-90}" \
      scripts/carga_teastore.js > /dev/null 2>&1
  else
    # Caddy not up yet (first deployment): direct requests to each replica
    local i
    for i in 1 2 3; do
      local base; base=$(url_webui "$i")
      for _ in $(seq 1 "$CALENTAMIENTO"); do
        curl -s -m 10 -o /dev/null "$base/"
        curl -s -m 10 -o /dev/null "$base/category?category=2&page=1"
        curl -s -m 10 -o /dev/null "$base/product?id=7"
      done &
    done
    wait
  fi
  sleep 10   # let the last warm-up requests finish
}

# aplicar_perfil <profile>: recreates the three WebUI replicas with the profile's limits, waits and warms up
aplicar_perfil() {
  local linea; linea=$(perfiles_limpios | awk -v p="$1" '$1 == p')
  [ -z "$linea" ] && { echo "Profile $1 not found in $ARCHIVO_PERFILES"; return 1; }
  local _ n1 n2 n3 _tasa; read -r _ n1 n2 n3 _tasa <<< "$linea"
  local i=1 nodo cpus mem
  for nodo in "$n1" "$n2" "$n3"; do
    IFS=: read -r cpus mem <<< "$nodo"
    desplegar_webui "$i" "$cpus" "$mem" &
    i=$((i + 1))
  done
  wait
  esperar_webuis && calentar_webuis
}

caddy_ok() { curl -sf -m 10 -o /dev/null "http://$IP_CADDY:8000$RUTA_WEBUI/"; }

nodos_colector() {
  echo "webui-1@${IPS_BACKEND[0]}=${IPS_BACKEND[0]}:$PUERTO_WEBUI" \
       "webui-2@${IPS_BACKEND[1]}=${IPS_BACKEND[1]}:$PUERTO_WEBUI" \
       "webui-3@${IPS_BACKEND[2]}=${IPS_BACKEND[2]}:$PUERTO_WEBUI"
}

k6_run() {  # k6 in a container on 'carga', using the machine's network
  docker run --rm --network host -u "$(id -u):$(id -g)" -v "$PWD":/w -w /w "$K6_IMAGE" run "$@"
}