# Prototipo – Tarea 4 (Grupo 8)

Estimación de la latencia p95 de cada réplica en la ventana (t, t+3 s].

## Instalación

```bash
pip install -r requirements.txt
```

## Ejecución (en orden)

```bash
# 1. Conjuntos de entrenamiento y evaluación desde los datos crudos (sin filtrar por solicitudes)
python3 construir_datasets.py --datos datos_stack --salida dataset_stack --min-solicitudes 0

# 2. Comparación de los 5 modelos + método ingenuo, selección y evaluación final (~10-20 min)
python3 entrenar_comparar.py --datos dataset_stack --salida resultados_t4

# 3. Demo del componente inteligente sobre una corrida no vista
python3 demo_predictor.py --modelo resultados_t4 --datos dataset_stack/evaluacion.csv --puerto 9100
#    en otra terminal: curl http://localhost:9100/predicciones
```

`--rapido` en el paso 2 usa grillas mínimas para probar el flujo en ~3 min.

## Salidas de `resultados_t4/`

| Archivo | Contenido |
|---|---|
| `salida.txt` | Todo lo impreso en consola (la ejecución reproducible) |
| `resultados.json` | Métricas, hiperparámetros, tiempos, entorno |
| `validacion.csv` | MAE fuera de pliegue de cada familia (selección) |
| `evaluacion_final.csv` | Métricas en configuraciones y corridas no vistas |
| `por_corrida.csv`, `por_config.csv`, `por_escenario.csv` | Resultados desagregados |
| `error_por_tramo.csv`, `casos_error.csv` | Análisis de errores |
| `cobertura_filtro.csv` | Qué excluye la regla n_futura >= 20 |
| `fig_*.png` | Figuras del reporte |
| `modelo_seleccionado.joblib`, `meta_modelo.json` | Modelo para el predictor |
