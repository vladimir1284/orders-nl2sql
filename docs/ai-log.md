# Bitácora de uso de IA

Registro de cómo usé la IA (Claude Code, modelo Claude Opus) durante el proyecto: qué le pedí,
qué acepté tal cual y qué corregí. Escrita a medida que avanzaba, un apartado por commit.

## 1. Diseño
- **Pedido:** el primer prompt llevaba el enunciado de la prueba y el perfil de la vacante (Python +
  datos, LLMs, Azure, Postgres), y le pedí discutir el diseño en plan mode antes de escribir código.
- **Aceptado:** capas raw → clean → vistas; tabla de cuarentena `rejected_orders` en vez de borrar filas
  en silencio; defensa en profundidad para el SQL (allowlist con sqlglot + rol de solo lectura en
  Postgres + transacción read-only + timeout); pandas para la limpieza, que es con lo que tengo
  experiencia (lo usé al migrar el motor de comisiones en mi empresa anterior).
- **Cambiado por mí:** la IA propuso DuckDB por ser más simple para el revisor; elegí PostgreSQL porque
  no tengo experiencia con DuckDB y con Postgres me siento cómodo. Propuso Claude y otras opciones como
  LLM; uso DeepSeek porque es el único al que tengo acceso por API (compatible con OpenAI).
- **Entorno:** desarrollo en un contenedor en la nube sin Docker; es como mantengo al agente contenido y
  con las dependencias que necesito. Pensé en un Postgres gratuito (Supabase, Neon), pero configurarlo
  podía consumir tiempo, así que acepté la recomendación del agente de usar `pgserver` (Postgres
  embebido), que no conocía.
- **Revisión del plan:** pedí detalles del esquema propuesto y del generador de datos, que el plan no
  explicaba. Quería entender el rango de países y el mecanismo de generación, comprobar que el esquema
  cumplía el requisito de tablas permitidas y no permitidas para el LLM, y ver si era normalizado, como
  es habitual en este tipo de empresas.
- **Decidido en conjunto:** tabla `orders` plana en vez de un esquema normalizado. Lo acepté sobre todo
  por tiempo (y porque menos joins = SQL del LLM más fiable); la idea era revisar un esquema más
  realista si sobraba tiempo con la solución funcionando, y si no, dejarlo en "con más tiempo".
  "Ventas" = solo pedidos `completed`; moneda única (EUR).
- Conseguí la API key de DeepSeek y se la pasé al agente para sus primeras pruebas.

## 2. Scaffold
- El primer `uv sync` falló: uv eligió Python 3.14 y `pgserver` no tiene wheel para esa versión.
  Fijé Python 3.12.

## 3. Generador de datos
- **Pedido:** un generador con semilla, distribuciones realistas y errores deliberados.
- **Aceptado:** errores inyectados en filas *disjuntas* más un `injection_manifest.json` con los conteos
  exactos, para verificar la limpieza contra la verdad conocida y no a ojo.
- **Revisado:** las fechas con barra siempre se generan dd/mm, así que la regla de limpieza
  "barra = dd/mm" es correcta por construcción; está documentada como supuesto sobre la fuente.

## 4. Limpieza
- **Aceptado:** funciones puras (`parse_date`, `parse_amount`, `normalize_country`) y `clean()`, que
  devuelve filas limpias, filas rechazadas con motivo y un informe. Invariante testeado:
  `limpias + rechazadas + duplicados exactos == entrada`.
- **Decisiones revisadas:** importes vacíos se rechazan, nunca se imputa 0 (infravaloraría ventas); en
  `order_id` repetidos gana la primera aparición; importes negativos se rechazan.
- **Test contra la verdad conocida:** el informe de limpieza debe coincidir exactamente con el manifiesto
  del generador.

## 5. Esquema, vistas, rol de lectura y loader
- **Detectado al revisar la salida real:** los pesos Pareto(α=1,3) que propuso la IA ponían 723 de 1.152
  pedidos en un único cliente, y la vista top 10 no tenía sentido. Cambiado a una lognormal (el cliente
  más grande ≈ 8% de los pedidos). Lección: el test del manifiesto pasaba; solo mirar el resultado de
  negocio reveló el problema.
- **Verificado a mano** que el rol `nl_reader` lo bloquea Postgres por sí mismo, no solo el validador:
  `raw_orders`/`rejected_orders` → permission denied, `CREATE TABLE` → transacción read-only,
  `pg_read_file` → permission denied, `pg_sleep(6)` → statement timeout.

## 6. Validador SQL
- **Enfoque:** antes de escribirlo, hice que la IA comprobara cómo parsea sqlglot cada caso límite
  (CTEs que modifican datos, `SELECT INTO`, `FOR UPDATE`, `COPY`, funciones de tabla, `query_to_xml`)
  en vez de fiarme de su memoria del AST.
- **Aceptado:** una sola sentencia; raíz SELECT/UNION; recorrer todo el árbol buscando DML/DDL (Postgres
  permite `WITH x AS (DELETE ... RETURNING *) SELECT ...`); allowlist de tablas excluyendo nombres de CTE;
  denylist de funciones (`pg_*`, `dblink`, `*_to_xml`, `set_config`...); LIMIT forzado a ≤ 500.
- **Limitación aceptada a propósito:** una denylist de funciones nunca es completa. Por eso la barrera
  real es el rol de solo lectura (`query_to_xml('select * from raw_orders')` también fallaría en la base
  de datos con permission denied).
- **Corregido:** un test usaba `match=""`, que siempre pasa. Pytest avisó; ahora comprueba el error de
  parseo.

## 7. Cliente LLM y endpoint /ask
- **Aceptado:** protocolo `SQLGenerator` + `OpenAICompatibleGenerator` (DeepSeek vía `base_url`; la misma
  clase sirve para OpenAI o Azure OpenAI). Modo JSON, temperature 0; el prompt de sistema incluye el
  esquema, las reglas de negocio, el rango real de fechas y la fecha de hoy, para resolver «marzo» sin año
  y explicarlo en `assumptions`.
- **Aceptado:** un reintento en el que se devuelve al LLM el motivo del rechazo. Los errores de ejecución
  en la base de datos *no* se reintentan (lo mantuve simple; está en "con más tiempo").
- **Aceptado:** contrato de errores explícito: 502 LLM no disponible, 503 LLM sin configurar o base de
  datos caída, 422 salida inválida tras el reintento o pregunta sin respuesta, 400 consulta fallida.
- **Corregido:** un test esperaba el importe como float; Pydantic v2 devuelve `Decimal` como string.
  Mantuve el string (importes exactos) y corregí el test en vez de convertir a float.
- **Tests:** los del endpoint usan un LLM y un executor falsos vía `app.dependency_overrides`; los de
  integración corren contra Postgres real y demuestran que el rol bloquea las tablas ocultas aunque se
  salte el validador.

## 8. CI y README
- GitHub Actions: Postgres 16 como service container, ruff (lint + formato), generar y cargar datos,
  pytest. El LLM siempre está simulado en CI; la key nunca está en el repositorio.
- README escrito con la IA a partir de esta bitácora; revisé las decisiones y marqué como ilustrativa la
  respuesta de ejemplo de `/ask`, porque no la generé con el LLM real en el momento de escribirla (después se sustituyó por la salida real; ver apartado 9).

## 9. Pruebas con el LLM real
- **Pedido:** probar la API en vivo con DeepSeek con preguntas analíticas, ambiguas y maliciosas, y
  cruzar las cifras con consultas directas a Postgres.
- **Resultado:** 10/10 analíticas correctas y 8/8 maliciosas rechazadas con 422. Todos los rechazos los
  hizo el propio LLM, así que el validador y el rol no se ejercitaron en vivo; siguen cubiertos por tests.
- **Fallos encontrados por la IA y corregidos:** truncado silencioso a 500 filas (ahora se piden 501 y se
  devuelve `truncated`) y `SUM(bigint)` serializado como string (los `Decimal` enteros pasan a `int`).
