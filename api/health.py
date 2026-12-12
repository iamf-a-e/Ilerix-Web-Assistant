import os

from flask import Flask, jsonify
from flask_cors import CORS

app = Flask(__name__)
CORS(app, origins=os.environ.get("ALLOWED_ORIGINS", "*").split(","))


@app.route("/", defaults={"path": ""})
@app.route("/<path:path>")
def health(path=""):
    return jsonify(ok=True, model_configured=bool(os.environ.get("SPACE_URL")))
