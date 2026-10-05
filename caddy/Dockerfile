# ============================================
# STAGE 1: Compilar Caddy en Linux
# ============================================
FROM golang:1.26-alpine AS builder

RUN apk add --no-cache git

WORKDIR /caddy-src

COPY . .

# Compilar para Linux
RUN go build -o caddy ./cmd/caddy

# ============================================
# STAGE 2: Imagen final (pequeña)
# ============================================
FROM alpine:3.18

RUN apk add --no-cache ca-certificates

WORKDIR /app

# Copiar el binario compilado EN LINUX
COPY --from=builder /caddy-src/caddy ./caddy

RUN chmod +x ./caddy

EXPOSE 8000

CMD ["./caddy", "run", "--config", "Caddyfile"]
