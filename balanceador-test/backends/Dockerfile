# Imagen base Node.js (alpine = más pequeña)
FROM node:18-alpine

# Directorio de trabajo dentro del container
WORKDIR /app

# Copiar package.json
COPY package.json .

# Instalar dependencias
RUN npm install

# Copiar código de la app
COPY server.js .

# Exponer puerto (genérico, se sobrescribe en docker-compose)
EXPOSE 8001

# Comando para ejecutar
CMD ["node", "server.js"]