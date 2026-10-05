const express = require('express');
const { Client } = require('pg');
const app = express();

// Configuración
const PORT = process.env.PORT || 8001;
const LATENCY_MS = parseInt(process.env.LATENCY_MS || 50);

// Cliente PostgreSQL (sin conectar aún)
const client = new Client({
  host: 'postgres',
  port: 5432,
  database: 'tesis_db',
  user: 'tesis_user',
  password: 'tesis_password'
});

// Variable para saber si está conectado
let dbConnected = false;

// Función para reintentar conexión
function connectDB() {
  client.connect((err) => {
    if (err) {
      console.error(`[${PORT}] Error conectando a PostgreSQL, reintentando en 2s...`);
      // Reintentar en 2 segundos
      setTimeout(connectDB, 2000);
    } else {
      dbConnected = true;
      console.log(`[${PORT}] ✓ Conectado a PostgreSQL`);
    }
  });
}

// Intentar conectar al iniciar
connectDB();

// Métricas
let requestCount = 0;
let errorCount = 0;
let totalLatency = 0;
const startTime = Date.now();

// Middleware
app.use(express.json());

// Endpoint principal: obtener producto de BD
app.get('/api/test', (req, res) => {
  const startRequest = Date.now();
  requestCount++;

  if (!dbConnected) {
    errorCount++;
    res.status(503).json({ error: 'Database not ready' });
    return;
  }

  // Simular latencia adicional
  setTimeout(() => {
    const productId = Math.floor(Math.random() * 5) + 1;

    client.query('SELECT * FROM products WHERE id = $1', [productId], (err, result) => {
      if (err) {
        console.error('Error en query:', err);
        errorCount++;
        res.status(500).json({ error: 'Database error' });
        return;
      }

      const latency = Date.now() - startRequest;
      totalLatency += latency;

      const cpu = Math.floor(Math.random() * 100);
      const memory = Math.floor(Math.random() * 500);

      res.set('X-Node-CPU', cpu.toString());
      res.set('X-Node-Memory', memory.toString());

      res.json({
        status: 'ok',
        port: PORT,
        latency_ms: latency,
        product: result.rows[0],
        request_id: requestCount
      });
    });
  }, LATENCY_MS);
});

// Endpoint de métricas
app.get('/metrics', (req, res) => {
  const uptime = Date.now() - startTime;
  const avgLatency = requestCount > 0 ? (totalLatency / requestCount).toFixed(2) : 0;

  res.json({
    port: PORT,
    requests_total: requestCount,
    errors_total: errorCount,
    average_latency_ms: parseFloat(avgLatency),
    uptime_ms: uptime,
    requests_per_second: ((requestCount / uptime) * 1000).toFixed(2),
    database: dbConnected ? 'connected' : 'disconnected'
  });
});

// Endpoint de salud
app.get('/health', (req, res) => {
  const cpu = Math.floor(Math.random() * 100);
  const memory = Math.floor(Math.random() * 500);

  res.set('X-Node-CPU', cpu.toString());
  res.set('X-Node-Memory', memory.toString());

  res.status(200).json({
    status: 'healthy',
    port: PORT,
    database: dbConnected ? 'connected' : 'connecting',
    cpu_percent: cpu,
    memory_mb: memory
  });
});

// Endpoint para obtener todos los productos
app.get('/api/products', (req, res) => {
  const startRequest = Date.now();
  requestCount++;

  if (!dbConnected) {
    errorCount++;
    res.status(503).json({ error: 'Database not ready' });
    return;
  }

  client.query('SELECT * FROM products LIMIT 10', (err, result) => {
    if (err) {
      errorCount++;
      res.status(500).json({ error: 'Database error' });
      return;
    }

    const latency = Date.now() - startRequest;
    totalLatency += latency;

    const cpu = Math.floor(Math.random() * 100);
    const memory = Math.floor(Math.random() * 500);

    res.set('X-Node-CPU', cpu.toString());
    res.set('X-Node-Memory', memory.toString());

    res.json({
      status: 'ok',
      port: PORT,
      latency_ms: latency,
      products: result.rows,
      count: result.rows.length
    });
  });
});

// Manejo de errores 404
app.use((req, res) => {
  res.status(404).json({
    status: 'not_found',
    path: req.path,
    message: 'Endpoint no encontrado'
  });
});

// Iniciar servidor
app.listen(PORT, () => {
  console.log(`
╔════════════════════════════════════════════╗
║  Backend Balanceador - Pruebas de Carga   ║
╠════════════════════════════════════════════╣
║  Puerto: ${PORT}                                 ║
║  Latencia simulada: ${LATENCY_MS}ms                         ║
║  Base de datos: PostgreSQL (conectando)    ║
║  Endpoints:                                ║
║    GET  /api/test      - Producto random  ║
║    GET  /api/products  - Todos productos  ║
║    GET  /metrics       - Métricas         ║
║    GET  /health        - Estado           ║
╚════════════════════════════════════════════╝
  `);
});

// Graceful shutdown
process.on('SIGTERM', () => {
  console.log(`\n[${PORT}] Recibida señal SIGTERM, cerrando...`);
  if (dbConnected) {
    client.end();
  }
  process.exit(0);
});

process.on('SIGINT', () => {
  console.log(`\n[${PORT}] Recibida señal SIGINT, cerrando...`);
  if (dbConnected) {
    client.end();
  }
  process.exit(0);
});