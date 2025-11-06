
from typing import Optional
import json
import os
import re
import sqlite3
import time
import threading
import tempfile
from datetime import datetime
import tkinter as tk
from tkinter import scrolledtext, messagebox, Menu, filedialog, simpledialog

# ------------------- Runtime ffmpeg PATH patch (edit if needed) -------------------
# Update this to the ffmpeg bin directory you have downloaded.
_ffmpeg_bin = r"C:\Users\kusum\Downloads\ffmpeg-8.0-essentials_build (1)\ffmpeg-8.0-essentials_build\bin"
if os.path.isdir(_ffmpeg_bin):
    # Prepend so whisper/ffmpeg subprocesses can find ffmpeg in this process
    os.environ["PATH"] = _ffmpeg_bin + os.pathsep + os.environ.get("PATH", "")
# -------------------------------------------------------------------------------

# ---------- Optional dependencies ----------
try:
    import speech_recognition as sr  # type: ignore
    SPEECHRECOG_AVAILABLE = True
except Exception:
    sr = None  # type: ignore
    SPEECHRECOG_AVAILABLE = False

try:
    import whisper  # type: ignore
    WHISPER_AVAILABLE = True
except Exception:
    whisper = None  # type: ignore
    WHISPER_AVAILABLE = False

try:
    import requests  # type: ignore
    REQUESTS_AVAILABLE = True
except Exception:
    requests = None  # type: ignore
    REQUESTS_AVAILABLE = False

try:
    import pyttsx3  # type: ignore
    PYTTSX3_AVAILABLE = True
except Exception:
    pyttsx3 = None  # type: ignore
    PYTTSX3_AVAILABLE = False

# ---------- Whisper lazy model loader ----------
WHISPER_MODEL_NAME = os.getenv("WHISPER_MODEL", "small")
_whisper_model = None
_whisper_model_lock = threading.Lock()

def load_whisper_model():
    global _whisper_model
    if _whisper_model is not None:
        return _whisper_model
    if not WHISPER_AVAILABLE:
        return None
    with _whisper_model_lock:
        if _whisper_model is None:
            try:
                print(f"[WHISPER] Loading Whisper model '{WHISPER_MODEL_NAME}' (this may take a while)...")
                _whisper_model = whisper.load_model(WHISPER_MODEL_NAME)
                print(f"[WHISPER] Model '{WHISPER_MODEL_NAME}' loaded.")
            except Exception as e:
                print(f"[WHISPER ERROR] Failed to load model '{WHISPER_MODEL_NAME}': {e}")
                _whisper_model = None
    return _whisper_model

# ---------- Configuration ----------
DEBUG_KB = True
DB_FILENAME = "chatbot.db"
KB_FILENAME = "knowledge.json"  # external JSON file (user-provided)

# Read validator from env var if present (recommended) or set here directly
VALIDATION_URL = "http://127.0.0.1:5000/validate"
PING_URL = "https://www.google.com/"

# ---------- Utilities ----------
def now_iso() -> str:
    return datetime.utcnow().isoformat() + "Z"

def normalize_text(s: str) -> str:
    s = s.lower().strip()
    s = re.sub(r"[^a-z0-9\s']", " ", s)
    s = re.sub(r"\s+", " ", s)
    return s

def app_dir() -> str:
    try:
        return os.path.dirname(os.path.abspath(__file__)) or os.getcwd()
    except Exception:
        return os.getcwd()

# ---------- Database ----------
def init_db(conn: sqlite3.Connection):
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS interactions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT,
            user_text TEXT,
            bot_response TEXT,
            speech INTEGER DEFAULT 0,
            validated INTEGER DEFAULT 0,
            validation_result TEXT
        )""")
    c.execute("""
        CREATE TABLE IF NOT EXISTS bucket (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT,
            statement TEXT,
            validated INTEGER DEFAULT 0,
            validation_result TEXT
        )""")
    conn.commit()

# ---------- Knowledge base ----------
class KnowledgeBase:
    def __init__(self, path: str = KB_FILENAME):
        fixed_path = r"C:\Users\kusum\PycharmProjects\PythonProject4\chatbot2\chatbot2\knowledge.json"
        self.path = os.path.abspath(fixed_path)
        print(f"[KB INFO] Using knowledge base file at: {self.path}")
        self.intents = []
        self.DEBUG_KB = DEBUG_KB
        self._lock = threading.Lock()
        print(f"[KB INFO] Using knowledge base file at: {self.path}")
        self.load()

    def load(self):
        with self._lock:
            if os.path.exists(self.path):
                try:
                    with open(self.path, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    self.intents = data.get("intents", []) or []
                    if self.DEBUG_KB:
                        print(f"[KB DEBUG] Loaded {len(self.intents)} intents from {self.path}")
                    return
                except Exception as e:
                    print(f"[KB ERROR] Failed to load {self.path}: {e}")
                    self.intents = []
                    return
            self.intents = []
            if self.DEBUG_KB:
                print(f"[KB INFO] knowledge file not found at {self.path}. Creating empty KB in memory.")

    def save_to_file(self, path: Optional[str] = None) -> str:
        target = os.path.abspath(path or self.path)
        with self._lock:
            try:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with open(target, "w", encoding="utf-8") as f:
                    json.dump({"intents": self.intents}, f, ensure_ascii=False, indent=2)
                print(f"[KB INFO] ✅ File saved successfully at {target} with {len(self.intents)} intents")
            except Exception as e:
                print(f"[KB ERROR] ❌ Failed to save KB: {e}")
        return target

    def find_best_intent(self, text: str) -> Optional[dict]:
        text_norm = normalize_text(text)
        text_tokens = set(t for t in text_norm.split() if t)
        if self.DEBUG_KB:
            print(f"[KB DEBUG] Matching text='{text}' -> '{text_norm}' tokens={text_tokens} (intents={len(self.intents)})")
        best = None
        best_score = 0.0
        for intent in self.intents:
            patterns = intent.get("patterns", []) or []
            intent_tokens = set()
            raw_score = 0.0
            for p in patterns:
                p_norm = normalize_text(p)
                if not p_norm:
                    continue
                p_tokens = set(t for t in p_norm.split() if t)
                intent_tokens |= p_tokens
                overlap = len(text_tokens & p_tokens)
                raw_score += float(overlap)
                if p_norm and p_norm in text_norm:
                    raw_score += 1.0
                for w in p_tokens:
                    if w and (" " + w + " ") in (" " + text_norm + " "):
                        raw_score += 0.25
            normalized_score = raw_score / max(1, len(intent_tokens)) if intent_tokens else raw_score
            if self.DEBUG_KB:
                print(f"[KB DEBUG] intent={intent.get('tag')} raw={raw_score:.2f} norm={normalized_score:.3f}")
            if normalized_score > best_score:
                best_score = normalized_score
                best = intent
        threshold = 0.2
        if best and best_score >= threshold:
            if self.DEBUG_KB:
                print(f"[KB DEBUG] selected intent={best.get('tag')} score={best_score:.3f}")
            return best
        if self.DEBUG_KB:
            print(f"[KB DEBUG] no intent matched (best_score={best_score:.3f})")
        return None

    def _find_intent_by_tag(self, tag: str) -> Optional[dict]:
        for it in self.intents:
            if it.get("tag") == tag:
                return it
        return None

    def add_intent(self, intent: dict) -> dict:
        """
        Add or merge an intent into KB and persist to file.
        Returns the final intent object stored.
        """
        with self._lock:
            tag = intent.get("tag")
            if not tag:
                raise ValueError("Intent must have a tag")
            existing = self._find_intent_by_tag(tag)
            if existing:
                # merge patterns and update response/explain if provided
                pat = set(existing.get("patterns", []) or [])
                pat.update(intent.get("patterns", []) or [])
                existing["patterns"] = list(pat)
                if intent.get("response"):
                    existing["response"] = intent["response"]
                if "explain" in intent:
                    existing["explain"] = intent.get("explain", existing.get("explain", ""))
                if self.DEBUG_KB:
                    print(f"[KB DEBUG] Merged intent '{tag}' (patterns now {len(existing['patterns'])})")
                self.save_to_file(self.path)
                print(f"[KB INFO] >>> Persisted merged intent '{tag}' to {self.path}")
                return existing
            else:
                # create new
                new_intent = {
                    "tag": tag,
                    "patterns": intent.get("patterns", []) or [],
                    "response": intent.get("response", ""),
                    "explain": intent.get("explain", "")
                }
                self.intents.append(new_intent)
                if self.DEBUG_KB:
                    print(f"[KB DEBUG] Added new intent '{tag}'")

                # ✅ Always persist to absolute path immediately

                self.save_to_file(self.path)
                print(f"[KB INFO] >>> Persisted new intent '{tag}' to {self.path}")

                return new_intent

    def add_intent_from_validation(self, statement: str, result: dict) -> Optional[dict]:
        """
        Interpret a validation result and add to KB if valid.
        Expected result example:
          {"valid": true, "tag": "tag_name", "response": "...", "explain": "..."}
        Returns the added/merged intent, or None if not added.
        """
        if not isinstance(result, dict):
            print(f"[KB ERROR] Validation result not a dict: {result}")
            return None

        # accept bool True or truthy string
        valid_flag = str(result.get("valid")).strip().lower() in ("true", "1", "yes","valid","ok","approved")
        if not valid_flag:
            print(f"[KB INFO] Validation returned invalid or unknown for: {statement}")
            return None

        tag = result.get("tag") or f"auto_{int(time.time())}"
        response = result.get("response") or result.get("meaning") or ""
        explain = result.get("explain") or ""

        intent = {
            "tag": tag,
            "patterns": [statement],
            "response": response,
            "explain": explain
        }

        try:
            stored = self.add_intent(intent)
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump({"intents": self.intents}, f, ensure_ascii=False, indent=2)

            print(f"[KB INFO] ✅ Persisted validated intent '{tag}' directly to {self.path}")
            return stored

        except Exception as e:
            print(f"[KB ERROR] ❌ Failed to save validated intent '{tag}': {e}")
            return None




           # ---------- Bot logic ----------
class MiniBot:
    def __init__(self, db_path: str = DB_FILENAME, kb_path: str = KB_FILENAME):
        db_file = os.path.join(app_dir(), db_path)
        self.conn = sqlite3.connect(db_file, check_same_thread=False)
        init_db(self.conn)
        self.kb = KnowledgeBase(kb_path)
        self.kb.DEBUG_KB = DEBUG_KB
        self._bucket_lock = threading.Lock()

    def save_interaction(self, user_text: str, bot_response: str, speech: bool = False, validated: int = 0, validation_result: Optional[str] = None):
        c = self.conn.cursor()
        c.execute(
            "INSERT INTO interactions (timestamp, user_text, bot_response, speech, validated, validation_result) VALUES (?,?,?,?,?,?)",
            (now_iso(), user_text, bot_response, int(bool(speech)), validated, validation_result or "")
        )
        self.conn.commit()

    def add_to_bucket(self, statement: str):
        """
        Add a user's unknown statement to the bucket, avoiding trivial duplicates.
        """
        with self._bucket_lock:
            c = self.conn.cursor()
            # avoid adding exact duplicates that are unvalidated already
            c.execute("SELECT id FROM bucket WHERE statement=? AND validated=0", (statement,))
            if c.fetchone():
                if self.kb.DEBUG_KB:
                    print("[BUCKET] Duplicate unvalidated statement ignored.")
                return
            c.execute("INSERT INTO bucket (timestamp, statement, validated, validation_result) VALUES (?,?,?,?)",
                      (now_iso(), statement, 0, ""))
            self.conn.commit()
            if self.kb.DEBUG_KB:
                print(f"[BUCKET] Added statement to bucket: {statement!r}")

    def get_unvalidated_bucket(self):
        c = self.conn.cursor()
        c.execute("SELECT id, timestamp, statement FROM bucket WHERE validated=0")
        return c.fetchall()

    def mark_bucket_validated(self, bucket_id: int, result: dict):
        c = self.conn.cursor()
        c.execute("UPDATE bucket SET validated=1, validation_result=? WHERE id=?",
                  (json.dumps(result, ensure_ascii=False), bucket_id))
        self.conn.commit()

    def is_online(self) -> bool:
        if not REQUESTS_AVAILABLE:
            return False
        try:
            requests.get(PING_URL, timeout=3)
            return True
        except Exception:
            return False

    def validate_statement(self, statement: str) -> dict:
        if VALIDATION_URL and REQUESTS_AVAILABLE:
            try:
                resp = requests.post(VALIDATION_URL, json={"statement": statement}, timeout=60)
                resp.raise_for_status()
                data = resp.json()
                if isinstance(data, dict) and ("valid" in data):
                    return data
                return {"valid": False, "info": "Unexpected response from validation endpoint"}
            except Exception as e:
                return {"valid": False, "info": "Validation error: " + str(e)}
        return {"valid": None, "info": "No external validator configured. Marked unknown."}

    def respond(self, user_text: str, speech: bool = False) -> str:
        intent = self.kb.find_best_intent(user_text)
        if intent:
            reply = intent.get("response", "Interesting.")
            explain = intent.get("explain", "")
            bot_text = f"{reply}  (Teaching: {explain})" if explain else reply
            self.save_interaction(user_text, bot_text, speech=speech, validated=1, validation_result=json.dumps({"known": True}))
            return bot_text
        else:
            bot_text = "I don't know that yet. I'll note it and learn later. Could you tell me more?"
            self.save_interaction(user_text, bot_text, speech=speech, validated=0, validation_result="")
            self.add_to_bucket(user_text)
            if self.is_online():
                res = self.validate_statement(user_text)
                print(f"[VALIDATION] Response for '{user_text}': {res}")

                if isinstance(res, dict) and str(res.get("valid")).strip().lower() in ("true", "1", "yes", "valid",
                                                                                       "ok", "approved"):
                    added_intent = self.kb.add_intent_from_validation(user_text, res)
                    if added_intent:
                        # ✅ Immediately save to disk after learning
                        try:
                            self.kb.save_to_file(self.kb_path)

                            print(f"[KB INFO] Persisted validated intent '{added_intent.get('tag')}' to {self.kb.path}")
                        except Exception as ex:
                            print(f"[KB ERROR] Failed to persist KB after validation: {ex}")
                    else:
                        print(f"[KB WARN] add_intent_from_validation returned None for '{user_text}'")

            return bot_text

    def show_bucket(self) -> str:
        rows = self.get_unvalidated_bucket()
        if not rows:
            return "Bucket is empty."
        lines = [f"{r[0]} | {r[1]} | {r[2]}" for r in rows]
        return "\n".join(lines)

    def perform_validation_pass(self) -> dict:
        """
        Attempt to validate all unvalidated bucket statements.
        If validated successfully and marked valid=True by validator, store them into KB.
        Returns a dict summarizing results.
        """
        if not self.is_online():
            return {"ok": False, "reason": "offline"}
        rows = self.get_unvalidated_bucket()
        results = []
        for r in rows:
            bid, ts, stmt = r
            res = self.validate_statement(stmt)
            # mark as validated in DB even if invalid/unknown, store result for traceability
            try:
                self.mark_bucket_validated(bid, res)
            except Exception as e:
                print(f"[VALIDATION ERROR] Failed to mark bucket {bid}: {e}")
            added_intent = None
            # If validator claims it's valid and returned intent data, persist into KB
            if isinstance(res, dict) and str(res.get("valid")).strip().lower() in ("true", "1", "yes", "valid", "ok","approved"):
                try:
                    added_intent = self.kb.add_intent_from_validation(stmt, res)
                    self.kb.save_to_file()
                    print(f"[KB SAVE DEBUG] Force-saved KB after validation for '{stmt}'")
                except Exception as ex:
                    print(f"[KB ERROR] while adding validated statement: {ex}")
            results.append({"id": bid, "statement": stmt, "result": res, "added_intent": added_intent})
        return {"ok": True, "validated_count": len(results), "results": results}

    def recent_history(self, limit: int = 50) -> str:
        c = self.conn.cursor()
        c.execute("SELECT timestamp, user_text, bot_response, validated FROM interactions ORDER BY id DESC LIMIT ?", (limit,))
        rows = c.fetchall()
        out = [f"{r[0]} | USER: {r[1]} -> BOT: {r[2]} (validated={r[3]})" for r in rows]
        return "\n".join(out[::-1]) if out else "No history."

# ---------- TTS Manager ----------
class TTSManager:
    def __init__(self):
        self.available = PYTTSX3_AVAILABLE
        self.engine = None
        self.lock = threading.Lock()
        self.enabled = PYTTSX3_AVAILABLE
        self.voices = []
        if self.available:
            try:
                self.engine = pyttsx3.init()
                self.voices = self.engine.getProperty("voices") or []
            except Exception as e:
                print(f"[TTS] init failed: {e}")
                self.available = False
                self.engine = None
                self.voices = []
                self.enabled = False

    def speak(self, text: str):
        if not self.available or not self.enabled:
            return
        def worker(txt):
            try:
                with self.lock:
                    self.engine.say(txt)
                    self.engine.runAndWait()
            except Exception as e:
                print(f"[TTS ERROR] {e}")
        threading.Thread(target=worker, args=(text,), daemon=True).start()

    def set_enabled(self, enabled: bool):
        self.enabled = bool(enabled)

    def available_voices(self):
        return [v.name for v in self.voices] if self.voices else []

    def set_voice_by_index(self, idx: int):
        if not self.available or not self.engine:
            return
        try:
            if 0 <= idx < len(self.voices):
                self.engine.setProperty("voice", self.voices[idx].id)
        except Exception as e:
            print(f"[TTS] set voice failed: {e}")

# ---------- GUI ----------
class ChatGUI(tk.Tk):
    POLL_ONLINE_MS = 5000

    def __init__(self):
        super().__init__()
        self.title("MiniBot — audio-enabled (v3)")
        self.geometry("820x600")
        self.protocol("WM_DELETE_WINDOW", self.on_close)

        self.bot = MiniBot()
        self.bot.kb.DEBUG_KB = DEBUG_KB

        # TTS manager
        self.tts = TTSManager()

        # preferences
        self.prefer_offline_voice = False

        # build UI
        self.create_menu()
        self.create_widgets()
        self.bind_events()

        self.online = False
        self._last_online_state = None
        self.update_online_status()
        self.after(self.POLL_ONLINE_MS, self.periodic_online_check)

        print(f"[INFO] SpeechRecognition: {SPEECHRECOG_AVAILABLE}, Whisper: {WHISPER_AVAILABLE}, pyttsx3: {PYTTSX3_AVAILABLE}")
        if VALIDATION_URL:
            print(f"[INFO] Validation URL: {VALIDATION_URL}")
        else:
            print("[INFO] No VALIDATION_URL configured (validator disabled). Use Options -> Approve Bucket (manual) to add KB entries offline.")

    def create_menu(self):
        menubar = Menu(self)
        opts = Menu(menubar, tearoff=0)
        self.kb_debug_var = tk.BooleanVar(value=self.bot.kb.DEBUG_KB)
        opts.add_checkbutton(label="KB Debug", variable=self.kb_debug_var, command=self.toggle_kb_debug)
        self.voice_pref_var = tk.BooleanVar(value=self.prefer_offline_voice)
        opts.add_checkbutton(label="Prefer offline voice (Whisper)", variable=self.voice_pref_var, command=self.toggle_voice_pref)
        opts.add_command(label="Reload KB", command=self.reload_kb)
        tts_menu = Menu(opts, tearoff=0)
        self.tts_enabled_var = tk.BooleanVar(value=self.tts.enabled)
        tts_menu.add_checkbutton(label="Enable TTS (pyttsx3)", variable=self.tts_enabled_var, command=self.toggle_tts_enabled)
        voices = self.tts.available_voices()
        if voices:
            self.tts_voice_var = tk.IntVar(value=0)
            for idx, name in enumerate(voices):
                tts_menu.add_radiobutton(label=name, variable=self.tts_voice_var, value=idx, command=self.on_tts_voice_change)
        else:
            tts_menu.add_command(label="No TTS voices found", state="disabled")
        opts.add_cascade(label="TTS Options", menu=tts_menu)
        opts.add_command(label="Save KB to file...", command=self.save_kb_to_file)
        opts.add_command(label="Approve Bucket (manual)", command=self.manual_approve_bucket)
        opts.add_separator()
        opts.add_command(label="About", command=self.show_about)
        menubar.add_cascade(label="Options", menu=opts)
        self.config(menu=menubar)

    def toggle_kb_debug(self):
        new = self.kb_debug_var.get()
        self.bot.kb.DEBUG_KB = new
        global DEBUG_KB
        DEBUG_KB = new
        print(f"[GUI] KB debug set: {new}")
        messagebox.showinfo("KB Debug", f"KB debug set to {new}. See terminal for logs.")

    def toggle_voice_pref(self):
        self.prefer_offline_voice = self.voice_pref_var.get()
        print(f"[GUI] Prefer offline voice: {self.prefer_offline_voice}")
        messagebox.showinfo("Voice pref", f"Prefer offline voice: {self.prefer_offline_voice}\nWhisper installed: {WHISPER_AVAILABLE}")

    def toggle_tts_enabled(self):
        new = self.tts_enabled_var.get()
        self.tts.set_enabled(new)
        messagebox.showinfo("TTS", f"TTS enabled: {new}")

    def on_tts_voice_change(self):
        idx = int(self.tts_voice_var.get())
        self.tts.set_voice_by_index(idx)
        messagebox.showinfo("TTS", f"TTS voice set to index {idx}")

    def save_kb_to_file(self):
        try:
            path = filedialog.asksaveasfilename(defaultextension=".json", initialfile=KB_FILENAME, filetypes=[("JSON files","*.json"),("All files","*.*")])
            if not path:
                return
            saved = self.bot.kb.save_to_file(path)
            messagebox.showinfo("Save KB", f"KB saved to {saved}")
        except Exception as e:
            messagebox.showerror("Save KB error", str(e))

    def create_widgets(self):
        top_frame = tk.Frame(self)
        top_frame.pack(side=tk.TOP, fill=tk.X, padx=6, pady=6)

        btn_reload_kb = tk.Button(top_frame, text="Reload KB", command=self.reload_kb)
        btn_reload_kb.pack(side=tk.LEFT, padx=(0,6))

        self.status_var = tk.StringVar(value="Offline")
        self.status_label = tk.Label(top_frame, textvariable=self.status_var, fg="red")
        self.status_label.pack(side=tk.LEFT)

        btn_show_bucket = tk.Button(top_frame, text="Show Bucket", command=self.show_bucket)
        btn_show_bucket.pack(side=tk.LEFT, padx=6)
        btn_validate = tk.Button(top_frame, text="Validate Bucket (online)", command=self.validate_bucket)
        btn_validate.pack(side=tk.LEFT, padx=6)
        btn_history = tk.Button(top_frame, text="History", command=self.show_history)
        btn_history.pack(side=tk.LEFT, padx=6)

        self.conv = scrolledtext.ScrolledText(self, state="disabled", wrap=tk.WORD)
        self.conv.pack(fill=tk.BOTH, expand=True, padx=6, pady=(0,6))

        entry_frame = tk.Frame(self)
        entry_frame.pack(side=tk.BOTTOM, fill=tk.X, padx=6, pady=6)

        self.entry = tk.Entry(entry_frame)
        self.entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0,6))
        self.entry.focus()

        send_btn = tk.Button(entry_frame, text="Send", width=12, command=self.on_send_click)
        send_btn.pack(side=tk.LEFT)

        if SPEECHRECOG_AVAILABLE and sr is not None:
            self.voice_btn = tk.Button(entry_frame, text="Voice", width=12, command=self.on_voice_click)
            self.voice_btn.pack(side=tk.LEFT, padx=(6,0))
        else:
            self.voice_btn = None

    def bind_events(self):
        self.entry.bind("<Return>", lambda e: self.on_send_click())

    def append_message(self, who: str, text: str):
        self.conv.configure(state="normal")
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        self.conv.insert(tk.END, f"{ts} | {who}: {text}\n\n")
        self.conv.see(tk.END)
        self.conv.configure(state="disabled")

    def on_send_click(self):
        raw = self.entry.get().strip()
        if not raw:
            return
        self.entry.delete(0, tk.END)
        self.append_message("YOU", raw)
        threading.Thread(target=self.get_bot_response, args=(raw, False), daemon=True).start()

    def get_bot_response(self, user_text: str, speech: bool):
        try:
            resp = self.bot.respond(user_text, speech=speech)
        except Exception as e:
            resp = f"Error generating response: {e}"
            print(f"[ERROR] respond: {e}")
        self.after(0, lambda: self.append_message("BOT", resp))
        if self.tts.enabled:
            speak_text = re.sub(r"\s*\(Teaching:.*\)$", "", resp)
            self.tts.speak(speak_text)

    def reload_kb(self):
        try:
            before = len(getattr(self.bot.kb, "intents", []))
            # ✅ Reload the same object instead of creating a new one
            self.bot.kb.load()
            after = len(getattr(self.bot.kb, "intents", []))
            msg = f"Reloaded KB: {before} -> {after} intents (same instance) from {self.bot.kb.path}"
            print(f"[GUI] {msg}")
            messagebox.showinfo("Reload KB", msg)

        except Exception as e:
            print(f"[GUI] Reload KB error: {e}")
            messagebox.showerror("Reload KB error", f"Failed to reload KB: {e}")

    def show_bucket(self):
        try:
            text = self.bot.show_bucket()
            BucketViewer(self, text)
        except Exception as e:
            messagebox.showerror("Error", f"Cannot show bucket: {e}")

    def validate_bucket(self):
        def worker():
            self.after(0, lambda: self.status_var.set("Validating..."))
            result = self.bot.perform_validation_pass()
            if not result.get("ok"):
                self.after(0, lambda: messagebox.showwarning("Validation", f"Could not validate: {result.get('reason')}"))
            else:
                validated_count = result.get("validated_count", 0)
                details_lines = []
                for r in result.get("results", []):
                    add_info = ""
                    if r.get("added_intent"):
                        add_info = f" -> added tag '{r['added_intent'].get('tag')}'"
                    details_lines.append(f"ID {r['id']}: {r['statement']} -> {r['result']}{add_info}")
                details = "\n".join(details_lines)
                self.after(0, lambda: messagebox.showinfo("Validation complete", f"Validated {validated_count} items.\n\n{details}"))
            self.after(0, self.update_online_status)
        threading.Thread(target=worker, daemon=True).start()

    def show_history(self):
        try:
            text = self.bot.recent_history(limit=500)
            HistoryViewer(self, text)
        except Exception as e:
            messagebox.showerror("Error", f"Cannot show history: {e}")

    def periodic_online_check(self):
        self.update_online_status()
        self.after(self.POLL_ONLINE_MS, self.periodic_online_check)

    def update_online_status(self):
        """
        Update UI online/offline label. Trigger automatic validation when we
        detect that we're now online and previously we were not online.
        This treats prev=None (startup) as "not online" so validation runs on startup
        if the machine is online.
        """
        try:
            is_online = self.bot.is_online()
            prev = self._last_online_state
            self._last_online_state = is_online
            self.online = is_online
            if is_online:
                self.status_var.set("Online")
                self.status_label.config(fg="green")
            else:
                self.status_var.set("Offline")
                self.status_label.config(fg="red")

            # Trigger auto-validation when we transition from NOT-ONLINE to ONLINE.
            # (prev can be None at startup, which we treat as NOT-ONLINE)
            if (prev is not True) and is_online is True:
                def auto_validate_worker():
                    try:
                        self.after(0, lambda: self.append_message("SYSTEM", "Connection restored — validating previously unknown inputs..."))
                        res = self.bot.perform_validation_pass()
                        if res.get("ok") and res.get("validated_count", 0) > 0:
                            added = [r for r in res.get("results", []) if r.get("added_intent")]
                            msg_lines = []
                            for r in added:
                                tag = r["added_intent"].get("tag") if r.get("added_intent") else None
                                msg_lines.append(f"ID {r['id']}: tag={tag} statement={r['statement']}")
                            summary = "\n".join(msg_lines) if msg_lines else "No validated items were added to KB."
                            # show a short messagebox (run on main thread)
                            self.after(0, lambda: messagebox.showinfo("Auto-validation complete", f"Validated {res.get('validated_count')} items.\n\n{summary}"))
                            if self.tts.enabled:
                                self.tts.speak(f"Validation complete. {len(added)} items added to knowledge.")
                        else:
                            # nothing validated or offline response
                            if not res.get("ok"):
                                self.after(0, lambda: self.append_message("SYSTEM", f"Auto-validation skipped: {res.get('reason')}"))
                            else:
                                self.after(0, lambda: self.append_message("SYSTEM", "Auto-validation complete: no new knowledge added."))
                    except Exception as e:
                        print(f"[AUTO-VALIDATE ERROR] {e}")
                threading.Thread(target=auto_validate_worker, daemon=True).start()
        except Exception:
            self.status_var.set("Offline")
            self.status_label.config(fg="red")

    def manual_approve_bucket(self):
        """
        Manual approval flow: iterate unvalidated bucket items and ask the user
        whether to add them to the KB. If accepted, ask for tag and response and save.
        This enables offline KB growth without an external validator.
        """
        rows = self.bot.get_unvalidated_bucket()
        if not rows:
            messagebox.showinfo("Approve Bucket", "Bucket is empty.")
            return

        def worker():
            added = []
            for r in rows:
                bid, ts, stmt = r
                # Ask user whether to add
                prompt = f"Statement:\n\n{stmt}\n\nAdd this to the knowledge base?"
                ok = messagebox.askyesno("Approve statement", prompt)
                if not ok:
                    # mark as validated=false but keep validation_result to record user skipped
                    self.bot.mark_bucket_validated(bid, {"valid": False, "info": "User declined manual approval"})
                    continue
                # Ask for tag and response
                tag = simpledialog.askstring("Tag", "Tag for this intent (single word, e.g. 'new_fact')", initialvalue=f"auto_{int(time.time())}")
                if not tag:
                    messagebox.showwarning("Skipped", "No tag provided — skipping this item.")
                    self.bot.mark_bucket_validated(bid, {"valid": False, "info": "Skipped - no tag provided"})
                    continue
                response = simpledialog.askstring("Response", "Bot response for this intent:", initialvalue=f"Stored meaning for: {stmt}")
                if response is None:
                    messagebox.showwarning("Skipped", "No response provided — skipping this item.")
                    self.bot.mark_bucket_validated(bid, {"valid": False, "info": "Skipped - no response provided"})
                    continue
                explain = simpledialog.askstring("Explain", "Optional explanation (teaching text):", initialvalue="")
                # Build intent and save
                intent = {"tag": tag, "patterns": [stmt], "response": response, "explain": explain or ""}
                try:
                    stored = self.bot.kb.add_intent(intent)
                    # mark bucket validated and store validation result referencing manual approval
                    self.bot.mark_bucket_validated(bid, {"valid": True, "tag": stored.get("tag"), "source": "manual_approval"})
                    added.append(stored.get("tag"))
                except Exception as e:
                    print(f"[MANUAL APPROVE ERROR] {e}")
                    self.bot.mark_bucket_validated(bid, {"valid": False, "info": f"Error saving KB: {e}"})
            if added:
                self.after(0, lambda: messagebox.showinfo("Manual approval complete", f"Added {len(added)} intents to KB:\n\n" + "\n".join(added)))
            else:
                self.after(0, lambda: messagebox.showinfo("Manual approval complete", "No intents were added."))
        threading.Thread(target=worker, daemon=True).start()

    def on_voice_click(self):
        if not SPEECHRECOG_AVAILABLE or sr is None:
            messagebox.showinfo("Voice", "SpeechRecognition not installed. Install 'SpeechRecognition' and microphone support to enable voice.")
            return

        def voice_worker():
            recognizer = sr.Recognizer()
            try:
                with sr.Microphone() as source:
                    self.after(0, lambda: self.append_message("SYSTEM", "Listening..."))
                    audio = recognizer.listen(source, timeout=6, phrase_time_limit=12)
            except Exception as e:
                print(f"[VOICE ERROR] Microphone/listen error: {e}")
                self.after(0, lambda: messagebox.showerror("Microphone error", f"Could not record audio: {e}"))
                return

            recognized_text = None

            def try_whisper():
                nonlocal recognized_text
                if not WHISPER_AVAILABLE:
                    return
                try:
                    model = load_whisper_model()
                    if model is None:
                        print("[WHISPER] Model not available after load attempt.")
                        return
                    wav_bytes = audio.get_wav_data(convert_rate=None)
                    fd, tmp_path = tempfile.mkstemp(suffix=".wav")
                    os.close(fd)
                    try:
                        with open(tmp_path, "wb") as tmpf:
                            tmpf.write(wav_bytes)
                            tmpf.flush()
                        if self.bot.kb.DEBUG_KB:
                            print(f"[WHISPER] Transcribing WAV via whisper from {tmp_path}")
                        result = model.transcribe(tmp_path)
                        text = result.get("text", "").strip() if isinstance(result, dict) else str(result).strip()
                        if text:
                            recognized_text = text
                            if self.bot.kb.DEBUG_KB:
                                print(f"[WHISPER] Recognized: {recognized_text}")
                    finally:
                        try:
                            os.remove(tmp_path)
                        except Exception:
                            pass
                except Exception as ex:
                    print(f"[WHISPER ERROR] {ex}")

            def try_google():
                nonlocal recognized_text
                try:
                    if self.bot.kb.DEBUG_KB:
                        print("[VOICE] Try Google Web Speech (online)")
                    recognized_text = recognizer.recognize_google(audio)
                    if self.bot.kb.DEBUG_KB:
                        print(f"[VOICE] Google -> {recognized_text}")
                except Exception as ex:
                    print(f"[VOICE ERROR] Google recognition: {ex}")

            prefer_offline = self.prefer_offline_voice

            if prefer_offline:
                try_whisper()
                if recognized_text is None:
                    try_google()
            else:
                try_google()
                if recognized_text is None:
                    try_whisper()

            if recognized_text:
                self.after(0, lambda: self.append_message("YOU (voice)", recognized_text))
                resp = self.bot.respond(recognized_text, speech=True)
                self.after(0, lambda: self.append_message("BOT", resp))
                if self.tts.enabled:
                    speak_text = re.sub(r"\s*\(Teaching:.*\)$", "", resp)
                    self.tts.speak(speak_text)
            else:
                guidance = "Could not recognize speech."
                net_issue = False
                if REQUESTS_AVAILABLE:
                    try:
                        requests.get(PING_URL, timeout=3)
                    except Exception:
                        net_issue = True
                if net_issue:
                    guidance += " Network/DNS appears unavailable. For Google online recognition ensure internet access, or install Whisper for offline STT (pip install -U openai-whisper)."
                else:
                    if WHISPER_AVAILABLE:
                        guidance += " Speech unclear. Try speaking more clearly or closer to the microphone."
                    else:
                        guidance += " No offline STT installed. Install Whisper (pip install -U openai-whisper) or enable internet."
                print(f"[VOICE INFO] {guidance}")
                self.after(0, lambda: messagebox.showwarning("Recognition failed", guidance))

        threading.Thread(target=voice_worker, daemon=True).start()

    def show_about(self):
        about = (
            "MiniBot — offline-first teaching chatbot with audio\n\n"
            "STT: SpeechRecognition (Google online) and Whisper (offline fallback)\n"
            "TTS: pyttsx3 (offline)\n"
            "Auto-validates unknown statements when connectivity returns and saves validated knowledge to knowledge.json.\n"
            "Use Options -> Approve Bucket (manual) to add entries locally without a validator."
        )
        messagebox.showinfo("About", about)

    def on_close(self):
        try:
            self.destroy()
        except Exception:
            pass

class BucketViewer(tk.Toplevel):
    def __init__(self, parent, text):
        super().__init__(parent)
        self.title("Bucket (unvalidated statements)")
        self.geometry("600x400")
        txt = scrolledtext.ScrolledText(self, wrap=tk.WORD)
        txt.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)
        txt.insert(tk.END, text)
        txt.configure(state="disabled")
        btn = tk.Button(self, text="Close", command=self.destroy)
        btn.pack(pady=6)

class HistoryViewer(tk.Toplevel):
    def __init__(self, parent, text):
        super().__init__(parent)
        self.title("Recent History")
        self.geometry("700x500")
        txt = scrolledtext.ScrolledText(self, wrap=tk.WORD)
        txt.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)
        txt.insert(tk.END, text)
        txt.configure(state="disabled")
        btn = tk.Button(self, text="Close", command=self.destroy)
        btn.pack(pady=6)

# ---------- Main ----------
def main():
    print("Starting MiniBot (single-file audio-enabled v3).")
    if not REQUESTS_AVAILABLE:
        print("[INFO] requests not available: online validation/checks disabled.")
    if not SPEECHRECOG_AVAILABLE:
        print("[INFO] SpeechRecognition not available: voice input disabled.")
    print(f"[INFO] Whisper available: {WHISPER_AVAILABLE}, pyttsx3 available: {PYTTSX3_AVAILABLE}")
    app = ChatGUI()
    app.mainloop()

if __name__ == "__main__":
    main()