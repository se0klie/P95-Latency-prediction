import http from 'k6/http';
import { check, sleep } from 'k6';

// ═══════════════════════════════════════════════════════════════
// STRESS TEST - Encuentra el punto de quiebre
// ═══════════════════════════════════════════════════════════════
// Objetivo: Aumentar carga hasta que el sistema falle
// Carga: 0 → 200 → 500 usuarios
// Duración: ~4 minutos
// ⚠️  ATENCIÓN: Esta prueba presionará el sistema al límite
// ═══════════════════════════════════════════════════════════════

export const options = {
  stages: [
    { duration: '30s', target: 50, name: 'warmup' },       // Calentar
    { duration: '2m', target: 200, name: 'ramp-up' },      // Subir lentamente a 200
    { duration: '1m', target: 500, name: 'push-limits' },  // Presionar límites
    { duration: '30s', target: 0, name: 'cooldown' },      // Bajar
  ],

  // Thresholds más permisivos - esperamos fallos
  thresholds: {
    'http_req_duration': ['p(95)<2000'],                   // 95% bajo 2s
    'http_req_failed': ['rate<0.5'],                       // Aceptamos hasta 50% de fallos
  },
};

const BASE_URL = 'http://127.0.0.1:8000';

export default function () {
  let response = http.get(`${BASE_URL}/api/test`, {
    timeout: '10s',  // Timeout más largo para estrés
  });
  
  check(response, {
    'status is 200': (r) => r.status === 200,
    'request completed': (r) => r.status !== 0,
  });

  sleep(0.1);
}

export function setup() {
  console.log('═══════════════════════════════════════════════════');
  console.log('🔥 Iniciando STRESS TEST 🔥');
  console.log('═══════════════════════════════════════════════════');
  console.log('URL: ' + BASE_URL);
  console.log('Patrón de carga: 50 → 200 → 500 usuarios');
  console.log('Duración: ~4 minutos');
  console.log('');
  console.log('⚠️  ESTE TEST ESTRESARÁ EL SISTEMA');
  console.log('Monitorea los backends y Caddy en otra terminal');
  console.log('═══════════════════════════════════════════════════');
  
  sleep(3);  // Pausa para que vea el mensaje
}

export function teardown(data) {
  console.log('═══════════════════════════════════════════════════');
  console.log('Stress Test completado');
  console.log('');
  console.log('PUNTOS A ANALIZAR:');
  console.log('1. ¿A cuántos usuarios empezó a fallar?');
  console.log('2. ¿Cuál fue el pico máximo de latencia?');
  console.log('3. ¿Qué porcentaje de requests fallaron?');
  console.log('4. ¿El dinámico resistió mejor que el estático?');
  console.log('═══════════════════════════════════════════════════');
}
