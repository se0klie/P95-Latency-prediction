set -uo pipefail
# construye dataset, lanza 3 nodos x perfil

ARCHIVO_PERFILES="${ARCHIVO_PERFILES:-scripts/perfiles.txt}"
[ -f "$ARCHIVO_PERFILES" ] || { echo "No se encuentra $ARCHIVO_PERFILES"; exit 1; }
command -v python > /dev/null || { echo "No hay 'python': activa el entorno con  source .venv/bin/activate"; exit 1; }
# perfiles tiene POR FILA por cada backend (3)-> nucleos de cpu:trabajo de cpu x solicitud:latencia io (simulado):memoria limite

perfiles_limpios() { tr -d '\r' < "$ARCHIVO_PERFILES" | awk '$1 !~ /^#/ && NF >= 4'; }
PERFILES="${PERFILES:-$(perfiles_limpios | awk '{print $1}' | tr '\n' ' ')}"
ESCENARIOS="${ESCENARIOS:-constante rampa picos rafagas onda}"
MAX_VUS="${MAX_VUS:-400}"
DURACION="${DURACION:-300}"
REPS="${REPS:-1}"
ENFRIAMIENTO="${ENFRIAMIENTO:-20}"
COLECTOR="${COLECTOR:-scripts/metrics-getter.py}"
CARGA="${CARGA:-scripts/carga.js}"
mkdir -p datos resultados

esperar_backends() {
  for puerto in 8001 8002 8003; do
    for _ in $(seq 1 60); do
      curl -sf "localhost:$puerto/health" > /dev/null && break
      sleep 1
    done
  done
}

for perfil in $PERFILES; do
  linea=$(perfiles_limpios | awk -v p="$perfil" '$1 == p')
  [ -z "$linea" ] && { echo "Perfil $perfil no existe en $ARCHIVO_PERFILES (disponibles: $(perfiles_limpios | awk '{print $1}' | tr '\n' ' '))"; continue; }
  read -r _ n1 n2 n3 <<< "$linea"
  i=1
  for nodo in "$n1" "$n2" "$n3"; do
    IFS=: read -r cpus work lat mem <<< "$nodo"
    export "B${i}_CPUS=$cpus" "B${i}_WORK=$work" "B${i}_LAT=$lat" "B${i}_MEM=$mem"
    i=$((i + 1))
  done

  echo "##### Perfil $perfil: $n1 | $n2 | $n3"
  docker compose up -d --force-recreate backend-1 backend-2 backend-3 > /dev/null 2>&1
  esperar_backends
  for p in 8001 8002 8003; do
    curl -s "localhost:$p/metrics" | grep -o '"config":"[^"]*"'
  done

  for rep in $(seq 1 "$REPS"); do
    for esc in $ESCENARIOS; do
      nombre="${esc}_${perfil}_${rep}"
      echo "=== $nombre | MAX_VUS=$MAX_VUS | ${DURACION}s ==="

      python "$COLECTOR" \
        --contenedores backend-1=http://localhost:8001 backend-2=http://localhost:8002 \
                       backend-3=http://localhost:8003 postgres \
        --salida "datos/${nombre}.csv" > "datos/${nombre}.log" 2>&1 &
      pid=$!
      sleep 3

      k6 run --quiet -e ESCENARIO="$esc" -e MAX_VUS="$MAX_VUS" -e DURACION="$DURACION" \
        -e SEMILLA="$rep" "$CARGA" --summary-export "resultados/${nombre}.json"

      sleep 3
      kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null
      echo "    -> datos/${nombre}.csv ($(($(wc -l < "datos/${nombre}.csv") - 1)) filas)"
      sleep "$ENFRIAMIENTO"
    done
  done
done

echo "Restaurando la configuración por defecto de los backends..."
unset B1_CPUS B1_WORK B1_LAT B1_MEM B2_CPUS B2_WORK B2_LAT B2_MEM B3_CPUS B3_WORK B3_LAT B3_MEM
docker compose up -d --force-recreate backend-1 backend-2 backend-3 > /dev/null 2>&1
echo "Listo."