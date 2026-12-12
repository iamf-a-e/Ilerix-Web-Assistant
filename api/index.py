import base64
import json
import os
import re

import requests
from flask import Flask, Response, jsonify, request
from flask_cors import CORS

app = Flask(__name__)
CORS(app, origins=os.environ.get("ALLOWED_ORIGINS", "*").split(","))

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
    """Accepts a data URL like data:image/jpeg;base64,.... Returns (bytes, mime) or None."""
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


STATUS_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Ilerix Chat API</title>
<style>
  body{margin:0;min-height:100vh;display:grid;place-items:center;background:#fdf3e3;color:#061226;font:16px/1.6 system-ui,-apple-system,"Segoe UI",sans-serif}
  main{width:min(460px,calc(100vw - 40px));background:#fffbf3;border-radius:28px;padding:34px;box-shadow:0 0 0 1px #e8d7bb,0 30px 60px -30px rgba(6,18,38,.4)}
  h1{margin:0 0 4px;font-size:28px;letter-spacing:-.03em}
  p{margin:0 0 22px;color:#55627a}
  .row{display:flex;justify-content:space-between;align-items:center;padding:14px 0;border-top:1px solid #e8d7bb}
  .pill{font-size:13px;font-weight:600;padding:5px 12px;border-radius:999px;background:#3da93a;color:#fff}
  .pill.warn{background:#f97316}
  .pill.off{background:#d4c5aa;color:#061226}
  small{display:block;margin-top:22px;color:#55627a}
  a{color:#061226}
</style>
</head>
<body>
<main>
  <h1>Ilerix Chat API</h1>
  <p>Deployment successful. The backend is running.</p>
  <div class="row"><span>Backend</span><span class="pill">Online</span></div>
  <div class="row"><span>Model server address</span><span class="pill __CONFIG_CLASS__">__CONFIG_TEXT__</span></div>
  <div class="row"><span>Model</span><span class="pill off" id="model">Checking...</span></div>
  <small>Endpoints: <a href="/api/health">/api/health</a>, <a href="/api/warm">/api/warm</a>, and POST /api/chat</small>
</main>
<script>
  fetch("/api/warm").then(function(r){return r.json()}).then(function(d){
    var el=document.getElementById("model");
    el.textContent=d.ready?"Ready":"Waking up";
    el.className="pill"+(d.ready?"":" warn");
  }).catch(function(){document.getElementById("model").textContent="Unknown"});
</script>
</body>
</html>"""


@app.route("/", methods=["GET"])
def status_page():
    page = STATUS_PAGE.replace("__CONFIG_TEXT__", "Configured" if SPACE_URL else "Not set")
    page = page.replace("__CONFIG_CLASS__", "" if SPACE_URL else "warn")
    return Response(page, mimetype="text/html")


@app.route("/favicon.ico", methods=["GET"])
def favicon():
    return "", 204


@app.route("/api/health", methods=["GET"])
def health():
    return jsonify(ok=True, model_configured=bool(SPACE_URL))


@app.route("/api/warm", methods=["GET"])
def warm():
    """Wake a sleeping Space and report whether it is ready."""
    try:
        gradio_prefix()
        return jsonify(ready=True)
    except Exception:
        return jsonify(ready=False)


@app.route("/api/chat", methods=["POST", "OPTIONS"])
def chat():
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
        return jsonify(error="model_unavailable"), 502

    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    needs_human = "[[HUMAN]]" in text
    text = text.replace("[[HUMAN]]", "").strip()
    return jsonify(response=text or "Sorry, I couldn't answer that.", needs_human=needs_human)
