import argparse
import collections
import csv
import json
import os
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import pandas as pd
from xgboost import XGBRegressor

sys.path.insert(0, os.path.join(os.getcwd(), "scripts"))
import colector_stack as col                      
import colector_teastore as col_local
from etiquetar_teastore import construir_features  

HISTORIA_S = 150
LAT_MAX_MS = 10000.0
ERROR_MAX = 0.5
PESO_HARDWARE = 0.30
PESO_ERRORES = 0.70

predicciones, estado = {}, {}
bloqueo_pred = threading.Lock()
ultimas_filas, ultimo_ciclo = {}, {"caddy_ok": 0, "timestamp": 0.0}  

SERIES_NODO = [
    ("balanceador_nodo_cpu_nucleos", "CPU cores used by the node's stack", "cpu_nucleos"),
    ("balanceador_nodo_cpu_limite", "CPU limit of the node's stack (cores)", "cpu_limite"),
    ("balanceador_nodo_cpu_pct_limite", "CPU used as % of the limit", "cpu_pct_limite"),
    ("balanceador_nodo_mem_mb", "Memory used by the node's stack (MB)", "mem_mb"),
    ("balanceador_nodo_mem_pct_limite", "Memory used as % of the limit", "mem_pct_limite"),
    ("balanceador_nodo_throttle_pct", "% of CPU periods throttled", "throttle_docker"),
]
SERIES_CADDY = [
    ("balanceador_caddy_inflight", "Requests in flight to the upstream", "inflight"),
    ("balanceador_caddy_rps", "Requests per second (Caddy window)", "rps"),
    ("balanceador_caddy_latencia_avg_ms", "Average latency in the Caddy window (ms)", "latencia_avg_ms"),
    ("balanceador_caddy_latencia_p95_ms", "p95 latency in the Caddy window (ms)", "latencia_p95_ms"),
    ("balanceador_caddy_tasa_error", "Error rate in the Caddy window", "tasa_error"),
    ("balanceador_caddy_solicitudes_ventana", "Requests in the Caddy window", "solicitudes_ventana"),
]
REGLAS = ("model", "no_traffic", "failing")
SERVICIOS_PILA_LOCAL = ("registry", "persistence", "auth", "image", "recommender", "webui")


def contenedores_pila_local(nombre):
    prefijo, separador, replica = nombre.rpartition("-")
    if not separador or prefijo not in ("webui", "st-webui") or not replica.isdigit():
        return [nombre]
    return [f"st-{servicio}-{replica}" for servicio in SERVICIOS_PILA_LOCAL]


def agregar_metricas_docker(datos):
    nucleos_host = max(d["cpu_limite_host"] for d in datos)
    if all(d["cpu_limite_configurado"] for d in datos):
        cpu_limite = min(sum(d["cpu_limite"] for d in datos), nucleos_host)
    else:
        cpu_limite = nucleos_host

    if all(d["mem_limite_mb"] > 0 for d in datos):
        mem_limite_mb = sum(d["mem_limite_mb"] for d in datos)
    else:
        mem_limite_mb = 0

    cpu_nucleos = sum(d["cpu_nucleos"] for d in datos)
    mem_mb = sum(d["mem_mb"] for d in datos)
    throttle_periodos = sum(d["throttle_periodos"] for d in datos)
    throttle_frenados = sum(d["throttle_frenados"] for d in datos)
    return {
        "config": f"cpu{cpu_limite:g}_m{mem_limite_mb:g}",
        "cpu_nucleos": cpu_nucleos,
        "cpu_pct_limite": 100 * cpu_nucleos / cpu_limite if cpu_limite else 0,
        "cpu_limite": cpu_limite,
        "mem_mb": mem_mb,
        "mem_pct_limite": 100 * mem_mb / mem_limite_mb if mem_limite_mb else 0,
        "throttle_docker": 100 * throttle_frenados / throttle_periodos if throttle_periodos else 0,
    }


def fila_actual(nombre, upstream, est, ok, colector=col, contenedores=None):
    nombres = contenedores or [nombre]
    with colector.bloqueo:
        datos = [dict(colector.ultimo_docker.get(n, {})) for n in nombres]
    if any(not d for d in datos):
        return None
    d = agregar_metricas_docker(datos) if contenedores else datos[0]
    e = est.get(upstream, {})
    return {
        "timestamp": pd.Timestamp.now(tz="UTC"), "contenedor": nombre, "config": d["config"],
        "cpu_nucleos": d["cpu_nucleos"], "cpu_pct_limite": d["cpu_pct_limite"], "cpu_limite": d["cpu_limite"],
        "mem_mb": d["mem_mb"], "mem_pct_limite": d["mem_pct_limite"], "throttle_docker": d["throttle_docker"],
        "inflight": e.get("inflight", np.nan), "rps": e.get("rps", np.nan),
        "latencia_avg_ms": e.get("latency_avg_ms", np.nan), "latencia_p95_ms": e.get("latency_p95_ms", np.nan),
        "tasa_error": e.get("error_rate", np.nan), "solicitudes_ventana": e.get("requests_window", 0),
        "estadisticas_ok": ok,
    }


def calcular_salud(fila):
    cpu, mem = fila.get("cpu_pct_limite"), fila.get("mem_pct_limite")
    if any(v is None or not np.isfinite(v) for v in (cpu, mem)):
        return None
    errores = fila.get("tasa_error")
    if errores is None or not np.isfinite(errores):
        if not fila.get("estadisticas_ok"):
            return None
        errores = 0.0
    hardware = max(0.0, min(1 - cpu / 100, 1 - mem / 100))
    sin_errores = max(0.0, 1 - min(max(errores, 0.0), 1.0))
    salud = 100 * (PESO_HARDWARE * hardware + PESO_ERRORES * sin_errores)
    return round(max(0.0, min(100.0, salud)), 2)


def predecir(modelo, features, historia):
    g = construir_features(pd.DataFrame(list(historia)))
    ultima = g.iloc[[-1]].copy()
    cruda = historia[-1]
    if cruda["solicitudes_ventana"] and cruda["tasa_error"] >= ERROR_MAX:
        return LAT_MAX_MS, float(ultima["latencia_p95_ms"].iloc[0]), "failing"
    lat_actual = max(float(ultima["latencia_p95_ms"].iloc[0]), 1.0)
    ultima["log_lat_actual"] = np.log1p(lat_actual)
    X = ultima[features].replace([np.inf, -np.inf], np.nan).fillna(0)
    cambio = float(modelo.predict(X)[0])
    pred = float(np.clip(np.expm1(np.log1p(lat_actual) + cambio), 1, LAT_MAX_MS))
    return pred, lat_actual, "no_traffic" if int(ultima["lectura_fallida"].iloc[0]) else "model"


def texto_prometheus():
    """/predicciones, /estado and the collected agent + Caddy metrics in Prometheus text format."""
    lineas = []

    def serie(nombre, ayuda, valores):
        lineas.extend([f"# HELP {nombre} {ayuda}", f"# TYPE {nombre} gauge"])
        for etiquetas, v in valores:
            if v is None or v == "" or (isinstance(v, float) and not np.isfinite(v)):
                continue                                 # no data: omit the sample
            et = ",".join(f'{k}="{val}"' for k, val in etiquetas.items())
            lineas.append(f"{nombre}{{{et}}} {float(v)!r}" if et else f"{nombre} {float(v)!r}")

    et = lambda n, up, cfg: {"nodo": n, "upstream": up, "config": cfg}
    serie("balanceador_prediccion_ms", "Latency predicted by the model (ms), as served on /predicciones",
          [(et(n, e["upstream"], e["config"]), e["prediccion_ms"]) for n, e in estado.items()])
    serie("balanceador_latencia_actual_ms", "p95 latency the prediction started from (ms)",
          [(et(n, e["upstream"], e["config"]), e["actual_ms"]) for n, e in estado.items()])
    serie("balanceador_salud", "Health score per upstream (0-100)",
          [(et(n, f["upstream"], f["config"]), f.get("salud")) for n, f in ultimas_filas.items()])
    serie("balanceador_regla", "Rule that produced the prediction (1 = active)",
          [({**et(n, e["upstream"], e["config"]), "regla": r}, int(e["regla"] == r))
           for n, e in estado.items() for r in REGLAS])
    for nombre, ayuda, columna in SERIES_NODO + SERIES_CADDY:
        serie(nombre, ayuda, [(et(n, f["upstream"], f["config"]), f.get(columna))
                              for n, f in ultimas_filas.items()])
    serie("balanceador_caddy_ok", "1 if the last read of Caddy /estadisticas succeeded",
          [({}, ultimo_ciclo["caddy_ok"])])
    serie("balanceador_ultimo_ciclo_timestamp_seconds", "Unix time of the predictor's last cycle",
          [({}, ultimo_ciclo["timestamp"])])
    return "\n".join(lineas) + "\n"


class Servidor(BaseHTTPRequestHandler):
    def do_GET(self):
        tipo = "application/json"
        with bloqueo_pred:
            if self.path.startswith("/predicciones"):
                cuerpo = json.dumps(predicciones)
            elif self.path.startswith("/estado"):
                cuerpo = json.dumps(estado, indent=2, default=str)
            elif self.path.startswith("/metrics"):
                cuerpo, tipo = texto_prometheus(), "text/plain; version=0.0.4"
            else:
                self.send_error(404)
                return
        self.send_response(200)
        self.send_header("Content-Type", tipo)
        self.end_headers()
        self.wfile.write(cuerpo.encode())

    def log_message(self, *args):
        pass


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--modelo", default="modelo_teastore")
    p.add_argument("--nodos", nargs="+", default=["webui-1@10.10.1.3=10.10.1.3:8080",
                                                  "webui-2@10.10.1.4=10.10.1.4:8080",
                                                  "webui-3@10.10.1.5=10.10.1.5:8080"])
    p.add_argument("--caddy", default="http://10.10.1.2:9200/estadisticas")
    p.add_argument("--host", default="10.10.1.1")
    p.add_argument("--puerto", type=int, default=9100)
    p.add_argument("--log", default="predicciones.csv")
    a = p.parse_args()

    modelo = XGBRegressor()
    modelo.load_model(os.path.join(a.modelo, "modelo.json"))
    features = json.load(open(os.path.join(a.modelo, "meta.json")))["features"]

    nodos = []
    for item in a.nodos:
        izq, _, upstream = item.partition("=")
        nombre, _, host_docker = izq.partition("@")
        if host_docker:
            colector = col
            contenedores = None
            threading.Thread(target=colector.vigilar_docker, args=(nombre, host_docker), daemon=True).start()
        else:
            colector = col_local
            contenedores = contenedores_pila_local(nombre)
            for contenedor in contenedores:
                threading.Thread(target=colector.vigilar_docker, args=(contenedor, None), daemon=True).start()
        nodos.append((nombre, upstream, colector, contenedores))
    historias = {n: collections.deque(maxlen=HISTORIA_S) for n, _, _, _ in nodos}

    servidor = ThreadingHTTPServer((a.host, a.puerto), Servidor)
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    print(f"Model {a.modelo} ({len(features)} features) | serving http://{a.host}:{a.puerto}/predicciones",
          flush=True)

    os.makedirs(os.path.dirname(a.log) or ".", exist_ok=True)
    with open(a.log, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["timestamp", "nodo", "upstream", "lat_actual_ms", "prediccion_ms", "regla"])
        while True:
            inicio = time.time()
            est, ok = col.leer_caddy(a.caddy)
            nuevas, nuevo_estado, filas = {}, {}, {}
            for nombre, upstream, colector, contenedores in nodos:
                fila = fila_actual(nombre, upstream, est, ok, colector, contenedores)
                if fila is None:
                    continue
                fila["salud"] = calcular_salud(fila)
                filas[nombre] = {**fila, "upstream": upstream}
                historias[nombre].append(fila)
                if len(historias[nombre]) < 5:
                    continue
                pred, actual, regla = predecir(modelo, features, historias[nombre])
                nuevas[upstream] = round(pred, 1)
                nuevo_estado[nombre] = {"upstream": upstream, "actual_ms": round(actual, 1),
                                        "prediccion_ms": round(pred, 1), "regla": regla, "config": fila["config"],
                                        "salud": fila["salud"]}
                w.writerow([datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                            nombre, upstream, round(actual, 1), round(pred, 1), regla])
            with bloqueo_pred:
                if ok and nuevas:
                    predicciones.clear(); predicciones.update(nuevas)
                    estado.clear(); estado.update(nuevo_estado)
                ultimas_filas.clear(); ultimas_filas.update(filas)
                ultimo_ciclo.update(caddy_ok=ok, timestamp=time.time())
            f.flush()
            time.sleep(max(0.0, 1.0 - (time.time() - inicio)))


if __name__ == "__main__":
    main()
