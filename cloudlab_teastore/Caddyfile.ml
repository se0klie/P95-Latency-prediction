{
	auto_https off
}

:8000 {
	reverse_proxy 10.10.1.3:8080 10.10.1.4:8080 10.10.1.5:8080 {
		# ML policy: power of two choices on the latency predicted by the model
		lb_policy prediccion {
			url http://10.10.1.1:9100/predicciones
			interval 1s
			max_age 5s
		}
		lb_try_duration 5s
		lb_try_interval 50ms
	}
}
