/*
  Reproducible load scenarios for data collection (k6).

  Usage (one run per scenario, while the collector is running):
    k6 run -e ESCENARIO=rampa carga.js

  Scenarios: constante, rampa, picos, rafagas, onda
  Options:   -e DURACION=600  -e MAX_VUS=150  -e SEMILLA=42  -e BASE_URL=http://127.0.0.1:8000

  Calibrate MAX_VUS so that backend-1 (the weakest) reaches ~100% CPU at the top of the ramp.
*/
import http from 'k6/http';
import { check, sleep } from 'k6';

const ESCENARIO = __ENV.ESCENARIO || 'rampa';
const DURACION = parseInt(__ENV.DURACION || '600', 10);
const MAX_VUS = parseInt(__ENV.MAX_VUS || '150', 10);
const SEMILLA = parseInt(__ENV.SEMILLA || '42', 10);
const BASE_URL = __ENV.BASE_URL || 'http://127.0.0.1:8000';

// Seeded generator: Math.random cannot be seeded, and "rafagas" must be repeatable
function generador(semilla) {
  let s = semilla >>> 0;
  return () => {
    s = (Math.imul(s, 1664525) + 1013904223) >>> 0;
    return s / 4294967296;
  };
}

const vus = (fraccion) => Math.max(1, Math.round(fraccion * MAX_VUS));

// k6 interpolates linearly between targets: a 1-2 s stage = abrupt change, then hold
function etapas() {
  const e = [];
  switch (ESCENARIO) {
    case 'constante':
      e.push({ duration: '10s', target: vus(0.4) }, { duration: `${DURACION - 10}s`, target: vus(0.4) });
      break;

    case 'rampa': {  // steps every 30 s from 5% to 100%
      const pasos = Math.floor(DURACION / 30);
      for (let i = 0; i < pasos; i++) {
        const t = vus(0.05 + 0.95 * i / Math.max(pasos - 1, 1));
        e.push({ duration: '2s', target: t }, { duration: '28s', target: t });
      }
      break;
    }

    case 'picos':  // low base, sudden 30 s spike every 120 s
      for (let t = 0; t < DURACION; t += 120) {
        e.push(
          { duration: '2s', target: vus(0.15) }, { duration: '88s', target: vus(0.15) },
          { duration: '1s', target: MAX_VUS },   { duration: '29s', target: MAX_VUS },
        );
      }
      break;

    case 'rafagas': {  // random level every 20 s
      const azar = generador(SEMILLA);
      for (let t = 0; t < DURACION; t += 20) {
        const n = vus(0.05 + 0.95 * azar());
        e.push({ duration: '1s', target: n }, { duration: '19s', target: n });
      }
      break;
    }

    case 'onda':  // smooth sine wave, 200 s period
      for (let t = 0; t < DURACION; t += 10) {
        e.push({ duration: '10s', target: vus(0.5 + 0.45 * Math.sin(2 * Math.PI * (t + 10) / 200)) });
      }
      break;

    default:
      throw new Error(`Unknown scenario: ${ESCENARIO}`);
  }
  return e;
}

export const options = {
  scenarios: {
    carga: {
      executor: 'ramping-vus',
      startVUs: 1,
      stages: etapas(),
      gracefulRampDown: '5s',
    },
  },
  discardResponseBodies: true,   // less overhead on the machine generating load
  // Loose thresholds: for data collection we WANT to see saturation, not abort on it
  thresholds: {
    http_req_failed: ['rate<0.9'],
  },
};

export default function () {
  // Mixed traffic: 60% mixed, 30% CPU-heavy, 10% light
  const r = Math.random();
  let ruta = '/api/products';
  if (r < 0.6) ruta = '/api/test';
  else if (r < 0.9) ruta = '/api/cpu';

  const res = http.get(`${BASE_URL}${ruta}`, { timeout: '10s', tags: { name: ruta } });
  check(res, { 'status 200': (x) => x.status === 200 });

  sleep(0.2 + Math.random() * 0.8);
}

export function setup() {
  console.log(`Scenario: ${ESCENARIO} | duration: ${DURACION}s | max VUs: ${MAX_VUS} | URL: ${BASE_URL}`);
}