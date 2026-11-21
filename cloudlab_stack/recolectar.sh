set -uo pipefail
source cloudlab_stack/comun.sh

PERFILES="${PERFILES:-$(perfiles_limpios | awk '{print $1}' | tr '\n' ' ')}"
ESCENARIOS="${ESCENARIOS:-constante rampa picos rafagas onda}"
MAX_TASA_FIJA="${MAX_TASA:-}"
DURACION="${DURACION:-300}"
REPS="${REPS:-1}"
REP_DESDE="${REP_DESDE:-1}"
ENFRIAMIENTO="${ENFRIAMIENTO:-20}"
mkdir -p datos_stack resultados_stack
command -v python > /dev/null || { echo "Activate the environment: source .venv/bin/activate"; exit 1; }
python -c "import pandas" 2>/dev/null || { echo "Missing libraries: source .venv/bin/activate && python -m pip install --user pandas"; exit 1; }
for f in scripts/colector_stack.py scripts/carga_teastore.js "$ARCHIVO_PERFILES"; do
  [ -f "$f" ] || { echo "Missing file: $f (copy the project again with rsync)"; exit 1; }
done

for perfil in $PERFILES; do
  tasa="${MAX_TASA_FIJA:-$(tasa_perfil "$perfil")}"
  [ -z "$tasa" ] && { echo "Profile $perfil has no peak rate (5th column) and MAX_TASA is not set; skipped"; continue; }
  echo "##### Profile $perfil | peak $tasa visits/s"
  for rep in $(seq "$REP_DESDE" $((REP_DESDE + REPS - 1))); do
    for esc in $ESCENARIOS; do
      nombre="${esc}_${perfil}_${rep}"
      if [ -f "datos_stack/${nombre}.csv" ] && [ "$(wc -l < "datos_stack/${nombre}.csv")" -gt 100 ]; then
        echo "=== $nombre already exists, skipped"
        continue
      fi
      if ! aplicar_perfil "$perfil" > "datos_stack/${nombre}.despliegue.log" 2>&1; then
        echo "    the stacks did not start ($(tail -n 1 "datos_stack/${nombre}.despliegue.log")); retrying once..."
        if ! aplicar_perfil "$perfil" >> "datos_stack/${nombre}.despliegue.log" 2>&1; then
          echo "    failed again; skipping $nombre (see datos_stack/${nombre}.despliegue.log)"
          continue
        fi
      fi
      caddy_ok || { echo "Caddy is not answering on $IP_CADDY:8000"; exit 1; }
      echo "=== $nombre | peak $tasa visits/s | ${DURACION}s ==="
      python scripts/colector_stack.py --nodos $(nodos_colector) \
        --caddy "http://$IP_CADDY:9200/estadisticas" \
        --salida "datos_stack/${nombre}.csv" > "datos_stack/${nombre}.log" 2>&1 &
      pid=$!
      sleep 3
      k6_run --quiet --log-output="file=resultados_stack/${nombre}.k6.log" \
        -e BASE_URL="http://$IP_CADDY:8000$RUTA_WEBUI" -e ESCENARIO="$esc" \
        -e MAX_TASA="$tasa" -e DURACION="$DURACION" -e SEMILLA="$rep" scripts/carga_teastore.js \
        --summary-export "resultados_stack/${nombre}.json"
      codigo=$?
      sleep 3
      kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null
      filas=$(($(wc -l < "datos_stack/${nombre}.csv") - 1))
      echo "    -> datos_stack/${nombre}.csv ($filas rows)"
      if [ "$codigo" -ne 0 ] && [ "$codigo" -ne 99 ]; then
        echo "    k6 ended with an error (code $codigo). Last lines of its log:"
        tail -n 5 "resultados_stack/${nombre}.k6.log" 2>/dev/null | sed 's/^/      /'
      fi
      if [ "$filas" -lt 10 ]; then
        echo "    The collector barely recorded data. Its log:"
        tail -n 5 "datos_stack/${nombre}.log" | sed 's/^/      /'
      fi
      sleep "$ENFRIAMIENTO"
    done
  done
done
echo "Done."