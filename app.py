"""
Bot de WhatsApp - Entrenador personal con IA
Lee tu plan de entrenamiento de Google Sheets, entiende texto y capturas
de actividades (Strava, Garmin...) y responde con Gemini.

Versión para Vercel.
"""
import os
import hmac
import hashlib
import threading
import collections
from datetime import datetime
from zoneinfo import ZoneInfo

import requests
from flask import Flask, request
from google import genai
from google.genai import types

# ---------------- Configuración (variables de entorno) ----------------
WA_TOKEN = os.environ["WHATSAPP_TOKEN"]            # token de acceso de Meta
PHONE_NUMBER_ID = os.environ["PHONE_NUMBER_ID"]    # ID del número del bot (panel de Meta)
# Opcional: lista de números permitidos separados por comas (sin +). Vacío = responde a cualquiera.
ALLOWED_NUMBERS = {n.strip().lstrip("+") for n in os.environ.get("ALLOWED_NUMBERS", "").split(",") if n.strip()}
SHEET_CSV_URLS = [u.strip() for u in os.environ["SHEET_CSV_URLS"].split(",") if u.strip()]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-flash-latest")
GRAPH_VERSION = os.environ.get("GRAPH_VERSION", "v23.0")  # pon la que salga en tu panel de Meta
APP_SECRET = os.environ.get("APP_SECRET", "")      # recomendado: verifica que los mensajes vienen de Meta

TZ = ZoneInfo("Europe/Madrid")
GRAPH = f"https://graph.facebook.com/{GRAPH_VERSION}"
HEADERS_WA = {"Authorization": f"Bearer {WA_TOKEN}"}

client = genai.Client(api_key=GEMINI_API_KEY)
app = Flask(__name__)

historiales = collections.defaultdict(lambda: collections.deque(maxlen=12))  # memoria corta por número (en Vercel se pierde al reciclarse)
vistos = collections.deque(maxlen=300)     # evita responder dos veces al mismo mensaje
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
- Respuestas cortas, aptas para WhatsApp (máximo unas 10 líneas, sin tablas).
- Si menciono dolor o posible lesión, recomienda parar y consultar a un profesional."""


# ---------------- WhatsApp ----------------
def enviar(destino: str, texto: str):
    for i in range(0, len(texto), 4000):  # límite de WhatsApp ~4096 caracteres
        r = requests.post(
            f"{GRAPH}/{PHONE_NUMBER_ID}/messages",
            headers=HEADERS_WA,
            json={
                "messaging_product": "whatsapp",
                "to": destino,
                "type": "text",
                "text": {"body": texto[i:i + 4000]},
            },
            timeout=20,
        )
        if r.status_code >= 300:
            print("Error enviando:", r.status_code, r.text)


def descargar_media(media_id: str):
    info = requests.get(f"{GRAPH}/{media_id}", headers=HEADERS_WA, timeout=20).json()
    r = requests.get(info["url"], headers=HEADERS_WA, timeout=30)
    r.raise_for_status()
    return r.content, info.get("mime_type", "image/jpeg")


# ---------------- IA ----------------
def preguntar_ia(numero: str, texto: str, imagen: bytes | None = None, mime: str | None = None) -> str:
    historial = historiales[numero]
    contents = [
        types.Content(role=rol, parts=[types.Part(text=t)]) for rol, t in list(historial)
    ]
    partes = []
    if imagen:
        partes.append(types.Part.from_bytes(data=imagen, mime_type=mime))
    partes.append(types.Part(text=texto or "Analiza esta actividad y compárala con lo que tenía planificado."))
    contents.append(types.Content(role="user", parts=partes))

    resp = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=contents,
        config=types.GenerateContentConfig(system_instruction=instrucciones_sistema()),
    )
    respuesta = (resp.text or "No he podido generar respuesta.").strip()

    historial.append(("user", ("[Captura de actividad] " if imagen else "") + (texto or "")))
    historial.append(("model", respuesta))
    return respuesta


def procesar(msg: dict):
    numero = msg["from"]  # se responde siempre a quien escribe
    with lock:
        try:
            tipo = msg.get("type")
            imagen = mime = None
            if tipo == "text":
                texto = msg["text"]["body"]
            elif tipo == "image":
                imagen, mime = descargar_media(msg["image"]["id"])
                texto = msg["image"].get("caption", "")
            else:
                enviar(numero, "De momento entiendo texto y capturas de pantalla 📸")
                return

            if texto.strip().lower() in ("reset", "/reset"):
                historiales[numero].clear()
                enviar(numero, "Conversación reiniciada ✅")
                return

            enviar(numero, preguntar_ia(numero, texto, imagen, mime))
        except Exception as e:
            print("Error procesando:", repr(e))
            enviar(numero, "⚠️ Algo ha fallado. Prueba otra vez en un momento.")


# ---------------- Rutas web ----------------
@app.get("/")
def salud():
    return "ok", 200


@app.get("/webhook")
def verificar():
    # Sin verify token: se acepta cualquier verificación de Meta.
    # La seguridad real la da APP_SECRET, que comprueba la firma de cada mensaje.
    if request.args.get("hub.mode") == "subscribe":
        return request.args.get("hub.challenge", ""), 200
    return "Forbidden", 403


@app.post("/webhook")
def recibir():
    if APP_SECRET:
        firma = request.headers.get("X-Hub-Signature-256", "")
        esperada = "sha256=" + hmac.new(APP_SECRET.encode(), request.get_data(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(firma, esperada):
            return "Forbidden", 403

    data = request.get_json(silent=True) or {}
    for entry in data.get("entry", []):
        for change in entry.get("changes", []):
            for msg in change.get("value", {}).get("messages", []):
                if msg.get("id") in vistos:
                    continue  # nunca responder dos veces al mismo mensaje
                if ALLOWED_NUMBERS and msg.get("from") not in ALLOWED_NUMBERS:
                    continue  # número no autorizado
                vistos.append(msg["id"])
                procesar(msg)  # en Vercel se procesa antes de responder (la función se congela al terminar)
    return "ok", 200


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
