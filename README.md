# Dataset de saturación de nodos para balanceo de carga

Este dataset registra, segundo a segundo, el estado de nodos de aplicación con distintas capacidades sometidos a distintos patrones de carga, con el fin de entrenar un modelo que anticipe la saturación de un nodo cualquiera en los próximos segundos.

Tiene dos niveles:

1. **Datos crudos** (`datos_cloudlab/*.csv`): las mediciones tal como las grabó el recolector, sin etiquetas.
2. **Dataset etiquetado** (`datos_cloudlab_etiquetados.csv`): generado a partir de los crudos por `scripts/etiquetar.py`, con las señales del modelo y la etiqueta.

Los datos crudos no se modifican nunca: el etiquetado puede repetirse con otros parámetros sin volver a recolectar.

---

## Entorno de recolección

| Aspecto | Valor |
|---|---|
| Plataforma | CloudLab, 6 servidores físicos en una red privada |
| Máquinas | `carga` (k6 y recolector), `caddy` (balanceador), `backend1` a `backend3` (nodos), `db` (PostgreSQL) |
| Balanceo durante la recolección | Caddy con `round_robin`, **sin** el mecanismo dinámico (baseline) |
| Generador de carga | k6, con `MAX_VUS=250` (valor calibrado) |
| Duración de cada corrida | 300 s, con 20 s de pausa entre corridas |
| Frecuencia de muestreo | 1 fila por segundo por contenedor |
| Corridas | 30 (6 perfiles de nodos × 5 escenarios de carga) |

### Escenarios de carga

| Escenario | Patrón |
|---|---|
| `constante` | 40 % de `MAX_VUS` durante toda la corrida |
| `rampa` | Escalones cada 30 s, del 5 % al 100 % de `MAX_VUS` |
| `picos` | Base del 15 %, con un pico al 100 % de 30 s cada 120 s |
| `rafagas` | Nivel aleatorio cada 20 s (reproducible con una semilla) |
| `onda` | Carga sinusoidal con un período de 200 s |

### Perfiles de nodos y nombre de la configuración

Cada perfil (`scripts/perfiles.txt`) define tres nodos. Cada nodo se identifica con un texto de configuración con este formato:

```
cpu<núcleos>_w<trabajo>_l<latencia>_m<memoria>
```

| Parte | Significado | Valores usados |
|---|---|---|
| `cpu` | Límite de CPU del contenedor, en núcleos | 0.25, 0.5, 0.75, 1 |
| `w` | Iteraciones de cálculo (PBKDF2) por solicitud: el costo de CPU de cada solicitud | 10000, 20000, 30000, 40000 |
| `l` | Espera de I/O simulada por solicitud, en ms | 20, 50, 100 |
| `m` | Límite de memoria del contenedor, en MB | 128, 256 |

Ejemplo: `cpu0.25_w40000_l100_m256` es un nodo de un cuarto de núcleo, con solicitudes muy pesadas, 100 ms de espera y 256 MB de memoria. En total hay 18 configuraciones distintas.

### Nombre de los archivos crudos

```
<escenario>_<perfil>_<repetición>.csv        ej.: rampa_p3_1.csv
```

---

## 1. Datos crudos (`datos_cloudlab/*.csv`)

Una fila por contenedor por segundo. Las métricas provienen de dos fuentes:

- **Docker (externa):** medida desde fuera del contenedor. Siempre disponible.
- **Nodo (interna):** el endpoint `/metrics` del propio backend. **Queda vacía cuando el nodo no responde** en 0,5 s, algo frecuente cuando está saturado. Para `postgres` siempre está vacía.

| # | Columna | Fuente | Unidad | Descripción |
|---|---|---|---|---|
| 1 | `timestamp` | Recolector | ISO 8601, UTC | Momento de la medición, con el reloj de la máquina `carga` |
| 2 | `contenedor` | Recolector | texto | `backend-1`, `backend-2`, `backend-3` o `postgres` |
| 3 | `cpu_nucleos` | Docker | núcleos | Núcleos de CPU usados en el último segundo |
| 4 | `cpu_pct_limite` | Docker | % | CPU usado como porcentaje del límite del contenedor. Puede superar levemente 100 por el muestreo |
| 5 | `mem_mb` | Docker | MB | Memoria usada, sin contar la caché inactiva de archivos |
| 6 | `mem_pct_limite` | Docker | % | Memoria usada como porcentaje del límite del contenedor |
| 7 | `red_rx_kb` | Docker | KB | Datos recibidos, **acumulados** desde que arrancó el contenedor |
| 8 | `red_tx_kb` | Docker | KB | Datos enviados, acumulados desde que arrancó el contenedor |
| 9 | `procesos` | Docker | cantidad | Procesos e hilos dentro del contenedor |
| 10 | `cpu_pct_app` | Nodo | % | CPU medido por el propio nodo desde su cgroup, como % de su límite |
| 11 | `inflight` | Nodo | cantidad | Solicitudes en curso en ese instante |
| 12 | `rps` | Nodo | solicitudes/s | Solicitudes atendidas por segundo, en una ventana de 3 s |
| 13 | `latencia_avg_ms` | Nodo | ms | Latencia promedio en una ventana de 3 s, medida dentro del nodo |
| 14 | `latencia_p95_ms` | Nodo | ms | Latencia del percentil 95 en una ventana de 3 s |
| 15 | `tasa_error` | Nodo | proporción (0 a 1) | Solicitudes con error (estado 500 o superior, o sin completar) en la ventana |
| 16 | `throttle_pct` | Nodo | % | Throttling informado por el nodo: % de períodos de CPU en que el kernel lo frenó por exceder su cuota |
| 17 | `cpu_limite_app` | Nodo | núcleos | Límite de CPU del contenedor, informado por el nodo |
| 18 | `config` | Nodo | texto | Configuración del nodo (ver formato arriba) |
| 19 | `throttle_docker` | Docker | % | Throttling medido por Docker. Equivalente a `throttle_pct`, pero disponible aunque el nodo no responda |

**Notas**

- Las latencias se miden **dentro del nodo**, desde que recibe la solicitud hasta que termina la respuesta. No incluyen la red ni la espera en Caddy.
- Una fila con las columnas 10 a 18 vacías indica que el nodo no respondió `/metrics` en ese segundo. Ese hecho se usa como señal de saturación.

---

## 2. Dataset etiquetado (`datos_cloudlab_etiquetados.csv`)

Generado con:

```bash
python scripts/etiquetar.py --datos datos_cloudlab --salida datos_cloudlab_etiquetados.csv
```

Solo incluye filas de los backends. Se excluyen:

- las filas de `postgres`;
- las corridas en que un nodo no respondió ni una vez (configuración desconocida, por carga residual de la corrida anterior);
- los últimos 5 segundos de cada corrida, que no tienen futuro con el cual etiquetar.

Tiene 41 columnas: 6 de identificación, 33 señales del modelo y 2 de etiqueta.

### 2.1 Identificación (no son entradas del modelo)

| Columna | Descripción |
|---|---|
| `corrida` | Nombre del archivo crudo de origen, sin extensión (ej.: `rampa_p3_1`) |
| `escenario` | Escenario de carga, tomado del nombre de la corrida |
| `contenedor` | `backend-1`, `backend-2` o `backend-3` |
| `config` | Configuración del nodo. Se usa para separar los nodos de prueba |
| `timestamp` | Momento de la medición (UTC) |
| `latencia_p95_ms` | Latencia p95 en ms. En los segundos sin respuesta se repite el último valor conocido |

### 2.2 Señales base (9 entradas del modelo)

Todas son **relativas a la capacidad del propio nodo**, para que el modelo funcione con cualquier tipo de nodo.

| Columna | Cálculo | Qué indica |
|---|---|---|
| `cpu_pct_limite` | De Docker | Qué parte de su capacidad de CPU usa el nodo |
| `mem_pct_limite` | De Docker | Presión de memoria |
| `throttle_pct` | `throttle_docker`, o el del nodo si faltara | Si la demanda de CPU supera la capacidad del nodo |
| `inflight_por_nucleo` | `inflight / cpu_limite_app` | Trabajo acumulado según el tamaño del nodo |
| `rps_por_nucleo` | `rps / cpu_limite_app` | Ritmo de llegada según el tamaño del nodo |
| `lat_rel` | `latencia_p95_ms / latencia habitual` | Cuántas veces más lenta está la cola de solicitudes respecto de lo normal del nodo |
| `lat_avg_rel` | `latencia_avg_ms / latencia habitual` | Lo mismo, para la latencia típica |
| `tasa_error` | Del nodo | Proporción de solicitudes con error |
| `lectura_fallida` | 1 si el nodo no respondió `/metrics` | Señal de colapso del nodo |

La **latencia habitual** es el percentil 10 de la latencia p95 del nodo en los últimos 120 segundos con tráfico. Solo usa el pasado, así que puede calcularse igual en tiempo real.

En los segundos sin respuesta del nodo, las señales que vienen de él repiten su último valor conocido, y `lectura_fallida` vale 1.

### 2.3 Señales de historia (24 entradas del modelo)

Para `cpu_pct_limite`, `throttle_pct`, `inflight_por_nucleo` y `lat_rel` se calculan seis variantes cada una, siempre dentro del mismo nodo y la misma corrida:

| Sufijo | Cálculo | Qué indica |
|---|---|---|
| `_lag1` | Valor de hace 1 s | Estado inmediatamente anterior |
| `_lag2` | Valor de hace 2 s | |
| `_lag5` | Valor de hace 5 s | |
| `_media5` | Promedio de los últimos 5 s | Nivel reciente, con menos ruido |
| `_delta1` | Valor actual menos el de hace 1 s | Cambio en el último segundo |
| `_pendiente5` | (Valor actual − valor de hace 5 s) / 5 | Tendencia: si la señal viene subiendo o bajando |

Ejemplo: `throttle_pct_pendiente5` indica si el throttling viene aumentando. Los valores que no pueden calcularse al inicio de cada corrida (por ejemplo, el de hace 5 s en el segundo 2) quedan en 0.

---

## Resumen del dataset de CloudLab

| Métrica | Valor |
|---|---|
| Filas crudas de backends | 29 421 |
| Filas etiquetadas | 26 421 |
| Tipos de nodo | 18 |
| Filas con saturación (`y = 1`) | 40,1 % |
| Filas de transición | 1 111 |
| Lecturas fallidas (nodo sin responder) | 38,4 % de las filas crudas de backends |

## Limitaciones conocidas

- **Carga residual entre corridas:** los backends se recreaban solo al cambiar de perfil. En los tres nodos más débiles, la pausa de 20 s no bastó para vaciar la cola de solicitudes pendientes, y en 8 casos el nodo no respondió durante toda la corrida siguiente. Esas corridas se excluyen del dataset etiquetado.
- **Saturación sin throttling:** Node.js usa un solo hilo, así que un nodo con límite de 1 núcleo puede saturarse sin que el kernel lo frene. En esos casos, la saturación solo se observa en la latencia y en la falta de respuesta (ej.: `cpu1_w40000_l20_m256`).
- **Latencia durante la saturación total:** cuando el nodo no responde, su latencia real se desconoce; solo se sabe que dejó de responder.
- **Ruido de la etiqueta en nodos rápidos:** en nodos con latencias muy bajas, un pico breve puede superar el umbral sin que haya una saturación real.