import argparse
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
import cambio_log
import joblib
import numpy as np
import pandas as pd

latest = {"t_s": None, "predicciones": {}}


class PredictionServer(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.rstrip("/") != "/predicciones":
            self.send_error(404)
            return
        body = json.dumps(latest, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--modelo", default="resultados_t4", help="folder with modelo_seleccionado.joblib")
    p.add_argument("--datos", default="dataset_stack/evaluacion.csv", help="dataset to replay")
    p.add_argument("--corrida", help="run to replay (default: the one with the largest latency variation)")
    p.add_argument("--velocidad", type=float, default=0.0, help="real seconds per simulated second (0 = no pause)")
    p.add_argument("--puerto", type=int, help="publishes the estimates at /predicciones")
    p.add_argument("--salida", default="demo_predicciones.csv", help="CSV with the estimates")
    a = p.parse_args()

    model = joblib.load(os.path.join(a.modelo, "modelo_seleccionado.joblib"))
    meta = json.load(open(os.path.join(a.modelo, "meta_modelo.json")))
    feats, h = meta["features"], int(meta.get("horizonte_s", 3))
    d = pd.read_csv(a.datos)
    d[feats] = d[feats].replace([np.inf, -np.inf], np.nan).fillna(0)
    d["lat_actual_ms"] = d["lat_actual_ms"].fillna(np.exp(d["log_lat_actual"]))

    run = a.corrida or d.groupby("corrida")["lat_futura_ms"].std().idxmax()
    g = d[d["corrida"] == run].sort_values(["t_s", "contenedor"])
    if g.empty:
        raise SystemExit(f"Run {run} is not in {a.datos}")
    print(f"Model: {meta['modelo']} | run: {run} | replicas: {sorted(g['contenedor'].unique())}")

    if a.puerto:
        threading.Thread(target=HTTPServer(("0.0.0.0", a.puerto), PredictionServer).serve_forever,
                         daemon=True).start()
        print(f"Estimates published at http://localhost:{a.puerto}/predicciones")

    records, times = [], []
    print(f"\n{'t':>4} " + " | ".join(f"{c:>26}" for c in sorted(g["contenedor"].unique())))
    for t, obs in g.groupby("t_s"):
        t0 = time.perf_counter()
        pred = model.predict(obs[feats]) 
        times.append((time.perf_counter() - t0) * 1000)
        latest["t_s"] = int(t)
        latest["predicciones"] = {c: round(float(v), 1) for c, v in zip(obs["contenedor"], pred)}
        for (_, row), v in zip(obs.iterrows(), pred):
            records.append({"t_s": t, "contenedor": row["contenedor"], "config": row["config"],
                            "lat_actual_ms": row["lat_actual_ms"], "estimada_ms": v,
                            "real_ms": row["lat_futura_ms"]})
        cells = [f"current {r.lat_actual_ms:7.0f} -> est {v:7.0f} ms" for r, v in zip(obs.itertuples(), pred)]
        if t % 10 == 0:
            print(f"{t:>4} " + " | ".join(cells))
        if a.velocidad:
            time.sleep(a.velocidad)

    r = pd.DataFrame(records)
    r.to_csv(a.salida, index=False)
    mae_model = (r["estimada_ms"] - r["real_ms"]).abs().mean()
    mae_naive = (r["lat_actual_ms"] - r["real_ms"]).abs().mean()
    times = np.array(times)
    print(f"\n{len(r)} estimates | model MAE {mae_model:.1f} ms vs naive {mae_naive:.1f} ms (compared at t+{h})")
    print(f"Time per decision (3 replicas): mean {times.mean():.2f} ms, p99 {np.percentile(times, 99):.2f} ms")
    print(f"Estimates saved to {a.salida}")


if __name__ == "__main__":
    main()
