"""Ustaad | Private, offline practice from notes and exam papers."""
from __future__ import annotations

import argparse
import collections
import io
import json
import logging
import math
import os
from pathlib import Path
import random
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX_BYTES = 32 * 1024 * 1024
MAX_PAGES = 400
MAX_TEXT = 1_500_000
MAX_SENTENCES = 12000
HISTORY = Path.home() / ".ustaad" / "scores.json"
LOCK = threading.Lock()
SLOT = threading.Semaphore(2)
logging.getLogger("pypdf").setLevel(logging.ERROR)


class StudyError(Exception):
    """A message that can be displayed directly to a learner."""


def tidy(s):
    return re.sub(r"\s+", " ", s).strip()


def normalise(s):
    return tidy(unicodedata.normalize("NFKC", s).replace("’", "'").casefold()).strip(" .!?,")


def ocr_page(raw, number):
    """Use optional Poppler and Tesseract tools, always on this machine."""
    if not (shutil.which("pdftoppm") and shutil.which("tesseract")):
        return ""
    try:
        image = subprocess.run(
            ["pdftoppm", "-f", str(number), "-l", str(number), "-scale-to", "2100",
             "-singlefile", "-gray", "-"], input=raw, capture_output=True, timeout=25, check=True)
        result = subprocess.run(["tesseract", "stdin", "stdout", "-l", "eng"],
                                input=image.stdout, capture_output=True, timeout=40, check=True)
        return result.stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return ""


def read_pdf(raw):
    try:
        from pypdf import PdfReader
    except ImportError:
        raise StudyError("PDF support is missing. Run python -m pip install pypdf once, or paste text.")
    if b"%PDF-" not in raw[:1024]:
        raise StudyError("Choose a PDF file, or paste your notes as text.")
    try:
        pdf = PdfReader(io.BytesIO(raw), strict=False)
        if pdf.is_encrypted and not pdf.decrypt(""):
            raise StudyError("This file is locked. Open it with its password and export an unlocked copy.")
        if len(pdf.pages) > MAX_PAGES:
            raise StudyError(f"Choose up to {MAX_PAGES} pages. Try saving one chapter as a PDF.")
        pages, skipped, scanned, total, attempts = [], [], [], 0, 0
        for n, page in enumerate(pdf.pages, 1):
            try:
                text = page.extract_text() or ""
            except Exception:
                text = ""
            if len(re.findall(r"\w", text)) < 12 and attempts < 12:
                attempts += 1
                recognized = ocr_page(raw, n)
                if len(recognized.strip()) > len(text.strip()):
                    text = recognized
                    scanned.append(n)
            if len(re.findall(r"\w", text)) < 12:
                skipped.append(n)
                text = ""
            total += len(text)
            if total > MAX_TEXT:
                raise StudyError("This document has too much text. Try a shorter section.")
            pages.append(text)
    except StudyError:
        raise
    except Exception:
        raise StudyError("I couldn’t open this PDF. Try an unlocked copy or paste its text.")
    if not any(pages):
        raise StudyError("I couldn’t read text from this PDF. Paste the text, use a searchable PDF, or install Tesseract and Poppler for scans.")
    notes = []
    if scanned:
        notes.append(f"OCR read {len(scanned)} scanned page(s). Check formulas against the PDF.")
    if skipped:
        nums = ", ".join(str(x) for x in skipped[:6]) + ("…" if len(skipped) > 6 else "")
        notes.append(f"Skipped pages with little or no readable text ({nums}).")
    return pages, notes


def clean_pages(pages):
    blocks = []
    repeats = collections.Counter()
    for text in pages:
        text = unicodedata.normalize("NFKC", text).replace("\xad", "")
        text = re.sub(r"([a-z])-[ \t]*\n\s*([a-z])", r"\1\2", text)
        lines = [tidy(line) for line in text.splitlines() if tidy(line)]
        # Some exam writers put each question number in its own text box.
        for i in range(len(lines)-1):
            if (re.fullmatch(r"(?:Q(?:uestion)?\s*)?[1-9]\d{0,2}[.)]?", lines[i], re.I)
                    and (CUE.match(lines[i+1]) or lines[i+1].startswith("(a)"))):
                lines[i+1] = lines[i] + " " + lines[i+1]
                lines[i] = ""
        blocks.append(lines)
        repeats.update(set(lines[:2] + lines[-2:]))
    for n, lines in enumerate(blocks, 1):
        kept = []
        for i, line in enumerate(lines):
            if not line:
                continue
            if (i < 2 or i >= len(lines) - 2) and len(line) < 100 and repeats[line] >= max(3, len(pages)*.55):
                continue
            if re.fullmatch(r"(?:page )?\d{1,4}(?: of \d+)?|\W+", line, re.I):
                continue
            if re.match(r"^(?:©|\[?turn over\b|blank page|do not write|additional page|please turn over)", line, re.I):
                continue
            kept.append(line)
        yield n, kept


STOP = set("""a an the these those their there into its because when what where why how which who whose
with without within for from of to at in on by than through between under over about across or and as but
is are was were will would should shall have has had can could may might must be been being that this it
they them we you your our his her she he all some such no not if most many more less only each both called
used known also use using one two first example following same given shown above below other any often
does do did explain describe state calculate find answer define give show name write question determine
tell identify list suggest complete choose select page marks mark figure diagram section total during
then so thus therefore while here just much after before means get goes need results depends starts
occurs happens make makes made form forms contains includes called refers there becomes seen important
definition term process different key number part type main common typically help helps another example""".split())
TOKEN = re.compile(r"[^\W_]+(?:[-’'][^\W_]+)*", re.UNICODE)
CUE = re.compile(r"^(?:what|where|which|when|how|why|explain|state|name|list|suggest|describe|"
                 r"give|define|calculate|show|find|determine|identify|compare|outline|write|draw|"
                 r"evaluate|discuss|complete|choose|select|estimate|prove|work out|solve|sketch)\b", re.I)


def stem(w):
    w = w.casefold()
    if len(w) > 5 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
        return w[:-1]
    return w


def terms(text):
    return [stem(w) for w in TOKEN.findall(text) if w.casefold() not in STOP and len(w) > 1]


def snippets(blocks):
    """Join wrapped PDF lines while preserving chapter and list boundaries."""
    seen = set()
    for page, lines in blocks:
        buffer = ""
        for line in lines + [""]:
            bullet = bool(re.match(r"^(?:[•▪●]|[-–*]\s|\d{1,3}[.)]\s)", line))
            line = re.sub(r"^(?:[•▪●]|[-–*]\s)\s*", "", line)
            heading = not CUE.match(line) and not line[:1].isdigit() and len(line.split()) < 6 and (line.isupper() or line.istitle() or (not buffer and line[:1].isupper() and " " in line and not re.search(r"[.:?!]|\b(?:is|are|has|was|will|by|in|of|on|can|an|the|a)$", line))) and not re.search(r"[.!?]$", line)
            if not line or heading or bullet or (buffer and re.search(r"[.!?]$", buffer)):
                if buffer:
                    for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9“\"(])|(?<=؛)\s+|(?<=۔)\s*", buffer):
                        s = tidy(s)
                        if 12 <= len(s) <= 850 and s.casefold() not in seen:
                            seen.add(s.casefold())
                            yield page, s
                            if len(seen) >= MAX_SENTENCES:
                                return
                buffer = ""
            if not heading:
                buffer = tidy(buffer + " " + line)


def dot(a, b):
    if len(a) > len(b):
        a, b = b, a
    return sum(x * b.get(w, 0) for w, x in a.items())


class Tutor:
    """Fit a sparse TF-IDF index and a small TextRank graph to each document."""
    def __init__(self, rows):
        self.rows = rows
        self.counts = [collections.Counter(terms(s)) for _, s in rows]
        self.df = collections.Counter(w for counts in self.counts for w in counts)
        self.idf = {w: 1 + math.log((1+len(rows))/(1+n)) for w, n in self.df.items()}
        self.vectors = [self.vector(c) for c in self.counts]
        self.rank = self.centrality()

    def vector(self, counts):
        vec = {w: (1 + math.log(n)) * self.idf[w] for w, n in counts.items() if w in self.idf}
        length = math.sqrt(dot(vec, vec)) or 1
        return {w: x/length for w, x in vec.items()}

    def centrality(self):
        # Link to nearby sentences sharing a term. Cap neighbours for long textbooks.
        graph = [dict() for _ in self.rows]
        last = collections.defaultdict(lambda: collections.deque(maxlen=3))
        for i, vec in enumerate(self.vectors):
            neighbours = set()
            for w in sorted(vec, key=vec.get, reverse=True)[:6]:
                neighbours.update(last[w])
                last[w].append(i)
            for j in neighbours:
                sim = dot(vec, self.vectors[j])
                if sim > .085:
                    graph[i][j] = graph[j][i] = sim
        ranks = [1.] * len(graph)
        totals = [sum(edges.values()) or 1 for edges in graph]
        for _ in range(8):
            ranks = [.15 + .85 * sum(v * ranks[j] / totals[j] for j, v in edges.items()) for edges in graph]
        return ranks

    def ask(self, query):
        counts = collections.Counter(terms(query))
        q = self.vector(counts)
        if not q:
            return []
        ranked = []
        for i, vec in enumerate(self.vectors):
            score = dot(q, vec)
            if score <= 0:
                continue
            overlap = len(counts.keys() & vec.keys()) / len(counts)
            page, sentence = self.rows[i]
            if overlap < .34 or (len(counts) >= 2 and len(vec.keys() & counts.keys()) < 2 and overlap < .5):
                continue
            # A declarative passage is a better answer than the same question repeated.
            score = (.68 * score + .30 * overlap + .02 * min(3, self.rank[i]))
            if sentence.endswith("?") or CUE.match(sentence):
                score *= .25
            ranked.append((score, -i, {"page": page, "text": sentence}))
        ranked.sort(reverse=True)
        return [item for score, _, item in ranked[:3] if score >= ranked[0][0]*.52]

    def candidates(self, i):
        sentence = self.rows[i][1]
        words = list(TOKEN.finditer(sentence))
        if not 4 <= len(words) <= 70 or "?" in sentence or CUE.match(sentence) or re.search(r"\.{4,}", sentence):
            return []
        candidates = []
        # A glossary entry may use a colon instead of an explicit definition.
        glossary = re.match(r"^([\w-]+(?: [\w-]+){0,3})\s*[:–—]\s+\S", sentence)
        if glossary and terms(glossary[1]):
            candidates.append((10.0, glossary[1]))
        # Prefer whole defined terms, including phrases such as 'kinetic energy'.
        definition = re.match(r"^(?:(?:A|An|The) )?([\w-]+(?: [\w-]+){0,3}?)\s+"
                              r"(?:is|are|means|refers to|describes|occurs when|:|–|—)\s+", sentence, re.I)
        if definition and not re.search(r" (?:known as|called|termed) ", sentence, re.I):
            term = definition[1]
            if terms(term) and term.lower().split()[0] not in STOP | {"it", "there"}:
                candidates.append((9.0, term))
        for pos, m in enumerate(words):
            word = m[0]
            if word.casefold() in STOP or len(word) < 3 or not word.isalpha():
                continue
            root = stem(word)
            if sentence.casefold().count(word.casefold()) > 1:
                continue
            val = math.log1p(self.df[root]) + min(len(word), 13)*.12
            val += .8 if pos == 0 or word.isupper() else 0
            if word.endswith(("ly", "ed", "ing")):
                val -= .85
            if re.search(r"(?:called|known as|termed) $", sentence[:m.start()], re.I):
                val += 4
            candidates.append((val, word))
        return sorted(candidates, reverse=True)

    def cards(self):
        choices, taken, seen = [], set(), set()
        for i in sorted(range(len(self.rows)), key=lambda k: -self.rank[k]):
            page, sentence = self.rows[i]
            for _, term in self.candidates(i):
                if normalise(term) in taken:
                    continue
                question = re.sub(r"(?<!\w)" + re.escape(term) + r"(?!\w)", "_____", sentence, flags=re.I)
                if question == sentence or question in seen:
                    continue
                taken.add(normalise(term))
                seen.add(question)
                choices.append(dict(page=page, prompt=question, answer=term, source=sentence,
                                    kind="gap", options=[], order=i))
                break
            if len(choices) == 240:
                break
        rng = random.Random(23)
        for item in choices:
            right = item["answer"]
            pool = [v for v in choices if v is not item and v["answer"].lower() not in item["source"].lower()
                    and right.lower() not in v["answer"].lower()]
            # Favour alternatives of similar length and from the same part of the notes.
            pool.sort(key=lambda v: (abs(len(v["answer"].split())-len(right.split())),
                                     abs(item["order"]-v["order"]) + rng.random()*8))
            if len(pool) >= 2:
                item["options"] = [right] + [v["answer"] for v in pool[:3]]
                rng.shuffle(item["options"])
        return choices


START = re.compile(r"^(?:(?:question|q)\s*)?([1-9]\d{0,2})(?:[.):]\s*|\s+)(?=\S)(.*)$", re.I)
KEY_HEADER = re.compile(r"^(?:answers?|answer key|mark scheme|solutions?)\s*:?\s*$", re.I)
OPTION = re.compile(r"^\(?([A-E])[.):]?\s+(.+)$")
DOTTED = re.compile(r"(?:\.{4,}|_{4,}|…{2,}|(?:\.\s){5,})")


def answer_map(s):
    mapping = {}
    for line in s.splitlines():
        line = tidy(line)
        if not line:
            continue
        # A multi-column MCQ mark scheme such as "1 B  2 C  3 A".
        if re.fullmatch(r"(?:\d{1,3}[.):\-]?\s*[A-Ea-e][,; ]*)+", line):
            for n, value in re.findall(r"(\d{1,3})[.):\-]?\s*([A-Ea-e])", line):
                mapping[str(int(n))] = value.upper()
        else:
            match = START.match(line)
            if match:
                mapping[match[1]] = match[2].strip()
    return mapping


def exam_cards(blocks):
    groups, loose, key_lines = [], [], []
    in_key, current = False, None
    for page, lines in blocks:
        for line in lines:
            if KEY_HEADER.match(line) and (groups or loose):
                in_key = True
                continue
            if in_key:
                key_lines.append(line)
                continue
            marker = START.match(line)
            if marker and (not re.match(r"^\d+(?:\.\d+|\s+(?:cm|kg|mm|km|Hz|mol)\b)", line)):
                current = {"page": page, "num": marker[1], "lines": [marker[2]]}
                groups.append(current)
            elif current:
                if not re.match(r"^(?:\[?total\b|end of (?:paper|questions)|\[?\d+\s*marks?\]?$)", line, re.I):
                    current["lines"].append(line)
            elif (CUE.match(line) or line.endswith("?")) and len(line) >= 10:
                loose.append({"page": page, "num": str(len(loose)+1), "lines": [line]})
    key = answer_map("\n".join(key_lines))
    cards = []
    for group in (groups or loose):
        body, options, correct, last = [], {}, "", None
        for raw in group["lines"]:
            line = DOTTED.sub(" ", raw).strip()
            if not line or re.fullmatch(r"\[\d+\]", line):
                continue
            solution = re.match(r"^(?:answer|ans\.?|solution)\s*[:=]\s*(.+)", line, re.I)
            if solution:
                correct = solution[1].strip()
                continue
            choice = OPTION.match(line)
            if choice and ord(choice[1])-65 == len(options) and body:
                last = choice[1]
                options[last] = choice[2]
            elif last:
                options[last] += " " + line
            else:
                body.append(line)
        if len(options) < 2:
            body.extend(k+" "+v for k,v in options.items())
            options = {}
        prompt = tidy(" ".join(body))
        if len(prompt) < 4:
            continue
        # Inline MCQs on a single line.
        parts = re.split(r"\s+\(?([A-E])[.)]?\s+(?=\S)", prompt)
        if len(parts) >= 7 and parts[1::2] == list("ABCDE"[:len(parts)//2]) and not options:
            prompt, options = parts[0], dict(zip(parts[1::2], parts[2::2]))
        if not options and not (CUE.match(prompt) or re.search(
                r"\?|\[\d+\]|\(a\)|\b(?:state|explain|calculate|find|write|describe|determine|"
                r"show that|which|what|how|give|solve|draw|evaluate|discuss)\b", prompt, re.I)):
            continue
        if re.match(r"^(?:answer (?:all|any|the)|read |do not |you must )", prompt, re.I):
            continue
        num = group["num"]
        answer = correct or key.get(num, "")
        if options:
            for letter, value in options.items():
                if normalise(answer) in (normalise(value), letter.lower()):
                    answer = letter
                    break
        if options and answer not in options:
            answer = ""
        cards.append(dict(kind="exam", num=num, page=group["page"], prompt=prompt[:3000],
                          options=list(options.values()), answer=answer, source=""))
    return cards[:240]


def prepare(pages, warnings):
    blocks = list(clean_pages(pages))
    rows = list(snippets(blocks))
    model = Tutor(rows)
    notes = model.cards()
    exam = exam_cards(blocks)
    if not exam and not notes and not rows:
        raise StudyError("There isn’t enough readable text. Try a longer section or paste your notes.")
    if len(rows) >= MAX_SENTENCES:
        warnings.append(f"Using the first {MAX_SENTENCES:,} passages. Choose a chapter for more detail.")
    kind = "exam" if exam and (len(exam) > 1 or not notes or len(notes) < 3) else "notes"
    return model, dict(pages=len(pages), warnings=warnings, notes=notes, exam=exam, kind=kind)


SAMPLES = {
    "physics": """Energy and motion
Kinetic energy is the energy an object has because of its motion.
Gravitational potential energy is the energy stored by an object because of its height in a gravitational field.
Power is the rate at which energy is transferred.
Work is done when a force moves an object in the direction of the force.
The unit of energy is called the joule.
Efficiency is the fraction of the input energy that is transferred usefully.
Friction is a force that opposes relative motion between surfaces.
Energy cannot be created or destroyed, but it can be transferred between objects.
\fForces
Velocity is the rate of change of displacement.
Acceleration is the rate of change of velocity.
Momentum is the product of mass and velocity.
Inertia is the tendency of an object to resist changes in its motion.
Weight is the gravitational force acting on an object.
Mass is a measure of the amount of matter in an object.
A balanced set of forces produces zero resultant force.""",
    "computer": """Computer Science • Practice paper
1 Which component stores data temporarily while a computer is running?
A Hard disk
B RAM
C ROM
D Optical disc
2 What is the denary value of the binary number 1010?
A 8
B 9
C 10
D 12
3 Which logic gate outputs 1 only when both of its inputs are 1?
A AND
B OR
C NAND
D XOR
4 Which data structure removes the first item that was added?
A Stack
B Tree
C Graph
D Queue
5 Which type of software translates a whole source program before execution?
A Editor
B Compiler
C Driver
D Debugger
\f6 What is the smallest unit of binary data?
A Byte
B Kilobyte
C Bit
D Nibble
7 How many different values can an unsigned 8-bit number represent?
A 128
B 255
C 256
D 512
8 Which device directs data packets between networks?
A Router
B Monitor
C Keyboard
D Printer
Answer key
1 B 2 C 3 A 4 D 5 B 6 C 7 C 8 A"""
}


def history(action="list", data=None):
    with LOCK:
        try:
            items = json.loads(HISTORY.read_text(encoding="utf-8"))
            if not isinstance(items, list):
                items = []
        except (ValueError, OSError):
            items = []
        if action == "list":
            return items
        if action == "clear":
            HISTORY.unlink(missing_ok=True)
            return []
        if action == "save":
            total, score, manual = (int(data[k]) for k in ("total", "score", "manual"))
            if not (0 <= score <= total <= 240 and 0 <= manual <= total and total > 0):
                raise StudyError("Invalid score.")
            entry = dict(title=str(data["title"])[:120], total=total, score=score, manual=manual,
                         mode="Quiz" if data["mode"] == "quiz" else "Practice", date=int(time.time()))
            items = [entry] + items[:99]
            HISTORY.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=HISTORY.parent, delete=False) as temp:
                json.dump(items, temp)
            os.replace(temp.name, HISTORY)
        return items


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, obj, code=200, html=False):
        body = (obj if html else json.dumps(obj, ensure_ascii=False)).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ("text/html" if html else "application/json") + "; charset=utf-8")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def allowed(self):
        return self.headers.get("Host") == self.server.host and self.path.startswith(self.server.route)

    def do_GET(self):
        if not self.allowed() or self.path != self.server.route:
            return self.send({}, 404)
        self.send(UI, html=True)

    def do_POST(self):
        if not self.allowed() or self.headers.get("Origin") != "http://" + self.server.host:
            return self.send({}, 403)
        if self.headers.get("X-Ustaad") != "local":
            return self.send({}, 403)
        if not SLOT.acquire(blocking=False):
            return self.send({"error": "Please wait for the current file to finish."}, 429)
        try:
            self.connection.settimeout(60)
            action = self.path[len(self.server.route):]
            size = int(self.headers.get("Content-Length", 0))
            if not 0 <= size <= MAX_BYTES:
                raise StudyError("Choose a file smaller than 32 MB.")
            raw = self.rfile.read(size)
            data = {} if action == "pdf" else json.loads(raw or b"{}")
            if action in ("list", "save", "clear"):
                return self.send(history(action, data))
            if action == "ask":
                model = self.server.models.get(data.get("id"))
                if model is None:
                    raise StudyError("This document is no longer open. Choose it again.")
                return self.send(model.ask(str(data.get("query", ""))[:500]))
            if action == "forget":
                self.server.models.pop(data.get("id"), None)
                return self.send({})
            if action == "pdf":
                pages, warnings = read_pdf(raw)
            elif action == "sample":
                pages, warnings = SAMPLES[data["sample"]].split("\f"), []
            elif action == "text":
                s = data["text"].strip()
                if len(s) > MAX_TEXT:
                    raise StudyError("Paste a shorter section.")
                pages, warnings = [s], []
            else:
                return self.send({}, 404)
            model, doc = prepare(pages, warnings)
            doc["id"] = secrets.token_urlsafe(16)
            with LOCK:
                while len(self.server.models) >= 2:
                    self.server.models.pop(next(iter(self.server.models)))
                self.server.models[doc["id"]] = model
            self.send(doc)
        except StudyError as err:
            self.send({"error": str(err)}, 400)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except Exception:
            self.send({"error": "Couldn’t finish that action. Try a smaller file or paste the text."}, 400)
        finally:
            SLOT.release()


def new_server(port=0):
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.host = "127.0.0.1:" + str(server.server_port)
    server.route = "/" + secrets.token_urlsafe(20) + "/"
    server.models = {}
    return server


def main():
    parser = argparse.ArgumentParser(description="Ustaad offline study tool")
    parser.add_argument("--no-browser", action="store_true", help="print the local address without opening it")
    args = parser.parse_args()
    with new_server() as server:
        url = "http://" + server.host + server.route
        print("Ustaad is running on this computer.\n" + url +
              "\nKeep this window open while studying. Press Ctrl+C to quit.", flush=True)
        if not args.no_browser:
            threading.Timer(.3, webbrowser.open, args=[url]).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


UI = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Ustaad · Offline study</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 40 40'%3E%3Crect width='40' height='40' rx='10' fill='%23156851'/%3E%3Cpath d='M6 10q9 0 13 5v17q-4-5-13-5M34 10q-9 0-13 5v17q4-5 13-5' fill='%23fffdf6'/%3E%3C/svg%3E">
<style>
:root{--ink:#15392f;--green:#14634e;--accent:#e5a53c;--muted:#5b706a;--paper:#faf9f4;--mist:#e9f3eb;--line:#dae3db;--red:#9f3c28}
*{box-sizing:border-box}
body{margin:0;background:var(--paper);color:var(--ink);font:16px/1.55 "Segoe UI",Arial,sans-serif}
button,input,textarea,select{font:inherit;color:inherit}
button,a,label,select{touch-action:manipulation}
button,select{cursor:pointer}
button:disabled{opacity:.48;cursor:default}
button,a{transition:background-color .15s,border-color .15s,box-shadow .15s}
button{border:0;background:transparent;padding:0;font-size:15px;font-weight:600}
:focus-visible{outline:3px solid #cd8321;outline-offset:4px}
a{color:var(--green);font-weight:600}
p,h1,h2,h3{margin:0;overflow-wrap:anywhere}
h1,h2,.brand{font-family:Georgia,"Times New Roman",serif;letter-spacing:-.036em;line-height:1.14}
h1{font-size:clamp(34px,4.6vw,52px)}
h2{font-size:32px}
h3{font-size:20px;line-height:1.35;letter-spacing:-.02em}
p{color:var(--muted);line-height:1.55}
svg{display:block;flex:none}
.i{width:21px;height:21px;stroke:currentColor;fill:none;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
header{border-bottom:1px solid var(--line);background:#fffefa}
.bar,.between,.row,.brand,nav,.btn,.pill,.link,.item,.tag{display:flex;align-items:center;gap:10px}
.bar,.between{justify-content:space-between}
.row,.between{flex-wrap:wrap}
.bar{height:80px;max-width:1160px;margin:auto;padding:0 34px}
.brand{font-size:32px;letter-spacing:-1.2px;gap:9px;color:#123f32}
nav{gap:32px;height:100%}
nav button{height:100%;display:flex;align-items:center;gap:8px;position:relative;color:var(--muted);font-weight:500}
nav button.on,nav button:hover{color:var(--green)}
nav button.on{font-weight:700}
nav button.on:after{content:"";position:absolute;height:3px;border-radius:4px;bottom:0;left:0;right:0;background:var(--green)}
nav .i{width:19px}
.pill{background:var(--mist);color:var(--green);padding:6px 13px;font-size:13px;font-weight:600;border-radius:24px;gap:7px}
.pill:before{content:"";width:8px;height:8px;background:#328060;border-radius:10px}
main{width:min(940px,100% - 52px);margin:0 auto 50px;outline:0}
.hero{display:flex;position:relative;align-items:center;justify-content:space-between;gap:16px;margin:36px 0 22px}
.hero .intro{padding:14px 0}
.hero h1{font-size:clamp(36px,4.4vw,52px);font-weight:600}
.hero p{margin-top:17px;font-size:18px}
.art{width:27%;min-width:195px;max-width:273px}
.under{display:inline-block;position:relative;z-index:0}
.under svg{position:absolute;left:-4%;width:108%;bottom:-6px;z-index:-1}
.box{background:white;border:1px solid var(--line);border-radius:20px;box-shadow:0 3px 5px #18362d04,0 7px 24px #31443104;padding:32px}
.upload{padding:14px}
.drop{display:flex;align-items:center;justify-content:center;flex-direction:column;border:2px dashed #a4c7b5;background:#f2f8f2;border-radius:13px;padding:30px 14px;text-align:center}
.drop.hover,.drop:hover{background:#ebf5ec;border-color:#57917b}
.drop h3{margin:12px 0 3px;font-size:23px}
.drop p{font-size:15px}
.btn{background:var(--green);color:white;display:inline-flex;justify-content:center;min-height:46px;padding:11px 22px;border-radius:10px;text-decoration:none;font-weight:600;border:1px solid transparent;gap:9px}
.btn:not(:disabled):hover{background:#0d4939}
.btn.secondary{background:white;color:var(--green);border-color:#c8d8ce}
.btn.secondary:hover,.tab:hover,.opt:hover:not(:disabled),.link:hover{background:var(--mist)}
.drop .btn{margin-top:21px;padding:12px 27px;min-width:176px;font-size:16px}
.link{color:var(--green);gap:7px;border-radius:7px;padding:5px 8px;font-weight:600;font-size:14px}
.link .i,.small .i{height:17px;width:17px}
.alt{display:flex;justify-content:center;align-items:center;margin:14px 0 0;color:var(--muted);font-size:14px;gap:0}
.alt .link{text-decoration:underline;text-underline-offset:3px;padding:3px 5px}
.privacy{display:flex;gap:7px;align-items:center;justify-content:center;color:var(--muted);font-size:14px;margin:16px auto 0;text-align:center}
.privacy .i{width:16px;height:16px}
.samples{margin:34px 0 14px;font-size:18px;font-weight:600}
.grid{display:grid;gap:16px;grid-template-columns:1fr 1fr}
.item{background:white;border:1px solid var(--line);padding:19px 21px;text-align:left;border-radius:15px;gap:15px;min-width:0;box-shadow:0 2px 4px #18362d03}
.item:hover{border-color:#88ad9d;box-shadow:0 3px 10px #1a5d4610}
.item>span:not(.icon){flex:1;min-width:0;overflow-wrap:anywhere}
.item strong{font-size:17px;display:block;margin:0 0 2px}
.item small,.small,small{font-size:14px;color:var(--muted);font-weight:400}
.icon{width:50px;height:50px;display:grid;place-items:center;border-radius:14px;background:#e0eee6;flex:none;color:#146349}
.icon .i{width:27px;height:27px;stroke-width:1.65}
.blue{color:#325897;background:#e4efff}
.gold{color:#985714;background:#fff0ce}
.item>.i{color:var(--green)}
.field,select{padding:12px 14px;border-radius:10px;background:white;border:1px solid #bbcec4;max-width:100%}
.field{display:block;resize:vertical;width:100%;margin:9px 0 14px;font-weight:400}
label{font-weight:600;font-size:15px}
details{border-top:1px solid var(--line);margin-top:19px;padding-top:16px}
summary{cursor:pointer;color:var(--green);font-weight:600;overflow-wrap:anywhere}
details p{margin-top:8px}
.narrow{max-width:770px;margin:40px auto}
.narrow h1{font-size:clamp(32px,4vw,42px);margin:16px 0 12px}
.narrow h2{margin-bottom:10px}
.narrow .box{margin:20px 0}
.doc{display:flex;align-items:center;gap:13px;min-width:0}
.doc>div{min-width:0;flex:1}
.doc strong{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-size:17px}
.doc .icon{width:43px;height:43px;border-radius:11px}
.doc .icon .i{width:23px;height:23px}
.sep{height:1px;background:var(--line);margin:23px 0}
.stack{display:grid;gap:12px;margin:20px 0 0}
.tag{font-size:13px;font-weight:600;color:var(--green);letter-spacing:.02em}
.tab{padding:7px 15px;border-radius:50px;color:var(--muted);border:1px solid var(--line);background:white;font-size:14px}
.tab.chosen,.opt.chosen{background:var(--mist);color:#114533;border-color:var(--green)}
.small.btn{padding:8px 14px;min-height:38px;font-size:14px}
.error,.info,.feedback{background:#fff3d8;border-radius:12px;padding:15px 18px;margin:17px 0;font-size:15px;color:#744b13;overflow-wrap:anywhere}
.error,.wrong{color:var(--red);background:#fff0eb}
.right{background:#e3f3e9;color:#165438}
.negative{color:var(--red)}
.feedback p{color:inherit;margin-top:6px}
.feedback .small{color:inherit}
.progress{background:#e3eae4;height:7px;border-radius:5px;margin:13px 0 22px;overflow:hidden}
.progress div{height:100%;background:#328267;border-radius:5px}
.prompt{font-weight:600;font-size:clamp(19px,2vw,24px);line-height:1.45;letter-spacing:-.012em;white-space:pre-wrap;overflow-wrap:anywhere;margin:13px 0 18px}
.blank{color:var(--green);letter-spacing:.04em}
.opt{display:flex;align-items:center;gap:15px;border:1px solid #cfdcd3;border-radius:12px;padding:14px 16px;text-align:left;font-size:16px;font-weight:500;background:white;overflow-wrap:anywhere}
.opt b{display:grid;place-items:center;flex:none;border-radius:8px;background:#f0f3ed;color:#476257;width:32px;height:32px}
.opt.chosen b{color:white;background:var(--green)}
.opt:disabled{opacity:1}
.result{text-align:center;padding:5px 0 15px}
.score{font-size:56px;font-weight:700;color:var(--green);line-height:1.3}
.result h2{margin-top:8px}
.result p{margin-bottom:12px}
.center{justify-content:center}
.review{margin-bottom:12px}
.review summary{font-weight:500;color:var(--ink)}
.review b{margin-right:9px}
.entry{padding:18px 0;border-top:1px solid var(--line);display:flex;gap:12px;align-items:center;justify-content:space-between}
.entry:first-child{border:0;padding-top:0}
.entry:last-child{padding-bottom:0}
.entry>div:first-child{flex:1;min-width:0;overflow-wrap:anywhere}
.entry strong{display:block}
.entry .mark{font-size:21px;font-weight:700;color:var(--green)}
.answer{font-size:18px;line-height:1.6;color:var(--ink);margin-top:10px;white-space:pre-wrap}
.loading{text-align:center;padding:72px 18px;margin:50px auto}
.spin{border:4px solid #d6e8dd;border-top-color:#1a6a51;border-radius:50%;width:46px;height:46px;margin:0 auto 20px;animation:turn 1s linear infinite}
@keyframes turn{to{transform:rotate(360deg)}}
@media(max-width:850px){
.hero h1{max-width:470px}.hero p{font-size:16px;max-width:460px}.bar{padding:0 25px}
.art{width:31%}.item{padding:16px;gap:12px}.item strong{font-size:16px}.item small{font-size:13px}
}
@media(max-width:650px){
.bar{height:68px;padding:0 18px;gap:6px}.brand{font-size:26px;gap:6px}.brand svg{width:33px}nav{gap:18px}nav button{font-size:14px;gap:4px}nav .i{width:16px}
.pill{display:none}main{width:calc(100% - 32px);margin-bottom:26px}
.hero{margin:25px 0 19px;gap:4px}.hero .intro{padding:0;flex:1}.hero h1{font-size:32px;letter-spacing:-1.05px;max-width:300px}
.art{min-width:0;width:32%;position:absolute;right:0;top:0;max-height:105px}.hero h1{width:69%}
.hero p{font-size:15px;max-width:none;margin-top:15px}.drop{padding:23px 9px}.drop h3{font-size:19px}.drop p{font-size:14px}
.privacy{font-size:13px}.grid{grid-template-columns:1fr;gap:11px}.samples{margin-top:27px}.icon{width:43px;height:43px}
.box{padding:20px 16px;border-radius:16px}.upload{padding:9px}.narrow{margin-top:24px}
.narrow .box{margin:15px 0}.item{padding:14px 12px}.item small{display:block;line-height:1.4}
.btn{padding:11px 16px}.field,select{font-size:16px}.tab{padding:7px 11px}.doc .link{font-size:13px}.questionFooter .btn{width:100%}
}
@media(max-width:380px){nav .i{display:none}.art{width:29%}.hero h1{font-size:28px}.doc .icon{display:none}}
@media(min-width:651px) and (max-height:860px){
 .bar{height:70px}.hero{margin:18px 0 15px}.art{width:24%}.drop{padding:20px 12px}
 .drop .btn{margin-top:15px}.samples{margin:20px 0 12px}.privacy{margin-top:12px}
 .narrow{margin:24px auto}.narrow .box{padding:24px;margin:15px 0}.opt{padding:10px 15px}
 .sep{margin:17px 0}.prompt{font-size:22px}.progress{margin-bottom:15px}main{margin-bottom:18px}
}
.legacy nav button+button{margin-left:28px}
.legacy nav .i,.legacy .privacy svg,.legacy .link svg,.legacy .brand svg,.legacy .pill:before{margin-right:7px}
.legacy .icon,.legacy .opt b{margin-right:14px}
.legacy .btn svg{margin-right:9px}.legacy #submit svg,.legacy form .btn svg{margin:0 0 0 9px}
.legacy .row>*+*{margin-left:8px}
@media(prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
</style>
</head><body>
<header><div class="bar">
<button class="brand" data-act="home" aria-label="Ustaad home">
<svg width="43" height="43" viewBox="0 0 48 48" aria-hidden="true">
<path fill="#15644c" d="M2 13Q11 12 22 19V42Q12 36 2 37Z M46 13Q37 12 26 19V42Q36 36 46 37Z"/>
<path fill="#419476" d="M7 7Q16 7 22 14V17Q14 11 7 11ZM41 7Q32 7 26 14V17Q34 11 41 11Z"/>
<path fill="#efa72e" d="M24 0Q25 7 32 8Q25 9 24 16Q23 9 16 8Q23 7 24 0Z"/>
</svg>Ustaad</button>
<nav aria-label="Main"><button id="study" class="on" data-act="study"></button><button id="history" data-act="history"></button></nav>
<span class="pill" title="Your documents stay on this computer">Offline</span>
</div></header>
<main tabindex="-1" id="app"></main>
<input type="file" accept=".pdf,application/pdf" id="file" hidden>
<template id="books">
<svg class="art" aria-hidden="true" viewBox="0 0 300 177" fill="none" stroke="#1c493b" stroke-width="2.4" stroke-linejoin="round" stroke-linecap="round">
<ellipse cx="151" cy="156" rx="141" ry="10" fill="#e1e7d9" stroke="none"/>
<path d="M225 124C211 87 234 69 268 54Q280 90 225 124Z" fill="#6aab7b"/>
<path d="M226 121Q234 91 257 68M225 123Q235 85 212 53"/>
<path d="M226 111Q188 96 202 40Q237 58 226 111Z" fill="#2e8061"/>
<path d="M227 123Q223 82 210 57M237 118Q249 87 291 91Q282 122 237 118Z" fill="#91be76"/>
<path d="M226 128Q251 100 276 98"/>
<path d="M203 115H265L257 150Q237 160 213 151Z" fill="#dc835d"/>
<path d="M200 111H268L267 122H201Z" fill="#f3b181"/>
<g transform="rotate(-3 103 135)">
<path d="M35 119H199V153H35Q19 152 19 136Q19 121 35 119Z" fill="#306e58"/>
<path d="M53 124H198Q192 135 198 148H53Q40 136 53 124Z" fill="#fff5dd"/>
<path d="M65 131H180M88 141H194" stroke="#c3b798" stroke-width="1.5"/>
<path d="M32 126V146M38 126V146" stroke="#99be89"/>
<path d="M154 134L174 134V164L164 156L154 164Z" fill="#ed9b40"/>
</g>
<g transform="rotate(4 128 107)">
<path d="M49 88H201Q215 88 215 104Q215 119 201 119H49Z" fill="#dd7951"/>
<path d="M49 94H186Q196 105 186 114H49Q55 104 49 94Z" fill="#fff7e5"/>
<path d="M59 100H163M53 107H179" stroke="#c3b798" stroke-width="1.5"/>
<path d="M199 95V111M205 96V110" stroke="#ffc9a3"/>
</g>
<g transform="rotate(-6 103 80)">
<path d="M46 58H184V91H46C26 91 24 58 46 58Z" fill="#f5bd51"/>
<path d="M68 63H183Q176 76 183 86H68Q54 76 68 63Z" fill="#fff7e5"/>
<path d="M77 70H177M109 80H171" stroke="#c3b798" stroke-width="1.5"/>
<path d="M43 66V83M49 66V83"/>
<path d="M95 72H110L107 98L101 92L92 99Z" fill="#39785f"/>
</g>
<g transform="rotate(-15 122 45)">
<path d="M71 40H154L175 46L154 52H71Z" fill="#f9c24d"/>
<path d="M70 40H82V52H70Q63 46 70 40Z" fill="#ed927a"/>
<path d="M83 40V52M88 40V52M155 41L152 46L155 51L174 46Z" fill="#fff1cb"/>
<path d="M164 44V48L174 46Z" fill="#21483b"/>
<path d="M89 46H152" stroke-width="1.4"/>
</g>
<path d="M25 23Q26 38 40 39Q26 40 25 56Q23 40 10 39Q23 37 25 23Z" fill="#ffce60" stroke-width="1.8"/>
<path d="M183 7Q184 16 192 17Q184 18 183 28Q182 18 174 17Q182 16 183 7Z" fill="#f5bd51" stroke-width="1.8"/>
<path d="M246 25V39M239 32H253M53 15L60 24M8 90L17 86M10 102H19" stroke-width="2.7"/>
</svg></template>
<script>
'use strict';
const $=s=>document.querySelector(s);
const app=$('#app'), file=$('#file');
const icons={
 book:'M3 4q5-1 9 2 4-3 9-2v15q-5-1-9 2-4-3-9-2z M12 6v15',
 history:'M3 11a9 9 0 1 1 2 7M3 4v7h6M12 7v5l3 2',
 folder:'M2 7V5a2 2 0 0 1 2-2h5l3 3h8a2 2 0 0 1 2 2v2M2 7v12a2 2 0 0 0 2 2h15l3-11H5L2 20',
 upload:'M12 16V3m-5 5 5-5 5 5M4 15v4q0 2 2 2h12q2 0 2-2v-4',
 lock:'M6 10V7a6 6 0 0 1 12 0v3M5 10h14q1 0 1 2v8q0 1-2 1H6q-2 0-2-1v-8q0-2 1-2zM12 14v3',
 next:'M4 12h16m-6-6 6 6-6 6',back:'M20 12H4m6-6-6 6 6 6',go:'M10 6l6 6-6 6',
 page:'M14 2H5v20h14V7zM14 2v6h5M8 12h8M8 16h6',
 code:'M8 7l-5 5 5 5M16 7l5 5-5 5M14 4l-4 16',
 atom:'M13 12a1 1 0 1 1-2 0 1 1 0 1 1 2 0M20 4C16 0 0 16 4 20S24 8 20 4ZM4 4C8 0 24 16 20 20S0 8 4 4Z',
 quiz:'M7 4H4v18h16V4h-3M8 2h8v4H8zM8 13l3 3 5-6',
 pen:'M4 16L17 3q1-1 2 0l2 2q1 1 0 2L8 20l-6 2zM15 5l4 4M4 16l4 4',
 ask:'M4 3h16q2 0 2 2v11q0 2-2 2H9l-6 4v-4q-1 0-1-2V5q0-2 2-2zM7 9h10M7 13h6',
 retry:'M3 10a9 9 0 1 1 2 8M3 4v6h6',
 close:'M6 6l12 12M18 6L6 18', tick:'M4 12l5 5L20 6'
};
const icon=name=>`<svg class="i" aria-hidden="true" viewBox="0 0 24 24"><path d="${icons[name]}"/></svg>`;
const safe=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const button=(text,act,ic='',cls='btn')=>`<button type="button" class="${cls}" data-act="${act}">${ic?icon(ic):''}${text}</button>`;
const tile=(title,desc,act,ic,color='')=>`<button class="item" data-act="${act}"><span class="icon ${color}">${icon(ic)}</span><span><strong>${title}</strong><small>${desc}</small></span>${icon('next')}</button>`;
// Some older laptop browsers implement grid gaps but ignore flexbox gaps.
if(!CSS.supports('aspect-ratio','1 / 1'))document.body.classList.add('legacy');
$('#study').innerHTML=icon('book')+'Study';
$('#history').innerHTML=icon('history')+'History';
let doc=null, pdfURL='', title='', kind='', limit=5, keyText='', session=null, view='', loading=false;
let lastQuery='', lastAnswers=null, loadId=0, saveError=false, controller;
function render(page,html){
 view=page;
 for(const id of ['study','history']){
  const current=(page==='history')===(id==='history');
  $('#'+id).classList.toggle('on',current);
  if(current)$('#'+id).setAttribute('aria-current','page');else $('#'+id).removeAttribute('aria-current');
 }
 app.innerHTML=(page==='home'||page==='busy')?html:`<div class="narrow">${html}</div>`;
 app.focus({preventScroll:true});
 window.scrollTo(0,0);
}
async function api(action,data={},signal){
 const r=await fetch(action,{method:'POST',headers:{'X-Ustaad':'local'},body:data instanceof Blob?data:JSON.stringify(data),signal});
 const body=await r.json();
 if(!r.ok)throw new Error(body.error||'Please open Ustaad again.');
 return body;
}
const errorText=e=>e instanceof TypeError?'Couldn’t reach Ustaad. Make sure the Python window is still open.':e.message;
function home(error=''){
 if(doc)api('forget',{id:doc.id}).catch(()=>{});
 if(pdfURL)URL.revokeObjectURL(pdfURL);
 doc=null;session=null;pdfURL='';keyText='';lastQuery='';lastAnswers=null;
 render('home',`<div class="hero"><div class="intro"><h1>What are we studying <span class="under">today?<svg viewBox="0 0 160 14" aria-hidden="true"><path fill="#eab041" d="M2 10Q60-6 157 6Q160 10 153 10Q67 5 3 14Z"/></svg></span></h1>
 <p>Turn your notes or past papers into practice questions and quizzes.</p></div>${$('#books').innerHTML}</div>
 ${error?`<div role="alert" class="error">${safe(error)}</div>`:''}
 <section class="box upload"><div class="drop" id="drop">
 <svg viewBox="0 0 78 70" width="76" height="68" aria-hidden="true" fill="none" stroke="#22634f" stroke-width="2.3" stroke-linejoin="round" stroke-linecap="round">
 <g transform="rotate(-10 36 35)"><rect x="15" y="10" width="39" height="51" rx="4" fill="#cee6d7"/></g>
 <path d="M28 5H49L62 18V53Q62 58 57 58H28Q23 58 23 53V10Q23 5 28 5Z" fill="#fffefa"/>
 <path d="M49 5V18H62" fill="#c1e1ce"/><path d="M31 26H52M31 33H45M31 40H40"/>
 <circle cx="57" cy="50" r="15" fill="#15644c"/><path d="M57 57V43M51 49L57 43L63 49" stroke="white"/>
 </svg>
 <h3>Drop your PDF here</h3><p>Notes or past papers · Up to 32 MB</p>
 ${button('Choose PDF','choose','folder')}
 <div class="alt">or ${button('paste text','paste','','link')}</div>
 </div></section>
 <p class="privacy">${icon('lock')}Your files stay on this device.</p>
 <h3 class="samples">Try a sample</h3>
 <div class="grid">${tile('Physics notes','Energy &amp; motion · 2 pages','physics','atom','blue')}
 ${tile('Computer Science paper','Multiple choice · 8 questions','computer','code','gold')}</div>`);
 const drop=$('#drop');
 drop.ondragover=e=>{e.preventDefault();drop.classList.add('hover')};
 drop.ondragleave=()=>drop.classList.remove('hover');
 drop.ondrop=e=>{e.preventDefault();drop.classList.remove('hover');if(e.dataTransfer.files.length)read(e.dataTransfer.files[0])};
}
function paste(){
 render('paste',button('Back','home','back','link')+`<h1>Paste your text</h1><p>Use full sentences for notes, or put each numbered question on a new line.</p>
 <section class="box"><label for="source">Notes or past paper</label><textarea spellcheck="false" dir="auto" class="field" id="source" maxlength="1500000" rows="10" placeholder="Paste your text here…"></textarea>
 <div class="between"><span class="small">Only processed on this computer</span>${button('Continue','text','next')}</div></section>`);
 $('#source').focus();
}
function read(f){
 if(f.size>32*1024*1024)return home('This file is over 32 MB. Try a smaller PDF.');
 if(f.type!=='application/pdf'&&!/\.pdf$/i.test(f.name))return home('Please choose a PDF file, or paste your notes as text.');
 load('pdf',f,f.name);
}
file.onchange=()=>{const f=file.files[0];file.value='';if(f)read(f)};
async function load(type,data,label){
 const id=++loadId;loading=true;controller=new AbortController();
 render('busy',`<div class="loading" role="status"><div class="spin"></div><h2>Preparing your questions…</h2><p>${safe(label)}</p><br>${button('Cancel','cancel','','btn secondary')}</div>`);
 try{
  const result=await api(type,data,controller.signal);
  if(id!==loadId)return;
  doc=result;title=label;kind=doc.kind;limit=5;
  if(type==='pdf')pdfURL=URL.createObjectURL(data);
  setup();
 }catch(e){if(id===loadId)home(errorText(e))}
 finally{if(id===loadId)loading=false}
}
function source(n){
 return pdfURL?`<a href="${pdfURL}#page=${n}" target="_blank" rel="noopener noreferrer">Open PDF · p. ${n}</a>`:`Page ${n}`;
}
function banner(){
 return `<div class="doc"><span class="icon">${icon('page')}</span><div><strong title="${safe(title)}">${safe(title)}</strong><span class="small">${doc.pages} page${doc.pages===1?'':'s'} ${pdfURL?' · '+source(1):''}</span></div>${button('Change','home','','link')}</div>`;
}
function setup(){
 session=null;
 const pool=doc[kind],size=pool.length;
 const counts=[...new Set([5,10,20,size].filter(n=>n<=size))];
 if(!counts.includes(limit))limit=counts[0]||0;
 const missing=kind==='exam'?pool.filter(q=>!q.answer).length:0;
 render('setup',`<section class="box">${banner()}${doc.warnings.map(w=>`<div class="info">${safe(w)}</div>`).join('')}
 <div class="sep"></div><div class="between">
 <div class="row">${['notes','exam'].filter(t=>doc[t].length).map(t=>button((t==='notes'?'Notes':'Past paper')+' · '+doc[t].length,t,'',t===kind?'tab chosen':'tab')).join('')}</div>
 ${size?`<label>Questions &nbsp;<select id="count">${counts.map(n=>`<option value="${n}" ${limit===n?'selected':''}>${n===size?'All '+n:n}</option>`).join('')}</select></label>`:''}</div>
 ${missing?`<details ${keyText?'open':''}><summary>Add an answer key (optional)</summary>
 <p class="small">Use one line per question, such as 1 B or 2 Photosynthesis. Check long answers yourself. Questions without a key are self-marked.</p>
 <textarea spellcheck="false" class="field" id="keys" rows="4" placeholder="1 B&#10;2 A&#10;3 C" aria-label="Answer key">${safe(keyText)}</textarea><div class="small" id="keyStatus" aria-live="polite"></div></details>`:''}
 ${kind==='exam'&&size?`<p class="small" style="margin-top:13px">${missing?'Self-mark questions that have no key. ':'Answers found in the paper. '}${pdfURL?'Open the PDF for diagrams and tables.':''}</p>`:''}</section>
 <h1>How do you want to study?</h1>
 ${!size?'<p>There are too few complete sentences for a quiz. Search the text below or choose a longer section.</p>':''}
 <div class="stack">${size?tile('Practice','Get feedback after each answer.','practice','pen')+tile('Quiz','Answer first, then see your score and review mistakes.','quiz','quiz','gold'):''}
 ${tile('Ask Ustaad','Find relevant passages in your document.','ask','ask','blue')}</div>`);
 if($('#count'))$('#count').onchange=e=>limit=+e.target.value;
 if($('#keys')){
  $('#keys').oninput=e=>{keyText=e.target.value;keyStatus()};
  keyStatus();
 }
}
function withKey(q){
 if(q.kind!=='exam'||!keyText.trim())return q;
 const map={};
 for(const line of keyText.split(/\n/)){
  const m=line.trim().match(/^(?:Q(?:uestion)?\s*)?(\d+)(?:[.):-]\s*|\s+)(.+)$/i);
  if(m)map[m[1]]=m[2].trim();
 }
 let answer=map[q.num]||q.answer;
 if(q.options.length){
  const idx=q.options.findIndex(x=>norm(x)===norm(answer));
  if(idx>=0)answer=letter(idx);
  else if(/^[A-E][.)]?$/i.test(answer))answer=answer[0].toUpperCase();
  if(answer&&!q.options.some((v,i)=>letter(i)===answer))answer='';
 }
 return {...q,answer};
}
function keyStatus(){
 const n=doc.exam.filter(q=>withKey(q).answer).length;
 $('#keyStatus').textContent=`${n} of ${doc.exam.length} questions have an answer to check against.`;
}
const norm=s=>String(s??'').normalize('NFKC').toLowerCase().trim().replace(/\s+/g,' ').replace(/[.,!?]+$/,'');
const letter=i=>String.fromCharCode(65+i);
function shuffle(arr){
 arr=[...arr];
 for(let i=arr.length-1;i>0;i--){const j=Math.floor(Math.random()*(i+1));[arr[i],arr[j]]=[arr[j],arr[i]]}
 return arr;
}
function start(mode,retry=null){
 let qs=retry||doc[kind].map(withKey);
 if(!retry){
  if(mode==='quiz')qs=shuffle(qs);
  if(kind==='notes'&&mode==='practice')qs.sort((a,b)=>a.order-b.order);
  qs=qs.slice(0,limit);
 }
 session={mode,qs,index:0,answers:[],selected:'',checked:false,finished:false};
 question();
}
function auto(q){
 return q.answer && (q.kind==='gap'||q.options.length||q.answer.split(/\s+/).length<=4);
}
function display(q,a){
 if(q.kind==='exam'&&q.options.length&&/^[A-E]$/.test(a)){
  const option=q.options[a.charCodeAt(0)-65];
  if(option)return a+' · '+option;
 }
 return a||'No answer';
}
function question(){
 const s=session,q=s.qs[s.index],isQuiz=s.mode==='quiz',typed=!q.options.length||(q.kind==='gap'&&!isQuiz);
 const label=isQuiz?'Quiz':'Practice';
 const explanation=q.kind==='gap'?'Fill in the blank':`Question ${q.num}`;
 render('question',`<div class="between">${button('End session','end','close','link')}<span class="tag">${label} · ${s.index+1} of ${s.qs.length}</span></div>
 <div class="progress"><div style="width:${(s.index+1)*100/s.qs.length}%"></div></div>
 <div class="doc"><div><strong>${safe(title)}</strong></div></div>
 <section class="box"><div class="between"><span class="tag">${explanation}</span><span class="small">${source(q.page)}</span></div>
 <div class="prompt" dir="auto">${safe(q.prompt).replace(/_____/g,'<span class="blank">_____</span>')}</div>
 ${typed?`<label for="response">Your answer</label><textarea spellcheck="false" id="response" class="field" dir="auto" rows="${q.kind==='gap'?2:4}" placeholder="Type your answer…" maxlength="5000">${safe(s.selected)}</textarea>`:
 `<div class="stack" role="group" aria-label="Choose an answer">${q.options.map((v,i)=>`<button class="opt" aria-pressed="false" data-i="${i}" data-act="select"><b>${letter(i)}</b>${safe(v)}</button>`).join('')}</div>`}
 <div id="feedback" aria-live="polite"></div><div class="sep"></div>
 <div id="actions" class="between questionFooter"></div></section>`);
 if(typed){
  $('#response').oninput=e=>{s.selected=e.target.value;$('#submit').disabled=!s.selected.trim()};
  $('#response').onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey&&q.kind==='gap'&&s.selected.trim()){e.preventDefault();submit()}};
 }
 const next=s.index+1===s.qs.length?'Finish quiz':'Next question';
 $('#actions').innerHTML=button(isQuiz?'Skip':'Show answer','skip','','link')+`<button class="btn" id="submit" data-act="submit" disabled>${isQuiz?next:'Check answer'}${icon('next')}</button>`;
 if(!auto(q))$('#actions .link').textContent=isQuiz?'Skip':'Review answer';
}
function selectOption(el){
 const s=session,q=s.qs[s.index];
 s.selected=q.kind==='exam'?letter(+el.dataset.i):q.options[+el.dataset.i];
 for(const opt of document.querySelectorAll('.opt')){
  opt.classList.toggle('chosen',opt===el);
  opt.setAttribute('aria-pressed',opt===el);
 }
 $('#submit').disabled=false;
}
function submit(skip=false){
 const s=session,q=s.qs[s.index];
 if(s.checked||(!skip&&!s.selected.trim()))return;
 const a=skip?'':s.selected.trim(),manual=!auto(q)&&!!a;
 const good=!!a&&norm(a)===norm(q.answer);
 const result={a,manual,good:manual?null:good};
 s.answers[s.index]=result;
 s.checked=true;
 if(s.mode==='quiz')return next();
 document.querySelectorAll('.opt,#response').forEach(el=>el.disabled=true);
 $('#feedback').innerHTML=feedback(q,result);
 $('#actions').innerHTML=manual?markButtons():`<span></span>${button(s.index+1===s.qs.length?'See results':'Next question','next','next')}`;
 $('#actions .btn')?.focus({preventScroll:true});
 $('#feedback').scrollIntoView({block:'nearest'});
 $('#actions').scrollIntoView({block:'nearest'});
}
function feedback(q,r){
 const intro=r.good===null?'Check your work':!r.a?'Skipped':r.good?(r.manual?'Marked correct':'Correct!'):(r.manual?'Marked for review':'Review this answer');
 return `<div class="feedback ${r.good===null?'':r.good?'right':'wrong'}"><strong>${intro}</strong>
 ${r.a&&(!r.good||!q.answer)?`<p>Your answer · ${safe(display(q,r.a))}</p>`:''}
 ${q.answer?`<p>${r.manual?'Reference':'Answer'} · <strong>${safe(display(q,q.answer))}</strong></p>`:
 '<p>No answer key was found. Compare your response with your notes or the mark scheme.</p>'}
 ${q.source?`<p>“${safe(q.source)}”</p>`:''}<p class="small">${source(q.page)}</p></div>`;
}
const markButtons=()=>button('Needs review','miss','','btn secondary')+button('I got it right','good','tick');
function mark(good){
 const s=session;
 s.answers[s.index].good=good;
 if(s.mode==='practice')next();else reviewManual();
}
function next(){
 const s=session;
 s.selected='';s.checked=false;
 if(++s.index<s.qs.length)return question();
 reviewManual();
}
function reviewManual(){
 const s=session;
 s.index=s.answers.findIndex(a=>a.good===null);
 if(s.index===-1)return results();
 const q=s.qs[s.index];
 render('manual',`<h1>Check your work</h1><p>${s.answers.filter(a=>a.good===null).length} left to self-mark</p>
 <section class="box"><span class="tag">Question ${q.num}</span><div class="prompt">${safe(q.prompt)}</div>
 ${feedback(q,s.answers[s.index])}<div class="between">${markButtons()}</div></section>`);
}
function results(){
 const s=session;
 const total=s.qs.length,score=s.answers.filter(a=>a.good).length,manual=s.answers.filter(a=>a.manual).length;
 if(!s.finished){
  s.finished=true;saveError=false;
  api('save',{title,total,score,manual,mode:s.mode}).catch(()=>{
   saveError=true;if(view==='result'&&session===s)$('#saveInfo').textContent='Couldn’t save this score on your computer.';
  });
 }
 render('result',`<section class="box"><div class="result"><span class="tag center">${s.mode==='quiz'?'Quiz':'Practice'} complete</span>
 <div class="score">${score} / ${total}</div><h2>${score===total?'All correct!':`${total-score} to review`}</h2>
 <p>${Math.round(score/total*100)}% correct${manual?' · '+manual+' self-marked':''}</p><p class="small" id="saveInfo">${saveError?'Couldn’t save this score on your computer.':''}</p>
 <div class="row center">${score!==total?button('Retry missed','retry','retry'):''}${button('Study again','setup','book',score===total?'btn':'btn secondary')}</div></div>
 ${s.qs.map((q,i)=>`<details class="review"><summary><b class="${s.answers[i].good?'':'negative'}">${s.answers[i].good?'✓':'×'}</b>${safe(q.prompt)}</summary>${feedback(q,s.answers[i])}</details>`).join('')}</section>
 <div class="row center">${button('Choose another document','home','back','link')}</div>`);
}
function ask(){
 render('ask',button('Study options','setup','back','link')+`<h1>Ask Ustaad</h1><p>Search your material for an explanation. Answers are passages from the document.</p>
 <section class="box">${banner()}<div class="sep"></div><form id="askForm"><label for="query">Your question</label>
 <input type="text" class="field" autocomplete="off" placeholder="${title==='Physics notes'?'What is kinetic energy?':'Ask about a topic in your document…'}" id="query" value="${safe(lastQuery)}" maxlength="500" required>
 <button class="btn">Find passages ${icon('next')}</button></form></section>
 <div aria-live="polite" id="answers"></div>`);
 const field=$('#query');
 field.focus();
 if(lastAnswers)answerList();
 $('#askForm').onsubmit=async e=>{
  e.preventDefault();
  const query=field.value.trim();
  if(!query)return;
  lastQuery=query;
  const current=doc;
  try{
   const ans=await api('ask',{id:doc.id,query});
   if(view!=='ask'||current!==doc||query!==lastQuery)return;
   lastAnswers=ans;answerList();
  }catch(err){if($('#answers'))$('#answers').textContent=errorText(err)}
 };
}
function answerList(){
 $('#answers').innerHTML=lastAnswers.length?lastAnswers.map((x,i)=>`<div class="box"><div class="between"><strong>${i?'Related passage':'Best match'}</strong><span class="small">${source(x.page)}</span></div>
 <p dir="auto" class="answer">${safe(x.text)}</p></div>`).join(''):'<div class="info">No close match. Try a key term from the document.</div>';
}
async function showHistory(){
 render('history','<h1>History</h1><div id="scores" aria-live="polite">Loading…</div>');
 try{
  const items=await api('list');
  if(view!=='history')return;
  $('#scores').innerHTML=items.length?
   `<div class="between"><p>Saved on this computer.</p>${button('Clear history','clear','','link negative')}</div><section class="box">${items.map(x=>`<div class="entry"><div><strong>${safe(x.title)}</strong><p class="small">${safe(x.mode)} · ${new Date(x.date*1000).toLocaleDateString(undefined,{day:'numeric',month:'short',year:'numeric'})}${x.manual?' · '+safe(x.manual)+' self-marked':''}</p></div><div class="mark">${safe(x.score)} / ${safe(x.total)}</div></div>`).join('')}</section>`:
   `<div class="box"><h3>No sessions yet</h3><p style="margin:10px 0 20px">Complete a practice session or quiz to see your scores here.</p>${button('Start studying','study','book')}</div>`;
 }catch(e){if($('#scores'))$('#scores').textContent=errorText(e)}
}
function canLeave(){
 return !session||session.finished||confirm('Leave this session? Your unfinished answers will be lost.');
}
document.addEventListener('click',async e=>{
 const b=e.target.closest('[data-act]');
 if(!b||b.disabled)return;
 const act=b.dataset.act;
 if(loading&&act!=='cancel')return;
 if(['home','history','study','end'].includes(act)&&!canLeave())return;
 switch(act){
 case 'cancel':++loadId;controller.abort();loading=false;home();break;
 case 'home':home();break;
 case 'study':if(doc)setup();else home();break;
 case 'history':session=null;showHistory();break;
 case 'clear':
  if(confirm('Delete all Ustaad scores saved on this computer?')){
   try{await api('clear');if(view==='history')showHistory()}
   catch(e){alert(errorText(e))}
  }break;
 case 'choose':file.click();break;
 case 'paste':paste();break;
 case 'text':{
  const text=$('#source').value.trim();
  if(text)load('text',{text},'Pasted text');else $('#source').focus();
  break;
 }
 case 'computer':case 'physics':load('sample',{sample:act},act==='computer'?'Computer Science paper':'Physics notes');break;
 case 'notes':case 'exam':kind=act;setup();break;
 case 'end':case 'setup':setup();break;
 case 'practice':case 'quiz':start(act);break;
 case 'ask':ask();break;
 case 'select':selectOption(b);break;
 case 'submit':submit();break;
 case 'skip':submit(true);break;
 case 'good':case 'miss':mark(act==='good');break;
 case 'next':next();break;
 case 'retry':start(session.mode,session.qs.filter((_,i)=>!session.answers[i].good));break;
 }
});
home();
</script></body></html>"""


if __name__ == "__main__":
    main()
