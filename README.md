# CADDY_BALANCER

Balanceador de carga consciente de la latencia, construido sobre una versión modificada del proxy inverso [Caddy](https://caddyserver.com). 

La aplicación de prueba es [TeaStore](https://github.com/DescartesResearch/TeaStore), desplegada en [CloudLab](https://www.cloudlab.us). Cada uno de los tres backends ejecuta un **stack completo de TeaStore** (registry, persistence, auth, image, recommender y WebUI) dentro de un límite de CPU y memoria distinto, y todos comparten una única base de datos.

## Arquitectura

1. Caddy registra estadísticas por upstream (peticiones en curso, RPS, latencia promedio y p95, tasa de error) en una ventana de 3 s y las publica en `:9200/estadisticas`.
2. En cada backend, un **agente** lee el cgroup `teastore.slice` (que agrupa todo el stack) y publica CPU, memoria y throttling en `:9300/metrics`. Se le llama agente, pero no contiene llamadas a APIs ni inteligencia detrás; sólo recoge métricas locales y las pone a disposición del sistema recolector.
3. El colector junta ambas fuentes en un CSV con una fila por réplica por segundo. Ese CSV es el dataset crudo.

## Estructura

| Ruta | Contenido |
|---|---|
| `caddy/` | Fork del código de Caddy v2 con el balanceo personalizado (cambios en `caddy/modules/caddyhttp/reverseproxy/`) |
| `cloudlab_teastore/comun.sh` | IPs, puertos y funciones compartidas (`dk` para Docker remoto, lectura de perfiles, `aplicar_perfil`, `k6_run`, `caddy_ok`, etc.) |
| `cloudlab_teastore/Caddyfile` | Configuración `round_robin`, la que se usa para recolectar |
| `cloudlab_teastore/compose-caddy.yml` | Compila y levanta el fork de Caddy en el nodo `caddy` |
| `cloudlab_teastore/modo_caddy.sh` | Cambia el Caddyfile activo y reinicia Caddy |
| `cloudlab_teastore/scripts/` | Generador de carga, colectores, perfiles, etiquetado y revisión de datos |
| `cloudlab_teastore/dataset/` | Dataset etiquetado ya generado (`datos_stack_etiquetados.csv`) y sus metadatos |
| `cloudlab_stack/comun.sh` | Extiende `cloudlab_teastore/comun.sh` para el modo *stack*: límites por máquina con `teastore.slice`, heaps de cada servicio, reintentos de arranque |
| `cloudlab_stack/desplegar.sh` | Despliegue inicial completo |
| `cloudlab_stack/calibrar.sh` | Rampa sobre un perfil para encontrar su tasa pico |
| `cloudlab_stack/recolectar.sh` | Campaña de recolección del dataset |
| `cloudlab_stack/compose-db.yml` | Base de datos compartida (nodo `servicios`) |
| `cloudlab_stack/compose-stack.yml` | Stack completo de TeaStore de cada backend, dentro de `teastore.slice` |
| `cloudlab_stack/compose-agente.yml`, `agente/` | Agente de métricas del cgroup (puerto `9300`) |
| `cloudlab_stack/predictor_stack.py` | Predictor en línea (no se usa para recolectar el dataset) |

### `cloudlab_teastore/scripts/`

| Archivo | Propósito |
|---|---|
| `carga_teastore.js` | Script de k6 que simula sesiones de usuarios de TeaStore. Escenarios: `constante`, `rampa`, `picos`, `rafagas`, `onda`. |
| `perfiles_stack.txt` | 12 perfiles heterogéneos (`p1`–`p12`): `cpus:memoria` de cada backend y tasa pico en visitas/s. |
| `colector_stack.py` | Une las métricas del agente de cada backend con `/estadisticas` de Caddy en un CSV por corrida. |
| `etiquetar_teastore.py` | Construye features y target (latencia p95 futura) a partir de los CSV de la campaña. |
| `revisar_teastore.py` | Revisa la calidad de cada corrida (filas, balance, saturación, fallos de k6). |
| `colector_teastore.py`, `metrics-getter.py` | Colector anterior basado en la API de Docker; lo importa `predictor_stack.py`. |

## Cómo replicar el levantamiento del dataset

Estos pasos reproducen desde cero el dataset crudo (`datos_stack/`) y el dataset etiquetado (`datos_stack_etiquetados.csv`). Todo se ejecuta desde el nodo `carga` (10.10.1.1), que controla las demás máquinas por su API remota de Docker en el puerto `2375`.

> Si solo necesitas los datos, el dataset etiquetado ya está en `cloudlab_teastore/dataset/datos_stack_etiquetados.csv`. Tiene 60 corridas: 12 perfiles × 5 escenarios × 1 repetición, horizonte de 3 s y 300 s de carga por corrida.

### 1. Preparar las máquinas en CloudLab

Crear un experimento con **6 nodos Ubuntu 22.04** conectados en una LAN con estas IPs (están fijas en `cloudlab_teastore/comun.sh`, los compose y el `Caddyfile`):

| Nodo | IP | Rol |
|---|---|---|
| `carga` | 10.10.1.1 | k6, colector y scripts |
| `caddy` | 10.10.1.2 | Caddy modificado |
| `backend1` | 10.10.1.3 | Stack TeaStore + agente |
| `backend2` | 10.10.1.4 | Stack TeaStore + agente |
| `backend3` | 10.10.1.5 | Stack TeaStore + agente |
| `servicios` | 10.10.1.6 | MariaDB compartida |

Conviene que `servicios` tenga muchos núcleos, para que la base de datos nunca sea el cuello de botella. Los backends necesitan como mínimo los recursos del perfil más grande (8 CPU y 8 GB).

En **cada nodo**, instalar Docker y exponer su API en la IP de la LAN. Reemplazar `<IP>` por la IP del nodo:

```bash
curl -fsSL https://get.docker.com | sh
sudo mkdir -p /etc/systemd/system/docker.service.d
sudo tee /etc/systemd/system/docker.service.d/lan.conf > /dev/null <<'CONF'
[Service]
ExecStart=
ExecStart=/usr/bin/dockerd -H fd:// -H tcp://<IP>:2375 --containerd=/run/containerd/containerd.sock
CONF
sudo systemctl daemon-reload && sudo systemctl restart docker
sudo usermod -aG docker "$USER"
```

> La API de Docker queda abierta sin autenticación. Hazlo solo en la LAN privada del experimento.

Los backends deben usar **cgroup v2 con el driver `systemd`**, que es lo que trae Ubuntu 22.04 por defecto. `desplegar.sh` lo verifica. Para comprobarlo a mano:

```bash
docker info --format '{{.CgroupDriver}} {{.CgroupVersion}}'  
```

En **`carga`**, además:

```bash
sudo apt-get update && sudo apt-get install -y python3-venv python3-pip rsync jq
docker pull grafana/k6
```

Salir y volver a entrar por SSH para que el grupo `docker` tenga efecto.

### 2. Copiar el proyecto a `carga`

Desde tu máquina:

```bash
rsync -az --exclude .git --exclude .venv ./ <usuario>@<host-de-carga>:~/P95-Latency-prediction/
```

En `carga`, crear el entorno de Python y el enlace `scripts`. **Todos los comandos se ejecutan desde la raíz del repositorio.** Los scripts de `cloudlab_stack/` buscan sus archivos en `scripts/...` relativo a esa raíz, y en el repositorio están en `cloudlab_teastore/scripts/`:

```bash
ssh <usuario>@<host-de-carga>
cd ~/P95-Latency-prediction
ln -s cloudlab_teastore/scripts scripts
python3 -m venv .venv
source .venv/bin/activate
pip install pandas numpy
```

### 3. Desplegar

```bash
bash cloudlab_stack/desplegar.sh
```

Hace siete pasos:

1. Verifica Docker en todas las máquinas y que los backends usen `systemd 2`.
2. Elimina contenedores de campañas anteriores.
3. Levanta MariaDB en `servicios` y espera a que responda en `:3306`.
4. Compila y levanta el agente de métricas en cada backend (`:9300/metrics`).
5. Descarga las imágenes de TeaStore en los backends.
6. Levanta los tres stacks con el perfil `p1` y muestra la salida del agente de cada uno. Tarda varios minutos.
7. Compila el fork de Caddy (varios minutos la primera vez), lo pone en modo `rr` (`round_robin`) y muestra `:9200/estadisticas`.

El despliegue está listo si el paso 6 muestra los tres stacks con `"ok": 1` y el paso 7 muestra un JSON con los tres upstreams.

El dataset se recolecta siempre con Caddy en **`round_robin`**, para que la carga de cada réplica no dependa del modelo. Si se cambió de modo, volver con:

```bash
bash cloudlab_teastore/modo_caddy.sh rr
```

### 4. (Opcional) Calibrar la tasa pico

La 5.ª columna de `perfiles_stack.txt` es la carga pico (visitas/s) de cada perfil. Se eligió para que la réplica más débil se sature cerca del pico y el resto no. Si tu hardware es distinto, recalibrar:

```bash
PERFIL=p1 DURACION=300 bash cloudlab_stack/calibrar.sh
```

Ejecuta una rampa escalonada hasta `MAX_TASA` (por defecto, la tasa del perfil). Por cada tramo de 30 s muestra la latencia p95, el % de CPU sobre el límite, los RPS y la tasa de error de cada réplica, más el CPU de la base de datos. Al final comprueba que cada nodo vuelva a responder después de la carga. Elegir la tasa en la que la p95 de la réplica más débil sube claramente y escribirla en la columna 5. Los datos quedan en `calibracion_stack/`.

### 5. Ejecutar la campaña de recolección

```bash
bash cloudlab_stack/recolectar.sh
```

Para cada **perfil × repetición × escenario**:

1. **Aplica el perfil.** En cada backend baja el stack anterior, fija los límites de la máquina con `systemctl set-property teastore.slice CPUQuota=… MemoryMax=…` y vuelve a levantar el stack. El heap de cada servicio es un % de la memoria: WebUI 15 %, persistence 10 %, image 8 %, recommender 6 %, auth 4 %, registry 2 %. Si un stack no arranca, lo reinicia. Después calienta los tres stacks a través de Caddy (30 visitas/s durante 180 s). Si el despliegue falla, lo reintenta una vez y, si vuelve a fallar, salta la corrida.
2. **Arranca el colector** `scripts/colector_stack.py`. Escribe una fila por réplica por segundo: CPU, memoria y throttling del agente, más las estadísticas de Caddy de los últimos 3 s.
3. **Ejecuta k6** (`scripts/carga_teastore.js`) con la forma del escenario, pico = tasa del perfil y semilla = número de repetición.
4. **Detiene el colector** y espera `ENFRIAMIENTO` segundos.

Archivos de cada corrida, con nombre `<escenario>_<perfil>_<rep>`:

| Archivo | Contenido |
|---|---|
| `datos_stack/<corrida>.csv` | Serie de tiempo del colector (dataset crudo) |
| `datos_stack/<corrida>.log` | Log del colector |
| `datos_stack/<corrida>.despliegue.log` | Log del despliegue del perfil |
| `resultados_stack/<corrida>.json` | Resumen de k6 |
| `resultados_stack/<corrida>.k6.log` | Log de k6 |

Cada corrida tarda unos 10 minutos, entre despliegue, calentamiento, 5 min de carga y pausa. La campaña completa (60 corridas) toma del orden de **10 horas**. Conviene correrla dentro de `tmux` o `screen`. Las corridas cuyo CSV ya tiene más de 100 filas se saltan, así que si se interrumpe basta con volver a lanzarla.

Variables de entorno:

| Variable | Por defecto | Significado |
|---|---|---|
| `PERFILES` | todos los de `perfiles_stack.txt` | Perfiles a ejecutar, p. ej. `"p1 p2"` |
| `ESCENARIOS` | `constante rampa picos rafagas onda` | Formas de carga |
| `DURACION` | `300` | Segundos de carga por corrida |
| `REPS` / `REP_DESDE` | `1` / `1` | Número de repeticiones e índice de la primera (también es la semilla de k6) |
| `MAX_TASA` | columna 5 del perfil | Fuerza la misma tasa pico en todos los perfiles |
| `ENFRIAMIENTO` | `20` | Pausa entre corridas (s) |
| `TASA_CALENTAMIENTO` / `DURACION_CALENTAMIENTO` | `30` / `180` | Calentamiento antes de cada corrida |
| `ARCHIVO_PERFILES` | `scripts/perfiles_stack.txt` | Archivo de perfiles alternativo |

Prueba rápida de una sola corrida antes de lanzar todo:

```bash
PERFILES=p1 ESCENARIOS=constante DURACION=60 bash cloudlab_stack/recolectar.sh
```

#### Escenarios de carga (`carga_teastore.js`)

| Escenario | Forma (fracción de la tasa pico) |
|---|---|
| `constante` | Plana al 40 % |
| `rampa` | Escalones de 30 s desde 5 % hasta 100 % |
| `picos` | 90 s al 15 % y luego un pico de 30 s al 100 %, repetido |
| `rafagas` | Un nivel aleatorio nuevo (5–100 %) cada 20 s, con semilla |
| `onda` | Onda senoidal entre 5 % y 95 % con período de 200 s |

Cada usuario virtual es una sesión de TeaStore: inicio, categorías, productos, login, carrito y logout. Compra con probabilidad `PROB_COMPRA = 0.3`. Por defecto el modelo de carga es abierto (tasa de llegadas).

#### Perfiles (`perfiles_stack.txt`)

Cada línea es `nombre  cpus:mem  cpus:mem  cpus:mem  tasa_pico` para `backend1..3`, p. ej. `p1  2:4g  4:6g  8:8g  60`. Los límites se aplican a la máquina completa (todo el stack de TeaStore de ese backend). Las líneas que empiezan con `#` se ignoran.

### 6. Revisar la calidad de las corridas

```bash
python scripts/revisar_teastore.py --datos datos_stack --resultados resultados_stack
```

Muestra una tabla por corrida con el número de filas, el % de segundos con estadísticas de Caddy y el balance de tráfico. También muestra cuánto tiempo estuvo la réplica débil tranquila, estresada o saturada, y los fallos de k6. Marca avisos como *few rows*, *unbalanced traffic* o *weak replica never stressed*. Conviene repetir las corridas con avisos: borrar su CSV y volver a lanzar `recolectar.sh`.

### 7. Etiquetar el dataset

```bash
python scripts/etiquetar_teastore.py --datos datos_stack \
  --salida datos_stack_etiquetados.csv --horizonte 3 --duracion 300
```

Hay que pasar `--datos` y `--salida`, porque los valores por defecto del script apuntan a `datos_teastore`. Para cada corrida y réplica, el script:

- Marca los segundos sin datos de Caddy (`lectura_fallida`) y rellena los huecos con el último valor.
- Construye señales normalizadas:
  - % de CPU y memoria sobre el límite y throttling;
  - peticiones en curso y RPS por núcleo;
  - latencia p95 y promedio relativas a la línea base de la propia réplica (percentil 10 móvil).
- Agrega features de historia: lags 1/2/5, media de 5 s, delta y pendiente de 5 s.
- Define el target: la latencia p95 `--horizonte` segundos en el futuro (`lat_futura_ms`) y `log_cambio = log1p(futura) - log1p(actual)`. Descarta las filas sin un futuro medido.

Genera `datos_stack_etiquetados.csv` y `datos_stack_etiquetados.csv.meta.json`, con la lista de features, el horizonte y la duración. También imprime un resumen por tipo de nodo. Usar el mismo `--duracion` que en la campaña. El resultado debe tener el mismo formato que `cloudlab_teastore/dataset/datos_stack_etiquetados.csv`.

### Solución de problemas

| Síntoma | Solución |
|---|---|
| `Docker is not answering on <ip>` | Docker no está instalado o no expone la API en `tcp://<ip>:2375` (paso 1). |
| `uses cgroup driver '...'; this deployment needs 'systemd 2'` | El backend no usa cgroup v2 con driver systemd. Usar Ubuntu 22.04 sin cambiar la configuración de cgroups de Docker. |
| `Missing file: scripts/...` | Falta el enlace `scripts` o no estás en la raíz del repositorio (paso 2). |
| `Activate the environment` / `Missing libraries` | `source .venv/bin/activate && pip install pandas numpy` |
| `the agent failed to start on <ip>` | Revisar `docker -H tcp://<ip>:2375 logs agente`. |
| `its agent does not see teastore.slice` | El stack no quedó dentro del slice. Revisar `docker -H tcp://<ip>:2375 ps` y volver a desplegar. |
| `stack N is not ready after 12 minutes` | Revisar `docker -H tcp://10.10.1.<3-5>:2375 logs webui-N` y `st-persistence`. Suele deberse a falta de memoria o a que la base de datos no responde. |
| `Caddy is not answering` | `docker -H tcp://10.10.1.2:2375 logs caddy` |
| El colector *barely recorded data* | Caddy (`curl http://10.10.1.2:9200/estadisticas`) o algún agente (`curl http://10.10.1.3:9300/metrics`) no responde. |
