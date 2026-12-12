import base64
import json
import os
import re

import requests
from flask import Flask, jsonify, request

app = Flask(__name__)

# ---------- CORS (manual, no flask-cors needed) ----------
ALLOWED = [
    o.strip().rstrip("/")
    for o in os.environ.get("ALLOWED_ORIGINS", "*").split(",")
    if o.strip()
]


def origin_allowed(origin):
    return "*" in ALLOWED or origin in ALLOWED


@app.before_request
def handle_preflight():
    if request.method == "OPTIONS":
        return "", 204  # after_request below adds the CORS headers


@app.after_request
def add_cors(resp):
    origin = request.headers.get("Origin", "")
    if origin and origin_allowed(origin):
        resp.headers["Access-Control-Allow-Origin"] = origin
        resp.headers["Vary"] = "Origin"
        resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
        resp.headers["Access-Control-Max-Age"] = "86400"
    return resp


@app.errorhandler(Exception)
def on_error(e):
    # Keeps CORS headers on crashes so the browser shows the real error
    app.logger.exception(e)
    return jsonify(error="server_error"), 500


# ---------- Config ----------
SPACE_URL = os.environ.get("SPACE_URL", "").rstrip("/")
HF_TOKEN = os.environ.get("HF_TOKEN", "")
MAX_IMAGE_BYTES = 3 * 1024 * 1024  # Vercel limits request bodies to about 4.5 MB
IMAGE_TYPES = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}


class Warming(Exception):
    pass


def auth_headers(json_body=True):
    h = {}
    if json_body:
        h["Content-Type"] = "application/json"
    if HF_TOKEN:
        h["Authorization"] = "Bearer " + HF_TOKEN
    return h


def clean_history(raw):
    out = []
    for m in (raw or [])[-9:]:
        if not isinstance(m, dict):
            continue
        role = "assistant" if m.get("role") == "assistant" else "user"
        text = " ".join(str(m.get("content", ""))[:1000].split())
        if not text:
            continue
        if out and out[-1]["role"] == role:
            out[-1]["content"] += " " + text
        else:
            out.append({"role": role, "content": text})
    while out and out[0]["role"] != "user":
        out.pop(0)
    return out


def transcript(history):
    return "\n".join(
        ("Ilerix: " if m["role"] == "assistant" else "Visitor: ") + m["content"]
        for m in clean_history(history)
    )


def decode_image(data_url):
    """Accepts a data URL like data:image/jpeg;base64,.... Returns (bytes, mime)."""
    m = re.match(r"^data:(image/[a-z+]+);base64,(.+)$", str(data_url or ""), flags=re.S)
    if not m or m.group(1) not in IMAGE_TYPES:
        raise ValueError("unsupported image")
    raw = base64.b64decode(m.group(2), validate=False)
    if len(raw) > MAX_IMAGE_BYTES:
        raise ValueError("image too large")
    return raw, m.group(1)


def gradio_prefix():
    for prefix in ("/gradio_api", ""):
        r = requests.get(SPACE_URL + prefix + "/info", headers=auth_headers(False), timeout=10)
        if r.status_code == 200 and "application/json" in r.headers.get("content-type", ""):
            return prefix
    raise Warming()


def call_space(message, image, history):
    """Call the Gradio /chat endpoint on the Space with text and/or one image."""
    prefix = gradio_prefix()

    file_data = None
    if image:
        raw, mime = image
        up = requests.post(
            SPACE_URL + prefix + "/upload",
            headers=auth_headers(False),
            files={"files": ("image." + IMAGE_TYPES[mime], raw, mime)},
            timeout=30,
        )
        up.raise_for_status()
        file_data = {"path": up.json()[0], "meta": {"_type": "gradio.FileData"}}

    body = {"data": [message, file_data, transcript(history)]}
    r = requests.post(SPACE_URL + prefix + "/call/chat", headers=auth_headers(), json=body, timeout=30)
    if r.status_code in (502, 503):
        raise Warming()
    r.raise_for_status()
    event_id = r.json()["event_id"]

    s = requests.get(SPACE_URL + prefix + "/call/chat/" + event_id, headers=auth_headers(), timeout=55)
    event, result = None, None
    for line in s.text.splitlines():
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            if event == "complete":
                result = json.loads(line[5:].strip())
            elif event == "error":
                raise RuntimeError("model error")
    if not result:
        raise RuntimeError("empty result")
    return str(result[0])


@app.route("/", defaults={"path": ""}, methods=["POST", "OPTIONS"])
@app.route("/<path:path>", methods=["POST", "OPTIONS"])
def chat(path=""):
    data = request.get_json(silent=True) or {}
    message = str(data.get("message", "")).strip()[:1000]
    image = None
    if data.get("image"):
        try:
            image = decode_image(data["image"])
        except Exception:
            return jsonify(error="invalid_image"), 400
    if not message and not image:
        return jsonify(error="empty message"), 400
    if not SPACE_URL:
        return jsonify(error="model server not configured"), 500

    try:
        text = call_space(message, image, data.get("history"))
    except Warming:
        return jsonify(error="warming_up"), 503
    except requests.exceptions.Timeout:
        return jsonify(error="timeout"), 504
    except Exception:
        app.logger.exception("space call failed")
        return jsonify(error="model_unavailable"), 502

    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    needs_human = "[[HUMAN]]" in text
    text = text.replace("[[HUMAN]]", "").strip()
    return jsonify(response=text or "Sorry, I couldn't answer that.", needs_human=needs_human)
