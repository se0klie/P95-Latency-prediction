import argparse
import json
import os
import numpy as np
import pandas as pd
from xgboost import XGBRegressor

TEST_CONFIGS = ["cpu0.5_m2048", "cpu0.75_m2048", "cpu1_m3072", "cpu2_m3072"]
LAT_MAX_MS = 10000


def cargar(ruta_csv):
    df = pd.read_csv(ruta_csv)
    meta = json.load(open(ruta_csv + ".meta.json"))
    df["log_lat_actual"] = np.log1p(df["lat_actual_ms"])
    features = meta["features"] + ["log_lat_actual"]
    faltan = [c for c in features + ["lat_futura_ms", "log_cambio"] if c not in df.columns]
    if faltan:
        raise SystemExit(f"Missing columns: {faltan}. Re-run etiquetar.py.")
    return df, features, meta


def dividir(df):
    es_test = df["config"].isin(TEST_CONFIGS)
    faltan = set(TEST_CONFIGS) - set(df["config"].unique())
    if faltan:
        raise SystemExit(f"Test node types not in the dataset: {sorted(faltan)}")
    train, test = df[~es_test].copy(), df[es_test].copy()
    return train, test

def entrenar(train, features, semilla):
    n_estimators=5000
    max_depth=6
    learning_rate=0.01

    modelo = XGBRegressor(n_estimators=n_estimators, max_depth=max_depth, learning_rate=learning_rate,
                          subsample=0.8, colsample_bytree=0.8, random_state=semilla)
    modelo.fit(train[features], train["log_cambio"])
    return modelo, n_estimators, max_depth, learning_rate


def predecir_ms(modelo, datos, features):
    cambio = modelo.predict(datos[features])
    return np.clip(np.expm1(datos["log_lat_actual"].values + cambio), 1, LAT_MAX_MS)


def metricas(real, pred):
    real, pred = np.asarray(real, float), np.asarray(pred, float)
    return {"n": len(real),
            "mae_ms": float(np.mean(np.abs(pred - real))),
            "mae_log": float(np.mean(np.abs(np.log1p(pred) - np.log1p(real))))}


def evaluar(test, pred):
    real, ingenua = test["lat_futura_ms"].values, test["lat_actual_ms"].values
    grupos = {
        "all rows": np.ones(len(test), bool),
        "responding now": test["lectura_fallida"].values == 0,
        "large changes": np.abs(np.log(real) - np.log(ingenua)) > np.log(2),
        "about to collapse": (test["lectura_fallida"].values == 0) & ((ingenua < 1000) & (real >= 5000)),
    }
    filas = []
    for nombre, m in grupos.items():
        if m.sum() == 0:
            continue
        mo, ing = metricas(real[m], pred[m]), metricas(real[m], ingenua[m])
        filas.append({"group": nombre, "rows": mo["n"],
                      "xgb_mae_log": mo["mae_log"], "naive_mae_log": ing["mae_log"],
                      "improvement_%": 100 * (ing["mae_log"] - mo["mae_log"]) / ing["mae_log"],
                      "xgb_mae_ms": mo["mae_ms"], "naive_mae_ms": ing["mae_ms"]})
    return pd.DataFrame(filas)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--datos", default="./dataset/datos_teastore_etiquetados.csv")
    p.add_argument("--salida", default="modelo_xgb")
    p.add_argument("--semilla", type=int, default=42)
    a = p.parse_args()

    df, features, meta = cargar(a.datos)
    train, test = dividir(df)
    print(f"train {len(train)} | test {len(test)} | {len(features)} features | seed {a.semilla}")

    modelo, estimators, depth, rate = entrenar(train, features, a.semilla)
    print(f"Arboles: {estimators}, profundidad: {depth}, a ritmo {rate}")
    pred = predecir_ms(modelo, test, features)

    tabla = evaluar(test, pred)
    pd.set_option("display.width", 200)
    print("\n" + tabla.round({"xgb_mae_log": 3, "naive_mae_log": 3, "improvement_%": 1,
                              "xgb_mae_ms": 0, "naive_mae_ms": 0}).to_string(index=False))

    os.makedirs(a.salida, exist_ok=True)
    modelo.save_model(os.path.join(a.salida, "modelo.json"))
    json.dump({"features": features, "target": "log_cambio",
               "horizonte_s": meta.get("horizonte_latencia", 3),
               "test_configs": TEST_CONFIGS}, open(os.path.join(a.salida, "meta.json"), "w"), indent=2)
    tabla.to_csv(os.path.join(a.salida, "resultados.csv"), index=False)
    print(f"\nSaved to {a.salida}/")


if __name__ == "__main__":
    main()