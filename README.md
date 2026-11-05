# CADDY_BALANCER

A latency-aware load balancer built on a modified [Caddy](https://caddyserver.com) reverse proxy. A machine-learning model (XGBoost) predicts each backend's 3s in the future from its resource and traffic metrics. Caddy then sends each request to the replica with the lower predicted latency, picking between two random candidates (*power of two choices*).

The system is evaluated against Caddy's built-in `round_robin` and `least_conn` policies. The test app is [TeaStore](https://github.com/DescartesResearch/TeaStore), deployed on [CloudLab](https://www.cloudlab.us) with three WebUI replicas that have different CPU and memory limits.

## Architecture

```
            ┌──────────── carga (10.10.1.1) ────────────┐
            │ k6 load generator · collector · predictor │
            │            predictor :9100/predicciones   │
            └───────────────┬───────────────▲───────────┘
                     HTTP :8000             │ GET predictions (every 1 s)
                            ▼               │
                 ┌──── caddy (10.10.1.2) ───┴──┐
                 │ modified Caddy               │
                 │ lb_policy prediccion         │
                 │ stats endpoint :9200         │
                 └───┬──────────┬──────────┬────┘
                     ▼          ▼          ▼
               backend1     backend2     backend3      TeaStore WebUI replicas (:8080)
              10.10.1.3    10.10.1.4    10.10.1.5      different CPU/memory limits
                     └──────────┼──────────┘
                                ▼
                    servicios (10.10.1.6): registry, db, persistence,
                    auth, image, recommender
```

1. Caddy records per-upstream statistics (in-flight requests, RPS, average and p95 latency, error rate) over a 3 s window. It serves them at `:9200/estadisticas`.
2. The collector combines these statistics with Docker metrics (CPU, memory, throttling) for each replica.
3. The predictor turns that time series into features and runs the XGBoost model. 
4. The `prediccion` selection policy in Caddy fetches the predictions every second. For each request it picks the better of two random upstreams. If the predictions are stale or tied, it uses the one with fewer in-flight requests.

## layout

| Path | Contents | 
|---|---|---|
| `caddy/` | Fork of the Caddy source with the custom load-balancing code 
| `cloudlab_teastore/` | CloudLab profile, Docker Compose files, Caddyfiles and shell scripts that run the experiments 
| `scripts/` | Load generator, metric collectors, dataset labelling and results analysis 
| `model.py` | Trains the XGBoost latency model 
| `predict.py` | Runs the trained model offline on a collector CSV, to check it

### `caddy/` — modified Caddy

This is the regular Caddy v2 source tree. All the changes are in `caddy/modules/caddyhttp/reverseproxy/`:

| File | Purpose |
|---|---|
| `seleccion_prediccion.go` | `lb_policy prediccion`: fetches latency predictions from an HTTP endpoint and selects an upstream with power of two choices. If there is no usable prediction, it falls back to fewer in-flight requests. |
| `estadisticas.go` | Records the duration and result of each request per upstream. Serves 3 s window stats as JSON at `/estadisticas` on `STATS_ADDR` (default `:9200`). |
| `dinamico.go` |  Experimental per-node connection limit using AIMD (additive increase, multiplicative decrease). The limit follows a weighted health score of RTT, CPU, memory and connections. |
| `caddyfile.go` | Caddyfile parsing for the dynamic-limit options (`weight_*`, `high_threshold`, `low_threshold`, `rtt_ref_ms`, `conn_ref`, `adjust_interval_ms`, `initial_conns`). |
| `reverseproxy.go`, `hosts.go` | Adds handler fields and hooks for the dynamic limit and statistics. Adds the per-upstream `dynLimit` used by `Full()`. |


### `cloudlab_teastore/` —  infrastructure

| File | Purpose |
|---|---|
| `profile.py` | CloudLab (geni-lib) profile. Creates 6 Ubuntu 22.04 nodes on a LAN (`carga`, `caddy`, `backend1-3`, `servicios`) and installs Docker with the API open on `:2375`. On `carga` it also installs Python, k6 and rsync. Hardware types can be chosen as parameters. |
| `comun.sh` | Shared variables (node IPs, ports, paths) and helpers: `dk` (remote Docker), profile parsing, `aplicar_perfil`, `k6_run`, `caddy_ok`, etc. Sourced by every other script. |
| `desplegar.sh` | One-time deployment: checks Docker, starts the shared TeaStore services, starts the WebUI replicas, builds the Caddy fork, and runs an end-to-end test. |
| `modo_caddy.sh` | Switches Caddy between `rr`/`baseline`, `lc` and `ml` by copying the matching Caddyfile and restarting the container. |
| `Caddyfile` / `Caddyfile.lc` / `Caddyfile.ml` | `round_robin`, `least_conn` and `prediccion` configurations. |
| `calibrar.sh` | Runs a ramp test on one profile to find the load at which the weakest replica saturates. Writes to `calibracion/`. |
| `recolectar.sh` | Data-collection campaign: for each profile × scenario × repetition, runs k6 while the collector logs metrics to `datos_teastore/` and `resultados_teastore/`. |
| `predictor_teastore.py` | Online predictor service. Polls Docker and Caddy stats, builds features, runs the model, and serves predictions on `:9100/predicciones`. |
| `evaluar.sh` | Evaluation campaign: runs every profile × scenario × balancer (`rr`, `lc`, `ml`) × repetition. For `ml` it starts the predictor. Writes to `datos_eval/` and `resultados_eval/`. |

### `scripts/` — data and analysis tools

| File | Purpose |
|---|---|
| `carga_teastore.js` | k6 script that simulates TeaStore user sessions (browsing; buys with probability `PROB_COMPRA`). Load scenarios: `constante`, `rampa`, `picos`, `rafagas`, `onda`. Uses open or closed models, a seeded RNG and an SLA metric (`dentro_sla`). |
| `perfiles_teastore.txt` | 12 heterogeneous node profiles (`p1`–`p12`). Each has three replicas `cpus:memory` and a peak rate in visits/s. |
| `metrics-getter.py` | Collects Docker metrics (CPU, memory, network, processes, throttling) for a set of containers. |
| `colector_teastore.py` | Combines Docker metrics from each backend with Caddy's `/estadisticas` into one CSV per run. |
| `analizar_eval.py` | Reads the evaluation results and writes the comparison tables in `evaluacion/` (p95/p99/avg latency, SLA %, throughput, errors, CPU use and imbalance). |
