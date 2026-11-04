import argparse
import glob
import json
import os
import re

import numpy as np
import pandas as pd

PATRON = re.compile(r"^(?P<bal>rr|lc|ml)_(?P<esc>[a-z]+)_(?P<perfil>p\d+)_(?P<rep>\d+)$")
METRICAS = { 
    "p95_ms": ("p95_ms", True), "p99_ms": ("p99_ms", True), "avg_ms": ("avg_ms", True),
    "sla_%": ("sla_%", False), "ok_rps": ("ok_rps", False), "error_%": ("error_%", True),
    "cpu_%": ("cpu_%", True), "cpu_gap_%": ("cpu_gap_%", True),
}


def valores(m):
    return m.get("values", m) if isinstance(m, dict) else {}


def leer_k6(ruta):
    met = json.load(open(ruta)).get("metrics", {})
    dur = valores(met.get("http_req_duration", {}))
    reqs = valores(met.get("http_reqs", {}))
    fallos = valores(met.get("http_req_failed", {}))
    sla = valores(met.get("dentro_sla", {}))
    tasa_fallo = fallos.get("value", fallos.get("rate", np.nan))
    return {
        "avg_ms": dur.get("avg"), "p50_ms": dur.get("med"), "p95_ms": dur.get("p(95)"), "p99_ms": dur.get("p(99)"),
        "requests": reqs.get("count"), "error_%": 100 * tasa_fallo if tasa_fallo is not None else np.nan,
        "ok_rps": reqs.get("rate", np.nan) * (1 - (tasa_fallo or 0)),
        "sla_%": 100 * sla.get("value", sla.get("rate", np.nan)) if sla else np.nan,
    }


def leer_recursos(ruta):
    if not os.path.exists(ruta):
        return {}
    d = pd.read_csv(ruta)
    if d.empty:
        return {}
    cpu = d.groupby("contenedor")["cpu_pct_limite"].mean()
    mem = d.groupby("contenedor")["mem_pct_limite"].mean()
    return {"cpu_%": cpu.mean(), "cpu_gap_%": cpu.max() - cpu.min(), "mem_%": mem.mean()}


def wilcoxon(a, b):
    try:
        from scipy.stats import wilcoxon as w
        if np.allclose(a, b):
            return np.nan
        return w(a, b).pvalue
    except Exception:
        return np.nan


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--datos", default="datos_eval")
    p.add_argument("--resultados", default="resultados_eval")
    p.add_argument("--salida", default="evaluacion")
    a = p.parse_args()

    filas = []
    for ruta in sorted(glob.glob(os.path.join(a.resultados, "*.json"))):
        nombre = os.path.basename(ruta)[:-5]
        m = PATRON.match(nombre)
        if not m:
            continue
        fila = {"run": nombre, "balancer": m["bal"], "scenario": m["esc"], "profile": m["perfil"],
                "rep": int(m["rep"])}
        fila.update(leer_k6(ruta))
        fila.update(leer_recursos(os.path.join(a.datos, nombre + ".csv")))
        filas.append(fila)
    if not filas:
        raise SystemExit(f"No evaluation results in {a.resultados}/")
    d = pd.DataFrame(filas)
    os.makedirs(a.salida, exist_ok=True)
    d.to_csv(os.path.join(a.salida, "corridas.csv"), index=False)
    pd.set_option("display.width", 220)

    cols = ["p50_ms", "p95_ms", "p99_ms", "sla_%", "ok_rps", "error_%", "cpu_%", "cpu_gap_%", "mem_%"]
    cols = [c for c in cols if c in d]
    orden = [b for b in ("rr", "lc", "ml") if b in d["balancer"].unique()]

    print(f"Runs: {len(d)} | balancers: {', '.join(orden)} | scenarios: {d['scenario'].nunique()} | "
          f"profiles: {d['profile'].nunique()} | repetitions: {d['rep'].nunique()}")
    print("\n=== Overall (mean over all runs) ===")
    general = d.groupby("balancer")[cols].mean().loc[orden]
    print(general.round(1).to_string())
    general.to_csv(os.path.join(a.salida, "resumen_balanceador.csv"))

    print("\n=== By scenario (mean over profiles and repetitions) ===")
    por_esc = d.groupby(["scenario", "balancer"])[["p95_ms", "p99_ms", "sla_%", "ok_rps", "error_%", "cpu_%"]].mean()
    print(por_esc.round(1).to_string())
    por_esc.to_csv(os.path.join(a.salida, "resumen_escenario.csv"))

    claves = ["scenario", "profile", "rep"]
    piv = {met: d.pivot_table(index=claves, columns="balancer", values=met) for met in METRICAS if met in d}
    comp = []
    for ref in [b for b in ("rr", "lc") if b in orden]:
        if "ml" not in orden:
            break
        for met, (_, menor_mejor) in METRICAS.items():
            if met not in piv:
                continue
            par = piv[met][[ref, "ml"]].dropna()
            if par.empty:
                continue
            mejora = (par[ref].mean() - par["ml"].mean()) / abs(par[ref].mean()) * 100
            if not menor_mejor:
                mejora = -mejora
            gana = (par["ml"] < par[ref]) if menor_mejor else (par["ml"] > par[ref])
            comp.append({"ML vs": ref.upper(), "metric": met, "pairs": len(par),
                         "baseline_mean": par[ref].mean(), "ml_mean": par["ml"].mean(),
                         "ML improvement_%": mejora, "ML better in_%": 100 * gana.mean(),
                         "wilcoxon_p": wilcoxon(par[ref].values, par["ml"].values)})
    if comp:
        c = pd.DataFrame(comp)
        print("\n=== ML against each baseline (paired by scenario, profile and repetition) ===")
        print("Positive improvement = ML better. p < 0.05 = statistically significant difference.")
        print(c.round({"baseline_mean": 1, "ml_mean": 1, "ML improvement_%": 1,
                       "ML better in_%": 0, "wilcoxon_p": 4}).to_string(index=False))
        c.to_csv(os.path.join(a.salida, "comparacion_ml.csv"), index=False)
    print(f"\nTables saved in {a.salida}/")


if __name__ == "__main__":
    main()