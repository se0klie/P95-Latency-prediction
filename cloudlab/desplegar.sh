set -uo pipefail
source cloudlab/comun.sh

echo "1/5 Verificando Docker en todas las máquinas..."
for ip in "$IP_CADDY" "${IPS_BACKEND[@]}" "$IP_DB"; do
  dk "$ip" info > /dev/null 2>&1 || { echo "  Docker no responde en $ip (¿terminó la instalación? revisa /tmp/setup-listo)"; exit 1; }
done
echo "  OK"

echo "2/5 Base de datos..."
DOCKER_HOST="tcp://$IP_DB:2375" docker compose -f cloudlab/compose-db.yml -p db up -d > /dev/null
for _ in $(seq 1 60); do dk "$IP_DB" exec postgres pg_isready -U tesis_user -d tesis_db > /dev/null 2>&1 && break; sleep 1; done
dk "$IP_DB" exec -i postgres psql -q -U tesis_user -d tesis_db <<'SQL'
CREATE TABLE IF NOT EXISTS products (
  id SERIAL PRIMARY KEY, name VARCHAR(100) NOT NULL,
  price NUMERIC(10, 2) NOT NULL, stock INTEGER NOT NULL DEFAULT 0);
INSERT INTO products (name, price, stock)
SELECT * FROM (VALUES ('Laptop', 899.99, 15), ('Mouse', 19.90, 120), ('Keyboard', 45.50, 80),
  ('Monitor', 229.00, 30), ('Headphones', 59.99, 60), ('Webcam', 39.99, 45), ('USB Hub', 24.50, 90),
  ('SSD 1TB', 89.00, 40), ('Router', 74.90, 25), ('Microphone', 99.00, 20)) v
WHERE NOT EXISTS (SELECT 1 FROM products);
SQL
echo "  $(dk "$IP_DB" exec postgres psql -tA -U tesis_user -d tesis_db -c 'SELECT COUNT(*) FROM products') productos"

echo "3/5 Backends (construye la imagen en cada máquina; la primera vez tarda)..."
aplicar_perfil p1 --build || exit 1
for i in 1 2 3; do
  curl -s "http://${IPS_BACKEND[$((i - 1))]}:800$i/metrics" | grep -o '"config":"[^"]*"'
done

echo "4/5 Caddy (compila tu módulo; la primera vez tarda varios minutos)..."
DOCKER_HOST="tcp://$IP_CADDY:2375" docker compose -f cloudlab/compose-caddy.yml -p caddy build
DOCKER_HOST="tcp://$IP_CADDY:2375" docker compose -f cloudlab/compose-caddy.yml -p caddy create > /dev/null
dk "$IP_CADDY" start caddy > /dev/null
bash cloudlab/modo_caddy.sh baseline || exit 1

echo "5/5 Prueba de extremo a extremo:"
for _ in 1 2 3 4 5 6; do curl -s "http://$IP_CADDY:8000/api/test" | grep -o '"node":"[^"]*"'; done
echo "Despliegue listo."
