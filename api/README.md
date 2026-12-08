# api — Lambda `verifai-api`

Punto de entrada de la app VerifAI Wallet al subsistema de auditoría. Se expone con **API Gateway HTTP API**, que valida el JWT de la sesión antes de ejecutar la Lambda.

Responsabilidades:
- Crear sesiones de 1 día y firmar su JWT (RS256) con KMS. Publicar la clave pública (JWKS).
- Validar la petición y descontar la **cuota diaria global** y la **cuota de la sesión**.
- Crear el análisis en estado `PENDING` (misma transacción que las dos cuotas).
- Firmar la URL de subida a S3 (5 min, ligada al SHA-256 y al Content-Type declarados).
- Consultar y borrar análisis (borrado del documento, el texto extraído y el informe: derecho de supresión).
- Limitar las sesiones por cliente (IP seudonimizada con HMAC) y añadir cabeceras de seguridad a todas las respuestas.

Los cambios de estado (`PROCESSING`, `COMPLETED`, `FAILED`) **no** son de esta Lambda: los hace Step Functions.

### Qué protege cada capa

| Capa | Qué hace | Qué no hace |
|---|---|---|
| Header `x-verifai-app-key` | Filtra llamadas casuales a `POST /sessions` | **No autentica.** El valor se puede extraer del APK, así que no demuestra que la petición venga de la app |
| JWT | Exige una sesión emitida por el servidor; lo valida API Gateway | No identifica a una persona |
| `max_per_session` | Limita los análisis de una sesión | No limita a un usuario: una sesión nueva tiene una cuota nueva |
| `max_daily` | Tope global que no depende del cliente | Alguien podría agotarlo y dejar sin servicio al resto |
| Throttling de la ruta `POST /sessions` (API Gateway) | Cubo compartido: 1 petición/s, ráfaga de 5 | Es común a todos los clientes: no impide que uno solo se quede con todas las sesiones |
| Límite por IP (`SESSIONS_PER_IP_PER_MINUTE`, `SESSIONS_PER_IP_PER_DAY`) | Frena a un cliente que pide sesiones en bucle para saltarse `max_per_session` | Varias personas pueden compartir IP (CGNAT de los operadores móviles), por eso los límites son holgados |

Play Integrity o Android Key Attestation quedan para una fase posterior.

## Configuración en AWS

| Campo | Valor |
|---|---|
| Nombre | `verifai-api` |
| Región | `eu-south-2` |
| Runtime / arquitectura | Python 3.13 / arm64 |
| Handler | `lambda_function.lambda_handler` |
| Memoria / timeout | 256 MB / 10 s |
| Rol | `verifai-api-role` = `AWSLambdaBasicExecutionRole` + política inline `verifai-api-data` ([iam-policy.json](iam-policy.json)) |
| Entrada | API Gateway HTTP API `verifai-http-api` (payload 2.0) |

Variables de entorno:

| Key | Value |
|---|---|
| `CONFIG_TABLE` | `verifai-config` |
| `ANALYSES_TABLE` | `verifai-analyses` |
| `SESSION_QUOTAS_TABLE` | `verifai-session-quotas` |
| `BUCKET` | `verifai-auditoria` |
| `SIGNING_KEY_ID` | Id de la clave KMS (no el alias): también se publica como `kid` |
| `TOKEN_ISSUER` | `https://<api-id>.execute-api.eu-south-2.amazonaws.com` (sin `/` final) |
| `TOKEN_AUDIENCE` | `verifai-audit` |
| `APP_PUBLIC_KEY` | Valor que debe enviar la app en `x-verifai-app-key` |
| `IP_HASH_SECRET` | Secreto aleatorio para el HMAC de la IP (`openssl rand -base64 32`). Sin él, el límite por IP está desactivado |
| `SESSIONS_PER_IP_PER_MINUTE` | `5` (opcional) |
| `SESSIONS_PER_IP_PER_DAY` | `30` (opcional) |

Sin dependencias externas: `boto3` viene incluido en el runtime de Lambda.

## API

| Método | Ruta | Autorización | Cuerpo | Respuesta | Gasta cuota |
|---|---|---|---|---|---|
| POST | `/sessions` | Header `x-verifai-app-key` | — | `201 {token, token_type, expires_at}` · `403` · `429 SESSION_RATE_LIMITED` | No |
| GET | `/.well-known/openid-configuration` | Ninguna | — | `200 {issuer, jwks_uri}` | No |
| GET | `/.well-known/jwks.json` | Ninguna | — | `200 {keys}` | No |
| POST | `/analyses` | JWT | `country`, `sha256` (base64), `size_bytes`, `content_type` | `201 {id, status, upload}` · `429 {code, error}` | Sí |
| POST | `/analyses/{id}/upload-url` | JWT | — | `200 {id, status, upload}` · `409` si no está en `PENDING` | No |
| GET | `/analyses/{id}` | JWT | — | `200 {id, status, country, created_at, from_cache, error_message?, report_url?}` | No |
| DELETE | `/analyses/{id}` | JWT | — | `204` · `404` · `409 ANALYSIS_IN_PROGRESS` · `500 DELETE_FAILED` | No |

- `upload` = `{method, url, headers: {Content-Type, x-amz-checksum-sha256}, expires_in_seconds}`. El cliente debe enviar **las dos cabeceras** en el `PUT`, y no debe enviar `Authorization`. S3 rechaza con `400 BadDigest` cualquier archivo con otro hash.
- `code` en el `429` es `DAILY_LIMIT_REACHED` o `SESSION_LIMIT_REACHED`.
- `expires_at` va en UTC: `2026-11-05T10:30:00Z`.
- **Borrado:** elimina `uploads/{id}/document`, `processed/{id}/text.json` y `reports/{id}/report.json` con claves fijas, sin listar el bucket (la versión anterior listaba `reports/` sin permiso `s3:ListBucket` y respondía `500`, hallazgo A3). El registro de DynamoDB solo se borra si S3 confirma todo, así que la app puede reintentar; un `404` en un reintento significa que ya se borró. Mientras el análisis está en `PROCESSING` responde `409`, porque el proceso escribiría el informe después del borrado.
- **Cabeceras:** todas las respuestas de la Lambda llevan `Strict-Transport-Security`, `Cache-Control: no-store`, `X-Content-Type-Options: nosniff`, `Content-Security-Policy: default-src 'none'; frame-ancestors 'none'` y `Referrer-Policy: no-referrer`. Las respuestas que genera API Gateway (el `401` del autorizador JWT y el `429` de su throttling) no pasan por la Lambda y una HTTP API no permite añadirles cabeceras.
- Las rutas `/analyses*` devuelven `401` si no reciben los claims del autorizador, por ejemplo si alguien llama por una Function URL.

## Datos que usa

`verifai-config` (partition key `id`):
- `GLOBAL`: `max_daily` (Number), `max_per_session` (Number), `countries` (List de String), `active_corpus` (String).
- `QUOTA#<YYYY-MM-DD>`: `used` (Number), `ttl` (Number, epoch). Lo crea esta Lambda; el día es UTC.

`verifai-session-quotas` (partition key `session_id`):
- `used` (Number), `ttl` (Number, epoch; expiración de la sesión + 1 día). La fila nace con el primer análisis.
- `IP#<hmac>#M#<YYYYMMDDHHMM>` y `IP#<hmac>#D#<YYYYMMDD>`: contadores de sesiones por cliente y minuto o día, con `ttl` de 2 días. `<hmac>` son 32 caracteres de HMAC-SHA256 de la IP con `IP_HASH_SECRET`; la IP no se guarda.

`verifai-analyses` (partition key `id`): `status`, `country`, `document_key`, `sha256`, `content_type`,
`size_bytes`, `created_at`, `day`, `ttl`; y los que escribe el proceso: `report_key`, `from_cache`, `error_message`.

El `session_id` **no** se guarda en `verifai-analyses`: ningún registro vincula una sesión con un contrato, y el análisis sigue accesible después de las 24 h.

## Puesta en marcha en la consola

Sigue este orden; algunos pasos dependen del anterior.

1. **SCP `TFM-Limites`** (cuenta de gestión): comprueba que permita `kms:*` y `apigateway:*`.
2. **KMS → Customer managed keys → Create key:**
   - Tipo **Asymmetric**, uso **Sign and verify**, especificación **RSA_2048**, región `eu-south-2`.
   - Alias `verifai-jwt`, etiqueta `Proyecto=verifai`.
   - Copia el **Key ID**: va en `SIGNING_KEY_ID` y en el ARN de `iam-policy.json`.
3. **DynamoDB → Create table:**
   - Nombre `verifai-session-quotas`, partition key `session_id` (String), **On-demand**, etiqueta `Proyecto=verifai`.
   - Luego **Additional settings → Time to Live → Turn on**, atributo `ttl`.
4. **`verifai-config` → item `GLOBAL`:** añade `max_per_session` (Number) = `5`. Hazlo **antes** de desplegar el código, porque la Lambda lo lee.
5. **API Gateway → Create API → HTTP API:**
   - Nombre `verifai-http-api`, integración Lambda `verifai-api` en `eu-south-2`, versión de payload 2.0.
   - Crea las 7 rutas de la tabla, todas con esa integración y **aún sin autorizador**.
   - Stage `$default` con **Auto-deploy**. Copia la **Invoke URL**.
6. **Genera `APP_PUBLIC_KEY`** una sola vez. No la guardes en Git; el servidor solo compara el valor, así que no hace falta conservar la clave privada:

   ```bash
   openssl genpkey -algorithm ed25519 | openssl pkey -pubout -outform DER | openssl base64 -A
   ```

7. **Lambda `verifai-api`:**
   - Sube `lambdas/dist/api.zip`.
   - Actualiza la política con [iam-policy.json](iam-policy.json). Ya incluye el Key ID de `verifai-jwt` (`9ef33348-...`); si recreas la clave, cámbialo.
   - Define las variables de la tabla anterior. `TOKEN_ISSUER` es la Invoke URL sin `/` final.
8. **Comprueba** que `GET <invoke-url>/.well-known/openid-configuration` y `/.well-known/jwks.json` responden `200`. El autorizador las necesita.
9. **API Gateway → Authorization → Manage authorizers → Create:**
   - Tipo **JWT**, identity source `$request.header.Authorization`.
   - Issuer: igual a `TOKEN_ISSUER`. Audience: `verifai-audit`.
   - Asígnalo a las 4 rutas `/analyses*`. No lo asignes a `/sessions` ni a `/.well-known/...`.
10. **Límite de peticiones** (AWS CLI; cambia `<api-id>`):

    ```bash
    aws apigatewayv2 update-stage --region eu-south-2 --api-id <api-id> --stage-name '$default' --default-route-settings ThrottlingRateLimit=5,ThrottlingBurstLimit=10 --route-settings '{"POST /sessions":{"ThrottlingRateLimit":1,"ThrottlingBurstLimit":5}}'
    ```

    Comprueba que la configuración se aplicó a la ruta (la clave debe ser exactamente `POST /sessions`):

    ```bash
    aws apigatewayv2 get-stage --region eu-south-2 --api-id <api-id> --stage-name '$default' --query '{default:DefaultRouteSettings,routes:RouteSettings}'
    ```

11. **Prueba** con los pasos de abajo y **borra la Function URL**: Lambda → Configuration → Function URL → Delete.
12. **App:** añade a `verifai-android-wallet-ui/local.properties` (no se sube a Git) estas dos líneas, con tus valores, y recompila:

    ```properties
    VERIFAI_AUDIT_API_URL=https://<api-id>.execute-api.eu-south-2.amazonaws.com
    VERIFAI_AUDIT_APP_KEY=<APP_PUBLIC_KEY>
    ```

## Desplegar a mano

Opción 1: pegar `lambda_function.py` en el editor de la consola → **Deploy**.

Opción 2: subir un zip (PowerShell, desde `lambdas/api`):

```powershell
Compress-Archive -Path lambda_function.py -DestinationPath ..\dist\api.zip -Force
```

Consola → **Code → Upload from → .zip file** → `lambdas/dist/api.zip`.

## Eventos de prueba (pestaña Test de la consola)

[events/](events/) contiene eventos con el formato de payload 2.0. Los eventos 01–06 incluyen los claims que añadiría el autorizador.
`01-create-analysis` usa el SHA-256 y el tamaño reales de `contrato-prueba-verifai.pdf`, así que la URL que devuelve sirve para subir ese archivo.

| Evento | Resultado esperado |
|---|---|
| `01-create-analysis` | `201`, descuenta las dos cuotas y crea el análisis `PENDING` |
| `02-create-invalid-country` | `400 Unsupported country: FR` |
| `03-create-invalid-sha256` | `400` |
| `04-get-analysis` | `404` con el id de ejemplo; `200` con un id real |
| `05-renew-upload-url` | `404` con el id de ejemplo; `200` con un id real en `PENDING` |
| `06-delete-analysis` | `404` con el id de ejemplo; `204` con un id real |
| `07-route-not-found` | `404 Route not found` |
| `08-create-session` | `201` tras sustituir `REPLACE_WITH_APP_PUBLIC_KEY` por tu clave; `403` si no |
| `09-create-session-missing-key` | `403` |
| `10-openid-configuration` | `200 {issuer, jwks_uri}` |
| `11-jwks` | `200 {keys}` |
| `12-analysis-without-token` | `401` |

En los eventos 04–06, sustituye `00000000-0000-0000-0000-000000000000` (en `rawPath` y en `requestContext.http.path`) por el `id` que devuelve el 01.

## Prueba local sin AWS

`tests/check_api.py` ejecuta todos los eventos contra el handler con clientes AWS falsos y verifica la firma del JWT con una clave RSA de prueba (necesita `openssl`), las cabeceras de seguridad, el borrado (204, 404, 409 y 500 sin borrar el registro) y el límite de sesiones por IP. Desde la raíz del repositorio, en Git Bash:

```bash
py -I api/tests/check_api.py api api/events
```

## Prueba contra la API desplegada

`tests/live_check.py` comprueba las cabeceras, el borrado de un análisis (`204` y después `404`) y envía 20 peticiones **concurrentes** a `/sessions`, que deben recibir algún `429`. Crea un análisis sin subir documento, así que no llama al modelo, pero consume uno de la cuota diaria.

```bash
VERIFAI_API_URL=https://<api-id>.execute-api.eu-south-2.amazonaws.com VERIFAI_APP_KEY=<clave> py -I api/tests/live_check.py
```

## Probar con curl

```bash
curl -s -X POST "https://YOUR-URL/sessions" -H "x-verifai-app-key: YOUR-APP-KEY"
```

```bash
curl -s -X POST "https://YOUR-URL/analyses" -H "Authorization: Bearer PASTE_TOKEN" -H "Content-Type: application/json" -d "{\"country\":\"ES\",\"sha256\":\"$(openssl dgst -sha256 -binary contract.pdf | base64)\",\"size_bytes\":$(stat -c %s contract.pdf),\"content_type\":\"application/pdf\"}"
```

```bash
curl -s -o /dev/null -w "%{http_code}\n" -X PUT "PASTE_upload.url" -H "Content-Type: application/pdf" -H "x-amz-checksum-sha256: $(openssl dgst -sha256 -binary contract.pdf | base64)" --data-binary @contract.pdf
```

```bash
curl -s "https://YOUR-URL/analyses/PASTE_ID" -H "Authorization: Bearer PASTE_TOKEN"
```

```bash
curl -s -o /dev/null -w "%{http_code}\n" -X DELETE "https://YOUR-URL/analyses/PASTE_ID" -H "Authorization: Bearer PASTE_TOKEN"
```

Para probar los límites:
1. Pon `max_per_session = 2` en `GLOBAL` y espera 1 minuto (caché de config).
2. Lanza tres `POST /analyses` con el mismo token. El tercero devuelve `429 SESSION_LIMIT_REACHED`, sin descontar la cuota global ni crear el análisis.
3. Sin token, la respuesta es `401` y no aparece ninguna invocación en los logs de la Lambda.
