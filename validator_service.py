import html
import re
import time
import requests
from flask import Flask, request, jsonify

app = Flask(__name__)

# Ollama / Local model configuration
OLLAMA_URL = "http://127.0.0.1:11434/api/generate"
MODEL_NAME = "deepseek-r1:1.5b"


# =====================================================
# Helper: Clean AI output into a pure 3–4 line definition
# =====================================================
def clean_text_output(text: str, term: str) -> str:
    """Strictly clean and format AI output into a clear definition (no meta or planning)."""
    text = html.unescape(text or "")
    text = text.replace("\\n", " ").replace("\\", " ")

    # Remove <think> or hidden reasoning
    text = re.sub(r"<think>.*?</think>", " ", text, flags=re.DOTALL | re.IGNORECASE)

    # Remove meta-explanations (like “the user wants…” etc.)
    text = re.sub(
        r"(?i)\b("
        r"the user wants|i should|let's|perhaps|we need|then i'll|first,|it's crucial|important to note|"
        r"they also mention|definition should|thinking process|planning|reasoning|"
        r"three to four lines|they specified|you asked me|okay|hmm|alright|now|i need to|i will"
        r")\b.*?[.?!]",
        "",
        text,
    )

    # Remove markdown, quotes, junk characters
    text = re.sub(r"[*_`#~^\"{}\\]+", "", text)
    text = re.sub(r"\s+", " ", text).strip()

    # Extract candidate sentences that look like definitions
    sentences = re.split(r'(?<=[.!?])\s+', text)
    definition_sentences = [
        s for s in sentences
        if re.match(rf"^(a|an|the|it|this|these|those|they|he|she|{re.escape(term)})", s.strip(), re.IGNORECASE)
    ]

    if not definition_sentences:
        definition_sentences = sentences

    clean_def = " ".join(definition_sentences[:4]).strip()

    # Truncate to a safe readable limit (~3–4 lines)
    if len(clean_def.split()) > 80:
        clean_def = " ".join(clean_def.split()[:80]) + "."

    # Fallback for empty or broken text
    if not clean_def or len(clean_def.split()) < 5:
        clean_def = f"{term.capitalize()} refers to a concept or process that needs more context."

    # Ensure it ends with a period
    if not clean_def.endswith("."):
        clean_def += "."

    return clean_def


# =====================================================
# Flask Routes
# =====================================================
@app.route("/")
def home():
    return (
        "<h3>✅ Validator Service (DeepSeek Local AI)</h3>"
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
            f"You are a formal educational dictionary. "
            f"Provide a clear, 3–4 line definition of '{statement}' only. "
            f"Do NOT include reasoning, planning, or self-reference. "
            f"Only the clean definition sentences themselves — no meta explanations."
        )

        payload = {"model": MODEL_NAME, "prompt": prompt}

        # Request model output
        r = requests.post(OLLAMA_URL, json=payload, stream=True, timeout=60)
        buffer = b""
        for chunk in r.iter_content(chunk_size=None):
            if chunk:
                buffer += chunk

        decoded = buffer.decode("utf-8", errors="ignore")

        # Extract response fragments safely
        matches = re.findall(r'"response":"(.*?)"', decoded)
        raw_out = "".join(matches)
        raw_out = bytes(raw_out, "utf-8").decode("unicode_escape", errors="ignore")

        # Clean garbled text
        raw_out = re.sub(r"[^A-Za-z0-9,.!?'\-\s]", "", raw_out)

        # Produce final cleaned response
        clean_response = clean_text_output(raw_out, statement)

        return jsonify({
            "valid": True,
            "tag": f"auto_{int(time.time())}",
            "response": clean_response,
            "explain": f"Validated locally using {MODEL_NAME}"
        })

    except Exception as e:
        print("[❌ ERROR]", e)
        return jsonify({"valid": False, "info": f"Validation error: {e}"})


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, threaded=True)
