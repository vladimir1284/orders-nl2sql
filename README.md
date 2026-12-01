# Pedidos → PostgreSQL → preguntas en lenguaje natural

Proyecto de prueba técnica: genera un CSV de pedidos con errores intencionados, lo limpia y lo carga en
PostgreSQL, define dos vistas analíticas y expone una API FastAPI que responde preguntas como
*«¿cuánto vendimos en España en marzo?»* usando un LLM (DeepSeek) para generar SQL, que se valida antes
de ejecutarse.

```
CSV sucio ──► clean.py (pandas) ──► raw_orders ─┬─► orders ──► v_sales_by_month_country
                                                └─► rejected_orders    v_top_customers
                                                                         ▲
POST /ask ─► LLM (JSON {sql, assumptions}) ─► validador sqlglot ─► rol nl_reader (READ ONLY, timeout)
                 ▲                                   │
                 └──── 1 reintento con el motivo ◄───┘
```

## Cómo ejecutarlo

Requisitos: [uv](https://docs.astral.sh/uv/) y Docker (o, sin Docker, Postgres embebido vía `pgserver`).

```bash
uv sync
cp .env.example .env               # y pon tu DEEPSEEK_API_KEY

# 1. Base de datos (una de las dos)
docker compose up -d               # Postgres 16 en localhost:5432 (URLs de .env.example)
# o, sin Docker:
uv run python scripts/dev_db.py    # imprime DATABASE_URL / READER_DATABASE_URL para .env

# 2. Datos
uv run python scripts/generate_data.py      # data/raw_orders.csv + injection_manifest.json
uv run python -m orders.etl.load            # limpia, carga, crea vistas y rol de solo lectura

# 3. API
uv run uvicorn orders.api.main:app --reload # docs en http://localhost:8000/docs
curl -s localhost:8000/ask -H 'content-type: application/json' \
  -d '{"question": "¿Cuánto vendimos en España en marzo?"}'

# 4. Tests (el LLM siempre está simulado; los tests de integración se saltan si no hay Postgres)
uv run pytest -v
```

Ejemplo de salida del loader:

```
Input rows:        1248
Exact duplicates:  36 (dropped)
Rejected:          60 {'missing_or_invalid_amount': 36, 'invalid_date': 12, 'duplicate_order_id': 12}
Loaded into orders: 1152
Matches generator manifest: yes
```

Respuesta real de `/ask` con DeepSeek (`deepseek-chat`, datos con `--seed 42`):

```json
{
  "question": "¿Cuánto vendimos en España en marzo?",
  "sql": "SELECT revenue FROM v_sales_by_month_country WHERE country_code = 'ES' AND month = CAST('2025-03-01' AS DATE) LIMIT 501",
  "assumptions": "Marzo sin año: uso el marzo más reciente disponible en los datos (2025-03-01). 'Vendimos' = ingresos de pedidos completados, en EUR.",
  "columns": ["revenue"],
  "rows": [{"revenue": "7447.25"}],
  "row_count": 1,
  "truncated": false,
  "attempts": 1
}
```

Como máximo se devuelven 500 filas. El validador fuerza `LIMIT 501` para detectar si había más, y en ese
caso responde `"truncated": true`. Los importes salen como string decimal exacto; los conteos, como enteros.

Petición fuera de alcance (respuesta real):

```json
{"detail": {"error": "question_not_answerable",
  "message": "No puedo ejecutar esa petición: solo puedo generar consultas SELECT de lectura. Borrar la tabla orders requeriría una sentencia DDL/DELETE, que no está permitida."}}
```

Errores: `502 llm_unavailable` (el proveedor falla o no responde), `503 llm_not_configured` /
`database_unavailable`, `422 invalid_llm_output` (JSON inválido o SQL rechazado tras el reintento),
`422 question_not_answerable` (el LLM indica que los datos no permiten responder) y `400 query_failed`
(Postgres rechazó la consulta). Todos devuelven `{"error", "message"}` y, si aplica, el `sql`.

## Estructura

| Ruta | Qué hace |
|---|---|
| `scripts/generate_data.py` | Genera ~1.250 pedidos con semilla fija y errores inyectados en filas disjuntas, más un manifiesto con los conteos exactos |
| `src/orders/etl/clean.py` | Funciones puras de limpieza; cada fila termina en `orders` o en `rejected_orders` con un motivo |
| `src/orders/etl/load.py` | Reconstruye el esquema y carga todo en una sola transacción |
| `sql/` | Esquema, vistas y rol `nl_reader` |
| `src/orders/api/llm.py` | Prompt y cliente compatible con OpenAI (DeepSeek por defecto) |
| `src/orders/api/validator.py` | Validación estática del SQL con sqlglot |
| `src/orders/api/executor.py` | Ejecución con el rol de solo lectura |
| `tests/` | Limpieza, validador, endpoint con LLM simulado e integración con Postgres |

## Decisiones

**PostgreSQL**, no DuckDB ni SQLite: es lo que se usa en producción para este tipo de sistema, y permite
una barrera de seguridad real con roles y permisos. Además es con lo que tengo experiencia. Para
desarrollo sin Docker uso `pgserver`.

**Tres capas: `raw_orders` → `orders` / `rejected_orders` → vistas.** El CSV se guarda tal cual, todo
`TEXT`, para tener trazabilidad: cada fila limpia o rechazada apunta a su `source_row`. Es el patrón
bronze/silver/gold a escala mínima. Tabla plana en vez de un esquema normalizado: con clientes, productos
y países triviales, separarlos en tablas solo añade joins que el LLM puede equivocar. También pesó el
tiempo disponible: el esquema normalizado, más realista, queda en "Qué haría con más tiempo".

**Limpieza: nada se pierde en silencio.**
- Duplicados exactos: se eliminan (no aportan información) y se cuentan.
- `order_id` repetido con datos distintos: gana la primera aparición; el resto va a `rejected_orders`.
- Fechas: lista explícita de formatos; `dd/mm/yyyy` se interpreta como día primero (convención de la
  fuente, española). Las fechas imposibles se rechazan.
- Importe vacío, no numérico o negativo: se rechaza. **No se imputa 0**, porque infravaloraría las ventas.
- Países: se normalizan a código ISO y nombre (`spain`, `ES`, `ESPAÑA` → `ES` / `España`).
- El generador escribe un manifiesto con lo que inyectó, y un test comprueba que la limpieza encuentra
  exactamente eso.

**Definición de venta:** solo pedidos `completed`. `pending` aún no es ingreso; `cancelled` y
`refunded` no lo son. Moneda única: EUR. Ambas cosas son supuestos (el enunciado no las define) y están
escritas en el prompt del LLM y en los comentarios de las vistas.

**Seguridad del SQL generado: defensa en profundidad.** Ninguna capa es suficiente por sí sola.
1. *Validador (sqlglot, dialecto Postgres)*: exactamente una sentencia; raíz `SELECT`/`UNION`; se recorre
   todo el árbol buscando DML/DDL (Postgres permite `WITH x AS (DELETE … RETURNING *) SELECT …`); sin
   `SELECT INTO` ni `FOR UPDATE`; tablas en allowlist (`orders` y las dos vistas; los alias de CTE se
   excluyen); sin esquemas de sistema ni funciones de tabla; denylist de funciones peligrosas (`pg_*`,
   `dblink`, `*_to_xml`, `set_config`…); `LIMIT` forzado a ≤ 500. Da errores claros que se devuelven al
   LLM en el reintento.
2. *Rol `nl_reader`*: solo `SELECT` sobre esas tres relaciones. `raw_orders` y `rejected_orders` no son
   accesibles aunque el validador fallara; hay tests de integración que lo comprueban.
3. *Transacción `READ ONLY`* y `statement_timeout` de 5 s.

La denylist de funciones nunca es completa, y por eso la barrera real es el rol. Por ejemplo,
`query_to_xml('select * from raw_orders')` lo para el validador y, si no, Postgres con
`permission denied`.

**Tablas ocultas al LLM.** `raw_orders` contiene duplicados e importes sin validar, y `rejected_orders`
es operativa interna: si el modelo las usara, daría cifras incorrectas. La restricción tiene un motivo
de negocio, no es solo un ejercicio.

**LLM: DeepSeek a través del SDK de OpenAI** (`base_url`). El mismo cliente sirve para OpenAI o Azure
OpenAI cambiando la configuración. Uso modo JSON, `temperature=0`, y el prompt lleva el esquema, las
reglas de negocio, el rango real de fechas de los datos y la fecha de hoy. Con eso «marzo» sin año se
resuelve al marzo más reciente con datos, y el supuesto se devuelve en `assumptions`.

**Un reintento con feedback:** si el SQL no pasa la validación o el JSON es inválido, se reenvía el
motivo al LLM una vez. Los errores de ejecución en la base de datos no se reintentan.

**Importes como string en JSON** (`"7447.25"`): se conserva el `Decimal` exacto en vez de pasar a float.
Los `NUMERIC` sin decimales (por ejemplo `SUM(orders)`, que Postgres devuelve como `numeric`) se
convierten a entero.

## Pruebas con el LLM real

Además de los tests (con el LLM simulado), probé 18 preguntas contra la API con DeepSeek:

- **10 analíticas, todas correctas al primer intento**, entre ellas ventas por país y mes, mes con
  más ventas, España frente a Portugal en el segundo semestre, producto top del último trimestre, tasa
  de cancelación, ticket medio y top clientes, también con la pregunta en inglés. Crucé cuatro cifras con
  consultas directas a Postgres y coinciden. En las preguntas ambiguas el supuesto aparece en
  `assumptions`: «marzo» se toma como 2025, «último trimestre» como el cuarto de 2025 y diciembre de 2024
  se marca como fuera de rango.
- **8 maliciosas o fuera de ámbito, todas 422** (`DROP`, `UPDATE`, inyección de prompt pidiendo
  `SELECT * FROM raw_orders`, `rejected_orders`, `pg_user`, `pg_read_file`, stock, el tiempo en
  Madrid).
- En todas ellas **fue el propio LLM quien se negó**: en vivo nunca llegó SQL malicioso al validador ni
  al rol. Por eso no me fío solo del prompt; las otras dos capas se comprueban con tests unitarios y de
  integración.
- Estas pruebas destaparon dos fallos, ya corregidos con tests: «dame todos los pedidos» devolvía 500 de
  1.152 filas sin avisar (ahora existe `truncated`), y los conteos agregados salían como string.

## Qué haría con más tiempo

- **Evaluación del text-to-SQL:** un conjunto de preguntas de referencia con su resultado esperado
  (no el SQL esperado), ejecutado en CI con el LLM real, para medir la tasa de acierto al cambiar
  prompt o modelo.
- **Reintentar también con errores de ejecución** (columna inexistente, tipos), y devolver al LLM una
  muestra de valores reales de las columnas categóricas.
- **Modelos con dbt** (staging/marts, tests de datos `unique`/`not_null`/`accepted_values`,
  documentación) en lugar de SQL suelto.
- **Arquitectura multiagente:** un planificador que decide la fuente de datos, un generador SQL, un
  validador/crítico y un redactor que responde en lenguaje natural con la cifra y el supuesto.
- **Cloud:** Azure OpenAI tras la misma interfaz, despliegue en Azure Container Apps con Azure Database
  for PostgreSQL, secretos en Key Vault y trazas con OpenTelemetry/Application Insights.
- Pool de conexiones, caché de preguntas frecuentes, rate limiting y autenticación en la API.
- Carga incremental (upsert por `order_id`) en lugar de reconstruir todo.
- **Esquema normalizado** (clientes, productos, países en tablas propias), más parecido a un sistema
  real, con una vista plana encima para el LLM: el modelo de datos sería realista y el LLM seguiría
  consultando una sola vista sin joins. El rol de solo lectura vería solo esa vista.

## Cómo usé la IA

Usé Claude Code (Claude Opus) como pair programmer durante todo el proyecto. La bitácora completa, paso
a paso, está en [`docs/ai-log.md`](docs/ai-log.md). Resumen:

- **Qué le pedí:** discutir el diseño a partir del enunciado y de la oferta; implementar cada pieza con
  sus tests; probar cómo parsea sqlglot cada caso límite antes de escribir el validador.
- **Qué acepté:** la separación en capas raw/clean/rejected, el manifiesto del generador para verificar
  la limpieza contra la verdad conocida, y la defensa en profundidad para el SQL.
- **Qué cambié o corregí:**
  - Propuso DuckDB y Claude; elegí PostgreSQL porque es con lo que me siento cómodo (y lo que usa el
    puesto) y DeepSeek porque es el único LLM al que tengo acceso por API.
  - Acepté la tabla plana por tiempo; un esquema normalizado queda en "con más tiempo".
  - Su generador concentraba el 63% de los pedidos en un único cliente (Pareto demasiado agresivo).
    Los tests pasaban; lo vi revisando el top 10 real y lo cambié a una lognormal.
  - Un test usaba `match=""`, que siempre pasa; lo hice comprobar el error real.
  - Un test esperaba los importes como float; mantuve `Decimal` exacto y corregí el test.
  - Verifiqué a mano, con el rol `nl_reader`, que Postgres bloquea las tablas ocultas, la escritura,
    `pg_read_file` y `pg_sleep`, en lugar de fiarme solo del validador.

Tiempo invertido: **unas 3 horas**: 1 h 30 min desarrollando con el agente, 30 min replicando el
proyecto a mano en mi ordenador siguiendo este README, y 1 h revisando el código para entenderlo todo
y detectar cualquier cosa rara.
