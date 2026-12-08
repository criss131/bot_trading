# Bot de trading cripto con ML

Le dices la moneda y el bot hace lo demás: **se valida, aprende, se evalúa, opera y se reentrena solo**, en la misma cuenta de Binance donde tú sigues operando a mano. Para cada bot eliges el mercado:
- **Spot:** solo compra y luego vende, sin apalancamiento.
- **Futuros perpetuos:** apalancamiento de hasta **3x**, con **largos y cortos**.

Funciona con cualquier exchange que soporte [ccxt](https://docs.ccxt.com).

> ⚠️ Esto no es asesoría financiera. La mayoría de los bots minoristas no le ganan a "comprar y mantener" una vez se pagan comisiones. Úsalo para aprender, y en real solo con dinero que puedas perder.

## Instalación (Windows, una sola vez)

1. Doble clic en **`instalar.bat`**. Hace cuatro cosas:
   - Busca Python 3.10+. Si no lo tienes, ofrece instalarlo con winget.
   - Crea el entorno `.venv` e instala las dependencias.
   - Crea el archivo `.env`.
   - Pone el ícono **"Bot de Trading"** en tu **Escritorio** y en el **menú Inicio**.
2. Listo. Desde ese momento abres todo con el ícono, sin abrir el código.

Al abrir el ícono, el panel aparece en su propia ventana, como una app (usa Edge o Chrome en modo aplicación, sin barra de navegador ni consola). Al cerrar esa ventana se apaga el panel, **pero los bots que iniciaste siguen corriendo** en sus ventanas. Para verlos o detenerlos, vuelve a abrir el ícono.

Si mueves la carpeta `C:\Trading` a otro lugar, ejecuta `instalar.bat` otra vez para actualizar el ícono.

También puedes usar la línea de comandos:

```powershell
cd C:\Trading
.venv\Scripts\activate
python main.py auto --symbol SOL/USDT          # dry-run: precios reales, órdenes simuladas
```

o `iniciar_bot.bat SOL/USDT` para lanzar un bot sin el panel.

## Panel de control (sin tocar código)

Ábrelo con el ícono **Bot de Trading** del escritorio (o con `iniciar_panel.bat`). Funciona solo en tu PC (`http://localhost:8501`).

| Pestaña | Qué puedes hacer |
|---|---|
| ⚙️ **Parámetros** | Ajustar estrategia, riesgo, capital, costos, modelo y filtro de calidad. Cada campo explica qué hace (icono ?). Valida antes de guardar, avisa si un valor es riesgoso y guarda una copia del config anterior en `backups\`. Incluye "Restaurar valores por defecto". |
| 🤖 **Bots** | Iniciar un bot eligiendo moneda, modo y capital. Ver en una tabla qué bots corren, su capital, posición, PnL y si pasaron el filtro. Botones **Detener**, **Vender y detener**, **Forzar cierre** y **Reiniciar estado**, más sus operaciones y su log. |
| 🧪 **Backtest** | Probar cualquier moneda con los parámetros guardados y ver su curva de capital contra buy & hold, sin afectar a los bots. |

Notas:
- Los cambios de parámetros se aplican **al reiniciar** cada bot.
- Si cambias la etiqueta, el modelo o la temporalidad, los modelos viejos se apartan (`.joblib.old`) y cada bot se reentrena al iniciar.
- Las API keys se ponen solo en `.env`: el panel indica si están configuradas, pero nunca muestra su valor.
- Para modo live, el panel exige las claves, la frase en `.env` **y** marcar la casilla de confirmación.

## Resultados con datos reales (diciembre 2026)

Se evaluaron BTC, ETH, SOL, BNB y XRP en spot, y ETH, SOL, XRP, BNB y HYPE en futuros, con 3 años de datos de Binance:
- **Velas de 1h:** la estrategia pierde en todas las monedas (−20% a −75%). Una operación de ida y vuelta cuesta ~0.3% entre comisión y slippage; para cubrirlo, el bot necesitaría acertar ~47% de las veces, y sus mejores señales aciertan 35-40%.
- **Velas de 4h** (ahora la configuración por defecto): mejora en casi todas, pero **ninguna pasa el filtro**. La más cercana fue XRP en futuros: +23.6% y Sharpe 0.69, pero pierde en los últimos 90 días.
- **Salida anticipada por señal:** cortaba las operaciones ganadoras antes del take. Ahora viene desactivada.
- **Error corregido:** antes, el backtest de evaluación se detenía con el kill switch en la primera mala racha y juzgaba el modelo solo por sus primeras semanas.

Conclusión: el filtro funciona como debe. Hoy el modelo no tiene una ventaja confiable, y la decisión correcta es **no operar con dinero real**. Para aprender cómo opera el bot, usa el **modo práctica** (dry-run o demo, aunque no pase el filtro). El escáner y el reentrenamiento semanal siguen revisando: cuando algo pase el filtro, aparecerá como aprobado.

## Capital pequeño (configurado para 10 USD)

El proyecto viene ajustado para practicar con **10 USD**:
- **Capital del bot** (`max_capital_quote`): 10 USD. El backtest y el dry-run también simulan con 10, así los resultados incluyen los mínimos de orden reales.
- **Orden mínima:** Binance exige ~5 USDT por orden. Con 1% de riesgo (0.10 USD), muchas órdenes quedarían por debajo. El **modo cuenta pequeña** sube la orden al mínimo **solo si** la pérdida al stop no pasa del **3% (0.30 USD)**. Si pasaría, el bot no opera.
- **Cantidad mínima en futuros:** algunos contratos exigen una cantidad mínima que vale mucho más que 10 USD (BTC: 0.001 BTC). El bot y el escáner descartan esas monedas.
- **Un bot a la vez:** con 10 USD solo cabe una posición. Si corres dos bots, cada uno necesita su propio capital.
- **Rentabilidad reciente:** el filtro de calidad exige que el modelo haya sido rentable en todo el backtest **y en los últimos 90 días**. El escáner ordena las monedas por esa rentabilidad reciente.

Ten en cuenta que haber sido rentable en el backtest, incluso recientemente, no garantiza que lo siga siendo. Por eso el bot se reentrena y se reevalúa cada semana.

## ¿Qué moneda operar? El escáner

En la pestaña **🔎 Escáner** del panel (o `python main.py scan --market spot|futures [--full]`) el bot revisa qué monedas son factibles **hoy**:

- **Rápido (~1 min).** Toma las 25 monedas con más volumen (sin stablecoins ni tokens apalancados) y revisa:
  - **Liquidez:** al menos 20M USDT negociados en 24h.
  - **Spread:** como máximo 0.10%.
  - **Volatilidad útil:** ATR entre 0.25% y 2.5% por vela. Con menos, las comisiones se comen el movimiento; con más, el precio se mueve de forma errática.
  - **Antigüedad:** al menos 1 año de historia.
  - **Orden mínima:** la del exchange debe caber en tu capital.
  - **Funding (futuros):** que no esté en niveles extremos.
- **Completo (5-15 min).** A las factibles les corre el modelo con backtest fuera de muestra y el filtro de calidad. Las que salen **aprobadas** son aquellas donde el bot muestra ventaja con los datos actuales.

Desde ahí mismo puedes iniciar un bot en **dry-run** con la moneda elegida para practicar. El escáner no predice precios: si ninguna moneda pasa el filtro, la respuesta correcta ese día es no operar. Los criterios se ajustan en `config.yaml`, en la sección `scanner`.

## Qué hace `auto` con la moneda que eliges

1. **Valida la moneda.** Revisa que exista en spot y que mueva al menos 5M USDT al día. Las monedas poco líquidas tienen tanto slippage que se comen cualquier ganancia.
2. **Descarga ~3 años de velas** de 1h. Si la moneda tiene menos de 1 año de historia, la rechaza.
3. **Aprende y se evalúa** con validación walk-forward (ver abajo).
4. **Pasa el filtro de calidad.** Solo puede **abrir posiciones** si su backtest fuera de muestra cumple todo esto: AUC ≥ 0.52, Sharpe ≥ 0.5, al menos 30 operaciones, drawdown no peor que −25% y retorno positivo. Si no lo cumple, queda en **modo observación**: sigue corriendo y registrando señales, pero no compra.
5. **Opera** con gestión de riesgo.
6. **Se reentrena solo cada semana** con los datos nuevos y vuelve a pasar el filtro. Una moneda puede entrar o salir de observación según cómo cambie el mercado.

Los umbrales están en `config.yaml` → `auto`. Puedes ajustarlos, pero bajarlos para que "pase" anula su propósito.

## Operar a mano al mismo tiempo

El bot está pensado para convivir con tu trading manual:

| Situación | Qué hace el bot |
|---|---|
| Tienes más USDT en la cuenta | Solo usa su capital asignado (`--capital`, por defecto 100 USDT) |
| Gastas a mano USDT "del bot" | Detecta que hay menos saldo libre, avisa y usa solo lo disponible |
| Tienes la misma moneda comprada a mano | Solo vende la cantidad que **él** compró |
| Vendes a mano monedas que compró el bot | Lo detecta, ajusta su posición o la da por cerrada |
| Quieres distinguir sus órdenes | Todas llevan `clientOrderId` que empieza por `bot-` |

**Recomendado: una subcuenta de Binance para el bot.** Los usuarios verificados (KYC + 2FA) pueden crear hasta 5. Le pasas a la subcuenta el capital del bot y creas la API key en ella. Así es imposible que el bot y tú se pisen el saldo, y ves su rendimiento por separado. Si no usas subcuenta, al menos **no operes a mano la misma moneda que el bot**, porque complica saber qué es de quién.

## Futuros con apalancamiento (largos y cortos)

Al iniciar un bot (en el panel o con `--market futures`) puedes elegir **Futuros**. Los ajustes están en Parámetros → *Futuros y apalancamiento*.

**Qué cambia respecto a spot:**
- **Cortos.** Se entrena un segundo modelo que estima si un corto va a ganar. Solo se usa si ese modelo muestra señal por sí mismo (AUC mínimo); si no, el bot opera solo largos.
- **Apalancamiento (1x a 3x).** El tamaño de cada posición se sigue calculando para perder ~1% del capital si salta el stop. Por eso **el apalancamiento no aumenta la pérdida por operación**: solo permite posiciones más grandes que el margen cuando el stop está cerca.
- **Liquidación.** El margen es **aislado**, así que una liquidación solo pierde el margen de esa posición. Antes de abrir, el bot comprueba que la liquidación quede al menos **2x más lejos que el stop**; si no, descarta la operación.
- **Stop y take en el exchange.** Al abrir, el bot deja colocados el stop-loss y el take-profit **en Binance**, así la posición queda protegida aunque tu PC se apague. Si por algún motivo no puede colocar el stop, **cierra la posición de inmediato**.
- **Costos.** El backtest descuenta la comisión de futuros (0.05%) y el *funding* estimado, que se cobra tanto a largos como a cortos (criterio conservador). El filtro de calidad además exige **cero liquidaciones** en el backtest.

**Antes de usar futuros:**
1. En Binance, la cuenta de futuros debe estar en modo **One-way** (*Una sola dirección*), no en Hedge.
2. **Usa una subcuenta para los futuros del bot.** En futuros, las posiciones de una misma moneda se suman: si tú operas BTC a mano y el bot también, se mezclan. Por seguridad, si el bot detecta una posición que no es suya en su moneda, no abre nada.
3. **Prueba en Demo Trading:** en https://demo.binance.com entra a *API Management*, crea una key y ponla en `.env` como `DEMO_API_KEY` / `DEMO_API_SECRET`. Luego inicia el bot en modo **testnet** con mercado **Futuros**.
4. Para pasar a dinero real, la API key live necesita además el permiso **"Enable Futures"**. Nunca actives retiros.

**Límites:**
- El funding real que cobra Binance no se descuenta del capital interno del bot (es un costo pequeño, pero existe).
- Si el exchange ejecuta tu stop o take, el bot lo detecta y registra el resultado como **"(estimado)"**, porque usa el precio del stop o del take, no el precio exacto de ejecución.
- Binance exige montos mínimos por orden en futuros (en BTC suele ser alto). Con poco capital, algunas operaciones se descartan por "orden demasiado pequeña".

## Decidir cada hora (opcional)

Con velas de 4h, por defecto el bot decide solo al cierre de cada vela (6 veces al día). Si activas **Parámetros → Estrategia → "Decidir cada hora"** (`strategy.hourly_decisions: true`), decide **cada hora** usando una vela de 4h armada con las **últimas 4 horas cerradas**:
- Se entrena con las 4 series de velas de 4h desfasadas (00-04, 01-05, 02-06…), cada una con sus propios indicadores.
- El stop y el take se calculan con el ATR de 4h, y la duración máxima sigue siendo 24 velas de 4h (96 horas).
- El filtro de calidad evalúa exactamente esta modalidad, hora a hora.
- Usa archivos propios (sufijo `_rh`), así que no se mezcla con el bot de 4h. No pueden correr los dos a la vez en la misma moneda.

En las pruebas con DOGE dio retornos parecidos a decidir cada 4h, pero con caídas más fuertes (cerca del límite de −25% del filtro).

## Varias monedas a la vez

Abre un proceso por moneda, cada uno con su propio capital:

```powershell
iniciar_bot.bat SOL/USDT live 50
iniciar_bot.bat ETH/USDT live 50
```

Cada moneda tiene su modelo, estado y log (`models\`, `state\`, `logs\`). **Ojo:** el tope de capital es por bot. Con dos bots de 50 USDT, el total en juego es 100.

## Pasar a dinero real, en orden

1. **Dry-run:** `python main.py auto --symbol SOL/USDT`. Déjalo días para ver cómo se comporta.
2. **Testnet:** en https://testnet.binance.vision (login con GitHub) genera una key y ponla en `.env` como `TESTNET_*`. Ejecuta `python main.py auto --symbol SOL/USDT --mode testnet`. Las señales se calculan con datos del mercado real; las órdenes van al testnet.
3. **Live**, solo después de semanas en testnet sin sorpresas:
   - Crea la API key (ideal en la subcuenta) con **solo "Spot Trading"**. **Nunca actives retiros**, y restringe la key a tu IP.
   - En `.env` pon `LIVE_API_KEY`, `LIVE_API_SECRET` y `LIVE_TRADING_CONFIRM=SI_ENTIENDO_EL_RIESGO`.
   - Ejecuta `python main.py auto --symbol SOL/USDT --mode live --live --capital 50`.

Cada modo guarda su estado aparte. Al cambiar de modo para la misma moneda, borra `state\binance_SOL-USDT_1h.json`.

## Controles y seguridad

| Control | Qué hace |
|---|---|
| Doble seguro para live | Necesita el flag `--live` **y** la frase en `.env` |
| Filtro de calidad | Un modelo sin evidencia de ventaja no abre posiciones. `--ignore-gate` lo salta solo en dry-run/testnet |
| `risk_per_trade` | Si salta el stop, pierde ~1% del capital del bot |
| `max_daily_loss_pct` | Con −3% en el día (UTC), no abre más hasta el día siguiente |
| `max_drawdown_pct` | Con −15% desde el máximo, vende y se detiene (kill switch) |
| `STOP_SOL-USDT` / `PANIC_SOL-USDT` | Crea un archivo vacío con ese nombre en la carpeta: el bot de esa moneda se detiene (PANIC además vende) |
| `STOP` / `PANIC` | Lo mismo, pero para todos los bots |
| Ctrl+C | Guarda el estado y sale; al reiniciar retoma donde iba |

**Limitación importante:** el stop-loss y el take-profit los vigila el bot cada 30 s, no el exchange. Si tu PC se apaga o pierde internet con una posición abierta, **no hay stop**. Para dejarlo corriendo sin vigilancia, usa un PC o servidor siempre encendido.

## Cómo aprende (el entrenamiento)

**Qué aprende el modelo.** Para cada vela se pregunta: *si compro aquí, ¿toco primero el take-profit (+3·ATR) o el stop-loss (−2·ATR) en las próximas 24 velas?* Esa es la etiqueta de **triple barrera**. Las features son indicadores técnicos: retornos, volatilidad, RSI, MACD, distancia a EMAs, volumen y hora/día.

**Cómo se evalúa (walk-forward).** Los datos se parten en bloques cronológicos. En cada bloque se entrena con el pasado y se predice el siguiente, con una "purga" de 24 velas entre ambos para que no se filtre el futuro. El filtro de calidad **solo mira esas predicciones fuera de muestra**.

**Cómo leer los logs:**
- **AUC.** 0.50 es azar.
- **Tasa base.** Es el porcentaje de velas con etiqueta 1. `exit_threshold` debe quedar por debajo de ella.
- **Punto de equilibrio.** Con take 3 y stop 2, hace falta acertar más del 40% antes de comisiones.

**Modelos** (`model.type`): `lightgbm` (recomendado), `random_forest` y `logistic` (línea base: si LightGBM no le gana, no hay señal real).

## Estrategia de multicanales (método del video)

`bot/channels.py` automatiza el método: línea de máximos (o mínimos) más respetada en la temporalidad
alta → rompimiento → canal en la temporalidad baja con dos mínimos crecientes (o máximos decrecientes)
y su paralela → compra en la línea de abajo y vende en la de arriba, con el stop un poco más allá de la
línea → si el canal se rompe, busca el canal contrario. Un máximo o mínimo solo cuenta cuando ya se
confirmó, así que el backtest no ve el futuro.

- Probarlo en 5 min con contexto de 15 min, como en el video: doble clic en `probar_canales.bat`
  (descarga 180 días de velas de DOGE y hace el backtest; no opera).
- Otra moneda o temporalidad: `probar_canales.bat SOL/USDT 15m 365` o
  `python main.py canales --symbol DOGE/USDT --market futures --timeframe 1h`.
- Prueba 3 variantes fijadas de antemano, con costos normales y dobles, y les aplica el mismo filtro
  de calidad que al modelo.

Resultado con DOGE (dic. 2023 a dic. 2026, 10 USD): **no aprueba** ni en 1h/4h (−75 %) ni en
4h/diario (entre −2 % y −45 %). Por eso no está conectado al bot que opera.

## Pronóstico de volatilidad GARCH (opcional)

GARCH(1,1) no predice hacia dónde va el precio, sino cuánto se va a mover en la próxima vela
(`bot/garch.py`; los parámetros se estiman solo con velas pasadas). Se activa en el panel →
Estrategia → "Usar pronóstico de volatilidad GARCH", o en `config.yaml`:
`volatility: garch_features: true`. Al reiniciar el bot, reentrena y vuelve a pasar el filtro.

Pruebas (dic. 2026, 10 USD, Sharpe sin → con GARCH como dato):
- Velas de 4h: DOGE 1,24 → 1,39 · ADA 0,92 → 1,56 (pero la caída llega a −27 % y no pasa el filtro)
  · NEAR 0,67 → 0,73 · SUI 1,29 → 1,65.
- Decidiendo cada hora: DOGE 0,99 → 0,90 (con costos dobles 0,65 → 0,88) · SOL −0,13 → 0,57
  · ETH 0,44 → 0,09 · XRP −0,22 → −0,14 · BNB 0,22 → 0,25.
- Usar GARCH para poner stop y take (`garch_stops`) empeoró casi todos los casos: no recomendado.

Por eso viene apagado y el bot de DOGE (que decide cada hora) sigue sin GARCH.

## Velas y tiempo de decisión por bot

Al iniciar un bot en el panel eliges **Velas** (15m, 30m, 1h, 2h, 4h, 6h, 12h, 1d) y **Decide cada** (al cierre
de la vela, o 12h ... 1h, 30m, 15m, 5m, 3m, 1m, 30s, 15s; tiene que dividir exacto a la vela). Cada combinación
es un bot distinto que se entrena y pasa el filtro de calidad por separado.

- Decidir más seguido que la vela: arma la vela que termina en ese momento (velas "desfasadas").
- El filtro de calidad se prueba con velas cerradas, como mínimo cada 5 min (3 años de historia). Por debajo
  (1m, 30s, 15s) eso solo pasa en vivo: arma la última vela con velas de 1m y el precio actual. No se puede probar
  en el backtest, así que su efecto real es desconocido.
- 1 semana no se puede: el modelo necesita ~200 velas de indicadores + ~300 para aprender. Con 1d se piden
  ~5 años de historia, así que solo sirve en monedas antiguas.
- Dos bots de la misma moneda y mercado no pueden correr a la vez (en futuros compartirían la posición).
- Para comparar antes de elegir: `comparar_decision.bat` (o
  `python main.py comparar --monedas DOGE/USDT --velas 4h --decisiones cierre 1h 5m`). No opera.

## Pasarle el bot a otra persona y actualizarlo

- `empaquetar.bat` arma `dist/BotTrading_<versión>.zip` solo con el código, el instalador, el actualizador y la
  guía (`LEEME PRIMERO.txt`). No lleva tus claves, tu `config.yaml`, velas, modelos, estado ni logs.
- Instalación nueva: descomprimir en `C:\BotTrading` y doble clic en `instalar.bat`.
- Actualización: detener los bots, cerrar el panel y arrastrar el ZIP nuevo encima de `actualizar.bat`. Conserva
  claves, configuración (solo le agrega las opciones nuevas), velas y modelos; antes guarda una copia del código
  anterior en `backups/`. Sube el número en `VERSION` cada vez que armes un paquete nuevo.

### Actualizaciones desde GitHub (botón en el panel)

- **Publicar** (quien mantiene el bot): doble clic en `publicar_actualizacion.bat`. Pide la versión nueva (propone
  la siguiente) y una línea de qué cambia, revisa que no vaya nada personal y hace commit + push al repositorio.
- **Recibir**: el panel revisa el repositorio cada 6 horas y avisa en la cabecera («Actualización … disponible»).
  En **Conexión → Actualizaciones** se ve qué trae y se instala con «Actualizar ahora» (con los bots detenidos).
  Conserva lo mismo que el ZIP. En una carpeta con `.git` usa `git pull --ff-only`.
- El repositorio sale de `updates.repo` en `config.yaml` (por defecto `criss131/bot_trading`). Si es **privado**,
  cada instalación necesita una clave de solo lectura (fine-grained token con *Contents: Read-only* sobre ese
  repositorio) guardada en Conexión → «Clave de actualización» (va a `.env` como `UPDATE_TOKEN`).

## Comandos sueltos

```powershell
python main.py download --symbol ETH/USDT   # baja/actualiza velas (añade --market futures para futuros)
python main.py backtest --symbol ETH/USDT   # walk-forward + backtest (guarda CSVs en data\)
python main.py train    --symbol ETH/USDT   # evalúa con filtro de calidad y entrena
python main.py run      --symbol ETH/USDT   # opera sin reentrenamiento automático
python -m pytest tests                      # tests
```

## Estructura

| Archivo | Qué hace |
|---|---|
| `instalar.bat` / `crear_accesos.ps1` | Instalación y accesos directos del escritorio |
| `abrir_panel.pyw` / `assets/bot.ico` | Lanzador tipo app (sin consola) y su ícono |
| `panel.py` / `iniciar_panel.bat` | Panel de control (Streamlit) |
| `bot/panel_utils.py` | Lógica del panel: config, validación, procesos |
| `config.default.yaml` | Valores por defecto (para "Restaurar") |
| `main.py` / `iniciar_bot.bat` | Línea de comandos / lanzador para Windows |
| `bot/auto.py` | Validar moneda, evaluar con filtro de calidad y entrenar |
| `bot/scanner.py` | Escáner de monedas factibles (rápido y completo) |
| `bot/data.py` | Descarga de velas (endpoint público, sin API key) |
| `bot/features.py` | Indicadores y etiquetas de triple barrera |
| `bot/model.py` | Entrenamiento walk-forward |
| `bot/backtest.py` | Simulación con comisiones y slippage |
| `bot/risk.py` | Tamaño de posición, límite diario y kill switch |
| `bot/strategy.py` | Reglas de entrada y salida (iguales en backtest y en vivo) |
| `bot/broker.py` | Dry-run, testnet/demo o exchange real; spot y futuros (stops en el exchange) |
| `bot/live.py` | Bucle en vivo: reconciliación, reentrenamiento y estado persistente |
