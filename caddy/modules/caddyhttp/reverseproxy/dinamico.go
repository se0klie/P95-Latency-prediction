package reverseproxy

// Límite dinámico de conexiones POR NODO con AIMD.
//
// Cambios necesarios en otros archivos (ver comentarios "PASO" abajo):
//   PASO 1  hosts.go       -> campos nuevos en Upstream y nueva versión de Full()
//   PASO 2  reverseproxy.go -> campos nuevos en Handler
//   PASO 3  reverseproxy.go -> llamar h.provisionDynamic() dentro de Provision()
//   PASO 4  reverseproxy.go -> reemplazar la llamada a adjustMaxConnectionsWithMetrics

import (
	"math"
	"time"

	"go.uber.org/zap"
	"go.uber.org/zap/zapcore"
)

func (h *Handler) provisionDynamic() {
	if !h.DynamicMaxConns {
		return
	}
	// si no se especifica, este es el default
	if h.WeightRTT+h.WeightCPU+h.WeightMem+h.WeightConn == 0 {
		h.WeightRTT, h.WeightCPU, h.WeightMem, h.WeightConn = 0.15, 0.6, 0.15, 0.1
	}
	if h.Alpha <= 0 {
		h.Alpha = 1
	}
	if h.Beta <= 0 || h.Beta >= 1 {
		h.Beta = 0.7
	}
	if h.MaxConnections <= 0 {
		h.MaxConnections = 100
	}
	if h.InitialConns <= 0 {
		h.InitialConns = 10
	}
	if h.HighThreshold <= 0 {
		h.HighThreshold = 0.7
	}
	if h.LowThreshold <= 0 {
		h.LowThreshold = 0.3
	}
	if h.RTTRefMs <= 0 {
		h.RTTRefMs = 500
	}
	if h.ConnRef <= 0 {
		h.ConnRef = 50
	}
	if h.AdjustIntervalMs <= 0 {
		h.AdjustIntervalMs = 250
	}
	for _, up := range h.Upstreams {
		up.dynLimit.Store(int64(h.InitialConns))
	}
}

// ponderacion
func (h *Handler) healthScore(rttMs, cpuPct, memPct, conns float64) float64 {
	return h.WeightRTT*math.Min(rttMs/h.RTTRefMs, 1) +
		h.WeightCPU*math.Min(cpuPct/100, 1) +
		h.WeightMem*math.Min(memPct/100, 1) +
		h.WeightConn*math.Min(conns/h.ConnRef, 1)
}

func (h *Handler) adjustUpstreamLimit(up *Upstream, rttMs, cpuPct, memPct, conns float64, failed bool) {
	if !h.DynamicMaxConns || up == nil {
		return
	}
	up.dynMu.Lock()
	defer up.dynMu.Unlock()

	score := 1.0
	if !failed {
		score = h.healthScore(rttMs, cpuPct, memPct, conns)
	}
	up.dynScore = 0.3*score + 0.7*up.dynScore

	now := time.Now()
	if now.Sub(up.dynLast) < time.Duration(h.AdjustIntervalMs)*time.Millisecond {
		return
	}
	up.dynLast = now

	old := up.dynLimit.Load()
	limit := old
	switch {
	case up.dynScore > h.HighThreshold || failed:
		limit = max(1, int64(math.Floor(float64(old)*h.Beta)))
	case up.dynScore < h.LowThreshold:
		limit = min(old+int64(math.Max(1, h.Alpha)), int64(h.MaxConnections))
	}
	if limit == old {
		return
	}
	up.dynLimit.Store(limit)

	msg := "capacidad disponible, aumentando"
	if limit < old {
		msg = "nodo estresado, reduciendo capacidad"
	}
	if c := h.logger.Check(zapcore.InfoLevel, msg); c != nil {
		c.Write(
			zap.String("upstream", up.Dial),
			zap.Int64("anterior", old),
			zap.Int64("nuevo", limit),
			zap.Float64("score", up.dynScore),
			zap.Float64("cpu", cpuPct),
			zap.Float64("mem_pct", memPct),
			zap.Float64("conns", conns),
			zap.Float64("rtt_ms", rttMs),
			zap.Bool("fallo", failed),
		)
	}
}
