import http from 'k6/http';
import { check, sleep } from 'k6';
import { Rate } from 'k6/metrics';

const ESCENARIO = __ENV.ESCENARIO || 'rampa';
const DURACION = parseInt(__ENV.DURACION || '600', 10);
const MODO = __ENV.MODO || 'abierto';
const MAX_TASA = parseFloat(__ENV.MAX_TASA || '20');
const MAX_VUS = parseInt(__ENV.MAX_VUS || (MODO === 'abierto' ? '2000' : '150'), 10);
const SEMILLA = parseInt(__ENV.SEMILLA || '42', 10);
const BASE_URL = (__ENV.BASE_URL || 'http://127.0.0.1:8000/tools.descartes.teastore.webui').replace(/\/$/, '');
const PROB_COMPRA = parseFloat(__ENV.PROB_COMPRA || '0.3');
const SLA_MS = parseFloat(__ENV.SLA_MS || '500');
const dentroSla = new Rate('dentro_sla');
const registrar = (res) => dentroSla.add(res.status === 200 && res.timings.duration <= SLA_MS);

function generador(semilla) {
  let s = semilla >>> 0;
  return () => {
    s = (Math.imul(s, 1664525) + 1013904223) >>> 0;
    return s / 4294967296;
  };
}
const PICO = MODO === 'abierto' ? MAX_TASA : MAX_VUS;
const vus = (fraccion) => Math.max(1, Math.round(fraccion * PICO));

function etapas() {
  const e = [];
  switch (ESCENARIO) {
    case 'constante':
      e.push({ duration: '10s', target: vus(0.4) }, { duration: `${DURACION - 10}s`, target: vus(0.4) });
      break;
    case 'rampa': {
      const pasos = Math.floor(DURACION / 30);
      for (let i = 0; i < pasos; i++) {
        const t = vus(0.05 + 0.95 * i / Math.max(pasos - 1, 1));
        e.push({ duration: '2s', target: t }, { duration: '28s', target: t });
      }
      break;
    }
    case 'picos':
      for (let t = 0; t < DURACION; t += 120) {
        e.push(
          { duration: '2s', target: vus(0.15) }, { duration: '88s', target: vus(0.15) },
          { duration: '1s', target: vus(1) },    { duration: '29s', target: vus(1) },
        );
      }
      break;
    case 'rafagas': {
      const azar = generador(SEMILLA);
      for (let t = 0; t < DURACION; t += 20) {
        const n = vus(0.05 + 0.95 * azar());
        e.push({ duration: '1s', target: n }, { duration: '19s', target: n });
      }
      break;
    }
    case 'onda':
      for (let t = 0; t < DURACION; t += 10) {
        e.push({ duration: '10s', target: vus(0.5 + 0.45 * Math.sin(2 * Math.PI * (t + 10) / 200)) });
      }
      break;
    default:
      throw new Error(`Unknown scenario: ${ESCENARIO}`);
  }
  return e;
}

const escenario = MODO === 'abierto'
  ? { executor: 'ramping-arrival-rate', startRate: 1, timeUnit: '1s', stages: etapas(),
      preAllocatedVUs: Math.min(500, MAX_VUS), maxVUs: MAX_VUS }
  : { executor: 'ramping-vus', startVUs: 1, stages: etapas(), gracefulRampDown: '5s' };

export const options = {
  scenarios: { carga: escenario },
  summaryTrendStats: ['avg', 'min', 'med', 'max', 'p(90)', 'p(95)', 'p(99)'],
  thresholds: {
    http_req_failed: ['rate<0.9'],
    ...Object.fromEntries(['home', 'category', 'product', 'login_page', 'login', 'add_to_cart', 'cart', 'logout']
      .flatMap((n) => [[`http_req_duration{name:${n}}`, ['max>=0']], [`http_req_failed{name:${n}}`, ['rate>=0']]])),
  },
};

const PARAMS_SIN_CUERPO = { timeout: '10s', responseType: 'none' };
let categorias = [];  
let productos = {};    
const elegir = (lista) => lista[Math.floor(Math.random() * lista.length)];
const pausa = () => sleep(0.2 + Math.random() * 0.8); 

function pagina(ruta, nombre, conCuerpo = false) {
  const params = conCuerpo ? { timeout: '10s', tags: { name: nombre } }
                           : { ...PARAMS_SIN_CUERPO, tags: { name: nombre } };
  const res = http.get(`${BASE_URL}${ruta}`, params);
  check(res, { 'status 200': (r) => r.status === 200 });
  registrar(res);
  return res;
}

function ids(cuerpo, patron) {
  const encontrados = new Set();
  for (const m of (cuerpo || '').matchAll(patron)) encontrados.add(m[1]);
  return [...encontrados];
}

function visitarCategoria() {
  if (categorias.length === 0) return null;
  const cat = elegir(categorias);
  const conCuerpo = !productos[cat];             
  const res = pagina(`/category?category=${cat}&page=1`, 'category', conCuerpo);
  if (conCuerpo) productos[cat] = ids(res.body, /product\?id=(\d+)/g);
  return productos[cat] && productos[cat].length ? elegir(productos[cat]) : null;
}

export default function () {
  const inicio = pagina('/', 'home', categorias.length === 0);
  if (categorias.length === 0) categorias = ids(inicio.body, /category\?category=(\d+)/g);
  pausa();

  if (Math.random() >= PROB_COMPRA) {
    const prod = visitarCategoria();
    pausa();
    if (prod) {
      pagina(`/product?id=${prod}`, 'product');
      pausa();
      if (Math.random() < 0.5) {
        const otro = visitarCategoria();
        if (otro) { pausa(); pagina(`/product?id=${otro}`, 'product'); }
      }
    }
    return;
  }

  const usuario = `user${(__VU % 90) + 1}`;   
  pagina('/login', 'login_page');
  pausa();
  const login = http.post(`${BASE_URL}/loginAction`,
    { username: usuario, password: 'password', signin: 'Sign in' },
    { ...PARAMS_SIN_CUERPO, tags: { name: 'login' } });
  check(login, { 'status 200': (r) => r.status === 200 });
  registrar(login);
  pausa();

  const prod = visitarCategoria();
  pausa();
  if (prod) {
    pagina(`/product?id=${prod}`, 'product');
    pausa();
    const carrito = http.post(`${BASE_URL}/cartAction`,
      { productid: prod, addToCart: 'Add to Cart' },
      { ...PARAMS_SIN_CUERPO, tags: { name: 'add_to_cart' } });
    check(carrito, { 'status 200': (r) => r.status === 200 });
    registrar(carrito);
    pausa();
    pagina('/cart', 'cart');
    pausa();
  }

  const salida = http.post(`${BASE_URL}/loginAction`, { logout: '' },
    { ...PARAMS_SIN_CUERPO, tags: { name: 'logout' } });
  check(salida, { 'status 200': (r) => r.status === 200 });
  registrar(salida);
}

export function setup() {
  const pico = MODO === 'abierto' ? `peak ${MAX_TASA} visits/s (pool ${MAX_VUS} users)` : `peak ${MAX_VUS} users`;
  console.log(`Scenario: ${ESCENARIO} | ${MODO} model | ${pico} | duration: ${DURACION}s | ` +
              `buyers: ${Math.round(PROB_COMPRA * 100)} % | URL: ${BASE_URL}`);
  const res = http.get(`${BASE_URL}/`, { timeout: '30s' });
  if (res.status !== 200) {
    console.error(`TeaStore is not answering at ${BASE_URL} (status ${res.status}). Is everything started?`);
  }
}