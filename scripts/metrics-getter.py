import argparse
import csv
import json
import threading
import time
import urllib.request
from datetime import datetime, timezone

import docker

COLUMNAS = [
    "timestamp", "contenedor",
    # Docker (outside view)
    "cpu_nucleos", "cpu_pct_limite", "mem_mb", "mem_pct_limite",
    "red_rx_kb", "red_tx_kb", "procesos",
    # Backend /metrics (inside view)
    "cpu_pct_app", "inflight", "rps", "latencia_avg_ms", "latencia_p95_ms", "tasa_error",
    "throttle_pct", "cpu_limite_app", "config",
    # Docker (outside view) — siempre disponible, aunque el nodo esté demasiado ocupado para responder
    "throttle_docker",
]

lock = threading.Lock()
detener = threading.Event()


def limite_cpu(contenedor, nucleos_host):
    hc = contenedor.attrs["HostConfig"]
    if hc.get("NanoCpus"):
        return hc["NanoCpus"] / 1e9
    if hc.get("CpuQuota") and hc.get("CpuPeriod"):
        return hc["CpuQuota"] / hc["CpuPeriod"]
    return nucleos_host


def calcular_cpu(s):
    cpu, pre = s["cpu_stats"], s["precpu_stats"]
    delta_cpu = cpu["cpu_usage"]["total_usage"] - pre["cpu_usage"].get("total_usage", 0)
    delta_sis = cpu.get("system_cpu_usage", 0) - pre.get("system_cpu_usage", 0)
    nucleos = cpu.get("online_cpus") or len(cpu["cpu_usage"].get("percpu_usage") or [1])
    if delta_sis <= 0 or delta_cpu < 0:
        return 0.0
    return (delta_cpu / delta_sis) * nucleos


def calcular_memoria(s):
    m = s.get("memory_stats", {})
    detalle = m.get("stats", {})
    cache = detalle.get("inactive_file", detalle.get("total_inactive_file", 0))
    usada = max(m.get("usage", 0) - cache, 0)
    limite = m.get("limit", 0) or 1
    return usada / 1024**2, 100 * usada / limite


def calcular_red(s):
    redes = s.get("networks", {}) or {}
    return (sum(r.get("rx_bytes", 0) for r in redes.values()) / 1024,
            sum(r.get("tx_bytes", 0) for r in redes.values()) / 1024)


def calcular_throttle(s):
    """% de periodos de CPU en que el kernel frenó al contenedor (desde fuera del contenedor)."""
    act = s["cpu_stats"].get("throttling_data", {}) or {}
    pre = s["precpu_stats"].get("throttling_data", {}) or {}
    dp = act.get("periods", 0) - pre.get("periods", 0)
    dt = act.get("throttled_periods", 0) - pre.get("throttled_periods", 0)
    return round(100 * dt / dp, 2) if dp > 0 else 0.0


def leer_metricas_app(url):
    """Reads the backend's /metrics. Returns empty values if it does not respond."""
    vacio = [""] * 9
    if not url:
        return vacio
    try:
        with urllib.request.urlopen(f"{url}/metrics", timeout=0.5) as r:
            d = json.load(r)
        return [d.get("cpu_pct", ""), d.get("inflight", ""), d.get("rps", ""),
                d.get("latency_avg_ms", ""), d.get("latency_p95_ms", ""), d.get("error_rate", ""),
                d.get("throttle_pct", ""), d.get("cpu_limit_cores", ""), d.get("config", "")]
    except Exception:
        return vacio  # a missing reading is also information (the node may be saturated)


def monitorear(contenedor, url, escritor, archivo, nucleos_host):
    lim = limite_cpu(contenedor, nucleos_host)
    for s in contenedor.stats(stream=True, decode=True):
        if detener.is_set():
            break
        if not s.get("precpu_stats", {}).get("system_cpu_usage"):
            continue
        cpu = calcular_cpu(s)
        mem_mb, mem_pct = calcular_memoria(s)
        rx, tx = calcular_red(s)
        fila = [
            datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            contenedor.name,
            round(cpu, 4), round(100 * cpu / lim, 2),
            round(mem_mb, 2), round(mem_pct, 2),
            round(rx, 1), round(tx, 1),
            s.get("pids_stats", {}).get("current", 0),
        ] + leer_metricas_app(url) + [calcular_throttle(s)]
        with lock:
            escritor.writerow(fila)
            archivo.flush()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--contenedores", nargs="+", required=True,
                   help="name or name=http://host:port (to also read its /metrics)")
    p.add_argument("--salida", default="metricas.csv")
    args = p.parse_args()

    clientes = {}

    def cliente_para(host):
        if host not in clientes:
            c = docker.DockerClient(base_url=f"tcp://{host}:2375") if host else docker.from_env()
            clientes[host] = (c, c.info()["NCPU"])
        return clientes[host]

    with open(args.salida, "w", newline="") as f:
        escritor = csv.writer(f)
        escritor.writerow(COLUMNAS)
        for item in args.contenedores:
            nombre, _, url = item.partition("=")
            nombre, _, host = nombre.partition("@")
            cliente, nucleos_host = cliente_para(host)
            c = cliente.containers.get(nombre)
            print(f"Monitoring {c.name} | CPU limit: {limite_cpu(c, nucleos_host)} cores | "
                  f"/metrics: {url or 'no'}")
            threading.Thread(target=monitorear, args=(c, url or None, escritor, f, nucleos_host),
                             daemon=True).start()
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            detener.set()
            print(f"\nStopped. Data saved to {args.salida}")


if __name__ == "__main__":
    main()