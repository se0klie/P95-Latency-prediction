Balanceador de carga consciente de la latencia, construido sobre una versión modificada del proxy inverso [Caddy](https://caddyserver.com). Un modelo de machine learning (XGBoost) predice la latencia p95 de cada backend 3 s en el futuro a partir de sus métricas de recursos y tráfico. Caddy envía cada petición a la réplica con menor latencia predicha, eligiendo entre dos candidatas al azar (*power of two choices*).

El sistema se compara con las políticas `round_robin` y `least_conn` que trae Caddy. La aplicación de prueba es [TeaStore](https://github.com/DescartesResearch/TeaStore), desplegada en [CloudLab](https://www.cloudlab.us) con tres réplicas del WebUI con distintos límites de CPU y memoria.

## Arquitectura

```
            ┌──────────── carga (10.10.1.1) ────────────┐
            │ generador k6 · colector · predictor       │
            │            predictor :9100/predicciones   │
            └───────────────┬───────────────▲───────────┘
                     HTTP :8000             │ GET predicciones (cada 1 s)
                            ▼               │
                 ┌──── caddy (10.10.1.2) ───┴──┐
                 │ Caddy modificado             │
                 │ lb_policy prediccion         │
                 │ estadísticas :9200           │
                 └───┬──────────┬──────────┬────┘
                     ▼          ▼          ▼
               backend1     backend2     backend3      réplicas TeaStore  (:8080)
              10.10.1.3    10.10.1.4    10.10.1.5      distintos límites de CPU/memoria
                     └──────────┼──────────┘
                                ▼
                    servicios (10.10.1.6): db
```

1. Caddy registra estadísticas por upstream (peticiones en curso, RPS, latencia promedio y p95, tasa de error) en una ventana de 3 s y las publica en `:9200/estadisticas`.
2. El colector combina esas estadísticas con las métricas de Docker (CPU, memoria, throttling) de cada réplica.
3. El predictor convierte esa serie de tiempo en features y ejecuta el modelo XGBoost.
4. La política `prediccion` de Caddy consulta las predicciones cada segundo. Para cada petición elige la mejor de dos réplicas al azar. Si las predicciones están desactualizadas o empatan, usa la que tenga menos peticiones en curso.

## Cómo replicar el levantamiento del dataset

Estos pasos reproducen desde cero el dataset crudo (`datos_teastore/`) y el dataset etiquetado (`datos_teastore_etiquetados.csv`). Todo se ejecuta en el nodo `carga` (10.10.1.1), que controla las otras cinco máquinas por su API remota de Docker en el puerto `2375`.

### 1. Crear el experimento en CloudLab

1. En CloudLab, ir a **Experiments → Create Experiment Profile** y subir `cloudlab_teastore/profile.py` (o pegarlo como script geni-lib).
2. Instanciar el perfil. Los parámetros son opcionales:
   - `tipo_hw`: tipo de hardware para todos los nodos (vacío = cualquiera disponible).
   - `tipo_hw_backends`: tres tipos separados por coma para `backend1,backend2,backend3`, si se quiere heterogeneidad real de hardware (deben ser del mismo cluster).
   - `tipo_hw_servicios`: una máquina con muchos núcleos para los servicios compartidos de TeaStore, para que nunca sean el cuello de botella.
3. Esperar a que los 6 nodos estén *Ready*. El script de arranque del perfil instala Docker (API en `tcp://<ip>:2375`), escribe `/etc/hosts`, y en `carga` además instala Python, `rsync`, `jq` y descarga la imagen `grafana/k6`. La instalación de un nodo terminó cuando existe `/tmp/setup-listo`; el log está en `/tmp/setup.log`:

```bash
ssh <usuario>@<host-de-carga> 'ls /tmp/setup-listo && tail -n 5 /tmp/setup.log'
```

Se puede repetir en cada nodo, o simplemente correr `desplegar.sh`, que avisa si Docker no responde en alguna máquina.

### 2. Copiar el proyecto a `carga`

Desde tu máquina, copiar el repositorio (el fork de Caddy se compila en el nodo `caddy` a partir de esta copia, usando la API remota de Docker):

```bash
rsync -az --exclude .git --exclude .venv ./ <usuario>@<host-de-carga>:~/P95-Latency-prediction/
```

Luego, en `carga`, crear el entorno de Python. **Todos los scripts se ejecutan desde la raíz del repositorio**, porque usan rutas relativas (`cloudlab_teastore/comun.sh`, `scripts/...`):

```bash
ssh <usuario>@<host-de-carga>
cd ~/P95-Latency-prediction
python3 -m venv .venv
source .venv/bin/activate
pip install docker pandas numpy
```

### 3. Desplegar TeaStore y Caddy

```bash
bash cloudlab_teastore/desplegar.sh
```

Hace seis pasos:

1. Verifica Docker en todas las máquinas.
2. Elimina contenedores de una campaña anterior.
3. Levanta los servicios compartidos en `servicios` (registry, db, persistence, auth, image, recommender) y espera a que persistence devuelva categorías. Si reporta **0 categorías**, abrir `http://10.10.1.3:8080/tools.descartes.teastore.webui/status` y generar la base de datos desde ahí.
4. Descarga la imagen del WebUI en los tres backends y aplica el perfil `p1`.
5. Compila el Caddy modificado (varios minutos la primera vez) y lo arranca en modo `round_robin` (baseline).
6. Envía peticiones de prueba a través de Caddy e imprime `:9200/estadisticas`. Si el JSON muestra los tres upstreams, todo está listo.

El dataset siempre se recolecta con Caddy en **modo baseline (`round_robin`)**, para que la carga que recibe cada réplica no dependa del modelo. Si se cambió de modo, volver con:

```bash
bash cloudlab_teastore/modo_caddy.sh baseline
```

### 4. (Opcional) Calibrar la tasa pico

La 5.ª columna de `scripts/profiles.txt` es la carga pico (visitas/s) de cada perfil. Se eligió para que la réplica más débil se sature cerca del pico mientras los servicios compartidos siguen holgados. Si tu hardware es distinto, recalibrar:

```bash
PERFIL=p1 DURACION=300 bash cloudlab_teastore/calibrar.sh
```

Ejecuta una rampa escalonada hasta `MAX_TASA` (por defecto, la tasa del perfil) e imprime, por cada tramo de 30 s, la latencia p95, el % de CPU sobre el límite, los RPS y la tasa de error de cada réplica, además del CPU de los servicios compartidos. Elegir la tasa en la que la latencia p95 de la réplica más débil sube claramente y escribirla en la columna 5. Los datos crudos quedan en `calibracion/`.

### 5. Ejecutar la campaña de recolección

```bash
bash cloudlab_teastore/recolectar.sh
```

Para cada **perfil × repetición × escenario**:

1. Vuelve a desplegar las tres réplicas del WebUI con los límites de CPU/memoria del perfil (heap de la JVM = `HEAP_PCT`% de la memoria) y las calienta a través de Caddy.
2. Arranca `scripts/colector_teastore.py`, que escribe una fila por réplica por segundo: métricas de Docker (CPU, memoria, throttling) + estadísticas de Caddy en ventana de 3 s (peticiones en curso, RPS, latencia promedio/p95, tasa de error).
3. Ejecuta k6 (`scripts/carga_teastore.js`) con la forma de carga del escenario, pico = tasa del perfil y semilla = número de repetición.
4. Detiene el colector y espera `ENFRIAMIENTO` segundos.
