package reverseproxy

import (
	"encoding/json"
	"net/http"
	"os"
	"sort"
	"sync"
	"time"
)

const ventanaEstadisticas = 3 * time.Second

type registroSolicitud struct {
	fin      time.Time
	duracion float64 // ms
	fallo    bool
}

type estadisticasUpstream struct {
	mu        sync.Mutex
	registros []registroSolicitud
	host      *Host
}

var (
	estadisticasPorUpstream sync.Map
	iniciarServidorEst      sync.Once
)

func iniciarEstadisticas() {
	iniciarServidorEst.Do(func() {
		addr := os.Getenv("STATS_ADDR")
		if addr == "" {
			addr = ":9200"
		}
		mux := http.NewServeMux()
		mux.HandleFunc("/estadisticas", servirEstadisticas)
		go func() { _ = http.ListenAndServe(addr, mux) }()
	})
}

func registrarSolicitud(up *Upstream, duracionMs float64, fallo bool) {
	if up == nil {
		return
	}
	v, _ := estadisticasPorUpstream.LoadOrStore(up.Dial, &estadisticasUpstream{})
	e := v.(*estadisticasUpstream)
	ahora := time.Now()
	e.mu.Lock()
	e.host = up.Host
	e.registros = append(e.registros, registroSolicitud{fin: ahora, duracion: duracionMs, fallo: fallo})
	e.podar(ahora)
	e.mu.Unlock()
}

func (e *estadisticasUpstream) podar(ahora time.Time) {
	limite := ahora.Add(-ventanaEstadisticas)
	i := 0
	for i < len(e.registros) && e.registros[i].fin.Before(limite) {
		i++
	}
	if i > 0 {
		e.registros = append(e.registros[:0], e.registros[i:]...)
	}
}

type resumenUpstream struct {
	RPS           float64 `json:"rps"`
	LatenciaAvgMs float64 `json:"latency_avg_ms"`
	LatenciaP95Ms float64 `json:"latency_p95_ms"`
	TasaError     float64 `json:"error_rate"`
	Inflight      int     `json:"inflight"`
	Solicitudes   int     `json:"requests_window"`
	VentanaS      float64 `json:"window_s"`
}

func servirEstadisticas(w http.ResponseWriter, _ *http.Request) {
	ahora := time.Now()
	salida := map[string]resumenUpstream{}
	estadisticasPorUpstream.Range(func(k, v any) bool {
		e := v.(*estadisticasUpstream)
		e.mu.Lock()
		e.podar(ahora)
		n := len(e.registros)
		r := resumenUpstream{Solicitudes: n, VentanaS: ventanaEstadisticas.Seconds()}
		if e.host != nil {
			r.Inflight = e.host.NumRequests()
		}
		if n > 0 {
			duraciones := make([]float64, n)
			suma, fallos := 0.0, 0
			for i, reg := range e.registros {
				duraciones[i] = reg.duracion
				suma += reg.duracion
				if reg.fallo {
					fallos++
				}
			}
			sort.Float64s(duraciones)
			idx := int(0.95 * float64(n))
			if idx >= n {
				idx = n - 1
			}
			r.RPS = float64(n) / ventanaEstadisticas.Seconds()
			r.LatenciaAvgMs = suma / float64(n)
			r.LatenciaP95Ms = duraciones[idx]
			r.TasaError = float64(fallos) / float64(n)
		}
		e.mu.Unlock()
		salida[k.(string)] = r
		return true
	})
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(salida)
}
