from flask import Flask, render_template, request, jsonify, session, redirect, url_for
import os, re, json, queue, sqlite3, requests, threading, time
from datetime import datetime, timedelta
import speech_recognition as sr
import pyttsx3
from werkzeug.security import generate_password_hash, check_password_hash

# ----------------- Config -----------------
app = Flask(__name__)
app.secret_key = "super_secret_key_123"  # change this in production
DB_FILENAME = "chatbot.db"
KB_FILENAME = "knowledge.json"
VALIDATION_URL = "http://127.0.0.1:5000/validate"
PING_URL = "https://www.google.com/"
DEBUG = True

# ----------------- MiniBot -----------------
class MiniBot:
    def __init__(self, db_path, kb_path):
        self.db_path = db_path
        self.kb_path = kb_path
        self.kb = self.load_kb()

    def load_kb(self):
        if os.path.exists(self.kb_path):
            with open(self.kb_path, "r", encoding="utf-8") as f:
                return json.load(f)
        return {"intents": []}

bot = MiniBot(DB_FILENAME, KB_FILENAME)
def get_conn():
    conn = sqlite3.connect(DB_FILENAME, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


# ----------------- Auto Fix for Missing Columns -----------------
def ensure_schema_updated():
    conn = get_conn()
    c = conn.cursor()

    try:
        c.execute("ALTER TABLE interactions ADD COLUMN user_id INTEGER")
        print("[DB MIGRATION] Added user_id column to interactions table.")
    except sqlite3.OperationalError:
        pass

    try:
        c.execute("ALTER TABLE bucket ADD COLUMN user_id INTEGER")
        print("[DB MIGRATION] Added user_id column to bucket table.")
    except sqlite3.OperationalError:
        pass

    conn.commit()
    conn.close()

ensure_schema_updated()

# ----------------- Utilities -----------------
def now_iso(): return datetime.utcnow().isoformat() + "Z"

def normalize_text(s): return re.sub(r"[^a-z0-9\s']", " ", s.lower().strip())

def is_online():
    try:
        requests.get(PING_URL, timeout=3)
        return True
    except:
        return False

def get_conn():
    conn = sqlite3.connect(DB_FILENAME, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn

# ----------------- Database -----------------
def init_db():
    conn = get_conn()
    c = conn.cursor()

    c.execute("""CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE,
        email TEXT UNIQUE,
        password_hash TEXT
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS interactions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        timestamp TEXT,
        user_text TEXT,
        bot_response TEXT,
        speech INTEGER DEFAULT 0,
        validated INTEGER DEFAULT 0,
        validation_result TEXT,
        FOREIGN KEY (user_id) REFERENCES users(id)
    )""")

    c.execute("""CREATE TABLE IF NOT EXISTS bucket (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        timestamp TEXT,
        statement TEXT,
        validated INTEGER DEFAULT 0,
        validation_result TEXT,
        FOREIGN KEY (user_id) REFERENCES users(id)
    )""")

    conn.commit()
    conn.close()

init_db()

# ----------------- Knowledge Base -----------------
class KnowledgeBase:
    def __init__(self, path=KB_FILENAME):
        self.path = path
        self.intents = []
        self.load()

    def load(self):
        if os.path.exists(self.path):
            with open(self.path, "r", encoding="utf-8") as f:
                self.intents = json.load(f).get("intents", [])
        else:
            self.intents = []

    def save(self):
        with open(self.path, "w", encoding="utf-8") as f:
            json.dump({"intents": self.intents}, f, indent=2)

    def find_best(self, text):
        text_tokens = set(normalize_text(text).split())
        best, best_score = None, 0.0
        for i in self.intents:
            for p in i.get("patterns", []):
                p_tokens = set(normalize_text(p).split())
                score = len(text_tokens & p_tokens) / max(len(p_tokens), 1)
                if score > best_score:
                    best, best_score = i, score
        return best if best_score >= 0.2 else None

    def add(self, tag, statement, response, explain=""):
        existing = next((x for x in self.intents if x["tag"] == tag), None)
        if existing:
            existing["patterns"].append(statement)
        else:
            self.intents.append({
                "tag": tag, "patterns": [statement],
                "response": response, "explain": explain
            })
        self.save()

kb = KnowledgeBase()

# ----------------- Speech Recognition -----------------
def recognize_speech():
    recognizer = sr.Recognizer()
    with sr.Microphone() as source:
        print("[🎤] Listening...")
        audio = recognizer.listen(source, timeout=6, phrase_time_limit=10)
        try:
            text = recognizer.recognize_google(audio)
            print(f"[✅] Recognized: {text}")
            return text
        except Exception as e:
            print("[Speech ERROR]", e)
            return None

# ----------------- TTS (Thread-Safe) -----------------
tts_engine = pyttsx3.init()
tts_queue = queue.Queue()

def tts_worker():
    while True:
        text = tts_queue.get()
        if text is None:
            break
        try:
            tts_engine.say(text)
            tts_engine.runAndWait()
        except Exception as e:
            print("[TTS ERROR]", e)
        tts_queue.task_done()

threading.Thread(target=tts_worker, daemon=True).start()

def speak_offline(text):
    tts_queue.put(text)

# ----------------- Bot Logic -----------------
def respond(user_text, speech=False):
    user_id = session.get("user_id")
    conn = get_conn()
    c = conn.cursor()
    intent = kb.find_best(user_text)

    if intent:
        reply = intent["response"]
        c.execute("""INSERT INTO interactions
                     (user_id, timestamp, user_text, bot_response, speech, validated, validation_result)
                     VALUES (?,?,?,?,?,?,?)""",
                  (user_id, now_iso(), user_text, reply, int(speech), 1, json.dumps({"known": True})))
        conn.commit()
        conn.close()
        return reply

    reply = "I don't know that yet — let's learn it together!"
    c.execute("""INSERT INTO interactions
                 (user_id, timestamp, user_text, bot_response, speech, validated, validation_result)
                 VALUES (?,?,?,?,?,?,?)""",
              (user_id, now_iso(), user_text, reply, int(speech), 0, ""))
    c.execute("INSERT INTO bucket (user_id, timestamp, statement, validated, validation_result) VALUES (?,?,?,?,?)",
              (user_id, now_iso(), user_text, 0, ""))
    conn.commit()

    if is_online():
        try:
            res = requests.post(VALIDATION_URL, json={"statement": user_text}, timeout=60)
            data = res.json()
            if data.get("valid"):
                kb.add(data["tag"], user_text, data["response"], data.get("explain", ""))
        except Exception as e:
            print("[VALIDATION ERROR]", e)
    conn.close()
    return reply


# ----------------- Auth Routes -----------------
@app.route("/signup", methods=["POST"])
def signup():
    username = request.form.get("username")
    email = request.form.get("email")
    password = request.form.get("password")

    if not (username and email and password):
        return jsonify({"error": "All fields are required"}), 400

    conn = get_conn()
    c = conn.cursor()
    try:
        c.execute("INSERT INTO users (username, email, password_hash) VALUES (?, ?, ?)",
                  (username, email, generate_password_hash(password)))
        conn.commit()
        conn.close()
        return jsonify({"success": True, "message": "Signup successful! Please log in."})
    except sqlite3.IntegrityError:
        conn.close()
        return jsonify({"error": "Username or email already exists"}), 400


@app.route("/login", methods=["POST"])
def login():
    email = request.form.get("email")
    password = request.form.get("password")

    conn = get_conn()
    c = conn.cursor()
    c.execute("SELECT * FROM users WHERE email=?", (email,))
    user = c.fetchone()
    conn.close()

    if user and check_password_hash(user["password_hash"], password):
        session["user_id"] = user["id"]
        session["username"] = user["username"]
        return jsonify({"success": True, "message": "Login successful!"})
    else:
        return jsonify({"error": "Invalid email or password"}), 401


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return jsonify({"success": True, "message": "Logged out"})

# ----------------- Flask Routes -----------------
@app.before_request
def require_login():
    # Allow open access to these routes
    open_routes = {"login", "signup", "static"}

    # Some routes like favicon or None endpoints should be ignored too
    if request.endpoint is None or request.endpoint in open_routes:
        return

    # If not logged in, redirect to the SPA base (which handles showing login)
    if not session.get("user_id"):
        # Instead of redirecting to /login (which doesn't exist as page)
        # just render the SPA with login section active
        return render_template("base.html")


@app.route("/")
def home():
    return render_template("base.html", username=session.get("username", "User"))

@app.route("/learn")
def learn():
    return jsonify({"intents": kb.intents})

@app.route("/practice", methods=["POST"])
def practice():
    text = request.form.get("user_input", "")
    bot_reply = respond(text)
    return jsonify({"bot_reply": bot_reply})

@app.route("/progress")
def progress():
    user_id = session.get("user_id")
    c = get_conn().cursor()
    c.execute("SELECT user_text, bot_response FROM interactions WHERE user_id=? ORDER BY id DESC LIMIT 20", (user_id,))
    rows = [{"user_text": r[0], "bot_response": r[1]} for r in c.fetchall()]
    return jsonify({"history": rows})

@app.route("/voice", methods=["POST"])
def voice():
    text = recognize_speech()
    if not text:
        return jsonify({"error": "Could not recognize speech."})
    reply = respond(text, speech=True)
    speak_offline(reply)
    return jsonify({"user_text": text, "bot_reply": reply})

@app.route("/text", methods=["POST"])
def text():
    user_text = request.form.get("user_input", "")
    reply = respond(user_text, speech=False)
    speak_offline(reply)
    return jsonify({"user_text": user_text, "bot_reply": reply})


if __name__ == "__main__":
    app.run(debug=True, port=8000)
