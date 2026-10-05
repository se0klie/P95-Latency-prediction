"""
Recolector de métricas por contenedor (CPU, memoria, red, procesos) vía la API de Docker.
Escribe una fila por contenedor por segundo en un CSV.

Uso:
    pip install docker
    python colector_metricas.py --contenedores backend1 backend2 backend3 postgres --salida metricas.csv
"""
import argparse
import csv
import threading
import time
from datetime import datetime, timezone

import docker

COLUMNAS = [
    "timestamp", "contenedor",
    "cpu_nucleos",        # núcleos usados (1.0 = un núcleo completo)
    "cpu_pct_limite",     # % del límite de CPU asignado al contenedor (lo que importa para saturación)
    "mem_mb", "mem_pct_limite",
    "red_rx_kb", "red_tx_kb",  # acumulados desde el arranque
    "procesos",
]

lock = threading.Lock()
detener = threading.Event()


def limite_cpu(contenedor, nucleos_host):
    """Devuelve el límite de CPU en núcleos (si no hay límite, usa los núcleos del host)."""
    hc = contenedor.attrs["HostConfig"]
    if hc.get("NanoCpus"):
        return hc["NanoCpus"] / 1e9
    if hc.get("CpuQuota") and hc.get("CpuPeriod"):
        return hc["CpuQuota"] / hc["CpuPeriod"]
    return nucleos_host


def calcular_cpu(s):
    """Núcleos usados entre dos muestras consecutivas (misma fórmula que `docker stats`)."""
    cpu, pre = s["cpu_stats"], s["precpu_stats"]
    delta_cpu = cpu["cpu_usage"]["total_usage"] - pre["cpu_usage"].get("total_usage", 0)
    delta_sis = cpu.get("system_cpu_usage", 0) - pre.get("system_cpu_usage", 0)
    nucleos = cpu.get("online_cpus") or len(cpu["cpu_usage"].get("percpu_usage") or [1])
    if delta_sis <= 0 or delta_cpu < 0:
        return 0.0
    return (delta_cpu / delta_sis) * nucleos


def calcular_memoria(s):
    """Memoria real usada (sin caché de archivos), igual que `docker stats`."""
    m = s.get("memory_stats", {})
    detalle = m.get("stats", {})
    cache = detalle.get("inactive_file", detalle.get("total_inactive_file", 0))
    usada = max(m.get("usage", 0) - cache, 0)
    limite = m.get("limit", 0) or 1
    return usada / 1024**2, 100 * usada / limite


def calcular_red(s):
    redes = s.get("networks", {}) or {}
    rx = sum(r.get("rx_bytes", 0) for r in redes.values())
    tx = sum(r.get("tx_bytes", 0) for r in redes.values())
    return rx / 1024, tx / 1024


def monitorear(contenedor, escritor, archivo, nucleos_host):
    lim = limite_cpu(contenedor, nucleos_host)
    # stream=True entrega una muestra por segundo aprox. sin bloquear entre llamadas
    for s in contenedor.stats(stream=True, decode=True):
        if detener.is_set():
            break
        if not s.get("precpu_stats", {}).get("system_cpu_usage"):
            continue  # la primera muestra no tiene referencia previa
        cpu = calcular_cpu(s)
        mem_mb, mem_pct = calcular_memoria(s)
        rx, tx = calcular_red(s)
        fila = [
            datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            contenedor.name,
            round(cpu, 4),
            round(100 * cpu / lim, 2),
            round(mem_mb, 2), round(mem_pct, 2),
            round(rx, 1), round(tx, 1),
            s.get("pids_stats", {}).get("current", 0),
        ]
        with lock:
            escritor.writerow(fila)
            archivo.flush()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--contenedores", nargs="+", required=True, help="Nombres de los contenedores")
    p.add_argument("--salida", default="metricas.csv")
    args = p.parse_args()

    cliente = docker.from_env()
    nucleos_host = cliente.info()["NCPU"]

    with open(args.salida, "w", newline="") as f:
        escritor = csv.writer(f)
        escritor.writerow(COLUMNAS)
        hilos = []
        for nombre in args.contenedores:
            c = cliente.containers.get(nombre)
            print(f"Monitoreando {c.name} (límite CPU: {limite_cpu(c, nucleos_host)} núcleos)")
            h = threading.Thread(target=monitorear, args=(c, escritor, f, nucleos_host), daemon=True)
            h.start()
            hilos.append(h)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            detener.set()
            print(f"\nDetenido. Datos guardados en {args.salida}")


if __name__ == "__main__":
    main()