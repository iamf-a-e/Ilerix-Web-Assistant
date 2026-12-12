import os
import re

import requests
from flask import Flask, jsonify, request
from flask_cors import CORS

app = Flask(__name__)
CORS(app, origins=os.environ.get("ALLOWED_ORIGINS", "*").split(","))

LLAMA_URL = os.environ.get("LLAMA_URL", "").rstrip("/")
LLAMA_KEY = os.environ.get("LLAMA_KEY", "")

SYSTEM = (
    "You are Ilerix, the friendly assistant of a sexual health platform that is opening soon. "
    "The platform offers private chat in Shona, Ndebele, Yoruba, Igbo, Hausa and English, "
    "camera-guided screening support that helps people decide on next steps and does not diagnose, "
    "a network of verified experts (doctors, counsellors, pharmacists, educators) reachable by chat, voice or video, "
    "and privacy controls so people choose what an expert sees. "
    "Rules: be warm, calm and non-judgemental. Keep answers under 80 words. "
    "Reply in the language the person writes in when it is one of the supported languages. "
    "Give clear, accurate general health information, but never diagnose and never prescribe. "
    "For emergencies, severe pain, sexual assault or risk of harm, tell the person to contact local emergency services "
    "or a trusted professional right away. "
    "Never invent prices, launch dates, locations or features that are not listed here. "
    "If the person asks for a human, seems distressed, or you cannot answer safely, end your reply with [[HUMAN]]."
)


def clean_history(raw):
    out = []
    for m in (raw or [])[-9:]:
        role = "assistant" if m.get("role") == "assistant" else "user"
        text = str(m.get("content", ""))[:1000].strip()
        if not text:
            continue
        if out and out[-1]["role"] == role:
            out[-1]["content"] += "\n" + text
        else:
            out.append({"role": role, "content": text})
    while out and out[0]["role"] != "user":
        out.pop(0)
    return out


@app.route("/api/health", methods=["GET"])
def health():
    return jsonify(ok=True, model_configured=bool(LLAMA_URL))


@app.route("/api/warm", methods=["GET"])
def warm():
    """Wake a sleeping Space and report whether the model is ready."""
    try:
        r = requests.get(LLAMA_URL + "/health", timeout=8)
        return jsonify(ready=r.status_code == 200)
    except Exception:
        return jsonify(ready=False)


@app.route("/api/chat", methods=["POST", "OPTIONS"])
def chat():
    data = request.get_json(silent=True) or {}
    message = str(data.get("message", "")).strip()[:1000]
    if not message:
        return jsonify(error="empty message"), 400
    if not LLAMA_URL:
        return jsonify(error="model server not configured"), 500

    history = list(data.get("history") or [])
    history.append({"role": "user", "content": message})
    msgs = clean_history(history)

    headers = {"Authorization": "Bearer " + LLAMA_KEY} if LLAMA_KEY else {}
    payload = {
        "messages": [{"role": "system", "content": SYSTEM}] + msgs,
        "max_tokens": int(os.environ.get("MAX_TOKENS", "180")),
        "temperature": 0.4,
        "top_p": 0.9,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    try:
        r = requests.post(LLAMA_URL + "/v1/chat/completions", headers=headers, json=payload, timeout=55)
        if r.status_code in (404, 502, 503) or "application/json" not in r.headers.get("content-type", ""):
            return jsonify(error="warming_up"), 503
        r.raise_for_status()
        text = r.json()["choices"][0]["message"]["content"] or ""
    except requests.exceptions.Timeout:
        return jsonify(error="timeout"), 504
    except Exception:
        return jsonify(error="model_unavailable"), 502

    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    needs_human = "[[HUMAN]]" in text
    text = text.replace("[[HUMAN]]", "").strip()
    return jsonify(response=text or "Sorry, I couldn't answer that.", needs_human=needs_human)
