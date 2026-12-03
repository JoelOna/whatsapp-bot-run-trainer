"""
Bot de Telegram - Entrenador personal con IA (versión Vercel + Gemini)
Lee tu plan de entrenamiento de Google Sheets, entiende texto y capturas
de actividades (Strava, Garmin...) y responde con Gemini.
"""
import os
import hmac
import time
import threading
import collections
import functools
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import requests
from flask import Flask, request, Response
from google import genai
from google.genai import types

# ---------------- Configuración (variables de entorno) ----------------
TELEGRAM_TOKEN = os.environ["TELEGRAM_TOKEN"]      # token que te da @BotFather
SHEET_CSV_URLS = [u.strip() for u in os.environ["SHEET_CSV_URLS"].split(",") if u.strip()]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")
# Modelos de reserva si el principal no existe o se queda sin cuota gratuita
MODELOS_RESERVA = ["gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite"]
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "")  # recomendado: comprueba que los mensajes vienen de Telegram
ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")   # contraseña para /setup y /webhookinfo (sin ella, quedan bloqueadas)
# Opcional: usuarios permitidos, separados por comas. Vale el ID numérico o el @usuario.
# Vacío = responde a cualquiera que le escriba.
ALLOWED_USERS = {u.strip().lstrip("@").lower() for u in os.environ.get("ALLOWED_USERS", "").split(",") if u.strip()}

# Preguntas rápidas que aparecen como botones con /preguntas.
# Puedes cambiarlas aquí o con la variable PREGUNTAS (separadas por "|").
PREGUNTAS_POR_DEFECTO = [
    "🏃 ¿Qué entrenamiento me toca hoy?",
    "📅 ¿Qué me toca mañana?",
    "🗓️ ¿Cómo es mi semana de entrenamientos?",
    "📊 ¿Cuántos km y desnivel llevo esta semana?",
    "✅ ¿Cómo voy de cumplimiento del plan este mes?",
    "🎯 ¿Cómo voy de cara a mi próxima carrera?",
    "💡 Dame un consejo para mejorar según mis últimos entrenamientos",
]
PREGUNTAS = [p.strip() for p in os.environ.get("PREGUNTAS", "").split("|") if p.strip()] or PREGUNTAS_POR_DEFECTO

# Menú de comandos que aparece al pulsar "/" en Telegram (se registra al abrir /setup)
COMANDOS = [
    {"command": "preguntas", "description": "Ver preguntas rápidas"},
    {"command": "reset", "description": "Empezar la conversación de cero"},
    {"command": "ocultar", "description": "Ocultar los botones de preguntas"},
    {"command": "start", "description": "Mensaje de bienvenida"},
]

TZ = ZoneInfo("Europe/Madrid")
API = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}"
FILE_API = f"https://api.telegram.org/file/bot{TELEGRAM_TOKEN}"

client = genai.Client(api_key=GEMINI_API_KEY)
app = Flask(__name__)

historiales = collections.defaultdict(lambda: collections.deque(maxlen=12))  # memoria corta por chat (en Vercel se pierde al reciclarse)
vistos = collections.deque(maxlen=300)  # evita responder dos veces al mismo mensaje
lock = threading.Lock()


# ---------------- Datos del plan ----------------
def leer_hojas() -> str:
    bloques = []
    for i, url in enumerate(SHEET_CSV_URLS, start=1):
        try:
            r = requests.get(url, timeout=20)
            r.raise_for_status()
            r.encoding = "utf-8"
            bloques.append(f"### Hoja {i}\n{r.text.strip()}")
        except Exception as e:
            bloques.append(f"### Hoja {i}\n(No se pudo leer: {e})")
    return "\n\n".join(bloques)


def instrucciones_sistema() -> str:
    ahora = datetime.now(TZ)
    dias = ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
    return f"""Eres mi entrenador personal de running y trail. Hablas en español, cercano y directo.
Hoy es {dias[ahora.weekday()]} {ahora:%d/%m/%Y}, hora {ahora:%H:%M} (Madrid).

Este es mi plan de entrenamiento y mis estadísticas (en CSV):
{leer_hojas()}

Cómo debes actuar:
- Si pregunto qué me toca (hoy, mañana, esta semana...), responde con la sesión exacta del plan.
- Si te mando una captura o datos de una actividad, compárala con lo planificado para ese día:
  distancia, ritmo, desnivel, pulso. Di qué ha ido bien y 1-3 cosas concretas a mejorar.
- Usa las estadísticas del plan para hablar de carga semanal, progresión y cumplimiento.
- Si algo no está en el plan, dilo; no te inventes datos.
- Respuestas cortas para un chat de móvil (máximo unas 10 líneas), en texto plano:
  sin tablas, sin asteriscos ni markdown. Puedes usar algún emoji.
- Si menciono dolor o posible lesión, recomienda parar y consultar a un profesional."""


# ---------------- Telegram ----------------
def enviar(chat_id: int, texto: str, botones: dict | None = None):
    trozos = [texto[i:i + 4000] for i in range(0, len(texto), 4000)] or [""]  # límite de Telegram: 4096
    for n, trozo in enumerate(trozos):
        datos = {"chat_id": chat_id, "text": trozo}
        if botones and n == len(trozos) - 1:
            datos["reply_markup"] = botones
        r = requests.post(f"{API}/sendMessage", json=datos, timeout=20)
        if r.status_code >= 300:
            print("Error enviando:", r.status_code, r.text)


def escribiendo(chat_id: int):
    try:
        requests.post(f"{API}/sendChatAction", json={"chat_id": chat_id, "action": "typing"}, timeout=5)
    except Exception:
        pass


def descargar_archivo(file_id: str) -> bytes:
    info = requests.get(f"{API}/getFile", params={"file_id": file_id}, timeout=20).json()
    r = requests.get(f"{FILE_API}/{info['result']['file_path']}", timeout=30)
    r.raise_for_status()
    return r.content


# ---------------- IA ----------------
def preguntar_ia(chat_id: int, texto: str, imagen: bytes | None = None, mime: str | None = None) -> str:
    historial = historiales[chat_id]
    contents = [
        types.Content(role=rol, parts=[types.Part(text=t)]) for rol, t in list(historial)
    ]
    partes = []
    if imagen:
        partes.append(types.Part.from_bytes(data=imagen, mime_type=mime))
    partes.append(types.Part(text=texto or "Analiza esta actividad y compárala con lo que tenía planificado."))
    contents.append(types.Content(role="user", parts=partes))

    config = types.GenerateContentConfig(system_instruction=instrucciones_sistema())
    modelos = [GEMINI_MODEL] + [m for m in MODELOS_RESERVA if m != GEMINI_MODEL]
    # 404 = no existe, 429 = sin cuota -> siguiente modelo
    # 500/503 = saturado -> un reintento tras 2 s y, si sigue, siguiente modelo
    resp, ultimo_error = None, None
    for modelo in modelos:
        for intento in range(2):
            try:
                resp = client.models.generate_content(model=modelo, contents=contents, config=config)
                break
            except Exception as e:
                codigo = getattr(e, "code", None)
                if codigo not in (404, 429, 500, 503):
                    raise
                ultimo_error = e
                print(f"Modelo {modelo} no disponible ({codigo}), intento {intento + 1}")
                if codigo in (404, 429):
                    break  # no tiene sentido reintentar este modelo
                if intento == 0:
                    time.sleep(2)
        if resp is not None:
            break
    if resp is None:
        raise ultimo_error
    respuesta = (resp.text or "No he podido generar respuesta.").strip()

    historial.append(("user", ("[Captura de actividad] " if imagen else "") + (texto or "")))
    historial.append(("model", respuesta))
    return respuesta


def autorizado(usuario: dict) -> bool:
    if not ALLOWED_USERS:
        return True
    return (str(usuario.get("id", "")) in ALLOWED_USERS
            or (usuario.get("username") or "").lower() in ALLOWED_USERS)


def procesar(msg: dict):
    chat_id = msg["chat"]["id"]  # se responde siempre a quien escribe
    with lock:
        try:
            imagen = mime = None
            if "text" in msg:
                texto = msg["text"]
            elif "photo" in msg:
                imagen = descargar_archivo(msg["photo"][-1]["file_id"])  # la de mayor resolución
                mime = "image/jpeg"
                texto = msg.get("caption", "")
            elif msg.get("document", {}).get("mime_type", "").startswith("image/"):
                imagen = descargar_archivo(msg["document"]["file_id"])
                mime = msg["document"]["mime_type"]
                texto = msg.get("caption", "")
            else:
                enviar(chat_id, "De momento entiendo texto y capturas de pantalla 📸")
                return

            comando = texto.strip().lower().split("@")[0]  # "/preguntas@mi_bot" -> "/preguntas"
            if comando == "/start":
                enviar(chat_id, "¡Hola! Soy tu entrenador 🏃\n"
                                "Pregúntame qué te toca hoy o mándame una captura de tu actividad.\n"
                                "• /preguntas → preguntas rápidas con botones\n"
                                "• /reset → empezar la conversación de cero")
                return
            if comando in ("/preguntas", "preguntas"):
                enviar(chat_id, "Elige una pregunta 👇 (o escribe la tuya)", {
                    "keyboard": [[{"text": p}] for p in PREGUNTAS],
                    "resize_keyboard": True,
                    "one_time_keyboard": True,
                    "input_field_placeholder": "Elige o escribe tu pregunta",
                })
                return
            if comando in ("/ocultar", "ocultar"):
                enviar(chat_id, "Botones ocultos. Escribe /preguntas para volver a verlos.",
                       {"remove_keyboard": True})
                return
            if comando in ("reset", "/reset"):
                historiales[chat_id].clear()
                enviar(chat_id, "Conversación reiniciada ✅")
                return

            escribiendo(chat_id)
            enviar(chat_id, preguntar_ia(chat_id, texto, imagen, mime))
        except Exception as e:
            print("Error procesando:", repr(e))
            codigo = getattr(e, "code", None)
            if codigo in (500, 503):
                enviar(chat_id, "😮‍💨 Gemini está saturado ahora mismo. Prueba otra vez en unos minutos.")
            elif codigo == 429:
                enviar(chat_id, "⏳ Se ha agotado la cuota gratuita de Gemini por ahora. Prueba más tarde.")
            else:
                enviar(chat_id, "⚠️ Algo ha fallado. Prueba otra vez en un momento.")


# ---------------- Acceso privado ----------------
def solo_admin(vista):
    """Pide usuario y contraseña (ADMIN_USER / ADMIN_PASSWORD) antes de abrir la página."""
    @functools.wraps(vista)
    def envoltorio(*args, **kwargs):
        if not ADMIN_PASSWORD:
            return "🔒 Página desactivada: define ADMIN_PASSWORD en Vercel.", 403
        auth = request.authorization
        if (not auth
                or not hmac.compare_digest(auth.username or "", ADMIN_USER)
                or not hmac.compare_digest(auth.password or "", ADMIN_PASSWORD)):
            return Response("🔒 Acceso restringido", 401,
                            {"WWW-Authenticate": 'Basic realm="Bot entrenador", charset="UTF-8"'})
        return vista(*args, **kwargs)
    return envoltorio


# ---------------- Rutas web ----------------
@app.get("/")
def salud():
    return "ok", 200


@app.get("/webhookinfo")
@solo_admin
def webhookinfo():
    """Estado de la conexión con Telegram (equivale a getWebhookInfo, sin exponer el token)."""
    r = requests.get(f"{API}/getWebhookInfo", timeout=20).json()
    if not r.get("ok"):
        return f"❌ Error de Telegram: {r.get('description')}", 500
    i = r["result"]

    def fecha(ts):
        return datetime.fromtimestamp(ts, timezone.utc).astimezone(TZ).strftime("%d/%m/%Y %H:%M:%S") if ts else "—"

    lineas = [
        "Estado del bot de Telegram",
        "",
        f"Conectado:              {'✅ sí' if i.get('url') else '❌ no (abre /setup)'}",
        f"URL del webhook:        {i.get('url') or '—'}",
        f"Mensajes pendientes:    {i.get('pending_update_count', 0)}",
        f"Último error:           {i.get('last_error_message') or 'ninguno ✅'}",
        f"Fecha último error:     {fecha(i.get('last_error_date'))}",
        f"Usa clave secreta:      {'sí' if WEBHOOK_SECRET else 'no (recomendado poner WEBHOOK_SECRET)'}",
        f"Tipos de mensaje:       {', '.join(i.get('allowed_updates', [])) or 'todos'}",
        f"Conexiones máximas:     {i.get('max_connections', '—')}",
        f"IP:                     {i.get('ip_address', '—')}",
    ]
    return Response("\n".join(lineas), 200, {"Content-Type": "text/plain; charset=utf-8"})


@app.get("/setup")
@solo_admin
def setup():
    """Abre https://TU-PROYECTO.vercel.app/setup una vez para conectar el bot con Telegram."""
    url = request.url_root.replace("http://", "https://").rstrip("/") + "/webhook"
    datos = {"url": url, "allowed_updates": ["message"], "drop_pending_updates": True}
    if WEBHOOK_SECRET:
        datos["secret_token"] = WEBHOOK_SECRET
    r = requests.post(f"{API}/setWebhook", json=datos, timeout=20).json()
    if r.get("ok"):
        c = requests.post(f"{API}/setMyCommands", json={"commands": COMANDOS}, timeout=20).json()
        menu = "✅ Menú de comandos registrado" if c.get("ok") else f"⚠️ Menú no registrado: {c.get('description')}"
        return f"✅ Bot conectado. Telegram enviará los mensajes a {url}\n{menu}", 200
    return f"❌ Error: {r.get('description')}", 500


@app.post("/webhook")
def recibir():
    if WEBHOOK_SECRET:
        recibido = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if not hmac.compare_digest(recibido, WEBHOOK_SECRET):
            return "Forbidden", 403

    update = request.get_json(silent=True) or {}
    msg = update.get("message")
    if not msg or update.get("update_id") in vistos:
        return "ok", 200
    vistos.append(update.get("update_id"))
    if not autorizado(msg.get("from", {})):
        return "ok", 200  # usuario no autorizado: se ignora
    procesar(msg)  # en Vercel se procesa antes de responder (la función se congela al terminar)
    return "ok", 200


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
