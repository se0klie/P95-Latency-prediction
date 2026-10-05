import http from 'k6/http';
import { check, group, sleep } from 'k6';

// ═══════════════════════════════════════════════════════════════
// LOAD TEST - Prueba de carga básica
// ═══════════════════════════════════════════════════════════════
// Objetivo: Validar comportamiento bajo carga normal
// Carga progresiva: 50 → 100 usuarios
// Duración total: 2 minutos
// ═══════════════════════════════════════════════════════════════

export const options = {
  // Escenarios de carga
  stages: [
    { duration: '30s', target: 50, name: 'ramp-up' },      // Aumentar a 50 usuarios
    { duration: '1m', target: 100, name: 'sustained' },    // Subir a 100 usuarios
    { duration: '30s', target: 0, name: 'ramp-down' },     // Bajar a 0 (graceful shutdown)
  ],

  // Umbrales de éxito (si los superas, la prueba se marca como fallida)
  thresholds: {
    'http_req_duration': ['p(95)<500', 'p(99)<1000'],      // 95% bajo 500ms, 99% bajo 1s
    'http_req_failed': ['rate<0.1'],                       // Menos del 10% de errores
    'group_duration': ['p(95)<600'],                       // Grupos bajo 600ms
  },

  // Opciones de ejecución
  ext: {
    loadimpact: {
      projectID: 3477034,  // Reemplazar con tu ID de Load Impact si usas
      name: 'Balanceador - Load Test',
    },
  },
};

// URL del balanceador
const BASE_URL = 'http://127.0.0.1:8000';

export default function () {
  // Grupo 1: Peticiones básicas
  group('Request básico', function () {
    let response = http.get(`${BASE_URL}/api/test`);
    
    check(response, {
      'status is 200': (r) => r.status === 200,
      'response time < 500ms': (r) => r.timings.duration < 500,
      'tiene body': (r) => r.body && r.body.length > 0,
      'respuesta JSON válida': (r) => {
        try {
          const json = JSON.parse(r.body);
          return json.status === 'ok' && json.port;
        } catch {
          return false;
        }
      },
    });
  });

  // Pequeña pausa entre peticiones
  sleep(0.5);

  // Grupo 2: Verificar métricas del backend
  group('Obtener métricas', function () {
    let response = http.get(`${BASE_URL}/metrics`);
    
    check(response, {
      'status is 200': (r) => r.status === 200,
      'tiene contadores': (r) => {
        try {
          const json = JSON.parse(r.body);
          return json.requests_total !== undefined && json.average_latency_ms !== undefined;
        } catch {
          return false;
        }
      },
    });
  });

  sleep(0.5);
}

// Función de setup (corre una sola vez antes de las pruebas)
export function setup() {
  console.log('═══════════════════════════════════════════════════');
  console.log('Iniciando Load Test');
  console.log('URL: ' + BASE_URL);
  console.log('Usuarios: 0 → 50 → 100 → 0');
  console.log('Duración: ~2 minutos');
  console.log('═══════════════════════════════════════════════════');

  // Verificar que el balanceador está disponible
  let isReachable = false;
  for (let i = 0; i < 5; i++) {
    try {
      let response = http.get(`${BASE_URL}/status`, { timeout: '5s' });
      if (response.status === 200) {
        console.log('✓ Balanceador alcanzable');
        isReachable = true;
        break;
      }
    } catch (error) {
      console.log(`Intento ${i + 1}/5 fallido...`);
      sleep(1);
    }
  }

  if (!isReachable) {
    console.error('✗ No se puede alcanzar el balanceador en ' + BASE_URL);
    console.error('Verifica que Caddy esté corriendo');
  }
}

// Función de teardown (corre una sola vez al final)
export function teardown(data) {
  console.log('═══════════════════════════════════════════════════');
  console.log('Load Test completado');
  console.log('Revisa los resultados arriba');
  console.log('═══════════════════════════════════════════════════');
}
