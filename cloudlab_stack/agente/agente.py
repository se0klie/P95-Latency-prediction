import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CGROUP = os.environ.get("CGROUP", "/host_cgroup/teastore.slice")
PUERTO = int(os.environ.get("PUERTO", "9300"))
ultimo = {"ok": 0}
bloqueo = threading.Lock()


def leer(nombre):
    with open(os.path.join(CGROUP, nombre)) as f:
        return f.read()


def claves(texto):
    return {k: int(v) for k, v in (l.split() for l in texto.splitlines() if l.strip())}


def limite_cpu():
    cuota, periodo = leer("cpu.max").split()
    return os.cpu_count() if cuota == "max" else int(cuota) / int(periodo)


def muestrear():
    previo = None
    while True:
        try:
            ahora = time.time()
            stat = claves(leer("cpu.stat"))
            lim = limite_cpu()
            mem = int(leer("memory.current"))
            mem_max = leer("memory.max").strip()
            mem_max = int(mem_max) if mem_max != "max" else None
            inactiva = claves(leer("memory.stat")).get("inactive_file", 0)
            if previo:
                dt = ahora - previo["t"]
                nucleos = (stat["usage_usec"] - previo["usage_usec"]) / 1e6 / dt
                periodos = stat.get("nr_periods", 0) - previo.get("nr_periods", 0)
                frenados = stat.get("nr_throttled", 0) - previo.get("nr_throttled", 0)
                usada = max(mem - inactiva, 0)
                mem_mb_lim = round(mem_max / 1024**2) if mem_max else 0
                with bloqueo:
                    ultimo.clear()
                    ultimo.update({
                        "ok": 1, "config": f"cpu{lim:g}_m{mem_mb_lim}",
                        "cpu_nucleos": round(nucleos, 4), "cpu_limite": lim,
                        "cpu_pct_limite": round(100 * nucleos / lim, 2),
                        "mem_mb": round(usada / 1024**2, 2),
                        "mem_pct_limite": round(100 * usada / mem_max, 2) if mem_max else 0.0,
                        "throttle_pct": round(100 * frenados / periodos, 2) if periodos > 0 else 0.0,
                    })
            previo = {"t": ahora, **stat}
        except Exception as e:              
            with bloqueo:
                ultimo.clear()
                ultimo.update({"ok": 0, "error": str(e)})
            previo = None
        time.sleep(1)


class Servidor(BaseHTTPRequestHandler):
    def do_GET(self):
        if not self.path.startswith("/metrics"):
            self.send_error(404)
            return
        with bloqueo:
            cuerpo = json.dumps(ultimo).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(cuerpo)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    threading.Thread(target=muestrear, daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", PUERTO), Servidor).serve_forever()
