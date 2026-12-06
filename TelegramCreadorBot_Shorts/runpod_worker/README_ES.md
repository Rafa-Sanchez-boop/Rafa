# Animación real por GPU para TelegramCreadorBot Shorts

Este worker usa el modelo abierto LTX-2.5 para transformar las imágenes de las escenas en un clip con movimiento continuo. El bot conserva su narración, música, subtítulos y archivo de metadatos. El worker se ejecuta bajo demanda en RunPod Serverless.

## Requisitos que cobran

- Una cuenta de RunPod con saldo y un endpoint Serverless. Deja **Active workers = 0**, **Max workers = 1**, **Idle timeout = 5–10 s**, y establece el límite de ejecución a 1200 s. Así no queda una GPU encendida esperando y no se lanzan trabajos paralelos.
- Selecciona GPU de 80 GB (A100 80 GB como primera opción) para el modelo LTX-2.5 de 22B. El precio real lo muestra RunPod al crear el endpoint y puede cambiar según disponibilidad.
- El modelo y sus archivos son alrededor de 66 GiB. En RunPod, el worker los descarga de Hugging Face al almacenamiento de la máquina GPU en su primer arranque. El primer video puede tardar bastante más; los arranques fríos podrían repetir la descarga. Si quieres conservar los modelos entre arranques, puedes conectar un volumen de red de al menos 100 GB; ese almacenamiento puede cobrar mientras exista, aunque no se esté generando un video.
- Acepta las condiciones del modelo Lightricks LTX-2.5 en Hugging Face y crea un token de solo lectura. El token se añade como secreto `HF_TOKEN` en RunPod. No lo pongas en el bot, GitHub ni el chat.
- No es un clon de Runway Gen-4 ni garantiza la misma calidad. Es generación de video abierta por GPU.

## Desplegar el worker

1. En Hugging Face, acepta los términos de `Lightricks/LTX-2.5` y crea un token Read.
2. Construye esta carpeta como imagen Docker para `linux/amd64` y publícala en un registro Docker privado, o usa la opción de RunPod para desplegar desde un repositorio Git conectado.
3. Crea un endpoint **Serverless de tipo Queue** con esa imagen. Configura una GPU de 80 GB, 0 workers activos, 1 máximo, 5–10 segundos de espera inactiva y 1200 segundos de tiempo máximo por trabajo. Activa FlashBoot si aparece disponible. No agregues workers permanentes.
4. Añade `HF_TOKEN` como variable secreta del worker de RunPod. Si usas volumen de red, móntalo en `/runpod-volume`.
5. Copia el **Endpoint ID** y crea una clave API de RunPod.
6. En Render → servicio `telegram-story-shorts` → Environment, guarda `RUNPOD_API_KEY` y `RUNPOD_ENDPOINT_ID`. Opcionalmente guarda `RUNPOD_MAX_SECONDS=1200`. Render reinicia el worker con esos secretos.
7. En Telegram, manda `/crear` y una idea. El bot esperará la tarea GPU, comprobará que haya un MP4 y luego enviará el Short con narración y subtítulos.

## Datos de una solicitud

El worker recibe de 3 a 7 imágenes JPEG comprimidas, una descripción de movimiento por escena y la duración de la narración (35–55 s). Genera un clip vertical 720×1280 y devuelve el MP4 al bot. Las claves no viajan dentro de la solicitud de generación.

## Costos y límites

RunPod Serverless factura los segundos de GPU en ejecución; también puede cobrar durante inicialización/descarga según su tarifa y configuración. No existe una garantía de costo exacto por Short hasta medir una ejecución real. El límite configurado de 1200 segundos detiene una ejecución atascada; el endpoint limita a un worker para evitar varias generaciones simultáneas. Revisa Usage/Billing después del primer Short y baja el límite o apaga el endpoint si el costo no te conviene.
