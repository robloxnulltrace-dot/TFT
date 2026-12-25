#!/usr/bin/env python3
"""
TF2 Chat Translator (Linux / Bazzite)  -  v2 with live console

- Tails TF2's console.log (needs -condebug)
- Translates every chat line into the language picked in the tray menu
- Sends the result to party chat through TF2's RCON (needs -usercon)
- Has a console window (tray -> "Show console") that shows what is happening
"""
import difflib
import json
import os
import re
import queue
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from deep_translator import GoogleTranslator
from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QColor, QFont, QFontDatabase, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

try:  # local language detection (pip install langdetect); optional
    from langdetect import DetectorFactory, detect_langs
    DetectorFactory.seed = 0
except Exception:
    detect_langs = None

# ---------------------------------------------------------------- settings
RCON_HOST = "127.0.0.1"
RCON_PORT = 40434                # must match +hostport in the launch options
RCON_PASSWORD = "tf2translate"   # must match +rcon_password in the launch options
TAG = "[TR]"                     # prefix on our own messages (also used to ignore them)
MY_NAME = os.environ.get("TF2_MY_NAME", "")  # optional: skip your own chat lines

RECOMMENDED_MODEL = "qwen3:1.7b"  # small + fast, used by the Download button
PREFERRED_MODELS = ["translategemma", "qwen3:1.7b", "qwen2.5:3b", "qwen2.5:1.5b", "qwen3:0.6b"]

PERF_MODES = {
    "smooth": "Smooth (GPU + few CPU threads)",
    "cpu": "CPU only (no GPU use)",
    "fast": "Fast (Ollama default, may lag)",
}

if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
    BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR))
else:
    APP_DIR = Path(__file__).resolve().parent
    BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR))
DATA_DIR = APP_DIR / "data"
DATA_DIR.mkdir(parents=True, exist_ok=True)
CONFIG_PATH = DATA_DIR / "tf2-translate.json"

LANGUAGES = {
    "English": "en",
    "Spanish": "es",
    "Portuguese": "pt",
    "French": "fr",
    "German": "de",
    "Russian": "ru",
    "Polish": "pl",
    "Turkish": "tr",
    "Italian": "it",
    "Dutch": "nl",
    "Swedish": "sv",
    "Finnish": "fi",
    "Ukrainian": "uk",
    "Chinese (Simplified)": "zh-CN",
    "Japanese": "ja",
    "Korean": "ko",
    "Arabic": "ar",
}

if sys.platform.startswith("win"):
    _pf86 = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
    _pf = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
    STEAM_ROOTS = [
        _pf86 / "Steam",
        _pf / "Steam",
        Path.home() / "Steam",
    ]
else:
    STEAM_ROOTS = [
        Path.home() / ".local/share/Steam",
        Path.home() / ".steam/steam",
        Path.home() / ".var/app/com.valvesoftware.Steam/.local/share/Steam",
    ]
TF2_SUBPATH = Path("steamapps/common/Team Fortress 2/tf")

# "Name :  message", optionally prefixed by *DEAD* / (TEAM) / *SPEC*
CHAT_RE = re.compile(r"^(?:\*DEAD\*)?(?:\*SPEC\*)?\s?(?:\(TEAM\) )?(.{1,64}?) :  (.+)$")

# ------------------------------------------------------------------ state
state = {
    "enabled": True,
    "language": "English",
    "log_path": "",
    "backend": "google",            # "google" or "ollama"
    "ollama_model": "",
    "ollama_url": "http://127.0.0.1:11434",
    "perf": "smooth",
    "mirror": True,                 # echo the program log into the TF2 in-game console
}
runtime = {"show_raw": False}
status = {"log": None, "rcon": "not tested yet", "lines": 0, "chat": 0, "requests": 0}


def load_config():
    try:
        if not CONFIG_PATH.exists():
            old = Path.home() / ".config" / "tf2-translate.json"
            if old.exists():
                CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(old, CONFIG_PATH)
        state.update(json.loads(CONFIG_PATH.read_text()))
    except Exception:
        pass
    if state["language"] not in LANGUAGES:
        state["language"] = "English"
    if state.get("perf") not in PERF_MODES:
        state["perf"] = "smooth"


def save_config():
    try:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(json.dumps(state))
    except Exception as e:
        log(f"could not save config: {e}")


# ----------------------------------------------------------------- logging
class Bus(QObject):
    message = Signal(str)
    models = Signal(list)


bus = Bus()
history = []
_mirror_q = queue.Queue()


def log(msg):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    history.append(line)
    if len(history) > 2000:
        del history[:500]
    bus.message.emit(line)
    if state.get("mirror") and not msg.startswith(("RAW:", "skipped", "CHAT detected", "WATCHING", "Steam libraries")):
        _mirror_q.put(msg)


# ------------------------------------------------------------------- RCON
def _recv_exact(sock, n):
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("connection closed by TF2")
        buf += chunk
    return buf


def _packet(pid, ptype, body):
    data = struct.pack("<ii", pid, ptype) + body.encode("utf-8") + b"\x00\x00"
    return struct.pack("<i", len(data)) + data


def _read_packet(sock):
    size = struct.unpack("<i", _recv_exact(sock, 4))[0]
    data = _recv_exact(sock, size)
    pid, ptype = struct.unpack("<ii", data[:8])
    return pid, ptype, data[8:-2].decode("utf-8", errors="replace")


def write_fallback_cfg(command):
    p = current_log_path()
    if not p:
        return
    cfg = p.parent / "cfg" / "translate_out.cfg"
    try:
        cfg.write_text(command + "\n")
        log(f"fallback: wrote {cfg.name}. In TF2 console you can type: exec translate_out")
    except Exception as e:
        log(f"fallback cfg failed: {e}")


_rcon_endpoint = None  # (host, port) cached after successful connect


def _rcon_candidates():
    cands = []
    if _rcon_endpoint:
        cands.append(_rcon_endpoint)
    cands += [(RCON_HOST, RCON_PORT), ("127.0.0.1", 27015), ("127.0.0.1", 40434)]
    # Try LAN IPs (TF2 sometimes binds game port to LAN interface)
    try:
        host = socket.gethostname()
        for info in socket.getaddrinfo(host, None, family=socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127."):
                cands.append((ip, 27015))
                cands.append((ip, RCON_PORT))
    except Exception:
        pass
    # Also try common local IP from default route socket trick
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        if ip and not ip.startswith("127."):
            cands.append((ip, 27015))
            cands.append((ip, RCON_PORT))
    except Exception:
        pass
    # de-dupe preserve order
    seen, out = set(), []
    for hp in cands:
        if hp not in seen:
            seen.add(hp)
            out.append(hp)
    return out


def rcon_send(commands, quiet=False, verbose=False):
    """Open one connection to the TF2 client, auth, run all commands."""
    global _rcon_endpoint
    def err(msg):
        if not quiet:
            log(msg)

    last_err = None
    for host, port in _rcon_candidates():
        try:
            with socket.create_connection((host, port), timeout=2) as s:
                s.sendall(_packet(1, 3, RCON_PASSWORD))
                authed = False
                for _ in range(3):  # server may send an empty response before the auth reply
                    pid, ptype, _body = _read_packet(s)
                    if ptype == 2:
                        if pid == -1:
                            last_err = ("WRONG_PASSWORD", host, port)
                            raise PermissionError("wrong password")
                        authed = True
                        break
                if not authed:
                    # some servers respond oddly; still try command
                    authed = True
                for i, c in enumerate(commands):
                    s.sendall(_packet(2 + i, 2, c))
                # Wait briefly for TF2 to answer: closing the socket right away can make it drop the commands.
                replies, deadline = [], time.time() + 0.5
                try:
                    while len(replies) < len(commands):
                        left = deadline - time.time()
                        if left <= 0:
                            break
                        s.settimeout(left)
                        _id, rtype, body = _read_packet(s)
                        if rtype == 0:
                            replies.append(body.strip())
                except OSError:
                    pass
                _rcon_endpoint = (host, port)
                if verbose:
                    shown = " | ".join(r for r in replies if r) or "(empty)"
                    log(f"TF2 answered {len(replies)}/{len(commands)} command(s) via {host}:{port}: {shown[:300]}")
                time.sleep(0.05)
                status["rcon"] = f"OK {host}:{port} ({time.strftime('%H:%M:%S')})"
                return True
        except PermissionError:
            status["rcon"] = "WRONG PASSWORD"
            err(f"RCON: wrong password on {host}:{port} (launch option +rcon_password must be tf2translate)")
            return False
        except (ConnectionRefusedError, OSError, socket.timeout) as e:
            last_err = (type(e).__name__, host, port)
            continue
        except Exception as e:
            last_err = (str(e), host, port)
            continue

    # No endpoint worked
    tried = ", ".join(f"{h}:{p}" for h, p in _rcon_candidates())
    if last_err:
        kind, host, port = last_err
        status["rcon"] = "REFUSED"
        err(f"RCON: could not connect (tried {tried}). "
            f"Last error: {kind} on {host}:{port}. TF2 must be running with -usercon +rcon_password tf2translate.")
    else:
        status["rcon"] = "REFUSED"
        err(f"RCON: could not connect (tried {tried}).")
    return False


def rcon_exec(command, verbose=False):
    return rcon_send([command], verbose=verbose)


def sanitize(text, limit):
    text = text.replace('"', "'").replace(";", ",").replace("\n", " ").replace("\r", " ")
    text = "".join(ch for ch in text if ch.isprintable())
    raw = text.encode("utf-8")[:limit]
    return raw.decode("utf-8", errors="ignore")


# ------------------------------------------------------------- translation
def mirror_worker():
    """Prints the program's log lines into TF2's in-game console (via 'echo')."""
    backoff_until = 0.0
    while True:
        batch = [_mirror_q.get()]
        time.sleep(0.05)  # let a burst of messages collect
        while len(batch) < 15:
            try:
                batch.append(_mirror_q.get_nowait())
            except queue.Empty:
                break
        if time.time() < backoff_until or not state.get("mirror"):
            continue
        cmds = [f"echo {sanitize(TAG + ' ' + m, 200)}" for m in batch]
        if not rcon_send(cmds, quiet=True):
            backoff_until = time.time() + 5  # TF2 not reachable, don't spam


def set_mirror(v):
    state["mirror"] = bool(v)
    save_config()
    log(f"mirror log to TF2 console: {'on' if v else 'off'}")


pool = ThreadPoolExecutor(max_workers=4)
ollama_pool = ThreadPoolExecutor(max_workers=1)  # local model: one at a time, in order
_cache = {}
_recent = {}                 # (name, text) -> time, to drop duplicate log lines
_req_times = deque()         # timestamps of real translation requests
MAX_REQUESTS_PER_MIN = 40


def allow_request():
    now = time.time()
    while _req_times and now - _req_times[0] > 60:
        _req_times.popleft()
    if len(_req_times) >= MAX_REQUESTS_PER_MIN:
        return False
    _req_times.append(now)
    return True


def ollama_models():
    try:
        url = state["ollama_url"].rstrip("/") + "/api/tags"
        with urllib.request.urlopen(url, timeout=2) as r:
            return [m["name"] for m in json.load(r).get("models", [])]
    except Exception as e:
        log(f"Ollama not reachable at {state['ollama_url']}: {e}")
        return []


def ollama_options(max_tokens):
    cores = os.cpu_count() or 4
    opts = {"temperature": 0, "num_predict": max_tokens, "num_ctx": 1024}
    mode = state.get("perf", "smooth")
    if mode == "smooth":
        opts["num_thread"] = max(2, cores // 4)      # leave the rest of the CPU for TF2
    elif mode == "cpu":
        opts["num_gpu"] = 0                           # never touch the GPU the game uses
        opts["num_thread"] = max(2, cores // 3)
    return opts


def ollama_chat(model, system, user, max_tokens=120, timeout=30):
    def call(think):
        payload = {
            "model": model,
            "stream": False,
            "keep_alive": -1,  # stay loaded: unloading/reloading mid-game is a big lag spike
            "options": ollama_options(max_tokens),
            "messages": ([{"role": "system", "content": system}] if system else [])
            + [{"role": "user", "content": user}],
        }
        if think is not None:
            payload["think"] = think
        req = urllib.request.Request(
            state["ollama_url"].rstrip("/") + "/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)["message"]["content"].strip()

    try:
        return call(False)  # thinking off = much faster on qwen3-style models
    except urllib.error.HTTPError as e:
        if e.code == 400:  # model doesn't know the "think" option
            return call(None)
        raise


_warned_big = set()


def pick_default(models):
    for key in PREFERRED_MODELS:
        for m in models:
            if key in m.lower():
                return m
    return models[0]


def ollama_model_name():
    model = state["ollama_model"]
    if not model:
        models = ollama_models()
        if not models:
            raise RuntimeError(f"no Ollama model installed - click 'Download {RECOMMENDED_MODEL}'")
        model = pick_default(models)
        state["ollama_model"] = model
        save_config()
        log(f"no Ollama model chosen, using {model}")
    m = re.search(r"(\d+(?:\.\d+)?)b\b", model.lower())
    if m and float(m.group(1)) >= 12 and model not in _warned_big:
        _warned_big.add(model)
        log(f"WARNING: {model} is a big model and will be slow/heavy. Try {RECOMMENDED_MODEL} instead.")
    return model


def pull_model(name=RECOMMENDED_MODEL, switch_backend=True):
    log(f"downloading {name} through Ollama (can take a few minutes)...")
    try:
        req = urllib.request.Request(
            state["ollama_url"].rstrip("/") + "/api/pull",
            data=json.dumps({"model": name, "stream": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        last = 0.0
        with urllib.request.urlopen(req, timeout=600) as r:
            for raw in r:
                try:
                    d = json.loads(raw)
                except ValueError:
                    continue
                if d.get("error"):
                    log(f"download failed: {d['error']}")
                    return
                total, done = d.get("total"), d.get("completed")
                if total and done and time.time() - last > 3:
                    log(f"downloading {name}: {done * 100 // total}%")
                    last = time.time()
        log(f"{name} downloaded")
        apply_model(name)
        if switch_backend:
            apply_backend("ollama")
        try:
            refresh_models()
        except Exception:
            pass
    except Exception as e:
        log(f"download failed: {e}  (is Ollama installed and running?)")


def ensure_recommended_model_download():
    """Auto-download recommended qwen model if missing."""
    try:
        models = ollama_models()
    except Exception:
        models = []
    if models is None:
        models = []
    if any(m == RECOMMENDED_MODEL or m.startswith(RECOMMENDED_MODEL + ":") for m in models):
        if not state.get("ollama_model"):
            state["ollama_model"] = RECOMMENDED_MODEL
            save_config()
        log(f"{RECOMMENDED_MODEL} already installed")
        return
    pull_model(RECOMMENDED_MODEL, switch_backend=(state.get("backend") == "ollama"))


NON_LATIN_TARGETS = {"ja", "zh-CN", "ko", "ru", "uk", "ar"}


def ollama_translate(text, lang_name, target_code=None):
    model = ollama_model_name()
    n = min(160, 24 + len(text))
    if "translategemma" in model.lower():
        prompt = (
            f"You are a professional translator. Translate the following online game chat message "
            f"into {lang_name}. Translate faithfully and naturally, every word including slang "
            f"(write slang or names phonetically if there is no equivalent). Do NOT explain, define, "
            f"interpret, answer or comment on the message. Only leave player names, game terms and "
            f"abbreviations like gg/lol as they are. If the message is already in {lang_name}, "
            f"repeat it exactly. Produce only the {lang_name} translation.\n\n{text}"
        )
        out = ollama_chat(model, None, prompt, max_tokens=n)
    else:
        system = (
            f"You are a translation engine, not a chatbot. Translate the user's message into {lang_name} "
            f"and output ONLY the {lang_name} translation. Always translate every word, including slang "
            f"(write slang or names phonetically if there is no equivalent). Never explain, define, "
            f"comment on or answer the message, even if it is a question or an insult. "
            f"Only leave player names, game terms (Medic, Heavy, ubercharge) and abbreviations "
            f"(gg, lol) as they are."
        )
        out = ollama_chat(model, system, text, max_tokens=n)
    out = clean_output(out)
    if out.upper().strip(".!") == "SAME":
        out = text

    # Small models sometimes leave English untouched when the target uses another script:
    # retry once with a firmer instruction.
    if (target_code in NON_LATIN_TARGETS and text.isascii() and len(text) > 3
            and difflib.SequenceMatcher(None, out.lower(), text.lower()).ratio() >= 0.9):
        retry = (
            f"Translate into {lang_name}. Write the answer ONLY in {lang_name}, using its own script. "
            f"If it is slang or a name, write it phonetically in {lang_name}. "
            f"Output only the result, nothing else.\n\n{text}"
        )
        out2 = clean_output(ollama_chat(model, None, retry, max_tokens=n))
        if out2:
            out = out2

    cjk = any(ord(c) > 0x2E00 for c in text)
    if not cjk and len(out) > 2 * len(text) + 20:
        log(f"model explained instead of translating, dropped: {out[:80]!r}")
        return None
    return out


_loaded_models = set()


def lower_ollama_priority():
    """Best effort: give Ollama's CPU threads a low priority so the game always wins."""
    if not sys.platform.startswith("linux"):
        return
    done = 0
    try:
        uid = os.getuid()
    except Exception:
        return
    try:
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                if os.stat(f"/proc/{pid}").st_uid != uid:
                    continue
                with open(f"/proc/{pid}/comm") as f:
                    if "ollama" not in f.read().lower():
                        continue
                for tid in os.listdir(f"/proc/{pid}/task"):
                    try:
                        os.setpriority(os.PRIO_PROCESS, int(tid), 10)
                        done += 1
                    except OSError:
                        pass
            except OSError:
                continue
    except OSError:
        pass
    if done:
        log(f"lowered CPU priority of {done} Ollama threads")


def unload_model():
    m = state["ollama_model"]
    if not m or m not in _loaded_models:
        return
    try:
        req = urllib.request.Request(
            state["ollama_url"].rstrip("/") + "/api/generate",
            data=json.dumps({"model": m, "keep_alive": 0}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        urllib.request.urlopen(req, timeout=2).read()
    except Exception:
        pass


def ollama_warmup():
    try:
        m = ollama_model_name()
        log(f"warming up Ollama model {m} ...")
        t0 = time.time()
        ollama_chat(m, "Reply with OK.", "hi", max_tokens=2, timeout=120)
        log(f"Ollama model ready ({int((time.time() - t0) * 1000)} ms)")
        _loaded_models.add(m)
        lower_ollama_priority()
    except Exception as e:
        log(f"Ollama warmup failed: {e}")


def same_language(text, target_code):
    """True if the text already looks like the target language (no translation needed)."""
    if detect_langs is None:
        return False
    try:
        probs = detect_langs(text)
    except Exception:
        return False
    t = target_code.lower()

    def is_t(code):
        code = code.lower()
        return code == t or (t.startswith("zh") and code.startswith("zh"))

    if is_t(probs[0].lang) and probs[0].prob >= 0.5:
        return True
    # very short ASCII messages ("furry femboys", "gg ez") are unreliable to detect;
    # when the target is English and English is a plausible reading, leave them alone
    if t == "en" and len(text.split()) <= 3 and text.isascii():
        return any(is_t(p.lang) and p.prob >= 0.3 for p in probs[:2])
    return False


def clean_output(out):
    out = re.sub(r"<think>.*?</think>", "", out, flags=re.S)  # thinking models (e.g. qwen3)
    out = out.replace("<think>", "").replace("</think>", "")
    lines = [l.strip() for l in out.strip().splitlines() if l.strip()]
    if not lines:
        return ""
    out = lines[0]  # explanations come after the translation, keep only the first line
    out = re.sub(r"^(translation|translated text|traduc\w+)\s*:\s*", "", out, flags=re.I)
    return out.strip().strip('"\u201c\u201d').strip()


def do_translate(text, target_code, lang_name):
    backend = state["backend"]
    if backend == "ollama":
        try:
            return ollama_translate(text, lang_name, target_code), "ollama:" + state["ollama_model"]
        except Exception as e:
            log(f"Ollama failed ({e}), falling back to Google for this message")
    out = GoogleTranslator(source="auto", target=target_code).translate(text)
    return out, "google"


def translate_and_say(name, text, queued_at=None):
    if queued_at and time.time() - queued_at > 15:
        log(f"dropped stale message ({int(time.time() - queued_at)}s old): {text!r}")
        return
    target = LANGUAGES[state["language"]]
    if same_language(text, target):
        log(f"skipped (already {state['language']}): {text!r}")
        return
    key = (state["backend"], state["ollama_model"], target, text)
    t0 = time.time()
    try:
        out = _cache.get(key)
        if out is None:
            if not allow_request():
                log(f"rate limit ({MAX_REQUESTS_PER_MIN}/min) reached, skipping: {text!r}")
                return
            status["requests"] += 1
            out, used = do_translate(text, target, state["language"])
            if len(_cache) > 500:
                _cache.clear()
            _cache[key] = out
    except Exception as e:
        log(f"TRANSLATE ERROR: {e}")
        return
    ms = int((time.time() - t0) * 1000)
    if not out or difflib.SequenceMatcher(None, out.strip().lower(), text.strip().lower()).ratio() >= 0.9:
        log(f"skipped (model returned it unchanged): {text!r}")
        return
    log(f"{name}: {text!r}  ->  {out!r}  ({ms} ms)")
    cmd = f'say_party "{sanitize(f"{TAG} {name}: {out}", 120)}"'
    if rcon_exec(cmd, verbose=True):
        log("sent to party chat")
    else:
        write_fallback_cfg(cmd)


def handle_line(line):
    line = line.rstrip("\r\n")
    status["lines"] += 1
    if runtime["show_raw"]:
        log(f"RAW: {line}")
    if TAG in line or line.startswith("(Party)"):
        return
    m = CHAT_RE.match(line)
    if not m:
        return
    name, text = m.group(1).strip(), m.group(2).strip()
    status["chat"] += 1
    if not state["enabled"]:
        log(f"chat seen but translator is disabled: {name}: {text}")
        return
    own = state.get("my_name") or MY_NAME
    if own and name == own:
        return
    if len(text) < 2 or not any(c.isalpha() for c in text):
        return  # nothing worth translating (numbers, symbols, single chars)
    now = time.time()
    if now - _recent.get((name, text), 0) < 3:
        return  # duplicate line
    _recent[(name, text)] = now
    if len(_recent) > 500:
        _recent.clear()
    log(f"CHAT detected: {name}: {text}")
    (ollama_pool if state["backend"] == "ollama" else pool).submit(translate_and_say, name, text, time.time())


# ------------------------------------------------------------- log finding
def steam_libraries():
    libs = []
    for root in STEAM_ROOTS:
        if not root.exists():
            continue
        libs.append(root)
        vdf = root / "steamapps/libraryfolders.vdf"
        try:
            for m in re.finditer(r'"path"\s+"([^"]+)"', vdf.read_text(errors="replace")):
                libs.append(Path(m.group(1)))
        except Exception:
            pass
    seen, out = set(), []
    for l in libs:
        if str(l) not in seen:
            seen.add(str(l))
            out.append(l)
    return out


def find_log():
    """Return (console.log path or None, tf folder or None)."""
    cands = []
    if state.get("log_path"):
        cands.append(Path(state["log_path"]))
    if os.environ.get("TF2_LOG"):
        cands.append(Path(os.environ["TF2_LOG"]))
    tf_folder = None
    for lib in steam_libraries():
        tf = lib / TF2_SUBPATH
        if tf.exists():
            tf_folder = tf_folder or tf
            cands.append(tf / "console.log")
    existing = [p for p in cands if p.exists()]
    if existing:
        return max(existing, key=lambda p: p.stat().st_mtime), tf_folder
    return None, tf_folder


def current_log_path():
    return Path(status["log"]) if status["log"] else None


# ----------------------------------------------------- steam launch options
def _autostart_hook():
    import shlex
    if getattr(sys, "frozen", False):
        exe = str(Path(sys.executable).resolve())
        if sys.platform.startswith("win"):
            return f'cmd /c ""{exe}" &"'
        return f"{shlex.quote(exe)} &"
    if sys.platform.startswith("win"):
        script = Path(__file__).resolve().parent / "autostart.cmd"
        # Steam on Windows: cmd /c "..." & %command%
        return f'cmd /c ""{script}" &"'
    script = Path(__file__).resolve().parent / "autostart.sh"
    return f"/bin/bash {shlex.quote(str(script))} &"


def _strip_our_injections(s: str) -> str:
    """Remove TF2Translate-injected hook/args, keep user's own options."""
    s = (s or "").strip()
    s = re.sub(r"env\s+-u\s+LD_LIBRARY_PATH\s+-u\s+LD_PRELOAD\s+\S*tf2tr-venv/bin/python\s*\\?\s*", "", s)
    s = re.sub(r"/bin/bash\s+\S*autostart\.sh\s*&\s*", "", s)
    s = re.sub(r'cmd\s+/c\s+""?[^"]*autostart\.cmd"?\s*&"?\s*', "", s, flags=re.IGNORECASE)
    s = re.sub(r"\S*tf2_translate\.py\s*--with-tf2\s*&\s*", "", s)
    s = re.sub(r"\S*autostart\.(sh|cmd)\s*&\s*", "", s, flags=re.IGNORECASE)
    s = re.sub(r'cmd\s+/c\s+""?[^"]*(?:TFT|tf2_translate)[^"]*"?\s*&"?\s*', "", s, flags=re.IGNORECASE)
    s = re.sub(r"\S*(?:/dist/TFT/TFT|/TFT)\s*&\s*", "", s)
    tokens = s.split()
    out = []
    i = 0
    our_flags = {"-condebug", "-usercon", "+net_start"}
    while i < len(tokens):
        t = tokens[i]
        tl = t.lower()
        if tl in our_flags:
            i += 1
            continue
        if tl in {"+hostport", "+rcon_password", "+ip", "+sv_rcon_whitelist_address"}:
            i += 2 if i + 1 < len(tokens) else 1
            continue
        if t == "%command%":
            i += 1
            continue
        out.append(t)
        i += 1
    return " ".join(out).strip()


def _useropts_sidecar(vdf_path: Path) -> Path:
    return vdf_path.with_suffix(vdf_path.suffix + ".tf2translate_useropts.txt")


def _load_saved_useropts(vdf_path: Path) -> str:
    p = _useropts_sidecar(vdf_path)
    try:
        if p.exists():
            return p.read_text(encoding="utf-8", errors="replace").strip()
    except Exception:
        pass
    return ""


def _save_useropts(vdf_path: Path, clean_opts: str):
    p = _useropts_sidecar(vdf_path)
    try:
        p.write_text(clean_opts.strip() + "\n", encoding="utf-8")
    except Exception:
        pass


def _merge_launch_options(existing: str, vdf_path: Path | None = None) -> str:
    raw = (existing or "").strip()
    hook = _autostart_hook()

    # Detect user's current launch options by stripping our injected bits.
    clean = _strip_our_injections(raw)

    # Persist last known non-empty user options as fallback only.
    saved = _load_saved_useropts(vdf_path) if vdf_path else ""
    if clean:
        if vdf_path and clean != saved:
            _save_useropts(vdf_path, clean)
        base = clean
    else:
        # Nothing detected now; keep last known user options if any.
        base = saved

    # Build: hook + %command% + user's options + required TF2Translate args.
    tokens = [t for t in base.split() if t != "%command%"]

    needed_flags = ["-condebug", "-usercon", "+net_start"]
    low = [t.lower() for t in tokens]
    for flag in needed_flags:
        if flag.lower() not in low:
            tokens.append(flag)
            low.append(flag.lower())

    # Ensure +ip 127.0.0.1
    low = [t.lower() for t in tokens]
    if "+ip" not in low:
        tokens += ["+ip", "127.0.0.1"]
    else:
        i = low.index("+ip")
        if i + 1 < len(tokens):
            tokens[i + 1] = "127.0.0.1"
        else:
            tokens.append("127.0.0.1")

    low = [t.lower() for t in tokens]
    if "+hostport" not in low:
        tokens += ["+hostport", str(RCON_PORT)]
    else:
        i = low.index("+hostport")
        if i + 1 < len(tokens):
            tokens[i + 1] = str(RCON_PORT)
        else:
            tokens.append(str(RCON_PORT))

    low = [t.lower() for t in tokens]
    if "+rcon_password" not in low:
        tokens += ["+rcon_password", RCON_PASSWORD]
    else:
        i = low.index("+rcon_password")
        if i + 1 < len(tokens):
            tokens[i + 1] = RCON_PASSWORD
        else:
            tokens.append(RCON_PASSWORD)

    # Needed for client RCON on some setups
    low = [t.lower() for t in tokens]
    if "+sv_rcon_whitelist_address" not in low:
        tokens += ["+sv_rcon_whitelist_address", "127.0.0.1"]

    final = (hook + " %command% " + " ".join(tokens)).strip()
    return " ".join(final.split())


def _steam_running():
    try:
        if sys.platform.startswith("win"):
            r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq steam.exe"], capture_output=True, text=True)
            return "steam.exe" in (r.stdout or "").lower()
        r = subprocess.run(["pgrep", "-af", r"steam\.sh|steamrt64/steam"], capture_output=True, text=True)
        return r.returncode == 0
    except Exception:
        return False


def _tf2_running():
    try:
        if sys.platform.startswith("win"):
            r = subprocess.run(["tasklist"], capture_output=True, text=True)
            out = (r.stdout or "").lower()
            return ("hl2.exe" in out) or ("tf.exe" in out) or ("tf_win64.exe" in out)
        r = subprocess.run(["pgrep", "-af", r"hl2_linux|hl2\.exe|tf_linux64|tf\.sh.*Team Fortress 2"], capture_output=True, text=True)
        return r.returncode == 0
    except Exception:
        return False


def watch_tf2_and_exit():
    """Exit TF2Translate after TF2 closes (only after TF2 was seen running)."""
    seen_running = False
    missing = 0
    while True:
        running = _tf2_running()
        if running:
            seen_running = True
            missing = 0
        elif seen_running:
            missing += 1
            # require a few misses to avoid false exit during TF2 startup/restart
            if missing >= 6:
                log("TF2 closed; exiting TF2Translate.")
                time.sleep(1)
                os._exit(0)
        time.sleep(5)


def watch_steam_and_repatch():
    """Steam can overwrite localconfig on exit; re-apply after Steam closes and keep checking."""
    was_running = False
    while True:
        running = _steam_running()
        if running:
            if not was_running:
                log("Steam is running; patched now, but Steam may overwrite on exit. Will auto-reapply when Steam closes.")
            was_running = True
            time.sleep(3)
            continue
        if was_running:
            time.sleep(2)
            try:
                ensure_tf2_launch_options()
                log("Re-applied TF2 launch options after Steam closed.")
            except Exception as e:
                log(f"failed to re-apply launch options after Steam closed: {e}")
            was_running = False
        else:
            try:
                ensure_tf2_launch_options(quiet=True)
            except Exception:
                pass
        time.sleep(30)


def restart_steam_and_apply_launch_options():
    """Close Steam, patch TF2 launch options, then relaunch Steam."""
    def run():
        log("Restarting Steam to apply TF2 launch options...")
        try:
            if sys.platform.startswith("win"):
                subprocess.run(["taskkill", "/IM", "steam.exe", "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                subprocess.run(["pkill", "-af", "steam"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass
        for _ in range(20):
            if not _steam_running():
                break
            time.sleep(1)
        if _steam_running():
            try:
                if sys.platform.startswith("win"):
                    subprocess.run(["taskkill", "/IM", "steam.exe", "/T", "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                else:
                    subprocess.run(["pkill", "-9", "-af", "steam"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except Exception:
                pass
            time.sleep(2)
        try:
            ensure_tf2_launch_options()
        except Exception as e:
            log(f"failed to patch launch options: {e}")
        # Relaunch Steam
        try:
            if sys.platform.startswith("win"):
                steam_exe = shutil.which("steam") or str(Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Steam" / "steam.exe")
                subprocess.Popen([steam_exe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            elif shutil.which("bazzite-steam"):
                subprocess.Popen(["bazzite-steam"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            elif shutil.which("steam"):
                subprocess.Popen(["steam"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            else:
                subprocess.Popen(["xdg-open", "steam://open/main"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            log("Steam relaunched; TF2 launch options applied.")
        except Exception as e:
            log(f"could not relaunch Steam: {e}")
    threading.Thread(target=run, daemon=True).start()


def ensure_tf2_launch_options(quiet=False):
    """Add required TF2 launch options + autostart hook without removing existing options."""
    roots = steam_libraries()
    changed_any = False
    for root in roots:
        userdata = root / "userdata"
        if not userdata.exists():
            continue
        for cfg in userdata.glob("*/config/localconfig.vdf"):
            try:
                text = cfg.read_text(encoding="utf-8", errors="replace")
            except Exception:
                continue
            if '"440"' not in text:
                continue

            m_app = re.search(r'"440"\s*\{', text)
            if not m_app:
                continue
            # Limit search to a reasonable window after 440 block start to avoid hitting other apps.
            window = text[m_app.start():m_app.start() + 12000]
            m_lo = re.search(r'("LaunchOptions"\s*")([^\"]*)(")', window)
            if m_lo:
                start = m_app.start() + m_lo.start(2)
                end = m_app.start() + m_lo.end(2)
                old = text[start:end]
                new = _merge_launch_options(old, cfg)
                if new == old:
                    continue
                new_text = text[:start] + new + text[end:]
            else:
                # Insert LaunchOptions into the 440 block.
                insert_val = _merge_launch_options("", cfg)
                # Insert after the opening brace line of the 440 block.
                m_open = re.search(r'"440"\s*\{\s*', text)
                if not m_open:
                    continue
                indent = "\t\t\t\t\t\t"
                ins = f'\n{indent}"LaunchOptions"\t\t"{insert_val}"'
                pos = m_open.end()
                new_text = text[:pos].rstrip("\n") + ins + text[pos:]

            backup = cfg.with_suffix(".vdf.bak_tf2translate")
            if not backup.exists():
                try:
                    shutil.copy2(cfg, backup)
                except Exception:
                    pass
            try:
                cfg.write_text(new_text, encoding="utf-8")
                changed_any = True
                log(f"updated TF2 launch options in {cfg}")
            except Exception as e:
                log(f"could not update launch options in {cfg}: {e}")
    if not changed_any and not quiet:
        log("TF2 launch options already set (or no Steam config found)")
    return changed_any


# ------------------------------------------------------------- log watcher
def watch_log():
    first_open = True
    warned = False
    while True:
        path, tf_folder = find_log()
        if not path:
            if not warned:
                if tf_folder:
                    log(f"TF2 folder found at {tf_folder} but there's no console.log yet. "
                        "Launch TF2 with -condebug in the launch options.")
                else:
                    log("Can't find TF2. Use tray menu -> 'Choose console.log...' to point to it.")
                warned = True
            time.sleep(2)
            continue
        warned = False
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                inode = os.fstat(f.fileno()).st_ino
                status["log"] = str(path)
                if first_open:
                    f.seek(0, 2)  # only new lines on first start
                    first_open = False
                log(f"WATCHING: {path}")
                buf = ""
                while True:
                    line = f.readline()
                    if line:
                        buf += line
                        if buf.endswith("\n"):
                            handle_line(buf)
                            buf = ""
                        continue
                    time.sleep(0.04)
                    try:
                        st = os.stat(path)
                        if st.st_ino != inode or st.st_size < f.tell():
                            log("console.log was recreated/truncated, reopening")
                            break
                    except FileNotFoundError:
                        break
        except Exception as e:
            log(f"log error: {e}")
            time.sleep(1)


# --------------------------------------------- setters shared by window + tray
def apply_language(name):
    if name in LANGUAGES and name != state["language"]:
        state["language"] = name
        save_config()
        log(f"language set to {name}")


def apply_backend(key):
    if key in ("google", "ollama") and key != state["backend"]:
        state["backend"] = key
        save_config()
        log(f"translation engine: {key}")
        if key == "ollama":
            threading.Thread(target=ollama_warmup, daemon=True).start()


def apply_model(m):
    if m and m != state["ollama_model"]:
        state["ollama_model"] = m
        save_config()
        log(f"Ollama model: {m}")
        if state["backend"] == "ollama":
            threading.Thread(target=ollama_warmup, daemon=True).start()


def apply_enabled(v):
    v = bool(v)
    if v != state["enabled"]:
        state["enabled"] = v
        save_config()
        log(f"translator {'enabled' if v else 'disabled'}")


def apply_perf(key):
    if key in PERF_MODES and key != state["perf"]:
        state["perf"] = key
        save_config()
        log(f"performance mode: {PERF_MODES[key]}")
        if state["backend"] == "ollama":
            threading.Thread(target=ollama_warmup, daemon=True).start()  # reload with new settings


def apply_my_name(n):
    n = n.strip()
    if n != state.get("my_name", ""):
        state["my_name"] = n
        save_config()
        log(f"your name set to {n!r} (your own chat won't be translated)" if n else "own-name filter cleared")


def refresh_models():
    def run():
        try:
            bus.models.emit(ollama_models())
        except RuntimeError:  # window already closed
            pass

    threading.Thread(target=run, daemon=True).start()


def choose_log():
    path, _ = QFileDialog.getOpenFileName(None, "Select TF2 console.log", str(Path.home()), "console.log (*.log)")
    if path:
        state["log_path"] = path
        save_config()
        log(f"console.log set to {path} (restart the translator to apply)")


# ----------------------------------------------------------- main window
UNDERTALE_QSS = """
QWidget {
    background: #000000;
    color: #ffffff;
    font-family: "Press Start 2P", "Determination Mono", "DTM Mono", "Pixel Operator", "DejaVu Sans Mono", "Monospace";
    font-size: 10px;
}
QMainWindow, QDialog {
    background: #000000;
}
QPlainTextEdit, QLineEdit, QComboBox, QListView {
    background: #000000;
    color: #ffffff;
    border: 3px solid #ffffff;
    selection-background-color: #f9ff00;
    selection-color: #000000;
    padding: 6px;
}
QPlainTextEdit {
    font-size: 10px;
    line-height: 1.4;
}
QPushButton {
    background: #000000;
    color: #ffffff;
    border: 3px solid #ffffff;
    padding: 8px 10px;
    font-weight: normal;
}
QPushButton:hover {
    color: #f9ff00;
    border-color: #f9ff00;
}
QPushButton:pressed {
    background: #f9ff00;
    color: #000000;
    border-color: #f9ff00;
}
QCheckBox { spacing: 8px; color: #ffffff; }
QCheckBox::indicator {
    width: 14px; height: 14px;
    border: 3px solid #ffffff;
    background: #000000;
}
QCheckBox::indicator:checked {
    background: #f9ff00;
}
QLabel { color: #ffffff; border: none; background: transparent; }
QComboBox::drop-down { border: none; width: 24px; }
QComboBox::down-arrow { image: none; border-left: 5px solid transparent; border-right: 5px solid transparent; border-top: 8px solid #ffffff; margin-right: 8px; }
QComboBox QAbstractItemView {
    background: #000000;
    color: #ffffff;
    border: 3px solid #ffffff;
    selection-background-color: #f9ff00;
    selection-color: #000000;
    outline: none;
}
QScrollBar:vertical {
    background: #000000;
    width: 16px;
    border: 2px solid #ffffff;
    margin: 0px;
}
QScrollBar::handle:vertical {
    background: #ffffff;
    min-height: 24px;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0px; }
QToolTip {
    background: #000000;
    color: #ffffff;
    border: 3px solid #ffffff;
    padding: 4px;
}
QMenu {
    background-color: #000000;
    color: #ffffff;
    border: 3px solid #ffffff;
    padding: 8px;
}
QMenu::item {
    padding: 8px 24px;
    background: transparent;
}
QMenu::item:selected {
    background-color: #000000;
    color: #f9ff00;
}
QMenu::item:disabled {
    color: #777777;
}
QMenu::separator {
    height: 2px;
    background: #ffffff;
    margin: 6px 4px;
}
QMenu::indicator {
    width: 14px;
    height: 14px;
    border: 2px solid #ffffff;
    background: #000000;
    margin-left: 6px;
}
QMenu::indicator:checked {
    background: #f9ff00;
}
"""


class ConsoleWindow(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("TFT - TF2 Translate")
        self.resize(1100, 700)
        self.setStyleSheet(UNDERTALE_QSS)

        # --- row 1: settings
        self.lang_cb = QComboBox()
        self.lang_cb.addItems(list(LANGUAGES))
        self.lang_cb.setCurrentText(state["language"])
        self.lang_cb.currentTextChanged.connect(apply_language)

        self.engine_cb = QComboBox()
        self.engine_cb.addItem("Google Translate (online)", "google")
        self.engine_cb.addItem("Ollama (local AI)", "ollama")
        self.engine_cb.setCurrentIndex(self.engine_cb.findData(state["backend"]))
        self.engine_cb.currentIndexChanged.connect(lambda i: apply_backend(self.engine_cb.itemData(i)))

        self.model_cb = QComboBox()
        self.model_cb.setMinimumWidth(220)
        self.model_cb.currentTextChanged.connect(apply_model)
        b_refresh = QPushButton("Refresh models")
        b_refresh.clicked.connect(refresh_models)

        self.enabled_cb = QCheckBox("Enabled")
        self.enabled_cb.setChecked(state["enabled"])
        self.enabled_cb.toggled.connect(apply_enabled)

        row1 = QHBoxLayout()
        row1.addWidget(QLabel("Translate into:"))
        row1.addWidget(self.lang_cb)
        row1.addSpacing(12)
        row1.addWidget(QLabel("Engine:"))
        row1.addWidget(self.engine_cb)
        row1.addSpacing(12)
        row1.addWidget(QLabel("Ollama model:"))
        row1.addWidget(self.model_cb)
        row1.addWidget(b_refresh)
        row1.addSpacing(12)
        row1.addWidget(self.enabled_cb)
        row1.addStretch()

        # --- row 2: tools
        b_game = QPushButton("Open TF2 console")
        b_game.setToolTip("Tells TF2 to open its in-game console (TF2 must be running)")
        b_game.clicked.connect(self.open_game_console)

        b_rcon = QPushButton("Test RCON")
        b_rcon.setToolTip("Sends 'echo' to TF2 and shows what TF2 answers")
        b_rcon.clicked.connect(self.test_rcon)

        b_tr = QPushButton("Test translation")
        b_tr.setToolTip("Pretends someone typed a Spanish message in chat")
        b_tr.clicked.connect(self.test_translation)

        b_get = QPushButton(f"Download {RECOMMENDED_MODEL}")
        b_get.setToolTip("Downloads a small, fast model through Ollama and selects it")
        b_get.clicked.connect(lambda: threading.Thread(target=pull_model, daemon=True).start())

        b_log = QPushButton("Choose console.log...")
        b_log.clicked.connect(choose_log)

        b_clear = QPushButton("Clear")

        self.mirror_cb = QCheckBox("Show this log in TF2 console")
        self.mirror_cb.setChecked(state["mirror"])
        self.mirror_cb.toggled.connect(set_mirror)

        raw = QCheckBox("Show raw TF2 log lines")
        raw.toggled.connect(lambda v: runtime.__setitem__("show_raw", v))

        row2 = QHBoxLayout()
        for w in (b_get, b_game, b_rcon, b_tr, b_log, b_clear, self.mirror_cb, raw):
            row2.addWidget(w)
        row2.addStretch()

        self.name_edit = QLineEdit(state.get("my_name", ""))
        self.name_edit.setPlaceholderText("your exact TF2 name")
        self.name_edit.setMaximumWidth(260)
        self.name_edit.editingFinished.connect(lambda: apply_my_name(self.name_edit.text()))
        row3 = QHBoxLayout()
        row3.addWidget(QLabel("My name (skip my own chat):"))
        row3.addWidget(self.name_edit)
        row3.addSpacing(16)
        row3.addWidget(QLabel("Performance:"))
        self.perf_cb = QComboBox()
        for k, label in PERF_MODES.items():
            self.perf_cb.addItem(label, k)
        self.perf_cb.setCurrentIndex(self.perf_cb.findData(state["perf"]))
        self.perf_cb.currentIndexChanged.connect(lambda i: apply_perf(self.perf_cb.itemData(i)))
        row3.addWidget(self.perf_cb)
        row3.addStretch()

        title = QLabel("*  TF2 TRANSLATE")
        title.setStyleSheet("color: #ffffff; font-size: 16px; padding: 6px; border: none;")

        subtitle = QLabel("*  human chat only. no bot spam.")
        subtitle.setStyleSheet("color: #cccccc; font-size: 9px; padding: 0px 6px 6px 6px; border: none;")

        self.status_label = QLabel("...")
        self.status_label.setWordWrap(True)
        self.status_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.status_label.setStyleSheet("border: 3px solid #ffffff; padding: 10px; background: #000000; color: #ffffff;")

        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setMaximumBlockCount(3000)
        self.text.setStyleSheet("background:#000000; color:#ffffff; font-family: 'Press Start 2P', 'Determination Mono', 'DTM Mono', 'Pixel Operator', 'DejaVu Sans Mono', 'Monospace'; font-size:10px; border: 3px solid #ffffff; padding: 8px;")
        b_clear.clicked.connect(self.text.clear)

        controls = QFrame()
        controls.setStyleSheet("QFrame { border: 3px solid #ffffff; background: #000000; } QLabel { border: none; }")
        controls_lay = QVBoxLayout(controls)
        controls_lay.setContentsMargins(10, 10, 10, 10)
        controls_lay.addLayout(row1)
        controls_lay.addLayout(row2)
        controls_lay.addLayout(row3)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)
        lay.addWidget(title)
        lay.addWidget(subtitle)
        lay.addWidget(controls)
        lay.addWidget(self.status_label)
        lay.addWidget(self.text)

        for line in history:
            self.text.appendPlainText(line)
        bus.message.connect(self.text.appendPlainText)
        bus.models.connect(self.populate_models)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh_status)
        self.timer.start(1000)
        self.refresh_status()
        refresh_models()

    def populate_models(self, models):
        self.model_cb.blockSignals(True)
        self.model_cb.clear()
        self.model_cb.addItems(models)
        cur = state["ollama_model"]
        if cur in models:
            self.model_cb.setCurrentText(cur)
        else:
            self.model_cb.setCurrentIndex(-1)
            self.model_cb.setPlaceholderText("choose a model" if models else "(Ollama not reachable)")
        self.model_cb.blockSignals(False)

    def open_game_console(self):
        def run():
            if rcon_send(["showconsole"], verbose=True):
                log("told TF2 to open its console")

        threading.Thread(target=run, daemon=True).start()

    def test_rcon(self):
        log("Testing RCON... (look in TF2's console for '[TR] RCON test')")

        def run():
            if rcon_send(["echo [TR] RCON test OK"], verbose=True):
                log("RCON test: connected and sent")

        threading.Thread(target=run, daemon=True).start()

    def test_translation(self):
        log("Simulating chat line from 'TestPlayer'")
        handle_line("TestPlayer :  hola amigo, como estas hoy?\n")

    def _sync(self, widget, ok, apply):
        if not ok:
            widget.blockSignals(True)
            apply()
            widget.blockSignals(False)

    def refresh_status(self):
        self._sync(self.mirror_cb, self.mirror_cb.isChecked() == state["mirror"],
                   lambda: self.mirror_cb.setChecked(state["mirror"]))
        self._sync(self.enabled_cb, self.enabled_cb.isChecked() == state["enabled"],
                   lambda: self.enabled_cb.setChecked(state["enabled"]))
        self._sync(self.lang_cb, self.lang_cb.currentText() == state["language"],
                   lambda: self.lang_cb.setCurrentText(state["language"]))
        self._sync(self.engine_cb, self.engine_cb.currentData() == state["backend"],
                   lambda: self.engine_cb.setCurrentIndex(self.engine_cb.findData(state["backend"])))
        self._sync(self.perf_cb, self.perf_cb.currentData() == state["perf"],
                   lambda: self.perf_cb.setCurrentIndex(self.perf_cb.findData(state["perf"])))
        if state["ollama_model"] and self.model_cb.currentText() != state["ollama_model"]:
            i = self.model_cb.findText(state["ollama_model"])
            if i >= 0:
                self._sync(self.model_cb, False, lambda: self.model_cb.setCurrentIndex(i))

        p = status["log"]
        if p:
            try:
                st = os.stat(p)
                age = int(time.time() - st.st_mtime)
                logtxt = f"{p}  (size {st.st_size // 1024} KB, last written {age}s ago)"
            except OSError:
                logtxt = f"{p} (missing)"
        else:
            logtxt = "NOT FOUND"
        self.status_label.setText(
            f"<b>console.log:</b> {logtxt}<br>"
            f"<b>RCON:</b> {status['rcon']} &nbsp; | &nbsp; "
            f"<b>lines read:</b> {status['lines']} &nbsp; <b>chat lines:</b> {status['chat']} &nbsp; | &nbsp; "
            f"<b>translate requests:</b> {status['requests']}"
        )


# --------------------------------------------------------------------- tray
def make_icon():
    for name in ("assets/tft.png", "assets/tft-256.png", "assets/tft-128.png"):
        p = BUNDLE_DIR / name
        if p.exists():
            icon = QIcon(str(p))
            if not icon.isNull():
                return icon
    icon = QIcon.fromTheme("preferences-desktop-locale")
    if not icon.isNull():
        return icon
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor("#cf6a32"))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(2, 2, 60, 60)
    p.setPen(QColor("white"))
    p.setFont(QFont("sans", 26, QFont.Weight.Bold))
    p.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, "TFT")
    p.end()
    return QIcon(pm)


_single_instance_fp = None

def _acquire_single_instance():
    global _single_instance_fp
    lock_path = DATA_DIR / "tf2-translate.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fp = open(lock_path, "w")
    try:
        if sys.platform.startswith("win"):
            import msvcrt
            fp.seek(0)
            fp.write("0")
            fp.flush()
            msvcrt.locking(fp.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except Exception:
        try:
            fp.close()
        except Exception:
            pass
        return False
    fp.seek(0)
    fp.truncate()
    fp.write(str(os.getpid()))
    fp.flush()
    _single_instance_fp = fp
    return True


def main():
    if not _acquire_single_instance():
        print("TFT (TF2 Translate) is already running.")
        return
    load_config()
    app = QApplication(sys.argv)
    app.setApplicationName("TFT")
    app.setApplicationDisplayName("TFT - TF2 Translate")
    app.setQuitOnLastWindowClosed(False)
    font_path = BUNDLE_DIR / "PressStart2P.ttf"
    if font_path.exists():
        QFontDatabase.addApplicationFont(str(font_path))
    app.setFont(QFont("Press Start 2P", 10))
    app.setStyleSheet(UNDERTALE_QSS)
    try:
        os.nice(5)  # this program should never compete with the game
    except OSError:
        pass
    app.aboutToQuit.connect(unload_model)

    app_icon = make_icon()
    app.setWindowIcon(app_icon)

    console = ConsoleWindow()
    console.setWindowIcon(app_icon)
    # Start minimized to tray (window can be opened from tray icon).
    # console.show()

    tray = QSystemTrayIcon(app_icon)
    menu = QMenu()
    menu.setStyleSheet(UNDERTALE_QSS)

    def show_console():
        console.show()
        console.raise_()
        console.activateWindow()

    show_act = QAction("Show window / console")
    show_act.triggered.connect(lambda _=False: show_console())
    menu.addAction(show_act)

    mirror_act = QAction("Show log in TF2 console", menu, checkable=True)
    mirror_act.setChecked(state["mirror"])
    mirror_act.toggled.connect(set_mirror)
    menu.addAction(mirror_act)

    choose_act = QAction("Choose console.log...")
    choose_act.triggered.connect(lambda _=False: choose_log())
    menu.addAction(choose_act)

    fix_act = QAction("Apply TF2 launch options (restart Steam)")
    fix_act.triggered.connect(lambda _=False: restart_steam_and_apply_launch_options())
    menu.addAction(fix_act)
    menu.addSeparator()

    title = QAction("")
    title.setEnabled(False)
    menu.addAction(title)

    lang_acts = {}
    lgroup = QActionGroup(menu)
    lgroup.setExclusive(True)
    for name in LANGUAGES:
        a = QAction(name, menu, checkable=True)
        a.triggered.connect(lambda _=False, n=name: apply_language(n))
        lgroup.addAction(a)
        menu.addAction(a)
        lang_acts[name] = a

    menu.addSeparator()
    backend_menu = menu.addMenu("Translation engine")
    bgroup = QActionGroup(backend_menu)
    bgroup.setExclusive(True)
    backend_acts = {}
    for label, key in (("Google Translate (online)", "google"), ("Ollama (local AI model)", "ollama")):
        a = QAction(label, backend_menu, checkable=True)
        a.triggered.connect(lambda _=False, k=key: apply_backend(k))
        bgroup.addAction(a)
        backend_menu.addAction(a)
        backend_acts[key] = a

    model_menu = menu.addMenu("Ollama model")

    def rebuild_models():
        model_menu.clear()
        models = ollama_models()
        if not models:
            none = model_menu.addAction("(Ollama not reachable or no models)")
            none.setEnabled(False)
            return
        g = QActionGroup(model_menu)
        g.setExclusive(True)
        for m in models:
            a = QAction(m, model_menu, checkable=True)
            a.setChecked(m == state["ollama_model"])
            a.triggered.connect(lambda _=False, mm=m: apply_model(mm))
            g.addAction(a)
            model_menu.addAction(a)

    model_menu.aboutToShow.connect(rebuild_models)

    menu.addSeparator()
    toggle = QAction("Enabled", menu, checkable=True)
    toggle.toggled.connect(apply_enabled)
    menu.addAction(toggle)

    quit_act = QAction("Quit")
    quit_act.triggered.connect(app.quit)
    menu.addAction(quit_act)

    def refresh_tray():
        title.setText(f"Translate chat into: {state['language']}")
        tray.setToolTip(f"TFT - TF2 Translate -> {state['language']} ({state['backend']})")
        for n, a in lang_acts.items():
            a.blockSignals(True)
            a.setChecked(n == state["language"])
            a.blockSignals(False)
        for k, a in backend_acts.items():
            a.blockSignals(True)
            a.setChecked(k == state["backend"])
            a.blockSignals(False)
        for a, v in ((toggle, state["enabled"]), (mirror_act, state["mirror"])):
            a.blockSignals(True)
            a.setChecked(v)
            a.blockSignals(False)

    menu.aboutToShow.connect(refresh_tray)
    refresh_tray()
    tray_timer = QTimer()
    tray_timer.timeout.connect(refresh_tray)
    tray_timer.start(1000)

    tray.setContextMenu(menu)  # right click

    def on_tray(reason):
        R = QSystemTrayIcon.ActivationReason
        if reason in (R.Trigger, R.MiddleClick):  # left / middle click
            if console.isVisible() and console.isActiveWindow():
                console.hide()
            else:
                show_console()

    tray.activated.connect(on_tray)
    tray.show()

    log("TFT (TF2 Translate) started")
    log(f"Steam libraries searched: {[str(l) for l in steam_libraries()] or 'none found'}")
    # Apply Steam TF2 launch options immediately on every run (autostart + rcon/condebug).
    try:
        ensure_tf2_launch_options()
    except Exception as e:
        log(f"launch-options setup failed: {e}")
    threading.Thread(target=watch_steam_and_repatch, daemon=True).start()
    threading.Thread(target=watch_tf2_and_exit, daemon=True).start()
    threading.Thread(target=ensure_recommended_model_download, daemon=True).start()
    threading.Thread(target=watch_log, daemon=True).start()
    threading.Thread(target=mirror_worker, daemon=True).start()
    if state["backend"] == "ollama":
        threading.Thread(target=ollama_warmup, daemon=True).start()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
