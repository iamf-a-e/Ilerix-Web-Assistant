import os

import requests
from flask import Flask, jsonify
from flask_cors import CORS

app = Flask(__name__)
CORS(app, origins=os.environ.get("ALLOWED_ORIGINS", "*").split(","))

SPACE_URL = os.environ.get("SPACE_URL", "").rstrip("/")
HF_TOKEN = os.environ.get("HF_TOKEN", "")


@app.route("/", defaults={"path": ""})
@app.route("/<path:path>")
def warm(path=""):
    """Wake a sleeping Space and report whether it is ready."""
    headers = {"Authorization": "Bearer " + HF_TOKEN} if HF_TOKEN else {}
    try:
        for prefix in ("/gradio_api", ""):
            r = requests.get(SPACE_URL + prefix + "/info", headers=headers, timeout=10)
            if r.status_code == 200 and "application/json" in r.headers.get("content-type", ""):
                return jsonify(ready=True)
    except Exception:
        pass
    return jsonify(ready=False)
