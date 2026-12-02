# Bot entrenador de WhatsApp (Vercel + Gemini)

Bot personal de WhatsApp que lee tu plan de entrenamiento en Google Sheets,
entiende texto y capturas de actividades, y te responde con Gemini como un entrenador.

## Archivos
- `app.py` – el bot
- `requirements.txt` – librerías
- `vercel.json` – configuración de Vercel (hasta 60 s por mensaje)
- `.env.example` – ejemplo de todas las variables de entorno
- `.gitignore` – evita subir tu `.env` real a GitHub

## 1. Hoja de entrenamientos (Google Sheets)
1. Crea la hoja. Columnas recomendadas: Fecha, Tipo, Descripción, Km, Desnivel, Ritmo objetivo, Hecho, Notas.
   Opcional: otra pestaña con estadísticas, objetivos, zonas de pulso y ritmos de referencia.
2. Archivo → Compartir → Publicar en la web → elige la pestaña → formato **CSV** → copia el enlace.
   Repite por cada pestaña. (Ojo: quien tenga el enlace puede verla.)

## 2. Clave de Gemini (gratis)
aistudio.google.com → **Get API key** → crear y copiar.

## 3. WhatsApp (Meta)
1. developers.facebook.com → **Crear app** → tipo *Business*.
2. Añade el producto **WhatsApp**. Te da un número de prueba gratuito.
3. En *API Setup*: apunta el **Phone number ID** y añade tu móvil como destinatario.
4. Token permanente (el de la pantalla caduca en 24 h):
   Business Settings → Usuarios del sistema → crear (Admin) → *Añadir activos*: tu app →
   *Generar token* con permisos `whatsapp_business_messaging` y `whatsapp_business_management`, caducidad "Nunca".

## 4. Desplegar en Vercel
1. Sube estos archivos a un repositorio de GitHub (en la raíz).
2. vercel.com → **Add New → Project** → importa el repositorio → Deploy.
3. Settings → **Environment Variables** (tienes un ejemplo en `.env.example`; en Vercel puedes pegarlo entero con *Import .env*):

| Variable | Valor |
|---|---|
| `WHATSAPP_TOKEN` | el token permanente de Meta |
| `PHONE_NUMBER_ID` | el ID del número de prueba |
| `ALLOWED_NUMBERS` (opcional) | números autorizados con prefijo y sin "+", separados por comas, ej. `34600111222,34611222333`. Si la dejas vacía, responde a cualquiera que escriba |
| `SHEET_CSV_URLS` | enlaces CSV separados por comas |
| `GEMINI_API_KEY` | la clave de AI Studio |
| `APP_SECRET` (recomendado) | App secret de Meta (Ajustes de la app → Básica). Comprueba que los mensajes vienen de Meta |

4. **Deployments → Redeploy** para que cargue las variables.

## 5. Conectar el webhook
Meta → WhatsApp → **Configuration** → Webhook:
- Callback URL: `https://TU-PROYECTO.vercel.app/webhook`
- Verify token: Meta obliga a rellenarlo, pero el bot no lo comprueba. Pon cualquier palabra
- Pulsa *Verify and save* y suscríbete al campo **messages**.

## 6. Usarlo
Escribe al número del bot:
- "¿Qué me toca hoy?" / "¿y el sábado?"
- "¿Cuántos km llevo esta semana?"
- Envía una captura de Strava/Garmin (con o sin texto) → compara con lo planificado y te da consejos.
- `reset` → borra la memoria de la conversación.

## Si no responde
- Vercel → tu proyecto → **Logs**.
- Si usas `ALLOWED_NUMBERS`, revisa que el número esté bien escrito (si no coincide, ignora los mensajes sin avisar).
- Con el número de prueba de Meta, cada número que escriba debe estar añadido como destinatario en *API Setup*.
- Error 401 al enviar → token de Meta caducado o mal copiado.
- Error 429 de Gemini → has superado el límite gratuito; espera un rato.

## Notas
- La memoria del chat es corta y se pierde cuando Vercel recicla la función.
- Muy de vez en cuando puede contestar dos veces al mismo mensaje.
