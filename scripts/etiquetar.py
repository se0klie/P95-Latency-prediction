import argparse
import glob
import json
import os

import numpy as np
import pandas as pd

CON_HISTORIA = ["cpu_pct_limite", "throttle_pct", "inflight_por_nucleo", "lat_rel"]
SENALES_BASE = ["cpu_pct_limite", "mem_pct_limite", "throttle_pct", "inflight_por_nucleo",
                "rps_por_nucleo", "lat_rel", "lat_avg_rel", "tasa_error", "lectura_fallida"]
FEATURES = SENALES_BASE + [f"{c}_{s}" for c in CON_HISTORIA
                           for s in ("lag1", "lag2", "lag5", "media5", "delta1", "pendiente5")]
META = ["corrida", "escenario", "contenedor", "config", "timestamp"]
TARGET = ["lat_actual_ms", "lat_futura_ms", "futura_imputada", "log_cambio"]


def cargar(carpeta):
    partes = []
    for ruta in sorted(glob.glob(os.path.join(carpeta, "*.csv"))):
        nombre = os.path.splitext(os.path.basename(ruta))[0]
        df = pd.read_csv(ruta, parse_dates=["timestamp"])
        df["escenario"] = nombre.split("_")[0]
        df["corrida"] = nombre
        partes.append(df)
    if not partes:
        raise SystemExit(f"No hay CSV en {carpeta}")
    df = pd.concat(partes, ignore_index=True)
    df["config"] = df.groupby(["corrida", "contenedor"])["config"].transform(
        lambda s: s.dropna().iloc[0] if s.notna().any() else np.nan)
    return df.dropna(subset=["config"]).copy()


def construir_features(g):
    g = g.sort_values("timestamp").copy()
    g["lectura_fallida"] = g["latencia_p95_ms"].isna().astype(int)
    if "throttle_docker" in g:
        g["throttle_pct"] = g["throttle_docker"].fillna(g["throttle_pct"])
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


def construir_target(g, h, valor_sin_respuesta):
    observada = g["latencia_p95_ms"].where(g["lectura_fallida"] == 0, valor_sin_respuesta)
    g["lat_actual_ms"] = observada.clip(lower=1)
    g["lat_futura_ms"] = g["lat_actual_ms"].shift(-h)
    g["futura_imputada"] = g["lectura_fallida"].shift(-h)
    g["log_cambio"] = np.log1p(g["lat_futura_ms"]) - np.log1p(g["lat_actual_ms"])
    return g


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--datos", default="datos")
    p.add_argument("--salida", default="datos_etiquetados.csv")
    p.add_argument("--horizonte", type=int, default=3, help="segundos hacia adelante del target")
    p.add_argument("--valor-sin-respuesta", type=float, default=10000,
                   help="ms asumidos cuando el nodo no respondió (timeout del cliente)")
    a = p.parse_args()

    grupos = []
    for _, g in cargar(a.datos).groupby(["corrida", "contenedor"]):
        grupos.append(construir_target(construir_features(g), a.horizonte, a.valor_sin_respuesta))
    d = pd.concat(grupos, ignore_index=True).dropna(subset=["lat_futura_ms"])
    d[FEATURES] = d[FEATURES].replace([np.inf, -np.inf], np.nan).fillna(0)
    d[META + FEATURES + TARGET].to_csv(a.salida, index=False)

    with open(a.salida + ".meta.json", "w") as f:
        json.dump({"features": FEATURES, "datos_crudos": a.datos, "horizonte_latencia": a.horizonte,
                   "valor_sin_respuesta_ms": a.valor_sin_respuesta}, f, indent=2)

    cambio_grande = d["log_cambio"].abs() > np.log(2)
    print(f"{len(d)} filas etiquetadas, {len(FEATURES)} señales -> {a.salida}")
    print(f"Target: p95 en los próximos {a.horizonte} s | mediana {d['lat_futura_ms'].median():.0f} ms | "
          f"imputado (nodo sin responder) {d['futura_imputada'].mean():.1%}")
    print(f"Cambios grandes (la p95 futura es más del doble o menos de la mitad de la actual): "
          f"{cambio_grande.sum()} filas ({cambio_grande.mean():.1%})")

    print("\nPor tipo de nodo:")
    r = d.assign(cambio_grande=cambio_grande).groupby("config").agg(
        filas=("lat_futura_ms", "size"),
        p95_mediana_ms=("lat_futura_ms", "median"),
        imputado_pct=("futura_imputada", lambda s: 100 * s.mean()),
        cambios_grandes=("cambio_grande", "sum"))
    print(r.round(1).sort_values("p95_mediana_ms").to_string())


if __name__ == "__main__":
    main()