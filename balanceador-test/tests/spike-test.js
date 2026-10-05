import http from 'k6/http';
import { check, sleep } from 'k6';

// ═══════════════════════════════════════════════════════════════
// SPIKE TEST - Prueba de picos repentinos de carga
// ═══════════════════════════════════════════════════════════════
// Objetivo: Ver cómo el balanceador se adapta a cambios bruscos
// Simula: Tráfico normal → Pico repentino → Vuelve a normal
// ═══════════════════════════════════════════════════════════════

export const options = {
  stages: [
    { duration: '20s', target: 10, name: 'baseline' },     // Carga baseline
    { duration: '10s', target: 100, name: 'spike' },       // SPIKE: salta a 100
    { duration: '20s', target: 100, name: 'hold-spike' }, // Mantén el spike
    { duration: '10s', target: 10, name: 'recovery' },     // Vuelve a baseline
    { duration: '20s', target: 0, name: 'cooldown' },      // Apagar
  ],

  thresholds: {
    'http_req_duration': ['p(95)<800', 'p(99)<2000'],  // Más permisivo para spikes
    'http_req_failed': ['rate<0.2'],                   // Aceptamos algo más de fallos
  },
};

const BASE_URL = 'http://127.0.0.1:8000';

export default function () {
  let response = http.get(`${BASE_URL}/api/test`);
  
  check(response, {
    'status is 200': (r) => r.status === 200,
    'response time < 1000ms': (r) => r.timings.duration < 1000,
  });

  sleep(0.2);
}

export function setup() {
  console.log('═══════════════════════════════════════════════════');
  console.log('Iniciando Spike Test');
  console.log('URL: ' + BASE_URL);
  console.log('Patrón: 10u → 100u (spike) → 10u');
  console.log('Duración: ~1.3 minutos');
  console.log('═══════════════════════════════════════════════════');
}

export function teardown(data) {
  console.log('═══════════════════════════════════════════════════');
  console.log('Spike Test completado');
  console.log('Observaciones importantes:');
  console.log('- ¿Cuál fue el pico máximo de latencia?');
  console.log('- ¿Cuánto tardó en recuperarse?');
  console.log('- ¿Hubo desconexiones?');
  console.log('═══════════════════════════════════════════════════');
}
