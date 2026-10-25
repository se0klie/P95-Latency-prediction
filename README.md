La aplicación de prueba es **TeaStore**, una tienda en línea de referencia basada en microservicios. El dataset se genera en **CloudLab**, con Caddy repartiendo el tráfico en modo *baseline* (round robin) mientras se registra el estado de cada réplica segundo a segundo.

## Estructura del proyecto

```
.
├── cloudlab_teastore/   Despliegue y recolección en CloudLab
├── scripts/             Generación de carga, recolección y etiquetado
```

## `cloudlab_teastore/`: experimento en CloudLab

| Archivo | Descripción |
|---|---|
| `profile.py` | Perfil de CloudLab: define las máquinas del experimento (balanceador, réplicas, servicios compartidos y generador de carga) y la red privada que las une |
| `comun.sh` | Configuración y funciones compartidas por los demás scripts: direcciones IP, rutas, archivo de perfiles y funciones para operar Docker en las otras máquinas |
| `desplegar.sh` | Prepara el experimento: levanta los servicios compartidos de TeaStore, las réplicas y Caddy |
| `compose-servicios.yml` | Servicios compartidos de TeaStore (registro, persistencia, base de datos y demás servicios de soporte), en una máquina aparte para que no sean el cuello de botella |
| `compose-webui.yml` | Réplica del servicio web de TeaStore, con límites de CPU y memoria por perfil y parámetros de la JVM ajustados a esos límites |
| `compose-caddy.yml` | Contenedor de Caddy, compilado desde el fork del repo|
| `Caddyfile` | Configuración de Caddy para la recolección (round robin y modo dinámico) |
| `calibrar.sh` | Prueba de calibración: sube la carga para encontrar la tasa a la que satura la réplica más débil |
| `recolectar.sh` | Ejecuta la campaña: por cada perfil y escenario, recrea las réplicas, calienta la aplicación, lanza la carga y guarda los datos. Retoma automáticamente si se interrumpe |

## `scripts/`: carga, recolección y etiquetado

| Archivo | Descripción |
|---|---|
| `perfiles_teastore.txt` | Los 12 perfiles de réplicas (21 tipos de nodo, de 0,5 a 4 núcleos y de 1,5 a 3 GB de memoria) y la tasa pico de cada perfil |
| `carga_teastore.js` | Script de k6. Cada iteración es una visita a la tienda (70 % navega, 30 % compra) con un modelo abierto de llegadas y cinco patrones: constante, rampa, picos, ráfagas y onda |
| `colector_teastore.py` | Recolector: cada segundo une las métricas de Docker (CPU, memoria, throttling) con las estadísticas de Caddy por réplica (latencia, throughput, errores, solicitudes en curso) y las guarda en CSV |
| `metrics-getter.py` | Funciones de medición de Docker que reutiliza el recolector |
| `etiquetar.py` | Calcula las señales del modelo y el target (latencia p95 de los próximos 3 segundos) a partir de los CSV crudos, y genera el dataset etiquetado junto con un `.meta.json` con la lista de señales |

## Flujo de trabajo

1. **Pruebas locales** (opcional): levantar `teastore_local/` y lanzar una corrida corta con `carga_teastore.js`.
2. **Instanciar el experimento** en CloudLab con `profile.py`.
3. **Desplegar** con `desplegar.sh`.
4. **Calibrar** con `calibrar.sh` si cambian las máquinas o los perfiles.
5. **Recolectar** con `recolectar.sh`, dentro de `tmux` para que una desconexión no interrumpa la campaña.
6. **Copiar los datos** a la máquina local con `rsync`.

## El dataset

- **Fuente:** 60 corridas de 5 minutos en CloudLab (12 perfiles × 5 escenarios).
- **Señales:** 33 por fila: 9 señales base, 24 de historia (retardos de 1, 2 y 5 s, media y pendiente de 5 s, cambio en 1 s). Todas usan solo el pasado, así que se pueden calcular en tiempo real.
- **Target:** latencia p95 de cada réplica en los próximos 3 segundos, medida por Caddy desde que envía la solicitud hasta que la respuesta está completa.