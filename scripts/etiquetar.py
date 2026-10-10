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
META = ["corrida", "escenario", "contenedor", "config", "timestamp", "latencia_p95_ms"]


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


def construir_etiqueta(g, h, factor, delta_min, umbral_error, min_fallos=2):
    lat = g["latencia_p95_ms"]
    validas = lat[(g["rps"] > 0) & (lat > 0)]
    base = validas.quantile(0.1) if len(validas) else lat.max()
    umbral = max(factor * base, base + delta_min)

    def max_futuro(s):
        return s.shift(-1)[::-1].rolling(h, min_periods=h).max()[::-1]

    def suma_futura(s):
        return s.shift(-1)[::-1].rolling(h, min_periods=h).sum()[::-1]

    lat_fut, err_fut = max_futuro(lat), max_futuro(g["tasa_error"])
    fallos_fut = suma_futura(g["lectura_fallida"])
    g["y"] = ((lat_fut > umbral) | (err_fut > umbral_error) | (fallos_fut >= min_fallos)).astype(float)
    g.loc[lat_fut.isna(), "y"] = np.nan
    fallos_recientes = g["lectura_fallida"].rolling(h, min_periods=1).sum()
    g["saturado_ahora"] = ((lat > umbral) | (g["tasa_error"] > umbral_error) |
                           ((g["lectura_fallida"] == 1) & (fallos_recientes >= min_fallos))).astype(int)
    return g


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--datos", default="datos")
    p.add_argument("--salida", default="datos_etiquetados.csv")
    p.add_argument("--horizonte", type=int, default=5)
    p.add_argument("--factor", type=float, default=3.0)
    p.add_argument("--delta-min-ms", type=float, default=100)
    p.add_argument("--umbral-error", type=float, default=0.01)
    p.add_argument("--min-fallos", type=int, default=2)
    a = p.parse_args()

    grupos = []
    for _, g in cargar(a.datos).groupby(["corrida", "contenedor"]):
        g = construir_etiqueta(construir_features(g), a.horizonte, a.factor,
                               a.delta_min_ms, a.umbral_error, a.min_fallos)
        grupos.append(g)
    d = pd.concat(grupos, ignore_index=True).dropna(subset=["y"])
    d[FEATURES] = d[FEATURES].replace([np.inf, -np.inf], np.nan).fillna(0)
    d[META + FEATURES + ["saturado_ahora", "y"]].to_csv(a.salida, index=False)

    with open(a.salida + ".meta.json", "w") as f:
        json.dump({"features": FEATURES, "datos_crudos": a.datos, "horizonte": a.horizonte,
                   "factor": a.factor, "delta_min_ms": a.delta_min_ms,
                   "umbral_error": a.umbral_error, "min_fallos": a.min_fallos}, f, indent=2)

    print(f"{len(d)} filas etiquetadas, {len(FEATURES)} señales -> {a.salida}")
    print(f"Saturación (y=1): {d['y'].mean():.1%} de las filas")
    transicion = (d["y"] == 1) & (d["saturado_ahora"] == 0)
    print(f"Filas de transición (aún sano, saturado en <= {a.horizonte} s): {transicion.sum()}")

    print("\nPor tipo de nodo:")
    r = d.groupby("config").agg(filas=("y", "size"), saturacion_pct=("y", "mean"),
                                transiciones=("y", lambda s: transicion[s.index].sum()))
    r["saturacion_pct"] = (100 * r["saturacion_pct"]).round(1)
    print(r.sort_values("saturacion_pct").to_string())

    print("\nPor escenario de carga:")
    print((100 * d.groupby("escenario")["y"].mean()).round(1).rename("saturacion_pct").to_string())


if __name__ == "__main__":
    main()