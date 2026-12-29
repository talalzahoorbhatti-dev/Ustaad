# Ustaad

Ustaad is a free Python study tool for a laptop. Open a PDF or paste text, then practise, take a quiz or ask a question about the material. After setup it works without an internet connection, a cloud account, an API key or a GPU.

## Start on Windows

1. Install Python 3.11 or newer if you need it.
2. Download this repository using **Code → Download ZIP**, then extract it.
3. Double-click **Start Ustaad.cmd**. The first launch installs the PDF reader into a local virtual environment if needed. That step needs internet access.
4. Keep the terminal open while you study. Ustaad opens in your browser. If the browser stays closed, copy the local address printed in the terminal.
5. Press **Ctrl+C** in the terminal to stop Ustaad.

If you have the separate portable ZIP, extract it and double-click its launcher. It includes the PDF reader and only needs Python 3.11+ and a browser. It can run offline from the first launch.

## Start from a terminal

Use a Python 3.11+ environment. Run the first command once while connected.

```sh
python -m pip install pypdf==6.21.4
python ustaad.py
```

On macOS or Linux, use `python3` if needed. You can also run `python ustaad.py --no-browser`. The samples and text input work without pypdf.

## Try it

- **Physics notes** includes definitions about energy and forces. Try asking “What is kinetic energy?” and open the matching page in your own PDF when studying from a file.
- **Computer Science paper** is an original eight-question sample with an answer key. Try a quiz, review errors and retry only the questions you missed.
- **Practice** shows feedback after each answer. With notes you supply the missing term. In a quiz, you choose from alternatives where possible.
- **Past papers** work best with one numbered question per line and A to E options on separate lines. Ustaad recognizes simple answer keys and accepts a pasted key with one line per question, such as `1 B` or `2 RAM`. Without a key, you can compare your answer with a mark scheme and mark it yourself. Longer responses also use self-marking. A skipped question counts as missed.
- **History** shows the last 100 completed sessions on this computer, including the number of self-marked questions. Choose **Clear history** to remove them.

## How it works

Ustaad builds a local TF-IDF index from your text. A sparse TextRank graph ranks sentences. Definition patterns and keyword scoring choose gaps and possible alternatives. Ask Ustaad uses cosine similarity and word overlap to retrieve passages with page numbers. This is extractive natural language processing. It quotes the source and does not run a generative language model.

The server binds to the loopback address on a random port and opens a private session URL. No external scripts, fonts, analytics or online inference are used. Documents and extracted passages stay in memory. Session titles (including filenames), scores, dates, modes and self-mark counts are saved to `~/.ustaad/scores.json`. Anyone using the same computer account can see them. Use **Clear history** on a shared device.

## What to check

- Use a trusted, unlocked, text-based PDF up to 32 MB, 400 pages and 1.5 million extracted characters. For a large textbook, select a chapter. The index covers up to 12,000 passages and each mode offers up to 240 questions.
- Scans need the optional Poppler `pdftoppm` and Tesseract `tesseract` commands with English language data on your PATH. Ustaad tries OCR on up to 12 pages with little text per file. A searchable PDF or pasted text also works.
- The question generator is tuned for English prose. Handwriting, columns, diagrams, formulas and nested exam subparts can be misread or grouped together. Use **Open PDF** to check the original. A score is for revision and is not an official exam grade.
- Automatic checks compare short text with the source or key, ignoring case and a little punctuation. Equivalent wording may need review. Verify suggested questions against the source.

## Development

The Python server, question engine and offline interface are in `ustaad.py`. Run `python -m unittest -v` to exercise the core study features. The sample materials are built in and no personal study files are included.
