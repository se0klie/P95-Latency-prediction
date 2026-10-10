set -uo pipefail
source cloudlab/comun.sh

PERFILES="${PERFILES:-$(perfiles_limpios | awk '{print $1}' | tr '\n' ' ')}"
ESCENARIOS="${ESCENARIOS:-constante rampa picos rafagas onda}"
MAX_VUS="${MAX_VUS:-400}"
DURACION="${DURACION:-300}"
REPS="${REPS:-1}"
ENFRIAMIENTO="${ENFRIAMIENTO:-20}"
COLECTOR="${COLECTOR:-scripts/metrics-getter.py}"
CARGA="${CARGA:-scripts/carga.js}"
mkdir -p datos resultados
command -v python > /dev/null || { echo "Activa el entorno: source .venv/bin/activate"; exit 1; }

for perfil in $PERFILES; do
  echo "##### Perfil $perfil"
  aplicar_perfil "$perfil" || continue
  caddy_ok || { echo "Caddy no responde en $IP_CADDY:8000"; exit 1; }
  for i in 1 2 3; do curl -s "http://${IPS_BACKEND[$((i - 1))]}:800$i/metrics" | grep -o '"config":"[^"]*"'; done

  for rep in $(seq 1 "$REPS"); do
    for esc in $ESCENARIOS; do
      nombre="${esc}_${perfil}_${rep}"
      echo "=== $nombre | MAX_VUS=$MAX_VUS | ${DURACION}s ==="
      # shellcheck disable=SC2046
      python "$COLECTOR" --contenedores $(contenedores_colector) \
        --salida "datos/${nombre}.csv" > "datos/${nombre}.log" 2>&1 &
      pid=$!
      sleep 3
      k6_run --quiet --log-output="file=resultados/${nombre}.k6.log" \
        -e BASE_URL="http://$IP_CADDY:8000" -e ESCENARIO="$esc" \
        -e MAX_VUS="$MAX_VUS" -e DURACION="$DURACION" -e SEMILLA="$rep" "$CARGA" \
        --summary-export "resultados/${nombre}.json"
      codigo=$?
      sleep 3
      kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null
      filas=$(($(wc -l < "datos/${nombre}.csv") - 1))
      echo "    -> datos/${nombre}.csv ($filas filas)"
      if [ "$codigo" -ne 0 ] && [ "$codigo" -ne 99 ]; then
        echo "    k6 terminó con error (código $codigo). Últimas líneas de su log:"
        tail -n 5 "resultados/${nombre}.k6.log" 2>/dev/null | sed 's/^/      /'
      fi
      if [ "$filas" -lt 10 ]; then
        echo "    El recolector casi no grabó datos. Su log:"
        tail -n 5 "datos/${nombre}.log" | sed 's/^/      /'
      fi
      sleep "$ENFRIAMIENTO"
    done
  done
done

echo "Restaurando el perfil p1..."
aplicar_perfil p1
echo "Listo."