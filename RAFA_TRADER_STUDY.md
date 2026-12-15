# IA Trader de prueba para Rafa

El proceso de estudio se ejecuta junto a Rafa con memoria independiente en
`/var/data/rafa_trader_study/study.sqlite3`. Rafa conserva sus predicciones y
su base de datos. El estudio consulta la base de Rafa en modo de solo lectura
para evitar avisos repetidos y comparar contratos con horarios próximos.
No hay código de órdenes ni credenciales de trading en el estudio.

## Uso

Como administrador, escribe /trader al bot. Recibirás un informe HTML privado
con resultados, hipótesis, noticias y la comparación disponible con Rafa.
Los datos se guardan por contrato y el resultado se toma de Kalshi.
Los porcentajes iniciales incluyen observaciones WAIT. El informe identifica
las estimaciones experimentales. El Brier menor indica mejor error cuadrático
de probabilidad en la muestra evaluada.

El estudio observa BTC y ETH entre los minutos 2 y 5 de cada contrato. Usa
velas cerradas de Kraken, volumen, operaciones recientes, precio frente al
strike y titulares disponibles. Se calcula una sola observación por contrato.
El modelo se ajusta después de reunir al menos 60 ejemplos de entrenamiento
y 20 posteriores de validación, excluyendo cierres que aún no se conocían al
inicio de la validación. Se revisa como máximo una vez por hora. La comparación
de validación no garantiza rentabilidad ni resultados futuros.

Solo se envían avisos privados PRUEBA con un modelo que superó la validación,
precio observado hasta 65 centavos y diferencia estimada de al menos cinco
puntos antes de comisiones. Se limita a cuatro intentos diarios y se omiten
contratos que Rafa ya alertó. No se envía un aviso si no se puede verificar
la deduplicación. Las señales pueden cambiar y la ejecución no está garantizada.

## Fuentes y videos

Se consultan titulares RSS de CoinDesk y la Reserva Federal cada 15 minutos.
Se conserva la hora de publicación y el enlace. Los titulares aportan contexto
limitado y la clasificación usa palabras clave.

Si OPENAI_API_KEY está configurada, se busca material público una vez al día
mediante la API de OpenAI, con un límite de salida por solicitud. Los resultados
de búsqueda son metadatos y no equivalen a haber visto un video. La búsqueda
y el análisis pueden generar cargos de API.

La búsqueda de YouTube mediante su API es opcional y requiere
RAFA_TRADER_YOUTUBE_API_KEY. Para descargar subtítulos se necesitan permisos
de edición del video y las variables RAFA_TRADER_YOUTUBE_REFRESH_TOKEN,
RAFA_TRADER_YOUTUBE_CLIENT_ID y RAFA_TRADER_YOUTUBE_CLIENT_SECRET.
No pongas secretos en Git. Sin permisos solo se guardan los metadatos.

Para analizar un video autorizado local, coloca un manifiesto JSON y su video
en /var/data/rafa_trader_study/authorized_material. Ejemplo

    {"authorized":true,"title":"Ruptura y retest","video_file":"ejemplo.mp4","transcript":"Texto autorizado","url":"https://example.org/curso"}

Se extraen hasta tres fotogramas con FFmpeg y se analiza el material con la
API de OpenAI. Se admiten hipótesis de retest, momentum y mechas. Se evalúan
en contratos posteriores al estudio con reglas fijas y datos congelados al
emitir. Las hipótesis se registran separadamente y no cambian las reglas de Rafa.

## Desactivar o retirar

En Render, configura RAFA_TRADER_STUDY_ENABLED=0 y vuelve a desplegar.
El supervisor detendrá el estudio al reiniciar y seguirá ejecutando Rafa.
Para retirar la integración por completo, restaura el Dockerfile anterior y
quita el comando /trader del asistente. La base del estudio permanece hasta
que decidas borrarla. No se borra la base de Rafa.


## Enviar material desde Telegram

El administrador puede enviar un video, audio, nota de voz o archivo TXT/MD al
chat privado de Rafa y responder al archivo con /estudiar. Ese comando autoriza
el envío del material a OpenAI para transcripción y análisis, lo cual puede
generar cargos. Usa únicamente material propio o con permiso. /material muestra
el estado. /trader muestra el informe y las hipótesis que se hayan podido extraer.

Telegram Bot API limita la descarga a 20 MB. El estudio admite por defecto hasta
30 minutos por archivo audiovisual. Se puede ajustar el límite con
RAFA_TRADER_MAX_VIDEO_MINUTES. El estudio toma hasta tres fotogramas y hasta
60.000 caracteres de transcripción por archivo. La cola procesa en segundo
plano. Las hipótesis se evalúan en contratos posteriores y no modifican a Rafa.
