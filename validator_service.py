import html
import re
import time
import requests
from flask import Flask, request, jsonify

app = Flask(__name__)

# Ollama local model configuration
OLLAMA_URL = "http://127.0.0.1:11434/api/generate"
MODEL_NAME = "deepseek-r1:1.5b"


def clean_text_output(text: str, term: str) -> str:
    """Clean, flatten, and limit the AI response to 2–3 concise sentences."""
    text = html.unescape(text or "")
    text = re.sub(r"<think>.*?</think>", " ", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[*_`#~^]+", "", text)
    text = re.sub(r"[\r\n]+", " ", text)
    text = re.sub(r"\\u003c.*?\\u003e", " ", text)
    text = re.sub(r"\s+", " ", text).strip()

    # Remove meta/instructional phrases
    meta_patterns = [
        r"\b(alright|okay|user|assistant|instruction|they want|suppose|maybe|now|well|so,|thus|therefore)\b.*?[.?!]",
    ]
    for p in meta_patterns:
        text = re.sub(p, "", text, flags=re.IGNORECASE)

    # Keep likely definition sentences
    sentences = re.split(r'(?<=[.!?])\s+', text)
    def_sentences = [
        s for s in sentences
        if re.match(
            r'^(a|an|the|it|this|these|those|they|he|she|ai|robot|'
            + re.escape(term)
            + r')',
            s.strip(),
            re.IGNORECASE,
        )
    ]
    if not def_sentences:
        def_sentences = sentences

    # Limit to 2–3 sentences
    final_text = " ".join(def_sentences[:3]).strip()
    if len(final_text) > 350:
        final_text = final_text[:350].rsplit(" ", 1)[0] + "..."

    if not final_text:
        final_text = f"'{term}' refers to a concept requiring context."

    return final_text


@app.route("/")
def home():
    return (
        "<h3>✅ Validator Service (DeepSeek local AI)</h3>"
        "<p>POST JSON {'statement': 'your text'} to /validate</p>"
    )


@app.route("/validate", methods=["POST"])
def validate():
    data = request.get_json(force=True)
    statement = (data.get("statement") or "").strip()
    if not statement:
        return jsonify({"valid": False, "info": "Empty statement"})

    try:
        # Concise, DeepSeek-safe prompt
        prompt = (
            f"Define '{statement}' in two or three formal and factual sentences. "
            f"Write only the definition text."
        )

        payload = {"model": MODEL_NAME, "prompt": prompt}

        # Safely stream bytes from Ollama
        r = requests.post(OLLAMA_URL, json=payload, stream=True, timeout=60)

        # --- NEW: byte-buffered streaming to prevent token corruption ---
        buffer = b""
        for chunk in r.iter_content(chunk_size=None):
            if chunk:
                buffer += chunk

        # Decode safely once after stream ends
        decoded = buffer.decode("utf-8", errors="ignore")

        # Extract response fragments
        matches = re.findall(r'"response":"(.*?)"', decoded)
        raw_out = "".join(matches)

        # Decode escaped unicode (\u003c etc.)
        raw_out = bytes(raw_out, "utf-8").decode("unicode_escape", errors="ignore")

        # Remove non-ASCII or garbled fragments
        raw_out = re.sub(r"[^A-Za-z0-9,.!?'\-\s]", "", raw_out)

        # Clean and format the final output
        clean_response = clean_text_output(raw_out, statement)

        return jsonify({
            "valid": True,
            "tag": f"auto_{int(time.time())}",
            "response": clean_response,
            "explain": f"Validated locally using {MODEL_NAME}"
        })

    except Exception as e:
        return jsonify({"valid": False, "info": f"Validation error: {e}"})


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, threaded=True)
