# Pruebas de Rendimiento - Balanceador de Cargas Escalable

## 🎯 Objetivo
Validar el algoritmo dinámico de `max_connections` comparándolo contra un balanceador estático.

## 📁 Estructura

```
balanceador-test/
├── backends/          # Servidores simulados (3 instancias)
├── caddy/             # Configuración del balanceador
├── tests/             # Scripts de prueba de carga (k6)
├── scripts/           # Scripts auxiliares
└── README.md          # Este archivo
```

## 🚀 INICIO RÁPIDO (5 minutos)

### 1️⃣ Instalar dependencias

```bash
# Ir a directorio de backends
cd backends
npm install

# Instalar k6 (si no lo tienes)
# macOS
brew install k6

# Linux
sudo apt-get install k6

# Windows
choco install k6
```

### 2️⃣ Lanzar los 3 backends

```bash
cd backends

# Opción A: Todo automático (si tienes bash)
chmod +x ../scripts/run-backends.sh
../scripts/run-backends.sh

# Opción B: Manualmente en 3 terminales diferentes
PORT=8001 npm start
PORT=8002 npm start
PORT=8003 npm start

# Verificar que funcionan:
curl http://localhost:8001/api/test
curl http://localhost:8002/api/test
curl http://localhost:8003/api/test
```

Deberías ver respuestas JSON como:
```json
{"status":"ok","port":8001,"timestamp":1696185600000}
```

### 3️⃣ Configurar Caddy

```bash
cd caddy

# Opción A: Ejecutar Caddy estándar (round-robin)
caddy run --config Caddyfile

# Opción B: Ejecutar tu Caddy modificado con el algoritmo dinámico
# /ruta/a/tu/caddy-binario run --config Caddyfile
```

Caddy estará escuchando en **http://localhost:8000**

Prueba:
```bash
curl http://localhost:8000/api/test
```

### 4️⃣ Ejecutar pruebas de carga

En una nueva terminal:

```bash
cd tests

# Prueba básica (ramp-up y hold)
k6 run load-test.js

# Con salida HTML (mejores gráficos)
k6 run --out=html=results.html load-test.js

# Prueba agresiva (para encontrar punto de quiebre)
k6 run stress-test.js
```

---

## 📊 Métricas que se generan

k6 mostrará automáticamente:
- ✅ **HTTP Requests**: total, tasa por segundo
- ⏱️ **Latencia**: promedio, p95, p99
- 🔴 **Errores**: 500s, timeouts, desconexiones
- 📈 **Throughput**: requests exitosos por segundo

---

## 🔄 FLUJO DE PRUEBAS RECOMENDADO

### **Semana 1: Baseline (Esta semana)**

1. **Prueba 1: Dinámico vs Estático en condiciones normales**
   ```bash
   # Run 1: Con tu algoritmo dinámico
   k6 run load-test.js --tag run=dynamic
   
   # Run 2: Con Caddy estándar (max_connections fijo)
   # Cambiar Caddyfile, relanzar Caddy
   k6 run load-test.js --tag run=static
   ```

2. **Prueba 2: Picos de carga inesperados**
   ```bash
   k6 run spike-test.js
   ```

3. **Prueba 3: Encontrar límites**
   ```bash
   k6 run stress-test.js
   ```

### **Semana 2: Ajustes y optimización**

1. Modificar parámetros alfa y beta
2. Re-ejecutar las 3 pruebas
3. Documentar qué cambió y por qué

---

## 🛠️ CONFIGURACIÓN INICIAL

### Backends (Node.js)
- Puerto: 8001, 8002, 8003
- Latencia simulada: 50ms (modificable)
- Endpoint: `GET /api/test`
- Métricas: `GET /metrics`

### Caddy
- Puerto: 8000 (público)
- Balanceador: localhost:8001, 8002, 8003
- Policy: `random` (inicialmente)

### k6
- Carga inicial: 50 usuarios
- Carga final: 100 usuarios
- Rampa: 30s sube, 1m mantiene, 30s baja

---

## 📝 PASOS SIGUIENTES

- [ ] Lanzar backends
- [ ] Configurar Caddy
- [ ] Ejecutar `load-test.js`
- [ ] Recolectar métricas de Run 1 (dinámico)
- [ ] Cambiar a estático y repetir
- [ ] Documentar diferencias

---

## 🐛 SOLUCIÓN DE PROBLEMAS

### "Puerto 8001 ya está en uso"
```bash
# Encontrar qué está usando el puerto
lsof -i :8001

# Matar el proceso
kill -9 <PID>
```

### "Caddy: permission denied"
```bash
# Dale permisos de ejecución
chmod +x /ruta/a/caddy
```

### "k6: comando no encontrado"
```bash
# Reinstala k6
brew reinstall k6  # macOS
sudo apt-get install k6  # Linux
```

### Los backends responden pero Caddy no
```bash
# Verifica que Caddyfile esté en el mismo directorio
ls -la caddy/Caddyfile

# Asegúrate de estar en la carpeta correcta
cd caddy
caddy validate --config Caddyfile
```

---

## 📞 Contacto
Daniel / Hailie - Equipo del Balanceador

**Próxima reunión:** [Será enviada por calendario]
