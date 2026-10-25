# syntax=docker/dockerfile:1
FROM golang:1.26-alpine AS builder
RUN apk add --no-cache git
WORKDIR /caddy-src

# 1. Download the dependencies first (only redone if go.mod or go.sum change)
COPY go.mod go.sum ./
RUN --mount=type=cache,target=/go/pkg/mod go mod download

# 2. Copy the code and compile, reusing the cache of already compiled code
COPY . .
RUN --mount=type=cache,target=/go/pkg/mod \
    --mount=type=cache,target=/root/.cache/go-build \
    go build -o caddy ./cmd/caddy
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
