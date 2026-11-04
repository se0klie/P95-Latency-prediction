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
import scripts.colector_teastore as col                 
from scripts.etiquetar_teastore import construir_features  

HISTORIA_S = 150
LAT_MAX_MS = 10000.0
ERROR_MAX = 0.5

predicciones, estado = {}, {}
bloqueo_pred = threading.Lock()


def fila_actual(nombre, upstream, est, ok):
    with col.bloqueo:
        d = dict(col.ultimo_docker.get(nombre, {}))
    if not d:
        return None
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


class Servidor(BaseHTTPRequestHandler):
    def do_GET(self):
        with bloqueo_pred:
            if self.path.startswith("/predicciones"):
                cuerpo = json.dumps(predicciones)
            elif self.path.startswith("/estado"):
                cuerpo = json.dumps(estado, indent=2, default=str)
            else:
                self.send_error(404)
                return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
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
        nodos.append((nombre, upstream))
        threading.Thread(target=col.vigilar_docker, args=(nombre, host_docker or None), daemon=True).start()
    historias = {n: collections.deque(maxlen=HISTORIA_S) for n, _ in nodos}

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
            nuevas, nuevo_estado = {}, {}
            for nombre, upstream in nodos:
                fila = fila_actual(nombre, upstream, est, ok)
                if fila is None:
                    continue
                historias[nombre].append(fila)
                if len(historias[nombre]) < 5:
                    continue
                pred, actual, regla = predecir(modelo, features, historias[nombre])
                nuevas[upstream] = round(pred, 1)
                nuevo_estado[nombre] = {"upstream": upstream, "actual_ms": round(actual, 1),
                                        "prediccion_ms": round(pred, 1), "regla": regla, "config": fila["config"]}
                w.writerow([datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                            nombre, upstream, round(actual, 1), round(pred, 1), regla])
            if ok and nuevas:                        
                with bloqueo_pred:
                    predicciones.clear(); predicciones.update(nuevas)
                    estado.clear(); estado.update(nuevo_estado)
            f.flush()
            time.sleep(max(0.0, 1.0 - (time.time() - inicio)))


if __name__ == "__main__":
    main()