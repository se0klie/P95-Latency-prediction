"""
Perfil CloudLab: balanceador de carga adaptativo con ML (tesis) - campaña TeaStore.

Seis maquinas fisicas en una LAN privada (10.10.1.0/24):
  carga     10.10.1.1  k6 + recolector + entrenamiento (controla todo el experimento)
  caddy     10.10.1.2  balanceador
  backend1  10.10.1.3  replica WebUI de TeaStore
  backend2  10.10.1.4  replica WebUI de TeaStore
  backend3  10.10.1.5  replica WebUI de TeaStore
  servicios 10.10.1.6  servicios compartidos de TeaStore (registry, db, persistence, auth, image, recommender)

Cada maquina instala Docker y expone su API SOLO en la LAN privada (puerto 2375),
para que 'carga' pueda desplegar y medir los contenedores de todas las demas.
Al terminar la instalacion se crea /tmp/setup-listo en cada maquina.
"""
import base64

import geni.portal as portal
import geni.rspec.pg as pg

pc = portal.Context()
pc.defineParameter("tipo_hw", "Tipo de hardware para todas las maquinas (vacio = cualquiera disponible)",
                   portal.ParameterType.STRING, "")
pc.defineParameter("tipo_hw_backends",
                   "Opcional: tipos de hardware de backend1,backend2,backend3 separados por coma "
                   "(para heterogeneidad real; deben ser del mismo cluster)",
                   portal.ParameterType.STRING, "")
pc.defineParameter("tipo_hw_servicios",
                   "Opcional: tipo de hardware de 'servicios' (conviene una maquina con muchos nucleos)",
                   portal.ParameterType.STRING, "")
params = pc.bindParameters()

hw_backends = [t.strip() for t in params.tipo_hw_backends.split(",") if t.strip()]
if hw_backends and len(hw_backends) != 3:
    pc.reportError(portal.ParameterError("Indica exactamente 3 tipos, separados por coma.",
                                         ["tipo_hw_backends"]))
pc.verifyParameters()

IMAGEN = "urn:publicid:IDN+emulab.net+image+emulab-ops//UBUNTU22-64-STD"
NODOS = [("carga", "10.10.1.1"), ("caddy", "10.10.1.2"), ("backend1", "10.10.1.3"),
         ("backend2", "10.10.1.4"), ("backend3", "10.10.1.5"), ("servicios", "10.10.1.6")]
HOSTS = "\n".join("{} {}".format(ip, nombre) for nombre, ip in NODOS)


def script_instalacion(ip, es_carga):
    s = """#!/bin/bash
exec > /tmp/setup.log 2>&1
set -x
cat >> /etc/hosts <<'HOSTS'
{hosts}
HOSTS
curl -fsSL https://get.docker.com | sh
mkdir -p /etc/systemd/system/docker.service.d
cat > /etc/systemd/system/docker.service.d/lan.conf <<'CONF'
[Service]
ExecStart=
ExecStart=/usr/bin/dockerd -H fd:// -H tcp://{ip}:2375 --containerd=/run/containerd/containerd.sock
CONF
systemctl daemon-reload
systemctl restart docker
for u in $(ls /users); do usermod -aG docker "$u"; done
""".format(hosts=HOSTS, ip=ip)
    if es_carga:
        s += """apt-get update
apt-get install -y python3-venv python3-pip rsync jq
docker pull grafana/k6
"""
    s += "touch /tmp/setup-listo\n"
    b64 = base64.b64encode(s.encode("utf-8")).decode("ascii")
    return "echo {} | base64 -d > /tmp/setup.sh && sudo bash /tmp/setup.sh".format(b64)


request = pc.makeRequestRSpec()
lan = request.LAN("lan")

for nombre, ip in NODOS:
    nodo = request.RawPC(nombre)
    nodo.disk_image = IMAGEN
    if nombre.startswith("backend") and hw_backends:
        nodo.hardware_type = hw_backends[int(nombre[-1]) - 1]
    elif nombre == "servicios" and params.tipo_hw_servicios:
        nodo.hardware_type = params.tipo_hw_servicios
    elif params.tipo_hw:
        nodo.hardware_type = params.tipo_hw
    iface = nodo.addInterface("if1")
    iface.addAddress(pg.IPv4Address(ip, "255.255.255.0"))
    lan.addInterface(iface)
    nodo.addService(pg.Execute(shell="bash", command=script_instalacion(ip, nombre == "carga")))

pc.printRequestRSpec(request)
