"""
Quality check of the TeaStore campaign, run by run, before labeling.

Usage (from the project root, with datos_teastore/ and resultados_teastore/ copied to your Mac):
    python scripts/revisar_teastore.py
    python scripts/revisar_teastore.py --csv revision_teastore.csv   # also saves the table

For each run it reports:
  rows            rows per replica (about 310 for a 5-minute run)
  caddy_%         % of rows with Caddy statistics
  balance         max/min requests per second among the replicas (round robin -> close to 1.0)
  weak: calm/stressed/saturated
                  % of seconds of the WEAKEST replica with p95 < 500 ms / 500 ms - 5 s / >= 5 s
  strong_p95      highest p95 (ms) of the strongest replica (it should stay low)
  k6_fail_%       % of failed requests seen by k6
  dropped         visits k6 could not start (not enough users ready)
and a list of warnings. Each scenario is expected to look different: 'constante' is mostly calm,
'rampa' and 'picos' should reach saturation at some point.
"""
import argparse
import glob
import json
import os
import re

import pandas as pd

PATRON = re.compile(r"^(?P<escenario>[a-z]+)_(?P<perfil>p\d+)_(?P<rep>\d+)\.csv$")


def cpu_de(config):
    m = re.match(r"cpu([\d.]+)_", str(config))
    return float(m.group(1)) if m else float("nan")


def k6_resumen(ruta):
    if not os.path.exists(ruta):
        return float("nan"), float("nan")
    try:
        met = json.load(open(ruta)).get("metrics", {})
        fallos = met.get("http_req_failed", {})
        tasa = fallos.get("value", fallos.get("rate"))
        dropped = met.get("dropped_iterations", {}).get("count", 0)
        return (100 * tasa if tasa is not None else float("nan")), dropped
    except Exception:
        return float("nan"), float("nan")


def revisar(ruta, dir_res):
    nombre = os.path.basename(ruta)
    m = PATRON.match(nombre)
    d = pd.read_csv(ruta)
    fila = {"run": nombre[:-4], "escenario": m["escenario"] if m else "?", "perfil": m["perfil"] if m else "?"}
    if d.empty:
        fila["aviso"] = "EMPTY FILE"
        return fila

    por_replica = d.groupby("contenedor").size()
    fila["rows"] = int(por_replica.median())
    fila["caddy_%"] = round(100 * d["estadisticas_ok"].mean(), 1)

    rps = d.groupby("contenedor")["rps"].mean()
    fila["balance"] = round(rps.max() / max(rps.min(), 1e-9), 2) if rps.min() > 0 else float("inf")

    cpus = d.groupby("contenedor")["config"].first().map(cpu_de)
    debil, fuerte = cpus.idxmin(), cpus.idxmax()
    p95 = d.loc[d["contenedor"] == debil, "latencia_p95_ms"].dropna()
    p95 = p95[p95 > 0]
    if len(p95):
        fila["weak_calm_%"] = round(100 * (p95 < 500).mean())
        fila["weak_stressed_%"] = round(100 * ((p95 >= 500) & (p95 < 5000)).mean())
        fila["weak_saturated_%"] = round(100 * (p95 >= 5000).mean())
    fila["strong_p95"] = round(d.loc[d["contenedor"] == fuerte, "latencia_p95_ms"].max())
    fila["k6_fail_%"], fila["dropped"] = k6_resumen(os.path.join(dir_res, nombre[:-4] + ".json"))
    fila["k6_fail_%"] = round(fila["k6_fail_%"], 2) if pd.notna(fila["k6_fail_%"]) else float("nan")

    avisos = []
    if fila["rows"] < 250:
        avisos.append("few rows")
    if por_replica.nunique() > 1 and por_replica.max() - por_replica.min() > 10:
        avisos.append("replicas with different row counts")
    if fila["caddy_%"] < 95:
        avisos.append("Caddy statistics missing")
    if fila["balance"] > 1.25:
        avisos.append("unbalanced traffic")
    if fila.get("weak_saturated_%", 0) > 50:
        avisos.append("weak replica collapsed most of the run")
    if fila["escenario"] in ("rampa", "picos") and fila.get("weak_calm_%", 100) == 100:
        avisos.append("weak replica never stressed")
    if fila["strong_p95"] >= 1000:
        avisos.append("strong replica also slow (shared services?)")
    fila["aviso"] = "; ".join(avisos)
    return fila


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--datos", default="datos_teastore")
    p.add_argument("--resultados", default="resultados_teastore")
    p.add_argument("--csv", default=None)
    a = p.parse_args()

    rutas = sorted(glob.glob(os.path.join(a.datos, "*.csv")))
    if not rutas:
        raise SystemExit(f"No CSV files in {a.datos}/")
    tabla = pd.DataFrame([revisar(r, a.resultados) for r in rutas])

    pd.set_option("display.width", 220)
    pd.set_option("display.max_rows", 500)
    columnas = ["run", "rows", "caddy_%", "balance", "weak_calm_%", "weak_stressed_%", "weak_saturated_%",
                "strong_p95", "k6_fail_%", "dropped", "aviso"]
    print(tabla[[c for c in columnas if c in tabla]].to_string(index=False))

    print(f"\nRuns: {len(tabla)} | profiles: {tabla['perfil'].nunique()} | scenarios: {tabla['escenario'].nunique()}")
    con_aviso = tabla[tabla["aviso"].astype(bool)]
    print(f"Runs with warnings: {len(con_aviso)}")
    print("\nWeakest replica by scenario (% of seconds, median over profiles):")
    print(tabla.groupby("escenario")[["weak_calm_%", "weak_stressed_%", "weak_saturated_%"]]
          .median().round(0).to_string())
    if a.csv:
        tabla.to_csv(a.csv, index=False)
        print(f"\nTable saved to {a.csv}")


if __name__ == "__main__":
    main()