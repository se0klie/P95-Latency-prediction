# script para automatizar la evaluaicon en cloudlab
set -uo pipefail
source cloudlab_teastore/comun.sh

PERFILES="${PERFILES:-p1 p2 p3 p11}"
ESCENARIOS="${ESCENARIOS:-constante rampa picos rafagas onda}"
BALANCEADORES="${BALANCEADORES:-rr lc ml}"
REPS="${REPS:-3}"; REP_DESDE="${REP_DESDE:-1}"
DURACION="${DURACION:-300}"; SLA_MS="${SLA_MS:-500}"
MODELO="${MODELO:-modelo_teastore}"
ENFRIAMIENTO="${ENFRIAMIENTO:-20}"
mkdir -p datos_eval resultados_eval

python -c "import docker, pandas, xgboost" 2>/dev/null || { echo "Missing libraries: source .venv/bin/activate && pip install docker pandas xgboost"; exit 1; }
for f in scripts/colector_teastore.py scripts/etiquetar_teastore.py scripts/metrics-getter.py scripts/carga_teastore.js \
         "$ARCHIVO_PERFILES" "$DIR_CL/Caddyfile.lc" "$DIR_CL/Caddyfile.ml" "$DIR_CL/predictor_teastore.py"; do
  [ -f "$f" ] || { echo "Missing file: $f"; exit 1; }
done
if [[ " $BALANCEADORES " == *" ml "* ]] && [ ! -f "$MODELO/modelo.json" ]; then
  echo "Missing model: $MODELO/modelo.json (train it and copy it to 'carga')"; exit 1
fi

pid_pred=""
detener_predictor() { [ -n "$pid_pred" ] && kill "$pid_pred" 2>/dev/null; wait "$pid_pred" 2>/dev/null; pid_pred=""; }
trap detener_predictor EXIT

for rep in $(seq "$REP_DESDE" $((REP_DESDE + REPS - 1))); do
  for perfil in $PERFILES; do
    tasa=$(tasa_perfil "$perfil")
    [ -z "$tasa" ] && { echo "Profile $perfil has no peak rate; skipped"; continue; }
    for esc in $ESCENARIOS; do
      for bal in $BALANCEADORES; do
        nombre="${bal}_${esc}_${perfil}_${rep}"
        if [ -f "resultados_eval/${nombre}.json" ]; then echo "=== $nombre already exists, skipped"; continue; fi
        echo "=== $nombre | peak $tasa visits/s | ${DURACION}s"

        bash "$DIR_CL/modo_caddy.sh" "$bal" > /dev/null || { echo "    Caddy did not switch to $bal"; exit 1; }
        aplicar_perfil "$perfil" > /dev/null 2>&1 || { echo "    profile $perfil failed to start; skipped"; continue; }

        if [ "$bal" = "ml" ]; then
          python "$DIR_CL/predictor_teastore.py" --modelo "$MODELO" --nodos $(nodos_colector) \
            --caddy "http://$IP_CADDY:9200/estadisticas" --log "datos_eval/${nombre}.pred.csv" \
            > "datos_eval/${nombre}.pred.log" 2>&1 &
          pid_pred=$!
          for _ in $(seq 1 30); do   # wait until it predicts the three replicas
            n=$(curl -s -m 2 "http://$IP_CARGA:9100/predicciones" 2>/dev/null | grep -o ':' | wc -l)
            [ "$n" -ge 3 ] && break; sleep 1
          done
          [ "$n" -ge 3 ] || { echo "    the predictor is not answering; see datos_eval/${nombre}.pred.log"; detener_predictor; continue; }
        fi

        python scripts/colector_teastore.py --nodos $(nodos_colector) --caddy "http://$IP_CADDY:9200/estadisticas" \
          --salida "datos_eval/${nombre}.csv" > "datos_eval/${nombre}.log" 2>&1 &
        pid_col=$!
        sleep 3
        k6_run --quiet --log-output="file=resultados_eval/${nombre}.k6.log" \
          -e BASE_URL="http://$IP_CADDY:8000$RUTA_WEBUI" -e ESCENARIO="$esc" -e MAX_TASA="$tasa" \
          -e DURACION="$DURACION" -e SEMILLA="$rep" -e SLA_MS="$SLA_MS" scripts/carga_teastore.js \
          --summary-export "resultados_eval/${nombre}.json"
        sleep 3
        kill "$pid_col" 2>/dev/null; wait "$pid_col" 2>/dev/null
        detener_predictor
        echo "    -> resultados_eval/${nombre}.json"
        sleep "$ENFRIAMIENTO"
      done
    done
  done
done
bash "$DIR_CL/modo_caddy.sh" rr > /dev/null
echo "Done."