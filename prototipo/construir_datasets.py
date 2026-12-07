
import argparse
import glob
import json
import os
import re
import sys

import numpy as np
import pandas as pd

HORIZON_S = 3             
END_TRIM_S = 10              
TEST_CONFIGS = ["cpu2_m8192", "cpu3_m6144", "cpu3_m8192", "cpu6_m4096", "cpu8_m6144"]

WITH_HISTORY = ["cpu_pct_limite", "throttle_pct", "inflight_por_nucleo", "lat_rel"]
BASE_SIGNALS = ["cpu_pct_limite", "mem_pct_limite", "throttle_pct", "inflight_por_nucleo",
                "rps_por_nucleo", "lat_rel", "lat_avg_rel", "tasa_error", "lectura_fallida"]
FEATURES = BASE_SIGNALS + [f"{c}_{s}" for c in WITH_HISTORY
                           for s in ("lag1", "lag2", "lag5", "media5", "delta1", "pendiente5")]
MODEL_FEATURES = FEATURES + ["log_lat_actual"]
ID_COLUMNS = ["corrida", "escenario", "perfil", "contenedor", "config", "timestamp", "t_s"]
TARGET_COLUMNS = ["lat_actual_ms", "lat_futura_ms", "log_cambio", "rps", "n_futura"]
RAW_COLUMNS = ["timestamp", "contenedor", "config", "cpu_pct_limite", "mem_pct_limite", "inflight",
               "rps", "latencia_avg_ms", "latencia_p95_ms", "tasa_error", "solicitudes_ventana"]
LOG_ERROR = re.compile(r"Traceback|ERROR|Error:|Exception", re.IGNORECASE)


def load_runs(folder):
    runs, warnings = [], []
    for path in sorted(glob.glob(os.path.join(folder, "*.csv"))):
        name = os.path.splitext(os.path.basename(path))[0]
        log = path[:-4] + ".log"
        if os.path.exists(log) and any(LOG_ERROR.search(line) for line in open(log, errors="ignore")):
            warnings.append(f"{name}: the .log contains errors")
        d = pd.read_csv(path)
        missing = set(RAW_COLUMNS) - set(d.columns)
        if missing:
            sys.exit(f"{path}: missing columns {sorted(missing)}")
        scenario, profile = (name.split("_") + [""])[:2]
        runs.append(d.assign(corrida=name, escenario=scenario, perfil=profile))
    if not runs:
        sys.exit(f"No CSV files in {folder}")
    return pd.concat(runs, ignore_index=True), warnings


def replica_cores(g):
    for col in ("cpu_nucleos", "cpu_limite", "cpu_limite_app"):
        if col in g and (g[col] > 0).any():
            return g[col].where(g[col] > 0).ffill().bfill()
    return pd.Series(float(re.search(r"cpu(\d+(?:\.\d+)?)", g["config"].iloc[0]).group(1)), index=g.index)


def build_series(g):
    g = g.copy()
    g["timestamp"] = pd.to_datetime(g["timestamp"], utc=True, format="mixed")
    g = g.sort_values("timestamp")
    g["t_s"] = (g["timestamp"] - g["timestamp"].iloc[0]).dt.total_seconds().round().astype(int)
    g = g.drop_duplicates("t_s", keep="last").set_index("t_s")

    fixed = g[["corrida", "escenario", "perfil", "contenedor", "config"]].iloc[0]
    g = g.reindex(range(g.index.min(), g.index.max() + 1)).assign(**fixed)
    g["timestamp"] = g["timestamp"].interpolate()
    g = g.rename_axis("t_s").reset_index()

    no_measurement = g["latencia_p95_ms"].isna()
    if "estadisticas_ok" in g:
        no_measurement |= g["estadisticas_ok"].astype(str).str.lower().isin(["0", "false", "nan"])
    g["lectura_fallida"] = no_measurement.astype(int)
    g["lat_actual_ms"] = g["latencia_p95_ms"]
    g["throttle_pct"] = g["throttle_docker"] if "throttle_docker" in g else g["throttle_pct"]

    cols = ["cpu_pct_limite", "mem_pct_limite", "throttle_pct", "inflight", "rps",
            "latencia_avg_ms", "latencia_p95_ms", "tasa_error"]
    g[cols] = g[cols].ffill().fillna(0)
    cores = replica_cores(g)
    g["inflight_por_nucleo"] = g["inflight"] / cores
    g["rps_por_nucleo"] = g["rps"] / cores

    with_traffic = g["latencia_p95_ms"].where(g["rps"] > 0)
    usual = with_traffic.rolling(120, min_periods=5).quantile(0.1).ffill()
    usual = usual.fillna(with_traffic).fillna(1).clip(lower=1)
    g["lat_rel"] = g["latencia_p95_ms"] / usual
    g["lat_avg_rel"] = g["latencia_avg_ms"] / usual

    for col in WITH_HISTORY:
        for k in (1, 2, 5):
            g[f"{col}_lag{k}"] = g[col].shift(k)
        g[f"{col}_media5"] = g[col].rolling(5, min_periods=1).mean()
        g[f"{col}_delta1"] = g[col].diff()
        g[f"{col}_pendiente5"] = (g[col] - g[col].shift(5)) / 5

    g["lat_futura_ms"] = g["lat_actual_ms"].shift(-HORIZON_S)
    g["n_futura"] = g["solicitudes_ventana"].shift(-HORIZON_S)
    g["log_lat_actual"] = np.log(g["latencia_p95_ms"].clip(lower=1))
    g["log_cambio"] = np.log(g["lat_futura_ms"].clip(lower=1) / g["latencia_p95_ms"].clip(lower=1))
    return g[g["t_s"] <= g["t_s"].max() - END_TRIM_S]


def main():
    p = argparse.ArgumentParser(description="Builds the training and evaluation datasets.")
    p.add_argument("--datos", required=True, help="folder with the raw .csv and .log files")
    p.add_argument("--salida", required=True, help="output folder")
    a = p.parse_args()

    raw, warnings = load_runs(a.datos)
    d = pd.concat([build_series(g) for _, g in raw.groupby(["corrida", "contenedor"])], ignore_index=True)
    trimmed = len(d)
    d = d.dropna(subset=["lat_futura_ms", "n_futura"])
    d[MODEL_FEATURES] = d[MODEL_FEATURES].replace([np.inf, -np.inf], np.nan).fillna(0)
    d["n_futura"] = d["n_futura"].round().astype(int)

    missing = set(TEST_CONFIGS) - set(d["config"])
    if missing:
        sys.exit(f"Test configs not found: {sorted(missing)}")
    is_test = d["config"].isin(TEST_CONFIGS)
    test = d[is_test]
    train = d[~d["corrida"].isin(test["corrida"])]
    assert not set(train["config"]) & set(test["config"]) and not set(train["corrida"]) & set(test["corrida"])

    os.makedirs(a.salida, exist_ok=True)
    columns = ID_COLUMNS + MODEL_FEATURES + TARGET_COLUMNS
    train[columns].to_csv(os.path.join(a.salida, "entrenamiento.csv"), index=False)
    test[columns].to_csv(os.path.join(a.salida, "evaluacion.csv"), index=False)
    json.dump({"features": MODEL_FEATURES, "objetivo": "lat_futura_ms", "horizonte_s": HORIZON_S,
               "recorte_final_s": END_TRIM_S, "configs_evaluacion": TEST_CONFIGS,
               "configs_entrenamiento": sorted(train["config"].unique()),
               "filas_entrenamiento": len(train), "filas_evaluacion": len(test)},
              open(os.path.join(a.salida, "meta.json"), "w", encoding="utf-8"), indent=2, ensure_ascii=False)

    sudden = lambda x: int((x["log_cambio"].abs() > np.log(2)).sum())
    summary = "\n".join([
        f"Runs: {raw['corrida'].nunique()} | raw rows: {len(raw)}",
        f"After trimming the last {END_TRIM_S} s: {trimmed} | without a future window: {trimmed - len(d)} "
        f"| valid: {len(d)}",
        f"Training: {len(train)} rows, {train['corrida'].nunique()} runs, {train['config'].nunique()} configs, "
        f"{sudden(train)} sudden changes",
        f"Evaluation: {len(test)} rows, {test['corrida'].nunique()} runs, {test['config'].nunique()} configs, "
        f"{sudden(test)} sudden changes",
        f"Discarded for sharing a run with evaluation: {len(d) - len(train) - len(test)}",
    ] + warnings)
    open(os.path.join(a.salida, "resumen.txt"), "w", encoding="utf-8").write(summary + "\n")
    print(summary)


if __name__ == "__main__":
    main()
