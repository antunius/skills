package main

import (
	"encoding/json"
	"log"
	"net/http"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/promauto"
	"github.com/prometheus/client_golang/prometheus/promhttp"
)

var (
	requests = promauto.NewCounterVec(prometheus.CounterOpts{
		Name: "orders_requests",
		Help: "Requests received",
	}, []string{"path", "method", "user_id"})

	errorsTotal = promauto.NewCounterVec(prometheus.CounterOpts{
		Name: "orders_errors_total",
		Help: "Errors",
	}, []string{"path", "status"})

	latency = promauto.NewSummaryVec(prometheus.SummaryOpts{
		Name:       "orders_request_latency_ms",
		Help:       "Request latency in ms",
		Objectives: map[float64]float64{0.5: 0.05, 0.99: 0.001},
	}, []string{"path"})

	ordersCreated = promauto.NewCounter(prometheus.CounterOpts{
		Name: "orders_created",
		Help: "Orders created",
	})
)

type statusRecorder struct {
	http.ResponseWriter
	status int
}

func (r *statusRecorder) WriteHeader(code int) { r.status = code; r.ResponseWriter.WriteHeader(code) }

func instrument(next http.HandlerFunc) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		start := time.Now()
		rec := &statusRecorder{ResponseWriter: w, status: 200}
		userID := r.Header.Get("X-User-ID")
		requests.WithLabelValues(r.URL.Path, r.Method, userID).Inc()
		next(rec, r)
		latency.WithLabelValues(r.URL.Path).Observe(float64(time.Since(start).Milliseconds()))
		if rec.status >= 400 {
			errorsTotal.WithLabelValues(r.URL.Path, http.StatusText(rec.status)).Inc()
		}
	}
}

func createOrder(w http.ResponseWriter, r *http.Request) {
	var body map[string]any
	if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
		w.WriteHeader(http.StatusBadRequest)
		return
	}
	ordersCreated.Inc()
	w.WriteHeader(http.StatusCreated)
}

func getOrder(w http.ResponseWriter, r *http.Request) {
	id := r.PathValue("id")
	if id == "0" {
		w.WriteHeader(http.StatusNotFound)
		return
	}
	_ = json.NewEncoder(w).Encode(map[string]string{"id": id})
}

func main() {
	mux := http.NewServeMux()
	mux.HandleFunc("POST /orders", instrument(createOrder))
	mux.HandleFunc("GET /orders/{id}", instrument(getOrder))
	mux.Handle("/metrics", promhttp.Handler())
	log.Fatal(http.ListenAndServe(":8080", mux))
}
