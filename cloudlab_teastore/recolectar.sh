#!/usr/bin/env bash
# TeaStore collection campaign (runs on 'carga', from the project root).
# Usage:
#   bash cloudlab_teastore/recolectar.sh                                   (all profiles and scenarios)
#   PERFILES="p1" ESCENARIOS="picos" bash cloudlab_teastore/recolectar.sh  (a single run, e.g. as a trial)
#   PERFILES="p1" REP_DESDE=2 REPS=1 bash cloudlab_teastore/recolectar.sh  (only repetition 2)
# Each profile uses its own peak rate (5th column of the profiles file, visits/s, open load model).
# MAX_TASA=<n> overrides it for every profile.
#
# The WebUI replicas are recreated, waited for and warmed up before EVERY run.
# Runs that already exist in datos_teastore/ are skipped (useful after an interruption).
# Produces datos_teastore/<scenario>_<profile>_<rep>.csv and resultados_teastore/<scenario>_<profile>_<rep>.json
set -uo pipefail
source cloudlab_teastore/comun.sh

PERFILES="${PERFILES:-$(perfiles_limpios | awk '{print $1}' | tr '\n' ' ')}"
ESCENARIOS="${ESCENARIOS:-constante rampa picos rafagas onda}"
MAX_TASA_FIJA="${MAX_TASA:-}"
DURACION="${DURACION:-300}"
REPS="${REPS:-1}"
REP_DESDE="${REP_DESDE:-1}"
ENFRIAMIENTO="${ENFRIAMIENTO:-20}"
mkdir -p datos_teastore resultados_teastore
command -v python > /dev/null || { echo "Activate the environment: source .venv/bin/activate"; exit 1; }
python -c "import docker, pandas" 2>/dev/null || { echo "Missing libraries: source .venv/bin/activate && pip install docker pandas"; exit 1; }
for f in scripts/colector_teastore.py scripts/metrics-getter.py scripts/carga_teastore.js "$ARCHIVO_PERFILES"; do
  [ -f "$f" ] || { echo "Missing file: $f (copy the project again with rsync)"; exit 1; }
done

for perfil in $PERFILES; do
  tasa="${MAX_TASA_FIJA:-$(tasa_perfil "$perfil")}"
  [ -z "$tasa" ] && { echo "Profile $perfil has no peak rate (5th column) and MAX_TASA is not set; skipped"; continue; }
  echo "##### Profile $perfil | peak $tasa visits/s"
  for rep in $(seq "$REP_DESDE" $((REP_DESDE + REPS - 1))); do
    for esc in $ESCENARIOS; do
      nombre="${esc}_${perfil}_${rep}"
      if [ -f "datos_teastore/${nombre}.csv" ] && [ "$(wc -l < "datos_teastore/${nombre}.csv")" -gt 100 ]; then
        echo "=== $nombre already exists, skipped"
        continue
      fi
      aplicar_perfil "$perfil" > /dev/null 2>&1 || { echo "Profile $perfil failed to start; skipped"; continue 2; }
      caddy_ok || { echo "Caddy is not answering on $IP_CADDY:8000"; exit 1; }
      echo "=== $nombre | peak $tasa visits/s | ${DURACION}s ==="
      # shellcheck disable=SC2046
      python scripts/colector_teastore.py --nodos $(nodos_colector) \
        --caddy "http://$IP_CADDY:9200/estadisticas" \
        --salida "datos_teastore/${nombre}.csv" > "datos_teastore/${nombre}.log" 2>&1 &
      pid=$!
      sleep 3
      k6_run --quiet --log-output="file=resultados_teastore/${nombre}.k6.log" \
        -e BASE_URL="http://$IP_CADDY:8000$RUTA_WEBUI" -e ESCENARIO="$esc" \
        -e MAX_TASA="$tasa" -e DURACION="$DURACION" -e SEMILLA="$rep" scripts/carga_teastore.js \
        --summary-export "resultados_teastore/${nombre}.json"
      codigo=$?
      sleep 3
      kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null
      filas=$(($(wc -l < "datos_teastore/${nombre}.csv") - 1))
      echo "    -> datos_teastore/${nombre}.csv ($filas rows)"
      if [ "$codigo" -ne 0 ] && [ "$codigo" -ne 99 ]; then
        echo "    k6 ended with an error (code $codigo). Last lines of its log:"
        tail -n 5 "resultados_teastore/${nombre}.k6.log" 2>/dev/null | sed 's/^/      /'
      fi
      if [ "$filas" -lt 10 ]; then
        echo "    The collector barely recorded data. Its log:"
        tail -n 5 "datos_teastore/${nombre}.log" | sed 's/^/      /'
      fi
      sleep "$ENFRIAMIENTO"
    done
  done
done
echo "Done."