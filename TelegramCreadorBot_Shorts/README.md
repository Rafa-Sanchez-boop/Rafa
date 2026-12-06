# Creador de historietas para YouTube Shorts

Bot privado de Telegram que convierte una idea en una historieta original y un MP4 vertical: guion, imágenes ilustradas con movimiento lento de cámara, narración en español, subtítulos por escena y texto con título, descripción y hashtags. Las escenas son ilustraciones con movimiento de cámara; no son animación completa de personajes ni sincronización de labios.

## Lo que genera

- Video MP4 vertical 1080 × 1920, pensado para Shorts y de menos de 3 minutos.
- Imágenes originales por escena, narración sintética y subtítulos dentro de la imagen.
- Archivo `youtube_metadata.txt` con el título, descripción, hashtags y guion.
- Solo responde a IDs indicados en `TELEGRAM_ALLOWED_USER_IDS` y solo en mensajes privados.

El bot no sube videos a YouTube ni garantiza que YouTube acepte el canal para monetización. Revisa el video, los derechos de los recursos y la política de monetización antes de publicar. Evita repetir historias casi idénticas; YouTube puede rechazar contenido masivo o poco original. Si el video representa una escena realista generada o alterada con IA, declara el uso de IA al subirlo.

## Comandos en Telegram

- `/start` o `/ayuda` — ver instrucciones.
- `/crear` — pedir una idea y generar el video.
- `/crear una historia de suspenso sobre un mensaje misterioso` — generar directamente.
- `/ideas` — recibir ideas originales.

## Requisitos

- Telegram bot token creado con `@BotFather`.
- Clave de API de OpenAI con facturación habilitada. La suscripción de ChatGPT no incluye el uso de API.
- Render Background Worker o un servidor siempre encendido.
- El contenedor instala FFmpeg; el proceso compone el MP4 localmente y lo envía por Telegram.

## Variables secretas

Configura estas variables en el alojamiento, no en el código:

| Variable | Obligatoria | Valor inicial |
|---|---:|---|
| `TELEGRAM_BOT_TOKEN` | Sí | Token privado de BotFather |
| `TELEGRAM_ALLOWED_USER_IDS` | Sí | Tu ID numérico de Telegram |
| `OPENAI_API_KEY` | Sí | Clave de API privada |
| `OPENAI_MODEL` | No | `gpt-6.2-astra` |
| `OPENAI_IMAGE_MODEL` | No | `gpt-image-2` |
| `OPENAI_VOICE_MODEL` | No | `gpt-4o-mini-tts` |
| `OPENAI_VOICE` | No | `coral` |
| `MAX_SCENES` | No | `5` |

No envíes tokens ni claves en el chat ni los guardes en GitHub. Puedes restablecer un token expuesto desde BotFather.

## Preparar el despliegue

1. En Telegram, inicia una conversación con `@BotFather`, crea un bot nuevo y guarda su token en un gestor de secretos.
2. Obtén tu ID numérico de Telegram. Al ponerlo en `TELEGRAM_ALLOWED_USER_IDS`, solo ese usuario podrá utilizar el bot.
3. Sube esta carpeta a un repositorio privado de GitHub.
4. En Render, crea un Background Worker desde ese repositorio usando el Blueprint `render.yaml`.
5. En las variables de entorno del worker, introduce el token de Telegram, tu ID y la clave API de OpenAI.
6. Despliega el servicio y abre el bot con `/start`.

Para correr localmente: instala Python 3.11+, FFmpeg y las fuentes DejaVu; instala `requirements.txt`, configura las variables del archivo `.env.example` en tu terminal y ejecuta `python bot.py`.

## Costos y límites

Cada video usa generación de texto, varias imágenes y una narración de API; el costo depende de los modelos, resolución y duración. OpenAI API se factura aparte de ChatGPT. Telegram limita actualmente los videos enviados por bots a 50 MB; el bot avisa si un MP4 excede ese límite.

El Blueprint usa el worker más pequeño de Render (`0.5c-512mb`), actualmente listado a $7 al mes. La generación con OpenAI genera cargos adicionales según el uso. No apliques el Blueprint si no aceptas esos costos.

El servicio no procesa a más de un video a la vez por usuario. Los archivos temporales se borran cuando se termina de enviar el video.
