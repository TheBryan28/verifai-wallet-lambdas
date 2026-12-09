# Evaluación del análisis (configuraciones × repeticiones)

`run_eval.py` mide la detección de cláusulas abusivas, la calidad de las citas, la variabilidad y el coste. Compara cuatro cosas:
- con RAG y sin RAG;
- distintos modelos (Bedrock o Vertex AI);
- un umbral de pertinencia frente a otro;
- varias ejecuciones del mismo contrato.

## Cómo funciona

1. **Pasada por la API**, una por contrato, igual que en la app: sesión → análisis → subida → `COMPLETED`.
   - Deja las cláusulas seudonimizadas en `processed/{id}/text.json`.
   - Su informe se guarda como la configuración `app`, que es la que esté desplegada.
2. **Invocación directa de `analyze`** para cada configuración y repetición, con el campo `overrides` del evento.
   - `analysis_id` toma la forma `{id}-{config}-r{n}`.
   - El informe va a `reports/{id}-{config}-r{n}/report.json`.
   - Step Functions nunca envía `overrides`, así que la app no se ve afectada.
3. **Métricas** contra las etiquetas y **limpieza**: `DELETE /analyses/{id}` y borrado de los informes de evaluación. Con `--keep`, no se borra nada.

`processed/` se borra a 1 día por la regla de ciclo de vida, así que las invocaciones deben hacerse en la misma ejecución que la pasada por la API. El script ya lo hace así.

## Requisitos

- Credenciales de la cuenta del proyecto (la de `eu-south-2`) con permiso para:
  - `lambda:InvokeFunction` sobre `analyze`;
  - `s3:GetObject` y `s3:DeleteObject` sobre `verifai-auditoria/reports/*`.
- Las variables `VERIFAI_API_URL` y `VERIFAI_APP_KEY`.
- `boto3` en el Python que se use.
- Para las configuraciones con Vertex AI, `analyze` debe tener configurado `VERTEX_PROJECT` y `GCP_WIF_CONFIG`. Consulta `AUDIT_PIPELINE.md`.
- Cuota: cada contrato consume **1 análisis** del límite diario (pasada por la API). Las invocaciones directas no consumen cuota, pero sí tokens del modelo.

## Ejecución

```bash
export VERIFAI_API_URL=https://<api-id>.execute-api.eu-south-2.amazonaws.com
export VERIFAI_APP_KEY=<clave de la app>
py -I tests/eval/run_eval.py --reps 3
```

Matriz por defecto, con 3 repeticiones cada configuración:

| Config | Recuperación | Proveedor | Modelo |
|---|---|---|---|
| `hybrid-claude` | hybrid | bedrock | `eu.anthropic.claude-sonnet-4-6` |
| `none-claude` | none | bedrock | `eu.anthropic.claude-sonnet-4-6` |
| `hybrid-gemini` | hybrid | vertex | `google/gemini-3.8-flash` |
| `none-gemini` | none | vertex | `google/gemini-3.8-flash` |

Otras matrices:

```bash
# Ablación de la recuperación con un solo modelo
py -I tests/eval/run_eval.py \
  --config hybrid=hybrid,bedrock,eu.anthropic.claude-sonnet-4-6 \
  --config vector=vector,bedrock,eu.anthropic.claude-sonnet-4-6 \
  --config lexical=lexical,bedrock,eu.anthropic.claude-sonnet-4-6 \
  --config none=none,bedrock,eu.anthropic.claude-sonnet-4-6

# Calibrar el umbral de pertinencia: todas las citas pasan por la cita textual y el juez
py -I tests/eval/run_eval.py --config hybrid-claude=hybrid,bedrock,eu.anthropic.claude-sonnet-4-6 --min-cosine 1.01

# Recalcular las métricas sin AWS, con informes ya descargados
py -I tests/eval/run_eval.py --from-reports tests/eval/results/<fecha>/reports
```

`--parallel` (2 por defecto) limita las invocaciones simultáneas para no saturar la cuota del modelo.

## Contratos y etiquetas

Cada contrato es un `contracts/<nombre>.labels.json`:

```json
{
  "pdf": "<nombre>.pdf",
  "country": "CO",
  "clauses": {
    "SEGUNDA": {"label": "abusive", "basis": "Ley 820 de 2003 art. 6 ..."},
    "#1": {"label": "lawful", "basis": "Preámbulo"}
  }
}
```

- La clave es el **inicio del encabezado** de la cláusula, sin distinguir tildes ni mayúsculas. Si varias claves coinciden, gana la más larga: «DÉCIMA TERCERA» antes que «DÉCIMA». También puede ser `#<clause_index>`.
- `label`:
  - `abusive`: la herramienta debería avisar.
  - `lawful`: no debería avisar.
  - Otro valor, o una cláusula sin etiqueta, queda fuera de las métricas.
- El contrato de prueba (`contrato-arrendamiento-prueba`) usa el PDF de `tests/fixtures`. **Sus etiquetas son una propuesta** (`"status": "draft"`): revísalas antes de usar los resultados en la memoria.
- Para los 3 contratos de los casos reales, añade sus PDF y sus `.labels.json` en `contracts/`.

## Salidas (`results/<fecha UTC>/`)

| Archivo | Contenido |
|---|---|
| `runs.csv` | Una fila por contrato × configuración × repetición: P/R/F1 con «alto» y con «alto+medio», niveles de riesgo, citas, pertinencia, tokens y tiempo |
| `clauses.csv` | Una fila por cláusula y ejecución, con el riesgo predicho y la etiqueta, para el análisis de errores |
| `summary.csv` / `summary.md` | Media ± desviación típica por configuración, proporción de cláusulas con el mismo nivel en todas las repeticiones y kappa de Fleiss |
| `reports/` | Todos los `report.json`: `<contrato>__<config>__r<n>.json` |

**Métricas:**
- **P/R/F1 (high):** un aviso cuenta si la cláusula sale con riesgo `high`. **(high+medium):** también cuenta `medium`.
- **Mismo riesgo en todas las repeticiones:** proporción de cláusulas que reciben el mismo nivel en las N ejecuciones de un contrato.
- **Kappa de Fleiss:** acuerdo entre repeticiones sobre los 4 niveles, corregido por el azar. 1 indica acuerdo total.
- **Tasa de artículo inexistente (sin RAG):** citas a una norma que está en el corpus, pero a un artículo que el corpus no tiene, sobre todas las citas que se pueden comprobar. Las citas a normas fuera del corpus se cuentan aparte (`not_in_corpus`) y no se pueden juzgar.
- **Citas descartadas:** las que la comprobación de pertinencia retira, ya sea porque la cita textual no está en la fuente o porque el juez la marcó `not_pertinent`.

## Prueba sin AWS

```bash
py -I -X utf8 tests/eval/metrics_test.py
```
