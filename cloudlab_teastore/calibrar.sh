#!/usr/bin/env bash
# Calibration: runs a ramp with one profile and records BOTH the WebUI replicas and the shared services.
# Goal: find the peak visit rate (MAX_TASA, visits/s, open load model) at which the weak replica
# saturates, the intermediate one is stressed and the shared services still have room.
#   MAX_TASA=30 PERFIL=p1 bash cloudlab_teastore/calibrar.sh
set -uo pipefail
source cloudlab_teastore/comun.sh
PERFIL="${PERFIL:-p1}"; DURACION="${DURACION:-300}"
MAX_TASA="${MAX_TASA:-$(tasa_perfil "$PERFIL")}"; MAX_TASA="${MAX_TASA:-30}"
nombre="calib_${PERFIL}_tasa${MAX_TASA}"
mkdir -p calibracion
command -v python > /dev/null || { echo "Activate the environment: source .venv/bin/activate"; exit 1; }
python -c "import docker, pandas" 2>/dev/null || { echo "Missing libraries: source .venv/bin/activate && pip install docker pandas"; exit 1; }
for f in scripts/colector_teastore.py scripts/metrics-getter.py scripts/carga_teastore.js "$ARCHIVO_PERFILES"; do
  [ -f "$f" ] || { echo "Missing file: $f (copy the project again with rsync)"; exit 1; }
done

echo "Applying profile $PERFIL..."
aplicar_perfil "$PERFIL" || exit 1

# Shared services: CPU and memory every 5 s
( while true; do
    dk "$IP_SERVICIOS" stats --no-stream --format "{{.Name}},{{.CPUPerc}},{{.MemUsage}}" \
      | sed "s/^/$(date +%s),/"
    sleep 5
  done ) > "calibracion/${nombre}_servicios.csv" 2>/dev/null &
pid_serv=$!

# shellcheck disable=SC2046
python scripts/colector_teastore.py --nodos $(nodos_colector) --caddy "http://$IP_CADDY:9200/estadisticas" \
  --salida "calibracion/${nombre}.csv" > "calibracion/${nombre}.log" 2>&1 &
pid_col=$!
sleep 3
k6_run --quiet -e BASE_URL="http://$IP_CADDY:8000$RUTA_WEBUI" -e ESCENARIO=rampa \
  -e MAX_TASA="$MAX_TASA" -e DURACION="$DURACION" scripts/carga_teastore.js \
  --summary-export "calibracion/${nombre}.json"
sleep 3
kill "$pid_col" "$pid_serv" 2>/dev/null; wait 2>/dev/null

python - "$nombre" <<'PY'
import sys, pandas as pd
n = sys.argv[1]
d = pd.read_csv(f"calibracion/{n}.csv")
d["t"] = (pd.to_datetime(d["timestamp"]) - pd.to_datetime(d["timestamp"]).min()).dt.total_seconds()
d["tramo"] = (d["t"] // 30 * 30).astype(int)
print("\nReplicas: p95 latency (ms) seen by Caddy, per 30-s step of the ramp")
print(d.pivot_table(index="tramo", columns="contenedor", values="latencia_p95_ms", aggfunc="median").round(0).to_string())
print("\nReplicas: CPU used (% of their limit)")
print(d.pivot_table(index="tramo", columns="contenedor", values="cpu_pct_limite", aggfunc="median").round(0).to_string())
print("\nReplicas: requests per second completed")
print(d.pivot_table(index="tramo", columns="contenedor", values="rps", aggfunc="median").round(1).to_string())
print("\nReplicas: error rate")
print(d.pivot_table(index="tramo", columns="contenedor", values="tasa_error", aggfunc="median").round(2).to_string())
s = pd.read_csv(f"calibracion/{n}_servicios.csv", names=["ts", "nombre", "cpu", "mem"])
s["cpu"] = s["cpu"].str.rstrip("%").astype(float)
print("\nShared services: CPU (% of ONE core; the machine has many) - median and max")
print(s.groupby("nombre")["cpu"].agg(["median", "max"]).round(0).to_string())
PY
echo "Raw data in calibracion/${nombre}*.csv"