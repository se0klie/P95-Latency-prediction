import argparse
import csv
import json
import os
import threading
import time
import urllib.request
from datetime import datetime, timezone

COLUMNAS = [
    "timestamp", "contenedor", "upstream", "config",
    "cpu_nucleos", "cpu_pct_limite", "cpu_limite", "mem_mb", "mem_pct_limite", "throttle_docker",
    "inflight", "rps", "latencia_avg_ms", "latencia_p95_ms", "tasa_error", "solicitudes_ventana",
    "estadisticas_ok",
]
NODOS_DEFECTO = ["webui-1@10.10.1.3=10.10.1.3:8080", "webui-2@10.10.1.4=10.10.1.4:8080",
                 "webui-3@10.10.1.5=10.10.1.5:8080"]

ultimo_docker = {}          
bloqueo = threading.Lock()


def leer_json(url, timeout=0.5):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.load(r)


def vigilar_docker(nombre, host, puerto=9300):
    """Polls the node's agent twice per second and keeps its latest metrics."""
    url = f"http://{host}:{puerto}/metrics"
    while True:
        try:
            m = leer_json(url)
            if m.get("ok"):
                with bloqueo:
                    ultimo_docker[nombre] = {
                        "config": m["config"], "cpu_nucleos": m["cpu_nucleos"],
                        "cpu_pct_limite": m["cpu_pct_limite"], "cpu_limite": m["cpu_limite"],
                        "mem_mb": m["mem_mb"], "mem_pct_limite": m["mem_pct_limite"],
                        "throttle_docker": m["throttle_pct"]}
        except Exception:
            pass
        time.sleep(0.5)


def leer_caddy(url):
    try:
        return leer_json(url), 1
    except Exception:
        return {}, 0


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--nodos", nargs="+", default=NODOS_DEFECTO)
    p.add_argument("--caddy", default="http://10.10.1.2:9200/estadisticas")
    p.add_argument("--salida", default="datos_stack/prueba.csv")
    a = p.parse_args()

    nodos = []
    for item in a.nodos:
        izq, _, upstream = item.partition("=")
        nombre, _, host = izq.partition("@")
        nodos.append((nombre, upstream))
        threading.Thread(target=vigilar_docker, args=(nombre, host or upstream.split(":")[0]), daemon=True).start()
        print(f"Monitoring {nombre} | agent {host} | Caddy upstream {upstream}", flush=True)

    os.makedirs(os.path.dirname(a.salida) or ".", exist_ok=True)
    with open(a.salida, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(COLUMNAS)
        try:
            while True:
                inicio = time.time()
                est, ok = leer_caddy(a.caddy)
                ts = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
                with bloqueo:
                    actual = {k: dict(v) for k, v in ultimo_docker.items()}
                for nombre, upstream in nodos:
                    d = actual.get(nombre)
                    if d is None:
                        continue
                    e = est.get(upstream, {})
                    w.writerow([ts, nombre, upstream, d["config"], d["cpu_nucleos"], d["cpu_pct_limite"],
                                d["cpu_limite"], d["mem_mb"], d["mem_pct_limite"], d["throttle_docker"],
                                e.get("inflight", ""), e.get("rps", ""), e.get("latency_avg_ms", ""),
                                e.get("latency_p95_ms", ""), e.get("error_rate", ""),
                                e.get("requests_window", ""), ok])
                f.flush()
                time.sleep(max(0.0, 1.0 - (time.time() - inicio)))
        except KeyboardInterrupt:
            print(f"\nStopped. Data saved to {a.salida}")


if __name__ == "__main__":
    main()
