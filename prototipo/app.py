import json
import os
import shutil
import subprocess
import sys
import cambio_log 
import altair as alt
import joblib
import numpy as np
import pandas as pd
import streamlit as st

HERE = os.path.dirname(os.path.abspath(__file__))
ALERT_FACTOR = 2.0  
ADMIN = "System administrator"
ANALYST = "ML analyst"

st.set_page_config(page_title="p95 latency per replica", layout="wide")

with st.sidebar:
    st.header("Settings")
    role = st.radio("Actor", [ADMIN, ANALYST])
    raw_dir = st.text_input("Raw data", "datos_stack")
    data_dir = st.text_input("Datasets", "dataset_stack")
    results_dir = st.text_input("Results", "resultados_t4")
    published_dir = st.text_input("Published model", "modelo_publicado")


@st.cache_data
def read_csv_cached(path, _mtime):
    return pd.read_csv(path)


def load_csv(path):
    return read_csv_cached(path, os.path.getmtime(path)) if os.path.exists(path) else None


@st.cache_resource
def load_model(folder, _mtime):
    model = joblib.load(os.path.join(folder, "modelo_seleccionado.joblib"))
    meta = json.load(open(os.path.join(folder, "meta_modelo.json")))
    return model, meta


def run_command(cmd):
    with st.spinner("Running: " + " ".join(cmd[1:3]) + " ..."):
        r = subprocess.run(cmd, capture_output=True, text=True, cwd=os.getcwd())
    (st.success if r.returncode == 0 else st.error)(f"Finished with exit code {r.returncode}")
    st.code((r.stdout + r.stderr)[-6000:] or "(no output)")


def admin_view():
    st.title("Administrator panel")
    model_path = os.path.join(published_dir, "modelo_seleccionado.joblib")
    if not os.path.exists(model_path):
        st.warning("No model has been published. The ML analyst must publish one (UC8).")
        return
    model, meta = load_model(published_dir, os.path.getmtime(model_path))
    feats = meta["features"]
    ev = load_csv(os.path.join(data_dir, "evaluacion.csv"))
    if ev is None:
        st.warning(f"{data_dir}/evaluacion.csv was not found")
        return
    if "regla_seleccion" not in meta:
        st.warning("The published model comes from an older version of the training script. "
                   "Retrain (UC6) and publish again (UC8).")
    st.caption(f"Published model: **{meta['modelo']}**. Source: replay of runs from the evaluation set "
               "(configurations the model never saw), as if they arrived from the collector every second.")

    c1, c2 = st.columns([2, 3])
    run = c1.selectbox("Run", sorted(ev["corrida"].unique()))
    g = ev[ev["corrida"] == run].sort_values(["t_s", "contenedor"]).copy()
    g[feats] = g[feats].replace([np.inf, -np.inf], np.nan).fillna(0)
    g["lat_actual_ms"] = g["lat_actual_ms"].fillna(np.exp(g["log_lat_actual"]))
    g["estimada_ms"] = model.predict(g[feats])  # Estimate p95 latency per replica
    t_min, t_max = int(g["t_s"].min()), int(g["t_s"].max())
    t = c2.slider("Second t of the run", t_min, t_max, min(t_min + 60, t_max))
    now = g[g["t_s"] == t]
    if now.empty:
        st.info("No observations at that second.")
        return

    st.subheader(f"Replica state at t = {t} s")
    cols = st.columns(len(now))
    for col, (_, r) in zip(cols, now.iterrows()):
        rising = r["estimada_ms"] > ALERT_FACTOR * max(r["lat_actual_ms"], 1)
        with col.container(border=True):
            st.markdown(f"**{r['contenedor']}** · `{r['config']}`")
            st.metric("Estimated p95 in (t, t+3 s]", f"{r['estimada_ms']:,.0f} ms",
                      delta=f"{r['estimada_ms'] - r['lat_actual_ms']:+,.0f} ms vs. current",
                      delta_color="inverse")
            st.caption(f"Current p95 (t−3 s, t]: {r['lat_actual_ms']:,.0f} ms")
            st.progress(min(r["cpu_pct_limite"] / 100, 1.0), text=f"CPU {r['cpu_pct_limite']:.0f} % of the limit")
            st.caption(f"Throttling {r['throttle_pct']:.0f} % · in flight/core {r['inflight_por_nucleo']:.1f}"
                       f" · errors {r['tasa_error'] * 100:.1f} %"
                       + (" · **no measurement**" if r["lectura_fallida"] == 1 else ""))
            if rising:
                st.error(f"Alert: a sudden increase is anticipated (more than {ALERT_FACTOR:.0f}× the current latency).")
            else:
                st.success("No sudden increase expected.")

    st.subheader("History: actual vs. estimated latency")
    st.caption("Each point is placed at t+3, the end of the estimated window. The actual latency is only known "
               "3 s later, so it ends before the estimate.")
    replica = st.selectbox("Replica", sorted(g["contenedor"].unique()))
    h = g[(g["contenedor"] == replica) & (g["t_s"] <= t)]
    series_names = ["Actual", "Estimated (model)", "Naive (current)"]
    long = pd.concat([
        pd.DataFrame({"second": h["t_s"] + 3, "ms": h["estimada_ms"], "series": series_names[1]}),
        pd.DataFrame({"second": h["t_s"] + 3, "ms": h["lat_actual_ms"], "series": series_names[2]}),
        pd.DataFrame({"second": h.loc[h["t_s"] <= t - 3, "t_s"] + 3,
                      "ms": h.loc[h["t_s"] <= t - 3, "lat_futura_ms"], "series": series_names[0]}),
    ])
    chart = alt.Chart(long).mark_line(strokeWidth=2).encode(
        x=alt.X("second:Q", title="Second of the run"),
        y=alt.Y("ms:Q", title="p95 latency (ms, log scale)", scale=alt.Scale(type="log")),
        color=alt.Color("series:N", title=None,
                        scale=alt.Scale(domain=series_names, range=["#191919", "#257de0", "#9c9c9c"])),
        strokeDash=alt.StrokeDash("series:N", legend=None,
                                  scale=alt.Scale(domain=series_names, range=[[1, 0], [1, 0], [5, 3]])),
        tooltip=["series", "second", alt.Tooltip("ms:Q", format=",.0f")],
    ).properties(height=320).interactive()
    st.altair_chart(chart, width="stretch")
    known = h[h["t_s"] <= t - 3]
    if len(known):
        mae_model = (known["estimada_ms"] - known["lat_futura_ms"]).abs().mean()
        mae_naive = (known["lat_actual_ms"] - known["lat_futura_ms"]).abs().mean()
        st.caption(f"Up to t = {t}: model MAE {mae_model:,.1f} ms vs. naive {mae_naive:,.1f} ms "
                   f"({len(known)} estimates already verifiable).")


def analyst_view():
    st.title("ML analyst panel")
    t5, t6, t7, t8 = st.tabs(["UC5 Datasets", "UC6 Train and compare", "UC7 Evaluation and errors",
                              "UC8 Publish model"])

    with t5:
        st.write("Computes the 34 causal signals and the target from the raw CSVs, and splits training and "
                 "evaluation by configuration and run (strict mode).")
        if st.button("Build datasets"):
            run_command([sys.executable, os.path.join(HERE, "construir_datasets.py"), "--datos", raw_dir,
                         "--salida", data_dir])
        path = os.path.join(data_dir, "resumen.txt")
        if os.path.exists(path):
            st.code(open(path).read())

    with t6:
        st.write("Hyperparameter search with GroupKFold by run, comparison of Ridge, KNN, decision tree, "
                 "Random Forest (150 and 80 trees) and XGBoost against the naive method, and a single final "
                 "evaluation. All models predict the log change with respect to the current latency, "
                 "clipped to [1, 10 001] ms. The selected model is the one with the lowest validation MAE "
                 "among those that decide for 3 replicas in under 10 ms at p99 (CA-05).")
        st.caption("A full run takes about 15 minutes.")
        if st.button("Train and compare"):
            run_command([sys.executable, os.path.join(HERE, "entrenar_comparar.py"), "--datos", data_dir,
                         "--salida", results_dir])
        val = load_csv(os.path.join(results_dir, "validacion.csv"))
        if val is not None:
            st.subheader("Validation MAE (out of fold, by run)")
            st.dataframe(val.round(2), width="stretch")

    with t7:
        ev = load_csv(os.path.join(results_dir, "evaluacion_final.csv"))
        if ev is None:
            st.info("Train the models first (UC6).")
        else:
            res = json.load(open(os.path.join(results_dir, "resultados.json")))
            st.subheader(f"Final evaluation · selected: {res['seleccionado']}")
            if res.get("mejor_por_validacion") and res["mejor_por_validacion"] != res["seleccionado"]:
                st.caption(f"{res['mejor_por_validacion']} had the lowest validation MAE but does not meet "
                           f"CA-05 (p99 ≥ 10 ms); {res['seleccionado']} is selected instead.")
            st.dataframe(ev.round(3), width="stretch")
            pc = res["por_corrida"]
            st.caption(f"By run: model {pc['mae_modelo_media']:.1f} ± {pc['mae_modelo_sd']:.1f} ms, naive "
                       f"{pc['mae_ingenuo_media']:.1f} ± {pc['mae_ingenuo_sd']:.1f} ms; the model wins in "
                       f"{pc['corridas_gana']} of {pc['corridas']} runs.")
            d = res["deteccion_aumentos"]
            st.caption(f"Sudden increases anticipated: {d['anticipados']} of {d['aumentos_reales']} "
                       f"({d['sensibilidad_pct']:.1f} %), false alarms: {d['falsas_alarmas']}.")
            for fig in ["fig_mae_modelos.png", "fig_serie_temporal.png", "fig_predicho_vs_real.png",
                        "fig_importancia.png"]:
                path = os.path.join(results_dir, fig)
                if os.path.exists(path):
                    st.image(path)
            for name, title in [("error_por_tramo.csv", "Error by actual latency range"),
                                ("umbrales_alerta.csv", "Alert threshold: sensitivity vs. precision"),
                                ("casos_error.csv", "Hits and errors"),
                                ("por_config.csv", "By configuration"), ("por_escenario.csv", "By scenario"),
                                ("cobertura_filtro.csv", "Coverage of the n_futura ≥ 20 rule")]:
                table = load_csv(os.path.join(results_dir, name))
                if table is not None:
                    st.subheader(title)
                    st.dataframe(table.round(2), width="stretch")

    with t8:
        path = os.path.join(results_dir, "modelo_seleccionado.joblib")
        if not os.path.exists(path):
            st.info("Train the models first (UC6).")
        else:
            meta = json.load(open(os.path.join(results_dir, "meta_modelo.json")))
            st.write(f"Selected model: **{meta['modelo']}** · hyperparameters `{meta['hiperparametros']}`")
            st.caption(f"Rule: {meta.get('regla_seleccion', 'lowest validation MAE')}. "
                       f"Target: {meta.get('transformacion', 'log1p')}.")
            inf = meta.get("inferencia")
            if inf:
                st.caption(f"Decision time for 3 replicas: mean {inf['media_ms']:.1f} ms, p99 {inf['p99_ms']:.1f} ms.")
            current = os.path.join(published_dir, "meta_modelo.json")
            if os.path.exists(current):
                st.caption(f"Currently published: {json.load(open(current))['modelo']}")
            if st.button("Publish for the administrator"):
                os.makedirs(published_dir, exist_ok=True)
                for f in ["modelo_seleccionado.joblib", "meta_modelo.json"]:
                    shutil.copy(os.path.join(results_dir, f), os.path.join(published_dir, f))
                st.cache_resource.clear()
                st.success(f"Model {meta['modelo']} published to {published_dir}/.")


if role == ADMIN:
    admin_view()
else:
    analyst_view()