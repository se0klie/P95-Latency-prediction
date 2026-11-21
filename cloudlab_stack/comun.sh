ARCHIVO_PERFILES="${ARCHIVO_PERFILES:-scripts/perfiles_stack.txt}"
source cloudlab_teastore/comun.sh
DIR_ST=cloudlab_stack
IP_DB="$IP_SERVICIOS"
IP_PROMETHEUS="${IP_PROMETHEUS:-}"   
PCT_WEBUI=15; PCT_PERS=10; PCT_IMG=8; PCT_REC=6; PCT_AUTH=4; PCT_REG=2

heap() { local h=$(( $1 * $2 / 100 )); [ "$h" -lt "$3" ] && h=$3; echo "$h"; }

limitar_maquina() {
  local ip=$1 pct mb
  pct=$(awk -v c="$2" 'BEGIN { printf "%d", c * 100 }')
  mb=$(mem_a_mb "$3")
  dk "$ip" run --rm --privileged --pid=host alpine:3.19 nsenter -t 1 -m -u -n -i \
    systemctl set-property --runtime teastore.slice CPUQuota="${pct}%" MemoryMax="${mb}M" MemorySwapMax=0 \
    > /dev/null 2>&1
}

desplegar_webui() {
  local i=$1 ip=${IPS_BACKEND[$(($1 - 1))]} mb procs
  mb=$(mem_a_mb "$3")
  procs=$(awk -v c="$2" 'BEGIN { p = int(c); if (p < c) p++; if (p < 4) p = 4; print p }')  # >= 4: smaller thread pools deadlock TeaStore
  DOCKER_HOST="tcp://$ip:2375" docker compose -f "$DIR_ST/compose-stack.yml" -p stack down --timeout 5 > /dev/null 2>&1
  limitar_maquina "$ip" "$2" "$3"
  DOCKER_HOST="tcp://$ip:2375" NOMBRE="webui-$i" IP_NODO="$ip" IP_DB="$IP_DB" PROCS="$procs" \
    H_WEBUI=$(heap "$mb" $PCT_WEBUI 512) H_PERS=$(heap "$mb" $PCT_PERS 384) H_IMG=$(heap "$mb" $PCT_IMG 384) \
    H_REC=$(heap "$mb" $PCT_REC 256) H_AUTH=$(heap "$mb" $PCT_AUTH 256) H_REG=$(heap "$mb" $PCT_REG 192) \
    docker compose -f "$DIR_ST/compose-stack.yml" -p stack up -d --force-recreate > /dev/null
}

esperar_webuis() {
  local i ip n
  for i in 1 2 3; do
    ip=${IPS_BACKEND[$((i - 1))]}
    for n in $(seq 1 360); do                  
      webui_lista "$i" && break
      if [ "$n" -eq 120 ]; then
        echo "stack $i not ready after 4 min: restarting its WebUI"
        dk "$ip" restart -t 5 "webui-$i" > /dev/null 2>&1
      elif [ "$n" -eq 240 ]; then
        echo "stack $i not ready after 8 min: restarting the whole stack"
        dk "$ip" restart -t 5 st-registry > /dev/null 2>&1; sleep 20
        dk "$ip" restart -t 5 st-persistence st-auth st-image st-recommender > /dev/null 2>&1; sleep 60
        dk "$ip" restart -t 5 "webui-$i" > /dev/null 2>&1
      fi
      sleep 2
    done
    webui_lista "$i" || { echo "stack $i is not ready after 12 minutes"; return 1; }
  done
}

TASA_CALENTAMIENTO="${TASA_CALENTAMIENTO:-30}"        
DURACION_CALENTAMIENTO="${DURACION_CALENTAMIENTO:-180}"

responde() { curl -s -m 10 -o /dev/null -w "%{http_code}" "$(url_webui "$1")/" | grep -q 200; }

agente_ok() { curl -sf -m 3 "http://$1:9300/metrics" | grep -q '"ok": 1'; }