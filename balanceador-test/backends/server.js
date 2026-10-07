const express = require('express');
const { Pool } = require('pg');
const fs = require('fs');
const os = require('os');
const crypto = require('crypto');

const app = express();

const PORT = process.env.PORT || 8001;
const NODE_NAME = process.env.NODE_NAME || os.hostname();
const LATENCY_MS = parseInt(process.env.LATENCY_MS || '50', 10);   
const CPU_WORK = parseInt(process.env.CPU_WORK || '20000', 10);   
const WINDOW_MS = parseInt(process.env.WINDOW_MS || '10000', 10); 

const pool = new Pool({
  host: process.env.DB_HOST || 'postgres',
  port: 5432,
  database: 'tesis_db',
  user: 'tesis_user',
  password: 'tesis_password',
  max: parseInt(process.env.DB_POOL || '10', 10),
});
pool.on('error', (err) => console.error(`[${NODE_NAME}] Pool error: ${err.message}`));

let dbConnected = false;
async function connectDB() {
  try {
    await pool.query('SELECT 1');
    dbConnected = true;
    console.log(`[${NODE_NAME}] ✓ Connected to PostgreSQL`);
  } catch (err) {
    console.error(`[${NODE_NAME}] PostgreSQL not ready, retrying in 2s...`);
    setTimeout(connectDB, 2000);
  }
}
connectDB();

const CG = '/sys/fs/cgroup';
const read = (p) => { try { return fs.readFileSync(p, 'utf8').trim(); } catch { return null; } };
const IS_V2 = read(`${CG}/cgroup.controllers`) !== null;

function cpuLimitCores() {
  if (IS_V2) {
    const v = read(`${CG}/cpu.max`);               
    if (v) {
      const [quota, period] = v.split(' ');
      if (quota !== 'max') return Number(quota) / Number(period);
    }
  } else {
    const q = Number(read(`${CG}/cpu/cpu.cfs_quota_us`));
    const p = Number(read(`${CG}/cpu/cpu.cfs_period_us`));
    if (q > 0 && p > 0) return q / p;
  }
  return os.cpus().length;                        
}

function cpuUsageUsec() {
  if (IS_V2) {
    const m = (read(`${CG}/cpu.stat`) || '').match(/usage_usec (\d+)/);
    if (m) return Number(m[1]);
  } else {
    const ns = read(`${CG}/cpuacct/cpuacct.usage`);
    if (ns) return Number(ns) / 1000;
  }
  const u = process.cpuUsage();               
  return u.user + u.system;
}

function memoryInfo() {
  let usage = 0, limit = os.totalmem(), inactive = 0;
  if (IS_V2) {
    usage = Number(read(`${CG}/memory.current`)) || 0;
    const l = read(`${CG}/memory.max`);
    if (l && l !== 'max') limit = Number(l);
    const m = (read(`${CG}/memory.stat`) || '').match(/inactive_file (\d+)/);
    if (m) inactive = Number(m[1]);
  } else {
    usage = Number(read(`${CG}/memory/memory.usage_in_bytes`)) || 0;
    const l = Number(read(`${CG}/memory/memory.limit_in_bytes`));
    if (l && l < os.totalmem()) limit = l;
    const m = (read(`${CG}/memory/memory.stat`) || '').match(/total_inactive_file (\d+)/);
    if (m) inactive = Number(m[1]);
  }
  if (!usage) usage = process.memoryUsage().rss;
  const used = Math.max(usage - inactive, 0);
  return { mb: used / 1024 ** 2, pct: (100 * used) / limit, limitMb: limit / 1024 ** 2 };
}

function cpuThrottle() {
  const s = read(IS_V2 ? `${CG}/cpu.stat` : `${CG}/cpu/cpu.stat`) || '';
  const p = s.match(/nr_periods (\d+)/);
  const t = s.match(/nr_throttled (\d+)/);
  return p && t ? { periods: Number(p[1]), throttled: Number(t[1]) } : null;
}

const LIMIT_CORES = cpuLimitCores();
const MEM_LIMIT_MB = memoryInfo().limitMb;
const CONFIG = `cpu${LIMIT_CORES}_w${CPU_WORK}_l${LATENCY_MS}_m${Math.round(MEM_LIMIT_MB)}`;
const sys = { cpu_pct: 0, mem_mb: 0, mem_pct: 0, throttle_pct: 0 };
let lastCpu = cpuUsageUsec();
let lastThr = cpuThrottle();
let lastT = process.hrtime.bigint();

setInterval(() => {
  const now = process.hrtime.bigint();
  const cpu = cpuUsageUsec();
  const wallUs = Number(now - lastT) / 1000;
  sys.cpu_pct = Math.max(0, (100 * (cpu - lastCpu)) / (wallUs * LIMIT_CORES));
  const mem = memoryInfo();
  sys.mem_mb = mem.mb;
  sys.mem_pct = mem.pct;
  const thr = cpuThrottle();
  if (thr && lastThr) {
    const dp = thr.periods - lastThr.periods;
    sys.throttle_pct = dp > 0 ? (100 * (thr.throttled - lastThr.throttled)) / dp : 0;
  }
  lastThr = thr;
  lastCpu = cpu;
  lastT = now;
}, 1000);

let requestCount = 0;
let errorCount = 0;
let inflight = 0;                
let recent = [];               
const startTime = Date.now();

function track(req, res, next) {
  const t0 = process.hrtime.bigint();
  inflight++;
  requestCount++;
  res.set('X-Node-Name', NODE_NAME);
  res.set('X-Node-CPU', sys.cpu_pct.toFixed(1));
  res.set('X-Node-Memory', sys.mem_pct.toFixed(1));       
  res.set('X-Node-Connections', String(inflight));
  res.set('X-Node-Throttle', sys.throttle_pct.toFixed(1));
  res.on('close', () => {
    inflight--;
    const ms = Number(process.hrtime.bigint() - t0) / 1e6;
    const error = res.statusCode >= 500 || !res.writableFinished;
    if (error) errorCount++;
    recent.push({ t: Date.now(), ms, error });
  });
  next();
}

function windowStats() {
  const cutoff = Date.now() - WINDOW_MS;
  recent = recent.filter((r) => r.t >= cutoff);
  const n = recent.length;
  if (n === 0) return { rps: 0, latency_avg_ms: 0, latency_p95_ms: 0, error_rate: 0 };
  const lat = recent.map((r) => r.ms).sort((a, b) => a - b);
  return {
    rps: +(n / (WINDOW_MS / 1000)).toFixed(2),
    latency_avg_ms: +(lat.reduce((a, b) => a + b, 0) / n).toFixed(2),
    latency_p95_ms: +lat[Math.min(n - 1, Math.floor(0.95 * n))].toFixed(2),
    error_rate: +(recent.filter((r) => r.error).length / n).toFixed(4),
  };
}

function cpuWork(iterations) {
  if (iterations > 0) crypto.pbkdf2Sync('tesis', 'salt', iterations, 32, 'sha256');
}

app.use(express.json());
app.use('/api', track);

app.get('/api/test', async (req, res) => {
  if (!dbConnected) return res.status(503).json({ error: 'Database not ready' });
  await new Promise((r) => setTimeout(r, LATENCY_MS));
  try {
    const id = Math.floor(Math.random() * 5) + 1;
    const result = await pool.query('SELECT * FROM products WHERE id = $1', [id]);
    cpuWork(CPU_WORK);
    res.json({ status: 'ok', node: NODE_NAME, product: result.rows[0], request_id: requestCount });
  } catch (err) {
    res.status(500).json({ error: 'Database error' });
  }
});

app.get('/api/cpu', (req, res) => {
  const iterations = parseInt(req.query.iterations || CPU_WORK, 10);
  cpuWork(iterations);
  res.json({ status: 'ok', node: NODE_NAME, iterations });
});

app.get('/api/products', async (req, res) => {
  if (!dbConnected) return res.status(503).json({ error: 'Database not ready' });
  try {
    const result = await pool.query('SELECT * FROM products LIMIT 10');
    res.json({ status: 'ok', node: NODE_NAME, products: result.rows, count: result.rows.length });
  } catch (err) {
    res.status(500).json({ error: 'Database error' });
  }
});

app.get('/metrics', (req, res) => {
  res.json({
    node: NODE_NAME,
    port: PORT,
    timestamp: new Date().toISOString(),
    cpu_pct: +sys.cpu_pct.toFixed(2),
    config: CONFIG,
    cpu_limit_cores: LIMIT_CORES,
    mem_limit_mb: Math.round(MEM_LIMIT_MB),
    throttle_pct: +sys.throttle_pct.toFixed(2),
    mem_mb: +sys.mem_mb.toFixed(2),
    mem_pct: +sys.mem_pct.toFixed(2),
    inflight,
    window_s: WINDOW_MS / 1000,
    ...windowStats(),
    requests_total: requestCount,
    errors_total: errorCount,
    uptime_ms: Date.now() - startTime,
    database: dbConnected ? 'connected' : 'disconnected',
  });
});

app.get('/health', (req, res) => {
  res.status(dbConnected ? 200 : 503).json({
    status: dbConnected ? 'healthy' : 'starting',
    node: NODE_NAME,
    cpu_pct: +sys.cpu_pct.toFixed(2),
    mem_mb: +sys.mem_mb.toFixed(2),
    inflight,
  });
});

app.use((req, res) => res.status(404).json({ status: 'not_found', path: req.path }));

app.listen(PORT, () => {
  console.log(`[${NODE_NAME}] port ${PORT} | cgroup ${IS_V2 ? 'v2' : 'v1'} | CPU limit ${LIMIT_CORES} cores | ` +
              `latency ${LATENCY_MS}ms | cpu_work ${CPU_WORK} | config ${CONFIG}`);
});

const shutdown = async (sig) => {
  console.log(`[${NODE_NAME}] ${sig} received, closing...`);
  await pool.end().catch(() => {});
  process.exit(0);
};
process.on('SIGTERM', () => shutdown('SIGTERM'));
process.on('SIGINT', () => shutdown('SIGINT'));