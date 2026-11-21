import argparse
import csv
import importlib.util
import json
import os
import threading
import time
import urllib.request
from datetime import datetime, timezone

import docker

RAIZ = os.getcwd()
_spec = importlib.util.spec_from_file_location("colector", os.path.join(RAIZ, "scripts", "metrics-getter.py"))
colector = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(colector) 

COLUMNAS = [
    "timestamp", "contenedor", "upstream", "config",
    # Docker
    "cpu_nucleos", "cpu_pct_limite", "cpu_limite", "mem_mb", "mem_pct_limite", "throttle_docker",
    # Caddy (last 3 s)
    "inflight", "rps", "latencia_avg_ms", "latencia_p95_ms", "tasa_error", "solicitudes_ventana",
    "estadisticas_ok",
]

ultimo_docker = {}
bloqueo = threading.Lock()


def config_contenedor(c):
    hc = c.attrs["HostConfig"]
    cpus = hc.get("NanoCpus", 0) / 1e9 if hc.get("NanoCpus") else 0
    mem_mb = round(hc.get("Memory", 0) / 1024**2) if hc.get("Memory") else 0
    return f"cpu{cpus:g}_m{mem_mb}"


def vigilar_docker(nombre, host_docker):
    cliente = docker.DockerClient(base_url=f"tcp://{host_docker}:2375") if host_docker else docker.from_env()
    nucleos_host = cliente.info()["NCPU"]
    while True:
        try:
            c = cliente.containers.get(nombre)
            lim = colector.limite_cpu(c, nucleos_host)
            host_config = c.attrs["HostConfig"]
            cpu_limite_configurado = bool(
                host_config.get("NanoCpus")
                or (host_config.get("CpuQuota") and host_config.get("CpuPeriod"))
            )
            mem_limite_mb = host_config.get("Memory", 0) / 1024**2
            cfg = config_contenedor(c)
            for s in c.stats(stream=True, decode=True):
                if not s.get("precpu_stats", {}).get("system_cpu_usage"):
                    continue
                cpu = colector.calcular_cpu(s)
                mem_mb, mem_pct = colector.calcular_memoria(s)
                throttle_frenados, throttle_periodos = colector.contadores_throttle(s)
                with bloqueo:
                    ultimo_docker[nombre] = {
                        "config": cfg, "cpu_nucleos": round(cpu, 4),
                        "cpu_pct_limite": round(100 * cpu / lim, 2), "cpu_limite": lim,
                        "cpu_limite_configurado": cpu_limite_configurado,
                        "cpu_limite_host": nucleos_host,
                        "mem_mb": round(mem_mb, 2), "mem_pct_limite": round(mem_pct, 2),
                        "mem_limite_mb": mem_limite_mb,
                        "throttle_docker": round(100 * throttle_frenados / throttle_periodos, 2)
                        if throttle_periodos else 0.0,
                        "throttle_frenados": throttle_frenados,
                        "throttle_periodos": throttle_periodos}
        except Exception as e:
            print(f"[{nombre}] Docker stream interrupted ({e}); reconnecting...", flush=True)
            time.sleep(1)


def leer_caddy(url):
    try:
        with urllib.request.urlopen(url, timeout=0.5) as r:
            return json.load(r), 1
    except Exception:
        return {}, 0


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--nodos", nargs="+",
                   default=["webui-1=webui-1:8080", "webui-2=webui-2:8080", "webui-3=webui-3:8080"])
    p.add_argument("--caddy", default="http://localhost:9200/estadisticas")
    p.add_argument("--salida", default="datos_teastore/prueba.csv")
    a = p.parse_args()

    nodos = []
    for item in a.nodos:
        izq, _, upstream = item.partition("=")
        nombre, _, host_docker = izq.partition("@")
        nodos.append((nombre, host_docker or None, upstream))
        threading.Thread(target=vigilar_docker, args=(nombre, host_docker or None), daemon=True).start()
        print(f"Monitoring {nombre} | Caddy upstream {upstream}")

    os.makedirs(os.path.dirname(a.salida) or ".", exist_ok=True)
    with open(a.salida, "w", newline="") as f:
        escritor = csv.writer(f)
        escritor.writerow(COLUMNAS)
        try:
            while True:
                inicio = time.time()
                est, ok = leer_caddy(a.caddy)
                ts = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
                with bloqueo:
                    docker_actual = {k: dict(v) for k, v in ultimo_docker.items()}
                for nombre, _, upstream in nodos:
                    d = docker_actual.get(nombre)
                    if d is None:
                        continue  
                    e = est.get(upstream, {})
                    escritor.writerow([
                        ts, nombre, upstream, d["config"],
                        d["cpu_nucleos"], d["cpu_pct_limite"], d["cpu_limite"],
                        d["mem_mb"], d["mem_pct_limite"], d["throttle_docker"],
                        e.get("inflight", ""), e.get("rps", ""), e.get("latency_avg_ms", ""),
                        e.get("latency_p95_ms", ""), e.get("error_rate", ""),
                        e.get("requests_window", ""), ok])
                f.flush()
                time.sleep(max(0.0, 1.0 - (time.time() - inicio)))
        except KeyboardInterrupt:
            print(f"\nStopped. Data saved to {a.salida}")


if __name__ == "__main__":
    main()