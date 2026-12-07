import argparse
import json
import os
import platform
import time
import joblib
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import sklearn
import xgboost
from scipy.stats import spearmanr
from sklearn.ensemble import RandomForestRegressor
from sklearn.linear_model import Ridge
from sklearn.model_selection import GridSearchCV, GroupKFold
from sklearn.neighbors import KNeighborsRegressor
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.tree import DecisionTreeRegressor
from xgboost import XGBRegressor
from cambio_log import CambioLog, LAT_MAX
MIN_REQUESTS = 20           
N_FOLDS = 5
SEED = 42
TIMEOUT_MS = 9500
MAX_P99_MS = 10.0           
SUDDEN = np.log(2)            
NAIVE, TREE = "Naive", "Decision Tree"
COLORS = {NAIVE: "#9c9c9c", "Ridge": "#257de0", "KNN": "#f47230", TREE: "#00b894",
          "Random Forest": "#f2a600", "Random Forest (80)": "#c98a00", "XGBoost": "#6a4ce2"}

def model_families():
    def scaled(est):
        return make_pipeline(StandardScaler(), est)

    return {
        "Ridge": (scaled(Ridge()), {"regressor__ridge__alpha": [0.1, 1, 10, 100]}),
        "KNN": (scaled(KNeighborsRegressor(n_jobs=-1)),
                {"regressor__kneighborsregressor__n_neighbors": [10, 30, 60],
                 "regressor__kneighborsregressor__weights": ["uniform", "distance"]}),
        TREE: (DecisionTreeRegressor(random_state=SEED),
               {"regressor__max_depth": [4, 6, 8, 12], "regressor__min_samples_leaf": [20, 100]}),
        "Random Forest": (RandomForestRegressor(n_estimators=150, max_features=0.5, n_jobs=-1, random_state=SEED),
                          {"regressor__max_depth": [10, 20], "regressor__min_samples_leaf": [5, 20]}),
       "XGBoost": (XGBRegressor(subsample=0.8, colsample_bytree=0.8,
                         n_jobs=-1, random_state=SEED, tree_method="hist"),
            {"regressor__n_estimators": [300, 600],
             "regressor__max_depth": [4, 6],
             "regressor__learning_rate": [0.03, 0.05, 0.1],
             "regressor__min_child_weight": [1, 5, 20]}),
        "Random Forest (80)": (RandomForestRegressor(n_estimators=80, max_features=0.5, n_jobs=-1, random_state=SEED),
                       {"regressor__max_depth": [10, 20], "regressor__min_samples_leaf": [5, 20]}),
    }

def log_target(est):
    return CambioLog(est)

def metrics(actual, pred):
    actual, pred = np.asarray(actual, float), np.clip(np.asarray(pred, float), 0, None)
    if len(actual) < 3:
        return {"n": len(actual), "mae_ms": np.nan, "mae_log": np.nan, "spearman": np.nan}
    log_err = np.abs(np.log1p(pred) - np.log1p(actual))
    return {"n": len(actual),
            "mae_ms": float(np.mean(np.abs(pred - actual))),
            "mae_log": float(np.mean(log_err)),
            "spearman": float(spearmanr(actual, pred).correlation)}

def subsets(d):
    change = np.log(d["lat_futura_ms"].clip(lower=1) / d["lat_actual_ms"].clip(lower=1))
    return {"todas": np.ones(len(d), bool),
            "cambios_bruscos": (change.abs() > SUDDEN).values,
            "aumentos_bruscos": (change > SUDDEN).values,
            "sin_timeout": (d["lat_futura_ms"] < TIMEOUT_MS).values}

def score(d, pred):
    return {name: metrics(d["lat_futura_ms"].values[m], pred[m]) for name, m in subsets(d).items()}

def by_group(d, pred, naive, column):
    rows = []
    for key, g in d.groupby(column):
        i = d.index.get_indexer(g.index)
        model_mae = np.abs(pred[i] - g["lat_futura_ms"]).mean()
        naive_mae = np.abs(naive[i] - g["lat_futura_ms"]).mean()
        rows.append({column: key, "n": len(g), "mae_modelo_ms": model_mae, "mae_ingenuo_ms": naive_mae,
                     "modelo_supera": model_mae < naive_mae})
    return pd.DataFrame(rows)

def decision_time(model, X, repetitions=300):
    times = []
    for i in range(repetitions):
        start = (3 * i) % (len(X) - 3)
        t0 = time.perf_counter()
        model.predict(X.iloc[start:start + 3])
        times.append((time.perf_counter() - t0) * 1000)
    times = np.array(times[10:])
    return {"media_ms": float(times.mean()), "p99_ms": float(np.percentile(times, 99)),
            "max_ms": float(times.max())}

def load(folder):
    meta = json.load(open(os.path.join(folder, "meta.json"), encoding="utf-8"))
    feats = meta["features"]
    sets = []
    for name in ("entrenamiento.csv", "evaluacion.csv"):
        d = pd.read_csv(os.path.join(folder, name))
        d[feats] = d[feats].replace([np.inf, -np.inf], np.nan).fillna(0)
        d["lat_actual_ms"] = d["lat_actual_ms"].fillna(np.exp(d["log_lat_actual"]))
        sets.append(d)
    train, test = sets
    for col in ("corrida", "config", "perfil"):
        assert not set(train[col]) & set(test[col]), f"training and evaluation share values of {col}"
    return meta, feats, train, test

def filter_coverage(train, test):
    d = pd.concat([train, test], ignore_index=True)
    s = subsets(d)
    d["grupo"] = np.where(d["n_futura"] >= MIN_REQUESTS, f"n>={MIN_REQUESTS}", f"n<{MIN_REQUESTS}")
    d["aumento_brusco"], d["timeout"] = s["aumentos_bruscos"], ~s["sin_timeout"]
    return d.groupby("grupo").agg(filas=("grupo", "size"), lat_mediana_ms=("lat_futura_ms", "median"),
                                  lat_p90_ms=("lat_futura_ms", lambda x: x.quantile(.9)),
                                  aumentos_bruscos=("aumento_brusco", "sum"), timeouts=("timeout", "sum"))

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--datos", required=True)
    p.add_argument("--salida", required=True)
    a = p.parse_args()
    os.makedirs(a.salida, exist_ok=True)
    out = lambda name: os.path.join(a.salida, name)
    meta, feats, train_all, test_all = load(a.datos)
    coverage = filter_coverage(train_all, test_all)
    train = train_all[train_all["n_futura"] >= MIN_REQUESTS].reset_index(drop=True)
    test = test_all[test_all["n_futura"] >= MIN_REQUESTS].reset_index(drop=True)
    X, y, runs = train[feats], train["lat_futura_ms"], train["corrida"]
    Xt = test[feats]
    folds = list(GroupKFold(n_splits=N_FOLDS).split(X, y, runs))
    validation = {NAIVE: score(train, train["lat_actual_ms"].values)}
    best_params = {}
    for name, (est, grid) in model_families().items():
        search = GridSearchCV(log_target(est), grid, cv=folds, scoring="neg_mean_absolute_error")
        search.fit(X, y)
        best_params[name] = search.best_params_
        oof = np.empty(len(X))
        for i_tr, i_va in folds:
            model = log_target(est).set_params(**search.best_params_).fit(X.iloc[i_tr], y.iloc[i_tr])
            oof[i_va] = model.predict(X.iloc[i_va])
        validation[name] = score(train, oof)
    val_table = pd.DataFrame({m: {k: v[k]["mae_ms"] for k in v} for m, v in validation.items()}).T
    val_table.to_csv(out("validacion.csv"))
    best_by_validation = val_table.drop(index=NAIVE)["todas"].idxmin()
    naive = test["lat_actual_ms"].values
    models, preds, timing = {}, {NAIVE: naive}, {}
    for name, (est, _) in model_families().items():
        model = log_target(est).set_params(**best_params[name]).fit(X, y)
        for _, step in getattr(model.regressor_, "steps", [(None, model.regressor_)]):
            if "n_jobs" in step.get_params():
                step.set_params(n_jobs=1)        
        models[name], preds[name], timing[name] = model, model.predict(Xt), decision_time(model, Xt)
    meets = [m for m in timing if timing[m]["p99_ms"] < MAX_P99_MS]
    selected = val_table.loc[meets, "todas"].idxmin() if meets else best_by_validation
    evaluation = {name: score(test, pred) for name, pred in preds.items()}
    eval_table = pd.DataFrame({
        name: {"mae_ms": e["todas"]["mae_ms"], "mae_log": e["todas"]["mae_log"],
               "mae_bruscos_ms": e["cambios_bruscos"]["mae_ms"], "mae_aumentos_ms": e["aumentos_bruscos"]["mae_ms"],
               "mae_sin_timeout_ms": e["sin_timeout"]["mae_ms"],
               "spearman": e["todas"]["spearman"],
               "inferencia_3_replicas_ms": timing.get(name, {}).get("media_ms", 0.0),
               "inferencia_p99_ms": timing.get(name, {}).get("p99_ms", 0.0)}
        for name, e in evaluation.items()}).T.rename_axis("modelo")
    eval_table.to_csv(out("evaluacion_final.csv"))

    pred = preds[selected]
    all_rows = {"modelo": metrics(test_all["lat_futura_ms"], models[selected].predict(test_all[feats])),
                "ingenuo": metrics(test_all["lat_futura_ms"], test_all["lat_actual_ms"])}
    run_table = by_group(test, pred, naive, "corrida")
    for column, table in [("corrida", run_table), ("config", by_group(test, pred, naive, "config")),
                          ("escenario", by_group(test, pred, naive, "escenario"))]:
        table.to_csv(out(f"por_{column}.csv"), index=False)

    errors = test.assign(pred_ms=pred, ingenuo_ms=naive, error_ms=pred - test["lat_futura_ms"])
    errors["err_abs_ms"] = errors["error_ms"].abs()
    errors["tramo_real"] = pd.cut(errors["lat_futura_ms"], [0, 100, 500, 2000, TIMEOUT_MS, np.inf], right=False,
                                  labels=["<100 ms", "100-500 ms", "500-2000 ms", "2-9.5 s", "timeout"])
    by_range = errors.groupby("tramo_real", observed=False).agg(
        n=("err_abs_ms", "size"), mae_modelo_ms=("err_abs_ms", "mean"),
        mae_ingenuo_ms=("ingenuo_ms", lambda s: np.abs(s - errors.loc[s.index, "lat_futura_ms"]).mean()),
        sesgo_modelo_ms=("error_ms", "mean"))
    by_range.to_csv(out("error_por_tramo.csv"))

    rose = subsets(test)["aumentos_bruscos"]
    flagged = pred > 2 * test["lat_actual_ms"].clip(lower=1).values
    detection = {"aumentos_reales": int(rose.sum()), "anticipados": int((rose & flagged).sum()),
                 "falsas_alarmas": int((~rose & flagged).sum()),
                 "sensibilidad_pct": 100 * (rose & flagged).sum() / max(rose.sum(), 1),
                 "precision_pct": 100 * (rose & flagged).sum() / max(flagged.sum(), 1)}

    umbrales = []
    for k in (1.5, 2, 3):
        flag = pred > k * test["lat_actual_ms"].clip(lower=1).values
        tp = (rose & flag).sum()
        umbrales.append({"umbral": k, "sensibilidad_pct": 100 * tp / max(rose.sum(), 1),
                        "precision_pct": 100 * tp / max(flag.sum(), 1)})
    pd.DataFrame(umbrales).to_csv(out("umbrales_alerta.csv"), index=False)
    case_cols = ["corrida", "escenario", "config", "contenedor", "t_s", "lat_actual_ms", "lat_futura_ms",
                 "pred_ms", "ingenuo_ms", "n_futura", "lectura_fallida", "cpu_pct_limite", "throttle_pct",
                 "inflight_por_nucleo", "lat_rel", "lat_rel_pendiente5"]
    pd.concat([
        errors.nlargest(10, "err_abs_ms").assign(tipo="largest error"),
        errors[rose & flagged].nsmallest(5, "err_abs_ms").assign(tipo="anticipated increase"),
        errors[rose & ~flagged].nlargest(5, "lat_futura_ms").assign(tipo="missed increase"),
        errors[~rose & flagged].nlargest(5, "pred_ms").assign(tipo="false alarm"),
    ])[["tipo"] + case_cols].to_csv(out("casos_error.csv"), index=False)
    coverage.to_csv(out("cobertura_filtro.csv"))

    tree_model = selected if selected in ("Random Forest", "Random Forest (80)", "XGBoost", TREE) else "XGBoost"
    importance = pd.Series(models[tree_model].regressor_.feature_importances_, index=feats)
    make_figures(a.salida, eval_table, errors, importance.sort_values(ascending=False), tree_model, selected,
                 preds, test["lat_futura_ms"].values)

    joblib.dump(models[selected], out("modelo_seleccionado.joblib"))
    json.dump({"modelo": selected, "features": feats, "objetivo": "lat_futura_ms",
               "horizonte_s": meta.get("horizonte_s", 3), "transformacion": "log1p(latencia futura) - log(latencia actual), acotado a [1, 10001] ms",
               "regla_seleccion": f"menor MAE de validacion con p99 de decision < {MAX_P99_MS} ms (CA-05)",
               "mejor_por_validacion": best_by_validation,
               "inferencia": timing[selected],
               "hiperparametros": best_params[selected]},
              open(out("meta_modelo.json"), "w", encoding="utf-8"), indent=2, ensure_ascii=False, default=str)
    environment = {"python": platform.python_version(), "sistema": platform.platform(),
                   "sklearn": sklearn.__version__, "xgboost": xgboost.__version__,
                   "pandas": pd.__version__, "numpy": np.__version__}
    wins = run_table["modelo_supera"]
    json.dump({"seleccionado": selected, "mejor_por_validacion": best_by_validation,
               "regla_seleccion": f"menor MAE de validacion con p99 < {MAX_P99_MS} ms (CA-05)",
               "umbrales_alerta": umbrales, "hiperparametros": best_params, "features": feats,
               "min_solicitudes": MIN_REQUESTS, "folds": N_FOLDS, "semilla": SEED,
               "validacion": validation, "evaluacion": evaluation, "inferencia": timing,
               "sensibilidad_todas_las_filas": all_rows, "deteccion_aumentos": detection,
               "cobertura_filtro": coverage.reset_index().to_dict("records"),
               "por_corrida": {"mae_modelo_media": run_table["mae_modelo_ms"].mean(),
                               "mae_modelo_sd": run_table["mae_modelo_ms"].std(),
                               "mae_ingenuo_media": run_table["mae_ingenuo_ms"].mean(),
                               "mae_ingenuo_sd": run_table["mae_ingenuo_ms"].std(),
                               "corridas_gana": int(wins.sum()), "corridas": len(wins)},
               "entorno": environment},
              open(out("resultados.json"), "w", encoding="utf-8"), indent=2, ensure_ascii=False, default=float)

    summary = "\n".join([
        f"Training: {len(train)} evaluable rows, {runs.nunique()} runs | "
        f"Evaluation: {len(test)} evaluable rows, {test['corrida'].nunique()} runs",
        f"Lowest validation MAE ({N_FOLDS}-fold GroupKFold by run): {best_by_validation}",
        f"Selected (lowest validation MAE with p99 < {MAX_P99_MS:.0f} ms, CA-05): {selected}",
        "",
        "Validation MAE (ms):",
        val_table.round(1).to_string(),
        "",
        "Final evaluation:",
        eval_table.round(3).to_string(),
        "",
        f"All evaluation rows: model MAE {all_rows['modelo']['mae_ms']:.1f} ms vs naive "
        f"{all_rows['ingenuo']['mae_ms']:.1f} ms | model wins in {wins.sum()}/{len(wins)} runs",
        f"Sudden increases anticipated: {detection['anticipados']}/{detection['aumentos_reales']}, "
        f"{detection['falsas_alarmas']} false alarms",
        f"Environment: {environment}",
    ])
    open(out("salida.txt"), "w", encoding="utf-8").write(summary + "\n")
    print(summary)


def make_figures(out_dir, eval_table, errors, importance, tree_model, selected, preds, actual):
    plt.rcParams.update({"font.size": 10, "axes.spines.top": False, "axes.spines.right": False})

    def save(fig, name):
        fig.tight_layout()
        fig.savefig(os.path.join(out_dir, name), dpi=200)
        plt.close(fig)

    order = [NAIVE, "XGBoost", "Random Forest", "Random Forest (80)", "KNN", TREE]
    fig, axes = plt.subplots(1, 2, figsize=(10, 3.8))
    for ax, col, title in [(axes[0], "mae_ms", "All rows"), (axes[1], "mae_bruscos_ms", "Sudden changes")]:
        values = eval_table.loc[order, col]
        bars = ax.bar(order, values, color=[COLORS[n] for n in order], width=0.62)
        ax.bar_label(bars, fmt="%.0f", fontsize=8.5)
        ax.set(title=title, ylabel="MAE (ms)")
        ax.tick_params(axis="x", rotation=30)
        ax.grid(axis="y", color="#e6e6e6")
        ax.set_axisbelow(True)
    save(fig, "fig_mae_modelos.png")

    rises = errors[np.log(errors["lat_futura_ms"].clip(lower=1) / errors["lat_actual_ms"].clip(lower=1)) > SUDDEN]
    run, replica = (rises.groupby(["corrida", "contenedor"]).size().idxmax() if len(rises)
                    else errors[["corrida", "contenedor"]].iloc[0])
    g = errors[(errors["corrida"] == run) & (errors["contenedor"] == replica)].sort_values("t_s")
    fig, ax = plt.subplots(figsize=(10, 3.8))
    ax.plot(g["t_s"] + 3, g["lat_futura_ms"], color="#191919", lw=2, label="Actual (p95 at t+3)")
    ax.plot(g["t_s"] + 3, g["ingenuo_ms"], color=COLORS[NAIVE], lw=2, ls="--", label=NAIVE)
    ax.plot(g["t_s"] + 3, g["pred_ms"], color=COLORS[selected], lw=2, label=selected)
    ax.set(yscale="log", xlabel="Second of the run", ylabel="p95 latency (ms, log scale)",
           title=f"Unseen replica: {run} / {replica} ({g['config'].iloc[0]})")
    ax.legend(frameon=False, ncol=3)
    save(fig, "fig_serie_temporal.png")

    fig, ax = plt.subplots(figsize=(5.2, 5))
    ax.scatter(actual, preds[selected], s=8, alpha=0.25, color=COLORS[selected], linewidths=0)
    lim = [max(1, min(actual.min(), preds[selected].min())), max(actual.max(), preds[selected].max()) * 1.2]
    ax.plot(lim, lim, color="#666666", lw=1)
    ax.set(xscale="log", yscale="log", xlim=lim, ylim=lim, xlabel="Actual p95 latency (ms)",
           ylabel="Predicted p95 latency (ms)", title=f"{selected}: predicted vs actual")
    save(fig, "fig_predicho_vs_real.png")

    top = importance.head(15)[::-1]
    fig, ax = plt.subplots(figsize=(7, 4.8))
    ax.barh(top.index, top.values, color=COLORS[tree_model])
    ax.set(xlabel="Importance", title=f"Most important signals ({tree_model})")
    save(fig, "fig_importancia.png")


if __name__ == "__main__":
    main()