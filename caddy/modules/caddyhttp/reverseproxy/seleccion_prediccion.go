package reverseproxy

import (
	"encoding/json"
	"fmt"
	weakrand "math/rand"
	"net/http"
	"sync"
	"time"

	"go.uber.org/zap"

	"github.com/caddyserver/caddy/v2"
	"github.com/caddyserver/caddy/v2/caddyconfig/caddyfile"
)

func init() {
	caddy.RegisterModule(PrediccionSelection{})
}

// PrediccionSelection selects the upstream with the lowest predicted latency
// between two random candidates.
type PrediccionSelection struct {
	// URL of the predictor service. It must return {"IP:port": predicted_ms, ...}
	URL string `json:"url,omitempty"`
	// How often predictions are fetched. Default: 1s.
	Interval caddy.Duration `json:"interval,omitempty"`
	// Predictions older than this are ignored (fallback to in-flight). Default: 5s.
	MaxAge caddy.Duration `json:"max_age,omitempty"`

	estado  *estadoPrediccion
	cliente *http.Client
	logger  *zap.Logger
}

type estadoPrediccion struct {
	mu           sync.RWMutex
	predicciones map[string]float64
	actualizado  time.Time
}

// CaddyModule returns the Caddy module information.
func (PrediccionSelection) CaddyModule() caddy.ModuleInfo {
	return caddy.ModuleInfo{
		ID:  "http.reverse_proxy.selection_policies.prediccion",
		New: func() caddy.Module { return new(PrediccionSelection) },
	}
}

// Provision sets defaults and starts the background fetch loop.
func (p *PrediccionSelection) Provision(ctx caddy.Context) error {
	if p.URL == "" {
		return fmt.Errorf("lb_policy prediccion: 'url' is required")
	}
	if p.Interval <= 0 {
		p.Interval = caddy.Duration(time.Second)
	}
	if p.MaxAge <= 0 {
		p.MaxAge = caddy.Duration(5 * time.Second)
	}
	p.logger = ctx.Logger()
	p.estado = &estadoPrediccion{predicciones: map[string]float64{}}
	p.cliente = &http.Client{Timeout: 800 * time.Millisecond}
	go p.bucle(ctx)
	return nil
}

func (p *PrediccionSelection) bucle(ctx caddy.Context) {
	ticker := time.NewTicker(time.Duration(p.Interval))
	defer ticker.Stop()
	p.actualizar()
	for {
		select {
		case <-ctx.Done(): // config reloaded or Caddy stopping
			return
		case <-ticker.C:
			p.actualizar()
		}
	}
}

func (p *PrediccionSelection) actualizar() {
	resp, err := p.cliente.Get(p.URL)
	if err != nil {
		p.logger.Debug("could not fetch predictions", zap.Error(err))
		return
	}
	defer resp.Body.Close()
	var nuevas map[string]float64
	if err := json.NewDecoder(resp.Body).Decode(&nuevas); err != nil {
		p.logger.Debug("invalid predictions", zap.Error(err))
		return
	}
	p.estado.mu.Lock()
	p.estado.predicciones = nuevas
	p.estado.actualizado = time.Now()
	p.estado.mu.Unlock()
}

func (p *PrediccionSelection) prediccion(dial string) (float64, bool) {
	p.estado.mu.RLock()
	defer p.estado.mu.RUnlock()
	if time.Since(p.estado.actualizado) > time.Duration(p.MaxAge) {
		return 0, false // stale: don't trust it
	}
	v, ok := p.estado.predicciones[dial]
	return v, ok
}

// Select implements power of two choices on the predicted latency.
func (p *PrediccionSelection) Select(pool UpstreamPool, _ *http.Request, _ http.ResponseWriter) *Upstream {
	disponibles := make([]*Upstream, 0, len(pool))
	for _, u := range pool {
		if u.Available() {
			disponibles = append(disponibles, u)
		}
	}
	switch len(disponibles) {
	case 0:
		return nil
	case 1:
		return disponibles[0]
	}
	i := weakrand.Intn(len(disponibles))
	j := weakrand.Intn(len(disponibles) - 1)
	if j >= i {
		j++
	}
	return p.mejor(disponibles[i], disponibles[j])
}

func (p *PrediccionSelection) mejor(a, b *Upstream) *Upstream {
	pa, okA := p.prediccion(a.Dial)
	pb, okB := p.prediccion(b.Dial)
	if okA && okB && pa != pb {
		if pa < pb {
			return a
		}
		return b
	}
	// No usable prediction, or a tie: fewer in-flight requests
	if a.Host.NumRequests() <= b.Host.NumRequests() {
		return a
	}
	return b
}

// UnmarshalCaddyfile sets up the policy from Caddyfile tokens.
func (p *PrediccionSelection) UnmarshalCaddyfile(d *caddyfile.Dispenser) error {
	d.Next() // consume the policy name
	if d.NextArg() {
		return d.ArgErr()
	}
	for d.NextBlock(0) {
		opcion := d.Val()
		if !d.NextArg() {
			return d.ArgErr()
		}
		switch opcion {
		case "url":
			p.URL = d.Val()
		case "interval", "max_age":
			dur, err := caddy.ParseDuration(d.Val())
			if err != nil {
				return d.Errf("bad %s value '%s': %v", opcion, d.Val(), err)
			}
			if opcion == "interval" {
				p.Interval = caddy.Duration(dur)
			} else {
				p.MaxAge = caddy.Duration(dur)
			}
		default:
			return d.Errf("unrecognized lb_policy prediccion option: %s", opcion)
		}
	}
	return nil
}

var (
	_ caddy.Provisioner     = (*PrediccionSelection)(nil)
	_ Selector              = (*PrediccionSelection)(nil)
	_ caddyfile.Unmarshaler = (*PrediccionSelection)(nil)
)
