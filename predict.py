import argparse
import json
import os
import sys

import numpy as np
import pandas as pd
from xgboost import XGBRegressor

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


HISTORIA_S = 150 
CON_HISTORIA = ["cpu_pct_limite", "throttle_pct", "inflight_por_nucleo", "lat_rel"]
SENALES_BASE = ["cpu_pct_limite", "mem_pct_limite", "throttle_pct", "inflight_por_nucleo",
                "rps_por_nucleo", "lat_rel", "lat_avg_rel", "tasa_error", "lectura_fallida"]
FEATURES = SENALES_BASE + [f"{c}_{s}" for c in CON_HISTORIA
                           for s in ("lag1", "lag2", "lag5", "media5", "delta1", "pendiente5")]
META = ["corrida", "escenario", "contenedor", "config", "timestamp"]

def construir_features(g):
    g = g.sort_values("timestamp").copy()
    g["lectura_fallida"] = g["latencia_p95_ms"].isna().astype(int)
    cols = ["cpu_pct_limite", "mem_pct_limite", "inflight", "rps", "latencia_avg_ms",
            "latencia_p95_ms", "tasa_error", "throttle_pct", "cpu_limite_app"]
    g[cols] = g[cols].ffill().fillna(0)
    nucleos = g["cpu_limite_app"].replace(0, np.nan).ffill().bfill().fillna(1)
    g["inflight_por_nucleo"] = g["inflight"] / nucleos
    g["rps_por_nucleo"] = g["rps"] / nucleos
    con_trafico = g["latencia_p95_ms"].where(g["rps"] > 0)
    base = con_trafico.rolling(120, min_periods=5).quantile(0.1).ffill()
    base = base.fillna(con_trafico).fillna(1).clip(lower=1)
    g["lat_rel"] = g["latencia_p95_ms"] / base
    g["lat_avg_rel"] = g["latencia_avg_ms"] / base
 
    for col in CON_HISTORIA:
        for k in (1, 2, 5):
            g[f"{col}_lag{k}"] = g[col].shift(k)
        g[f"{col}_media5"] = g[col].rolling(5, min_periods=1).mean()
        g[f"{col}_delta1"] = g[col].diff(1)
        g[f"{col}_pendiente5"] = (g[col] - g[col].shift(5)) / 5
    return g

 
def cargar_modelo(carpeta):
    modelo = XGBRegressor()
    modelo.load_model(os.path.join(carpeta, "modelo.json"))
    meta = json.load(open(os.path.join(carpeta, "meta.json")))
    return modelo, meta


def predecir_nodo(modelo, meta, historia):
    g = construir_features(historia.tail(HISTORIA_S))
    ultima = g.iloc[[-1]].copy()
    lat_actual = max(ultima["latencia_p95_ms"].iloc[0], 1)  
    ultima["log_lat_actual"] = np.log1p(lat_actual)
    X = ultima[meta["features"]].replace([np.inf, -np.inf], np.nan).fillna(0)
    cambio = float(modelo.predict(X)[0])
    return float(np.clip(np.expm1(np.log1p(lat_actual) + cambio), 1)), lat_actual


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--modelo", default="modelo_xgb")
    p.add_argument("--csv", required=True, help="a raw collector CSV")
    p.add_argument("--nodo", default="backend-1")
    p.add_argument("--cada", type=int, default=10, help="print one prediction every N seconds")
    a = p.parse_args()

    modelo, meta = cargar_modelo(a.modelo)
    datos = pd.read_csv(a.csv, parse_dates=["timestamp"])
    nodo = datos[datos["contenedor"] == a.nodo].sort_values("timestamp").reset_index(drop=True)
    h = meta.get("horizonte_s", 3)

    print(f"{'second':>6} {'current ms':>11} {'predicted ms':>13} {'real in ' + str(h) + ' s':>12} {'how far from real? ':>6}")
    for t in range(10, len(nodo) - h, a.cada):
        pred, actual = predecir_nodo(modelo, meta, nodo.iloc[: t + 1])
        futuro = nodo["latencia_p95_ms"].iloc[t + h]
        real = "no response" if pd.isna(futuro) else f"{futuro:.0f}"
        farness= abs(pred-actual)
        print(f"{t:>6} {actual:>11.0f} {pred:>13.0f} {real:>12} {farness:>12.2f}")


if __name__ == "__main__":
    main()