import argparse
import glob
import json
import os
import re

import numpy as np
import pandas as pd

CON_HISTORIA = ["cpu_pct_limite", "throttle_pct", "inflight_por_nucleo", "lat_rel"]
SENALES_BASE = ["cpu_pct_limite", "mem_pct_limite", "throttle_pct", "inflight_por_nucleo",
                "rps_por_nucleo", "lat_rel", "lat_avg_rel", "tasa_error", "lectura_fallida"]
FEATURES = SENALES_BASE + [f"{c}_{s}" for c in CON_HISTORIA
                           for s in ("lag1", "lag2", "lag5", "media5", "delta1", "pendiente5")]
META = ["corrida", "escenario", "perfil", "contenedor", "config", "timestamp", "t_s"]
TARGET = ["lat_actual_ms", "lat_futura_ms", "log_cambio"]
PATRON = re.compile(r"^(?P<escenario>[a-z]+)_(?P<perfil>p\d+)_(?P<rep>\d+)$")


def cargar(carpeta):
    partes = []
    for ruta in sorted(glob.glob(os.path.join(carpeta, "*.csv"))):
        nombre = os.path.splitext(os.path.basename(ruta))[0]
        m = PATRON.match(nombre)
        if not m:
            print(f"  skipped (not a campaign run): {nombre}")
            continue
        df = pd.read_csv(ruta, parse_dates=["timestamp"])
        df["corrida"], df["escenario"], df["perfil"] = nombre, m["escenario"], m["perfil"]
        df["t_s"] = (df["timestamp"] - df["timestamp"].min()).dt.total_seconds()
        partes.append(df)
    if not partes:
        raise SystemExit(f"No campaign CSVs in {carpeta}")
    return pd.concat(partes, ignore_index=True)


def construir_features(g):
    g = g.sort_values("timestamp").copy()
    sin_dato = (g["estadisticas_ok"].fillna(0) == 0) | (g["solicitudes_ventana"].fillna(0) == 0)
    g["lectura_fallida"] = sin_dato.astype(int)
    for col in ("latencia_p95_ms", "latencia_avg_ms", "tasa_error"):
        g[col] = g[col].where(~sin_dato)          # no requests -> no latency, carry the last one
    g["throttle_pct"] = g["throttle_docker"]
    cols = ["cpu_pct_limite", "mem_pct_limite", "inflight", "rps", "latencia_avg_ms",
            "latencia_p95_ms", "tasa_error", "throttle_pct", "cpu_limite"]
    g[cols] = g[cols].apply(pd.to_numeric, errors="coerce").ffill().fillna(0)
    nucleos = g["cpu_limite"].replace(0, np.nan).ffill().bfill().fillna(1)

    g["inflight_por_nucleo"] = g["inflight"] / nucleos
    g["rps_por_nucleo"] = g["rps"] / nucleos
    con_trafico = g["latencia_p95_ms"].where(~sin_dato)
    base = con_trafico.rolling(120, min_periods=5).quantile(0.1).ffill()
    base = base.fillna(con_trafico.expanding().min()).fillna(1).clip(lower=1)
    g["lat_rel"] = g["latencia_p95_ms"] / base
    g["lat_avg_rel"] = g["latencia_avg_ms"] / base

    for col in CON_HISTORIA:
        for k in (1, 2, 5):
            g[f"{col}_lag{k}"] = g[col].shift(k)
        g[f"{col}_media5"] = g[col].rolling(5, min_periods=1).mean()
        g[f"{col}_delta1"] = g[col].diff(1)
        g[f"{col}_pendiente5"] = (g[col] - g[col].shift(5)) / 5
    return g


def construir_target(g, h):
    g["lat_actual_ms"] = g["latencia_p95_ms"].clip(lower=1)
    medida_futura = g["lectura_fallida"].shift(-h) == 0
    g["lat_futura_ms"] = g["latencia_p95_ms"].shift(-h).where(medida_futura).clip(lower=1)
    g["log_cambio"] = np.log1p(g["lat_futura_ms"]) - np.log1p(g["lat_actual_ms"])
    return g


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--datos", default="datos_teastore")
    p.add_argument("--salida", default="datos_teastore_etiquetados.csv")
    p.add_argument("--horizonte", type=int, default=3, help="seconds ahead of the target")
    p.add_argument("--duracion", type=float, default=300, help="k6 load duration of each run (s)")
    p.add_argument("--margen", type=float, default=5,
                   help="seconds kept after the load ends (the collector starts ~3 s before k6)")
    a = p.parse_args()

    d0 = cargar(a.datos)
    grupos = []
    for _, g in d0.groupby(["corrida", "contenedor"]):
        g = g[g["t_s"] <= a.duracion + a.margen]          # trim the end of the run (k6 stopping)
        grupos.append(construir_target(construir_features(g), a.horizonte))
    d = pd.concat(grupos, ignore_index=True)
    sin_futuro = d["lat_futura_ms"].isna()
    d = d[~sin_futuro].copy()
    d[FEATURES] = d[FEATURES].replace([np.inf, -np.inf], np.nan).fillna(0)
    d[META + FEATURES + TARGET].to_csv(a.salida, index=False)

    with open(a.salida + ".meta.json", "w") as f:
        json.dump({"features": FEATURES, "datos_crudos": a.datos, "horizonte_latencia": a.horizonte,
                   "valor_sin_respuesta_ms": 10000, "origen_latencia": "caddy",
                   "duracion_s": a.duracion}, f, indent=2)

    cambio_grande = d["log_cambio"].abs() > np.log(2)
    print(f"\n{len(d)} labeled rows, {len(FEATURES)} signals -> {a.salida}")
    print(f"Dropped (no measured future): {int(sin_futuro.sum())} rows")
    print(f"Runs: {d['corrida'].nunique()} | node types: {d['config'].nunique()}")
    print(f"Target: p95 over the next {a.horizonte} s | median {d['lat_futura_ms'].median():.0f} ms | "
          f">= 5 s: {(d['lat_futura_ms'] >= 5000).mean():.1%}")
    print(f"Large changes (future p95 more than double or less than half the current): "
          f"{cambio_grande.sum()} rows ({cambio_grande.mean():.1%})")
    print("\nBy node type:")
    r = d.assign(cambio_grande=cambio_grande, saturada=d["lat_futura_ms"] >= 5000).groupby("config").agg(
        rows=("lat_futura_ms", "size"), runs=("corrida", "nunique"),
        p95_median_ms=("lat_futura_ms", "median"),
        saturated_pct=("saturada", lambda s: 100 * s.mean()),
        large_changes=("cambio_grande", "sum"))
    print(r.round(1).sort_values("p95_median_ms").to_string())


if __name__ == "__main__":
    main()